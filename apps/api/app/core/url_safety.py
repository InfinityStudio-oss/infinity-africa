"""Validation for URLs this backend will itself make requests to.

A merchant chooses their own webhook URL, and the server then fetches it —
on a test delivery and on every real event. That makes the field a
server-side request forgery vector: without a check, a merchant can point
it at `http://169.254.169.254/` and have our infrastructure fetch cloud
metadata for them, or sweep internal addresses and learn what responds from
the timing.

`HttpUrl` alone does not help. It validates that a string is shaped like a
URL, not that the URL is somewhere we should be willing to go.

Two rules, both enforced only in production:

- **HTTPS.** A webhook carries payment events and a signature; over plain
  http both are readable and alterable in transit.
- **Public addresses only.** Loopback, private ranges, link-local,
  reserved, multicast, unspecified, shared (CGNAT) space and cloud metadata
  addresses are all refused, for IPv4 and IPv6 — including IPv6 forms that
  carry an IPv4 address inside them (`::ffff:127.0.0.1`, 6to4).

The check here runs when the URL is saved. It cannot be the only one: DNS
can change between saving and sending (a rebinding attack), and even
between a check and the connection made a moment later. The delivery path
(app/core/outbound_webhook_http.py) therefore resolves again at send time
with `resolve_destination`, and connects only to the address it validated.

Local development needs `http://localhost` to work, so the check is
relaxed in `development` and `test` — deliberately, and only there. Every
other environment name, including a typo or a new staging environment,
is treated as production: a check that fails open on an unexpected
string is not a check.
"""

import ipaddress
import socket
import threading
from urllib.parse import urlparse

from app.config import get_settings
from app.core.errors import ValidationAPIError

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

# Refused outright by name, before any lookup.
_METADATA_HOSTS = {"169.254.169.254", "metadata.google.internal", "metadata"}

# Refused even though some of them look public. 169.254.169.254 and
# fd00:ec2::254 are already covered by link-local / private, but they are
# named because they are the specific addresses an SSRF attempt wants.
# 168.63.129.16 is Azure's WireServer: a genuinely public-looking address
# that only answers from inside Azure, so the range checks alone pass it.
# 100.100.100.200 (Alibaba) sits in shared CGNAT space, which is_global
# already rejects; it is listed so the intent survives a refactor.
_METADATA_IPS: frozenset[IPAddress] = frozenset(
    ipaddress.ip_address(a)
    for a in ("169.254.169.254", "fd00:ec2::254", "168.63.129.16", "100.100.100.200")
)

def _system_getaddrinfo(*args, **kwargs):
    """The real resolver, looked up at call time.

    A seam so tests can answer DNS without patching socket globally (which
    would also redirect a local test server's loopback lookups) - and
    resolved late, so a test that DOES patch socket.getaddrinfo to forbid
    network access still sees every lookup made here.
    """
    return socket.getaddrinfo(*args, **kwargs)


# Environments where internal destinations are allowed (a receiver on
# localhost). Anything else enforces.
_RELAXED_ENVIRONMENTS = frozenset({"development", "test"})


def enforce_public_destinations() -> bool:
    """Whether outbound URLs must be HTTPS and public. Fails closed."""
    return get_settings().environment.strip().lower() not in _RELAXED_ENVIRONMENTS


# DNS lookups are bounded three ways. socket.getaddrinfo has no timeout of
# its own, and a merchant controls their own name server: one that never
# answers held the calling thread for as long as the OS resolver liked.
# Run on a shared pool, that let one merchant's dead name server queue up
# behind every other merchant's delivery. Now each lookup gets its own
# short-lived thread and a hard timeout, and in-flight lookups are capped
# per hostname and overall, so a hung name server can only ever occupy a
# few slots and the rest of the platform keeps resolving.
_LOOKUP_TIMEOUT_SECONDS = 5.0
_MAX_LOOKUPS_IN_FLIGHT = 32
_MAX_LOOKUPS_PER_HOST = 2
_lookup_lock = threading.Lock()
_lookups_in_flight: dict[str, int] = {}


