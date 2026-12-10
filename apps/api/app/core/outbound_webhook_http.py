"""The only way this backend sends a request to a merchant-chosen URL.

A merchant's webhook URL is checked when it is saved
(app/core/url_safety.py). That check alone left a gap: `httpx.post` then
resolved the hostname again, by itself, at send time. A merchant
controlling their own DNS could answer the first lookup with a public
address and the second with 169.254.169.254 or 10.x, and our worker would
POST a signed payment event to an internal service — a DNS-rebinding SSRF.

This module closes that gap by resolving exactly once per send and making
the TCP connection to that validated address, and nowhere else:

1. The hostname is resolved here, in-process, and EVERY answer is checked
   (`resolve_destination`). In production a single internal answer refuses
   the whole send.
2. httpx is given a network backend that ignores the hostname at connect
   time and dials only the validated addresses. httpx/httpcore never
   perform their own lookup.
3. Everything above TCP still uses the original hostname: the URL (and so
   the Host header), TLS SNI, and certificate verification. A receiver
   behind a CDN or virtual host sees exactly the request it saw before,
   and a certificate that does not match the hostname still fails.
4. Redirects are never followed. A 3xx is reported as the non-2xx it is,
   which is what `httpx.post` already did; following one would be a
   second, unchecked destination.
5. Connect, read and write each have a timeout, and the whole exchange —
   DNS, connect, TLS, request, response — has a hard total deadline, so a
   receiver that trickles bytes cannot hold a worker indefinitely.
6. Proxy environment variables are ignored. A proxy would do its own DNS
   lookup and reopen the gap; nothing in this deployment uses one.

Retries and backoff are not this module's concern; the callers keep their
existing schedules. Failures surface as `httpx.HTTPError` subclasses, the
same contract `httpx.post` gave the callers, so their handling is
unchanged.

Nothing here logs the URL, its query string, headers, or the body.
"""

import logging
import ssl
import time
import typing
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError

import httpcore
import httpx

from app.config import get_settings
from app.core.url_safety import DestinationRefused, IPAddress, resolve_destination

logger = logging.getLogger("infinity.outbound_webhook_http")

_CONNECT_TIMEOUT_SECONDS = 5.0
# Hard ceiling for one send, end to end. Above the callers' 8s per-phase
# timeout so an ordinary slow receiver is unaffected; low enough that a
# scheduler tick is never held for long by one endpoint.
_TOTAL_TIMEOUT_SECONDS = 15.0
# Only the status code is used; a receiver's body is read just far enough
# to let the connection finish cleanly, never buffered without limit.
_MAX_RESPONSE_BYTES = 64 * 1024

# DNS lookups run here so a hung resolver is bounded by the deadline. Small
# and shared: a lookup that outlives its deadline keeps a thread until the
# system resolver gives up, and that must not grow without bound.
_dns_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="webhook-dns")


class WebhookDestinationRefused(httpx.TransportError):
    """The URL points somewhere this server will not connect to.

    A TransportError so callers treat it like any other failed delivery
    (counted, backed off, eventually given up), with no new branch.
    """


def _tls_verify() -> ssl.SSLContext | bool:
    """Certificate verification settings. Always on; a seam so tests can
    trust a local test CA without turning verification off."""
    return True


def _open_tcp(
    ip: str,
    port: int,
    *,
    timeout: float | None,
    local_address: str | None,
    socket_options: typing.Iterable[typing.Any] | None,
) -> httpcore.NetworkStream:
    """Opens the TCP connection to an already-validated IP literal. A
    literal needs no DNS, so nothing can be substituted here."""
    return httpcore.SyncBackend().connect_tcp(
        ip, port, timeout=timeout, local_address=local_address, socket_options=socket_options
    )


def _remaining(deadline: float, exc_type: type[Exception]) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise exc_type("total timeout exceeded")
    return remaining


def _cap(timeout: float | None, deadline: float, exc_type: type[Exception]) -> float:
    remaining = _remaining(deadline, exc_type)
    return remaining if timeout is None else min(timeout, remaining)


class _DeadlineStream(httpcore.NetworkStream):
    """Passes every operation through, shortening each timeout so the
    exchange as a whole cannot outlive the deadline."""

    def __init__(self, inner: httpcore.NetworkStream, deadline: float):
        self._inner = inner
        self._deadline = deadline

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return self._inner.read(max_bytes, _cap(timeout, self._deadline, httpcore.ReadTimeout))

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self._inner.write(buffer, _cap(timeout, self._deadline, httpcore.WriteTimeout))

    def close(self) -> None:
        self._inner.close()

    def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.NetworkStream:
        # server_hostname is the URL's hostname (httpcore passes the origin
        # host), so SNI and certificate matching use the name, not the IP.
        upgraded = self._inner.start_tls(
            ssl_context, server_hostname, _cap(timeout, self._deadline, httpcore.ConnectTimeout)
        )
        return _DeadlineStream(upgraded, self._deadline)

    def get_extra_info(self, info: str) -> typing.Any:
        return self._inner.get_extra_info(info)


