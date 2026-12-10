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
relaxed outside production — deliberately, and only there.
"""

import ipaddress
import socket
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


def resolve_destination(host: str, port: int, *, enforce: bool) -> list[IPAddress]:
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
            answers = _system_getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except (socket.gaierror, UnicodeError):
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


def validate_outbound_url(raw_url: str, *, field: str = "URL") -> str:
    """Returns the URL if this server may safely request it, else raises.

    Resolves the hostname, because a name is not a promise: `evil.test`
    can have an A record pointing at 127.0.0.1, so checking the literal
    string would miss it. Every resolved address must be public, not just
    the first.

    This is the check at the time of saving, so a merchant hears about a
    bad URL immediately. It is not what keeps delivery safe — DNS can
    change afterwards — so delivery repeats it and pins the connection
    (see app/core/outbound_webhook_http.py).
    """
    settings = get_settings()
    enforce = settings.environment == "production"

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

    try:
        port = parsed.port or 443
    except ValueError:
        raise ValidationAPIError(f"{field} has an invalid port") from None

    try:
        resolve_destination(host, port, enforce=True)
    except DestinationRefused as exc:
        if exc.reason in ("hostname did not resolve", "unparseable DNS answer"):
            raise ValidationAPIError(f"{field} could not be resolved. Check the hostname.") from None
        raise ValidationAPIError(f"{field} resolves to an internal address and cannot be used") from None

    return raw_url