class ResolutionUnavailable(Exception):
    """The lookup timed out, or too many are already in flight. Not a
    verdict on the destination - retrying later may succeed."""


def _bounded_getaddrinfo(host: str, port: int, *, timeout: float) -> list:
    with _lookup_lock:
        if (
            sum(_lookups_in_flight.values()) >= _MAX_LOOKUPS_IN_FLIGHT
            or _lookups_in_flight.get(host, 0) >= _MAX_LOOKUPS_PER_HOST
        ):
            raise ResolutionUnavailable("too many lookups in flight")
        _lookups_in_flight[host] = _lookups_in_flight.get(host, 0) + 1

    outcome: dict[str, object] = {}
    done = threading.Event()

    def _run() -> None:
        try:
            outcome["answers"] = _system_getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except BaseException as exc:  # noqa: BLE001 - reported to the waiter below
            outcome["error"] = exc
        finally:
            # Released when the lookup really ends, not when the caller
            # stops waiting: a hung lookup keeps its slot, which is what
            # stops it being retried into an unbounded pile of threads.
            with _lookup_lock:
                remaining = _lookups_in_flight.get(host, 1) - 1
                if remaining > 0:
                    _lookups_in_flight[host] = remaining
                else:
                    _lookups_in_flight.pop(host, None)
            done.set()

    threading.Thread(target=_run, name="outbound-dns", daemon=True).start()
    if not done.wait(max(0.0, timeout)):
        raise ResolutionUnavailable("DNS lookup timed out")
    if "error" in outcome:
        raise outcome["error"]  # type: ignore[misc]
    return outcome["answers"]  # type: ignore[return-value]


def is_public_address(ip: IPAddress) -> bool:
    """True only for an address this server may connect to on a merchant's
    behalf.

    `is_global` is the main test — it is the narrowest of the ipaddress
    predicates, and also excludes shared address space, benchmarking and
    documentation ranges that `is_private` misses. The explicit checks
    beside it are belt and braces: each is cheap, and a Python version
    that changes one table should not silently open a range.
    """
    if ip in _METADATA_IPS:
        return False

    if isinstance(ip, ipaddress.IPv6Address):
        # An IPv6 address can carry an IPv4 one that some network stacks
        # will route to. Judge the inner address too.
        embedded = [ip.ipv4_mapped, ip.sixtofour]
        if ip.teredo is not None:
            embedded.extend(ip.teredo)
        for inner in embedded:
            if inner is not None and not is_public_address(inner):
                return False

    # NAT64 (64:ff9b::/96) falls inside ::/8, which ipaddress marks
    # reserved, so it is refused below even when it wraps a public IPv4
    # address. That is the safe direction and is intentional: do not
    # "fix" it by allowing the prefix without also judging the embedded
    # address. The same holds for IPv4-compatible ::a.b.c.d.
    if isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local:
        # fec0::/10 - deprecated, but is_global still reports True for it.
        return False

    return ip.is_global and not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