class _PinnedBackend(httpcore.NetworkBackend):
    """Connects only to the addresses validated for one hostname."""

    def __init__(self, host: str, addresses: list[IPAddress], deadline: float):
        self._host = host
        self._addresses = addresses
        self._deadline = deadline

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: typing.Iterable[typing.Any] | None = None,
    ) -> httpcore.NetworkStream:
        if _normalise_host(host) != self._host:
            # Redirects are off and the client is single-use, so this only
            # fires if something upstream changes. Fail closed.
            raise httpcore.ConnectError("connection to an unvalidated host refused")

        # Same order the resolver gave, like socket.create_connection, so an
        # endpoint whose first address is unreachable still gets through.
        last_error: Exception | None = None
        for address in self._addresses:
            try:
                stream = _open_tcp(
                    str(address),
                    port,
                    timeout=_cap(timeout, self._deadline, httpcore.ConnectTimeout),
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last_error = exc
                continue
            return _DeadlineStream(stream, self._deadline)
        raise last_error or httpcore.ConnectError("no address to connect to")

    def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: typing.Iterable[typing.Any] | None = None,
    ) -> httpcore.NetworkStream:
        raise httpcore.ConnectError("unix sockets are not a webhook destination")

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


class _PinnedTransport(httpx.HTTPTransport):
    """httpx's own transport — request mapping, exception mapping, TLS —
    with its connection pool rebuilt around the pinned backend.

    HTTPTransport has no public hook for a network backend, so its pool is
    replaced. httpx is pinned in requirements.txt, and
    tests/test_outbound_webhook_ssrf.py proves end to end that the dial
    goes to the validated address; an upgrade that moves this attribute
    fails that test rather than quietly unpinning.
    """

    def __init__(self, backend: _PinnedBackend, *, verify: ssl.SSLContext | bool):
        ssl_context = httpx.create_ssl_context(verify=verify)
        super().__init__(verify=ssl_context, trust_env=False, retries=0)
        if not isinstance(self._pool, httpcore.ConnectionPool):  # pragma: no cover - httpx internals moved
            raise TypeError("httpx transport layout changed; refusing to send unpinned")
        self._pool = httpcore.ConnectionPool(
            ssl_context=ssl_context,
            max_connections=1,
            max_keepalive_connections=0,
            http1=True,
            http2=False,
            retries=0,
            network_backend=backend,
        )


def _normalise_host(host: str) -> str:
    return host.strip().rstrip(".").lower()


def _refuse(reason: str) -> typing.NoReturn:
    logger.warning("outbound webhook destination refused reason=%s", reason)
    raise WebhookDestinationRefused(f"destination refused: {reason}")


def _resolve_before(host: str, port: int, *, enforce: bool, deadline: float) -> list[IPAddress]:
    future = _dns_pool.submit(resolve_destination, host, port, enforce=enforce)
    try:
        return future.result(timeout=_remaining(deadline, httpx.ConnectTimeout))
    except FutureTimeoutError:
        raise httpx.ConnectTimeout("DNS resolution timed out") from None
    except DestinationRefused as exc:
        _refuse(exc.reason)


def send_webhook_request(
    url: str,
    *,
    content: bytes,
    headers: typing.Mapping[str, str],
    timeout: float,
) -> httpx.Response:
    """POSTs `content` to a merchant's URL, connecting only to a validated
    address. Same call shape and failure contract as `httpx.post`.

    The returned response is already closed. Only its status is
    meaningful; the body is read at most `_MAX_RESPONSE_BYTES` deep and
    not kept.
    """
    deadline = time.monotonic() + _TOTAL_TIMEOUT_SECONDS
    enforce = get_settings().environment == "production"

    try:
        target = httpx.URL(url)
    except (httpx.InvalidURL, TypeError):
        _refuse("invalid URL")

    if target.scheme not in ("http", "https"):
        _refuse("unsupported scheme")
    if enforce and target.scheme != "https":
        _refuse("https required")
    if not target.host:
        _refuse("no hostname")

    host = _normalise_host(target.raw_host.decode("ascii"))
    port = target.port or (443 if target.scheme == "https" else 80)
    addresses = _resolve_before(host, port, enforce=enforce, deadline=deadline)

    transport = _PinnedTransport(_PinnedBackend(host, addresses, deadline), verify=_tls_verify())
    timeouts = httpx.Timeout(
        connect=min(_CONNECT_TIMEOUT_SECONDS, timeout),
        read=timeout,
        write=timeout,
        pool=_CONNECT_TIMEOUT_SECONDS,
    )
    with httpx.Client(transport=transport, timeout=timeouts, follow_redirects=False, trust_env=False) as client:
        request = client.build_request("POST", target, content=content, headers=dict(headers))
        response = client.send(request, stream=True, follow_redirects=False)
        try:
            read = 0
            for chunk in response.iter_raw():
                read += len(chunk)
                if read >= _MAX_RESPONSE_BYTES:
                    break
        finally:
            response.close()
    return response