class DestinationRefused(Exception):
    """The destination is not one this server may connect to.

    `reason` is a fixed, URL-free phrase safe to log or show; the URL
    itself is merchant-controlled text and is never put in the message.
    """

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def resolve_destination(
    host: str, port: int, *, enforce: bool, timeout: float = _LOOKUP_TIMEOUT_SECONDS
) -> list[IPAddress]:
    """Every address `host` resolves to, in resolver order, each validated.

    With `enforce`, ALL answers must be public: a response mixing a public
    and a private address is refused outright rather than filtered. A
    legitimate endpoint has no reason to publish an internal address, and
    an answer that does is the shape a rebinding attempt takes.

    Without `enforce` (development) every answer is returned unchecked, so
    a receiver on localhost keeps working.

    The caller must connect only to the addresses returned here and must
    not resolve the name again — that second lookup is the gap this
    function exists to close.

    Raises ResolutionUnavailable if the lookup cannot finish within
    `timeout` or too many are already running; DestinationRefused for
    everything else, including any unexpected resolver error.
    """
    host = host.strip().rstrip(".").lower()
    if not host:
        raise DestinationRefused("no hostname")
    if enforce and host in _METADATA_HOSTS:
        raise DestinationRefused("metadata host")

    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None

    if literal is not None:
        addresses: list[IPAddress] = [literal]
    else:
        try:
            answers = _bounded_getaddrinfo(host, port, timeout=min(timeout, _LOOKUP_TIMEOUT_SECONDS))
        except ResolutionUnavailable:
            raise
        except Exception:  # noqa: BLE001 - gaierror, UnicodeError, or anything odd
            # Every failure to resolve is the same answer: no address to
            # check, so nothing to connect to. An unexpected exception type
            # must not escape as something callers do not handle.
            raise DestinationRefused("hostname did not resolve") from None
        addresses = []
        for entry in answers:
            # Strip an IPv6 zone id ("fe80::1%eth0"); the address alone
            # decides whether it is allowed.
            raw = str(entry[4][0]).split("%", 1)[0]
            try:
                candidate = ipaddress.ip_address(raw)
            except ValueError:
                # Unparseable answer: refuse rather than skip, since
                # skipping is how a filter gets talked past.
                raise DestinationRefused("unparseable DNS answer") from None
            if candidate not in addresses:
                addresses.append(candidate)

    if not addresses:
        raise DestinationRefused("hostname did not resolve")

    if enforce and not all(is_public_address(a) for a in addresses):
        raise DestinationRefused("resolves to an internal address")

    return addresses


def validate_outbound_url(raw_url: str, *, field: str = "URL", resolve: bool = True) -> str:
    """Returns the URL if this server may safely request it, else raises.

    Resolves the hostname, because a name is not a promise: `evil.test`
    can have an A record pointing at 127.0.0.1, so checking the literal
    string would miss it. Every resolved address must be public, not just
    the first.

    This is the check at the time of saving, so a merchant hears about a
    bad URL immediately. It is not what keeps delivery safe — DNS can
    change afterwards — so delivery repeats it and pins the connection
    (see app/core/outbound_webhook_http.py).

    `resolve=False` checks everything except DNS: scheme, metadata host
    names and literal IPs. The delivery worker uses that form, because the
    send itself resolves (bounded) and pins; a second lookup there only
    added a slow, unbounded step to a shared sequential queue.
    """
    enforce = enforce_public_destinations()

    parsed = urlparse(raw_url)

    if parsed.scheme not in ("http", "https"):
        raise ValidationAPIError(f"{field} must start with https://")

    if enforce and parsed.scheme != "https":
        raise ValidationAPIError(f"{field} must use https:// so payloads and signatures cannot be read in transit")

    host = (parsed.hostname or "").lower()
    if not host:
        raise ValidationAPIError(f"{field} must include a hostname")

    if not enforce:
        return raw_url

    if host in _METADATA_HOSTS:
        raise ValidationAPIError(f"{field} must be a public address")

    # A literal IP needs no lookup; a name does.
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None

    if literal is not None:
        if not is_public_address(literal):
            raise ValidationAPIError(f"{field} must be a public address, not an internal one")
        return raw_url

    if not resolve:
        return raw_url

    try:
        port = parsed.port or 443
    except ValueError:
        raise ValidationAPIError(f"{field} has an invalid port") from None

    try:
        resolve_destination(host, port, enforce=True)
    except ResolutionUnavailable:
        raise ValidationAPIError(f"{field} could not be resolved. Check the hostname.") from None
    except DestinationRefused as exc:
        if exc.reason in ("hostname did not resolve", "unparseable DNS answer"):
            raise ValidationAPIError(f"{field} could not be resolved. Check the hostname.") from None
        raise ValidationAPIError(f"{field} resolves to an internal address and cannot be used") from None

    return raw_url
