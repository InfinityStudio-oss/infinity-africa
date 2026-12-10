"""Outbound merchant webhooks cannot be steered at internal addresses.

The bug these pin: a merchant's webhook URL was validated by resolving its
hostname, and then `httpx.post` resolved it a second time to connect. A
merchant who controls their DNS could answer the check with a public
address and the connection with 169.254.169.254 — DNS rebinding — and our
worker would POST a signed payment event into our own network.

Nothing here touches a real network. DNS is answered by a fake resolver
(`url_safety._system_getaddrinfo`), and the TCP dial is intercepted at
`outbound_webhook_http._open_tcp`: the test records which IP the client
tried to reach, then connects it to a local HTTPS server on 127.0.0.1
with a certificate from a throwaway CA. So "dialled 93.184.215.14" below
means the pinned client asked for exactly that address and no other.
"""

import datetime as dt
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpcore
import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from app.config import get_settings
from app.core import outbound_webhook_http as outbound
from app.core import url_safety
from app.core.errors import ValidationAPIError
from app.core.outbound_webhook_http import (
    WebhookDestinationRefused,
    send_webhook_request,
)
from app.core.url_safety import validate_outbound_url

PUBLIC_V4 = "93.184.215.14"
PUBLIC_V4_B = "93.184.215.15"
PUBLIC_V6 = "2606:4700::1111"
HOST = "hooks.merchant.test"
URL = f"https://{HOST}/infinity/webhooks?tenant=abc"


# --- certificates -----------------------------------------------------------


def _key():
    return ec.generate_private_key(ec.SECP256R1())


def _write_pki(directory: Path, *, leaf_names: list[str]) -> tuple[Path, Path, Path]:
    """A CA, and a leaf it signed for `leaf_names`. Returns (ca, cert, key)."""
    now = dt.datetime.now(dt.timezone.utc)
    ca_key = _key()
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Infinity Test CA")])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=True,
                crl_sign=True, encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )

    leaf_key = _key()
    leaf_cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, leaf_names[0])]))
        .issuer_name(ca_name)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in leaf_names]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False
        )
        .sign(ca_key, hashes.SHA256())
    )

    ca_path = directory / "ca.pem"
    cert_path = directory / "leaf.pem"
    key_path = directory / "leaf.key"
    ca_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    cert_path.write_bytes(leaf_cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        leaf_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    return ca_path, cert_path, key_path


# --- local receiver ---------------------------------------------------------


class _Receiver:
    """A merchant receiver on 127.0.0.1. Records what actually arrived."""

    def __init__(self, *, tls_files: tuple[Path, Path] | None):
        self.requests: list[dict] = []
        self.sni: list[str | None] = []
        self.status = 200
        self.extra_headers: dict[str, str] = {}
        self.delay_seconds = 0.0
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                receiver.requests.append({"path": self.path, "headers": dict(self.headers), "body": body})
                if receiver.delay_seconds:
                    time.sleep(receiver.delay_seconds)
                self.send_response(receiver.status)
                for name, value in receiver.extra_headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *_args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        if tls_files is not None:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(str(tls_files[0]), str(tls_files[1]))
            context.sni_callback = lambda _sock, name, _ctx: receiver.sni.append(name)
            self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


# --- fixtures ---------------------------------------------------------------


@pytest.fixture
def production(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def development(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


class _FakeDNS:
    """Answers per hostname. A list of answer-lists is consumed one per
    lookup, which is how a rebinding resolver behaves."""

    def __init__(self):
        self.answers: dict[str, list[list[str]]] = {}
        self.lookups: list[str] = []

    def set(self, host: str, *answer_sets: list[str]):
        self.answers[host] = list(answer_sets)

    def __call__(self, host, port, *args, **kwargs):
        import socket

        self.lookups.append(host)
        queue = self.answers.get(host)
        if not queue:
            raise socket.gaierror("no such host")
        current = queue.pop(0) if len(queue) > 1 else queue[0]
        return [
            (socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))
            for ip in current
        ]


@pytest.fixture
def dns(monkeypatch):
    fake = _FakeDNS()
    monkeypatch.setattr(url_safety, "_system_getaddrinfo", fake)
    return fake


@pytest.fixture
def pki(tmp_path):
    return _write_pki(tmp_path, leaf_names=[HOST])


@pytest.fixture
def receiver(pki, monkeypatch):
    ca, cert, key = pki
    server = _Receiver(tls_files=(cert, key))
    # Verification stays fully on; the client just trusts the test CA
    # instead of the public ones.
    monkeypatch.setattr(outbound, "_tls_verify", lambda: ssl.create_default_context(cafile=str(ca)))
    yield server
    server.close()


@pytest.fixture
def dials(monkeypatch, receiver):
    """Every IP the client tries to connect to. Each dial is answered by
    the local receiver; IPs in `dials.unreachable` fail like a dead host."""

    class Dials(list):
        def __init__(self):
            super().__init__()
            self.unreachable: set[str] = set()

    record = Dials()

    def _dial(ip, port, *, timeout, local_address, socket_options):
        record.append((ip, port))
        if ip in record.unreachable:
            raise httpcore.ConnectError("unreachable")
        return httpcore.SyncBackend().connect_tcp("127.0.0.1", receiver.port, timeout=timeout)

    monkeypatch.setattr(outbound, "_open_tcp", _dial)
    return record


def _send(url=URL, **kwargs):
    return send_webhook_request(
        url,
        content=kwargs.get("content", b'{"event":"collection.success"}'),
        headers=kwargs.get("headers", {"Content-Type": "application/json", "X-Infinity-Event": "collection.success"}),
        timeout=kwargs.get("timeout", 8.0),
    )


# --- normal delivery still works -------------------------------------------


def test_public_https_delivery_reaches_the_receiver_unchanged(production, dns, receiver, dials):
    dns.set(HOST, [PUBLIC_V4])

    response = _send()

    assert response.status_code == 200
    assert response.is_success
    assert dials == [(PUBLIC_V4, 443)]
    [received] = receiver.requests
    # Path and query reach the receiver; Host and SNI carry the hostname,
    # not the pinned IP, so virtual hosts and CDNs route as before.
    assert received["path"] == "/infinity/webhooks?tenant=abc"
    assert received["headers"]["Host"] == HOST
    assert receiver.sni == [HOST]
    assert received["body"] == b'{"event":"collection.success"}'
    assert received["headers"]["X-Infinity-Event"] == "collection.success"


def test_public_ipv6_delivery_works(production, dns, receiver, dials):
    dns.set(HOST, [PUBLIC_V6])

    assert _send().status_code == 200
    assert dials == [(PUBLIC_V6, 443)]


def test_a_non_default_port_is_kept(production, dns, receiver, dials):
    dns.set(HOST, [PUBLIC_V4])

    _send(f"https://{HOST}:8443/hook")

    assert dials == [(PUBLIC_V4, 8443)]
    assert receiver.requests[0]["headers"]["Host"] == f"{HOST}:8443"


def test_an_unreachable_first_address_falls_back_to_the_next_validated_one(production, dns, receiver, dials):
    dns.set(HOST, [PUBLIC_V4, PUBLIC_V4_B])
    dials.unreachable.add(PUBLIC_V4)

    assert _send().status_code == 200
    assert dials == [(PUBLIC_V4, 443), (PUBLIC_V4_B, 443)]


def test_non_2xx_is_returned_not_raised(production, dns, receiver, dials):
    dns.set(HOST, [PUBLIC_V4])
    receiver.status = 500

    response = _send()

    assert response.status_code == 500
    assert not response.is_success


# --- DNS rebinding ----------------------------------------------------------


def test_rebinding_between_save_and_send_is_refused(production, dns, receiver, dials):
    """The exploit: public when the URL is saved, internal when it is used."""
    dns.set(HOST, [PUBLIC_V4], ["169.254.169.254"])

    assert validate_outbound_url(URL, field="Webhook URL") == URL  # save-time check passes

    with pytest.raises(WebhookDestinationRefused):
        _send()

    assert dials == []
    assert receiver.requests == []


def test_the_connection_uses_the_address_that_was_checked_not_a_fresh_lookup(production, dns, receiver, dials):
    """The narrow window: public at the send-time check, internal for any
    lookup after it. One lookup happens, and the dial goes to its answer."""
    dns.set(HOST, [PUBLIC_V4], ["127.0.0.1"], ["10.0.0.7"])

    assert _send().status_code == 200

    assert dns.lookups == [HOST]
    assert dials == [(PUBLIC_V4, 443)]


def test_each_send_rechecks_rather_than_trusting_an_earlier_result(production, dns, receiver, dials):
    dns.set(HOST, [PUBLIC_V4], ["10.0.0.7"])

    assert _send().status_code == 200
    with pytest.raises(WebhookDestinationRefused):
        _send()

    assert dials == [(PUBLIC_V4, 443)]


# --- internal and metadata destinations -------------------------------------


INTERNAL_ANSWERS = [
    "127.0.0.1",
    "10.0.0.5",
    "172.16.0.1",
    "192.168.1.1",
    "169.254.169.254",  # AWS / GCP / Azure IMDS
    "169.254.1.1",
    "100.100.100.200",  # Alibaba metadata, CGNAT space
    "100.64.0.1",
    "168.63.129.16",  # Azure WireServer
    "0.0.0.0",
    "224.0.0.1",
    "240.0.0.1",
    "255.255.255.255",
    "198.18.0.1",
    "::1",
    "::",
    "fe80::1",
    "fc00::1",
    "fd00:ec2::254",  # AWS IMDS over IPv6
    "ff02::1",
    "::ffff:127.0.0.1",
    "::ffff:169.254.169.254",
    "::ffff:10.0.0.1",
    "2002:a00:1::1",  # 6to4 wrapping 10.0.0.1
    "64:ff9b::a9fe:a9fe",  # NAT64 of 169.254.169.254
    "fec0::1",  # deprecated site-local; ipaddress still calls it global
]


@pytest.mark.parametrize("address", INTERNAL_ANSWERS)
def test_a_hostname_resolving_internal_is_refused_before_connecting(address, production, dns, dials):
    dns.set(HOST, [address])

    with pytest.raises(WebhookDestinationRefused):
        _send()

    assert dials == []


@pytest.mark.parametrize("address", INTERNAL_ANSWERS)
def test_save_time_validation_uses_the_same_rules(address, production, dns):
    dns.set(HOST, [address])

    with pytest.raises(ValidationAPIError):
        validate_outbound_url(URL, field="Webhook URL")


@pytest.mark.parametrize(
    "url",
    [
        "https://169.254.169.254/latest/meta-data/",
        "https://127.0.0.1/hook",
        "https://10.1.2.3/hook",
        "https://[::1]/hook",
        "https://[fd00:ec2::254]/hook",
        "https://[::ffff:10.0.0.1]/hook",
        "https://metadata.google.internal/computeMetadata/v1/",
        "https://metadata/",
    ],
)
def test_literal_internal_and_metadata_urls_are_refused_without_a_lookup(url, production, dns, dials):
    with pytest.raises(WebhookDestinationRefused):
        _send(url)

    assert dials == []
    assert dns.lookups == []


@pytest.mark.parametrize(
    "answers",
    [
        [PUBLIC_V4, "10.0.0.1"],
        ["10.0.0.1", PUBLIC_V4],
        [PUBLIC_V6, "::1"],
        [PUBLIC_V4, "fd00:ec2::254"],
    ],
)
def test_mixed_public_and_internal_answers_are_refused_entirely(answers, production, dns, dials):
    """Not filtered down to the public half: an answer containing an
    internal address is the shape a rebinding attempt takes."""
    dns.set(HOST, answers)

    with pytest.raises(WebhookDestinationRefused):
        _send()
    with pytest.raises(ValidationAPIError):
        validate_outbound_url(URL, field="Webhook URL")

    assert dials == []


def test_an_unresolvable_host_fails_cleanly(production, dns, dials):
    with pytest.raises(WebhookDestinationRefused):
        _send()
    assert dials == []


def test_plain_http_is_refused_in_production(production, dns, dials):
    dns.set(HOST, [PUBLIC_V4])

    with pytest.raises(WebhookDestinationRefused):
        _send(f"http://{HOST}/hook")

    assert dials == []


@pytest.mark.parametrize("url", ["ftp://hooks.merchant.test/x", "file:///etc/passwd", "not a url"])
def test_non_http_schemes_are_refused(url, production, dns, dials):
    with pytest.raises(WebhookDestinationRefused):
        _send(url)
    assert dials == []


# --- redirects --------------------------------------------------------------


@pytest.mark.parametrize(
    "location",
    [
        "http://169.254.169.254/latest/meta-data/iam/",
        "https://127.0.0.1/admin",
        f"https://{HOST}/elsewhere",
    ],
)
@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_redirects_are_never_followed(status, location, production, dns, receiver, dials):
    dns.set(HOST, [PUBLIC_V4])
    receiver.status = status
    receiver.extra_headers = {"Location": location}

    response = _send()

    assert response.status_code == status
    assert not response.is_success
    assert dials == [(PUBLIC_V4, 443)]
    assert len(receiver.requests) == 1


# --- TLS --------------------------------------------------------------------


def test_a_certificate_for_another_hostname_is_rejected(production, dns, tmp_path, monkeypatch):
    """Pinning the IP must not weaken TLS: the certificate is still checked
    against the URL's hostname, not the address dialled."""
    ca, cert, key = _write_pki(tmp_path, leaf_names=["someone-else.test"])
    server = _Receiver(tls_files=(cert, key))
    monkeypatch.setattr(outbound, "_tls_verify", lambda: ssl.create_default_context(cafile=str(ca)))
    monkeypatch.setattr(
        outbound,
        "_open_tcp",
        lambda ip, port, **kw: httpcore.SyncBackend().connect_tcp("127.0.0.1", server.port, timeout=kw["timeout"]),
    )
    dns.set(HOST, [PUBLIC_V4])
    try:
        with pytest.raises(httpx.ConnectError):
            _send()
        assert server.requests == []
    finally:
        server.close()


def test_verification_is_on_by_default(production, dns, pki, monkeypatch):
    """Without the test CA trusted, the same server must be refused - so
    the passing tests above are not passing because verification is off."""
    _ca, cert, key = pki
    server = _Receiver(tls_files=(cert, key))
    monkeypatch.setattr(
        outbound,
        "_open_tcp",
        lambda ip, port, **kw: httpcore.SyncBackend().connect_tcp("127.0.0.1", server.port, timeout=kw["timeout"]),
    )
    dns.set(HOST, [PUBLIC_V4])
    try:
        with pytest.raises(httpx.ConnectError):
            _send()
        assert server.requests == []
    finally:
        server.close()


# --- timeouts, proxies, logging ---------------------------------------------


def test_a_receiver_that_stalls_hits_the_total_deadline(production, dns, receiver, dials, monkeypatch):
    monkeypatch.setattr(outbound, "_TOTAL_TIMEOUT_SECONDS", 0.5)
    dns.set(HOST, [PUBLIC_V4])
    receiver.delay_seconds = 3.0

    started = time.monotonic()
    with pytest.raises(httpx.TimeoutException):
        _send(timeout=8.0)

    assert time.monotonic() - started < 2.5


def test_a_hung_resolver_hits_the_total_deadline(production, monkeypatch, dials):
    monkeypatch.setattr(outbound, "_TOTAL_TIMEOUT_SECONDS", 0.3)

    def _slow(*_args, **_kwargs):
        time.sleep(1.5)
        raise OSError("too late")

    monkeypatch.setattr(url_safety, "_system_getaddrinfo", _slow)

    with pytest.raises(httpx.ConnectTimeout):
        _send()
    assert dials == []


def test_proxy_environment_variables_cannot_reroute_the_connection(production, dns, receiver, dials, monkeypatch):
    """A proxy would make its own DNS lookup and reopen the gap."""
    for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "HTTP_PROXY"):
        monkeypatch.setenv(name, "http://10.9.9.9:3128")
    dns.set(HOST, [PUBLIC_V4])

    assert _send().status_code == 200
    assert dials == [(PUBLIC_V4, 443)]


def test_a_refusal_logs_no_url_query_or_host(production, dns, dials, caplog):
    dns.set(HOST, ["10.0.0.1"])

    with caplog.at_level("DEBUG"), pytest.raises(WebhookDestinationRefused) as exc:
        _send(f"https://{HOST}/hook?token=s3cr3t-value")

    logged = caplog.text + str(exc.value)
    assert "s3cr3t-value" not in logged
    assert HOST not in logged
    assert "internal address" in logged


# --- development keeps working ----------------------------------------------


def test_localhost_over_http_still_works_in_development(development, dns, monkeypatch):
    server = _Receiver(tls_files=None)
    seen = []

    def _dial(ip, port, *, timeout, local_address, socket_options):
        seen.append((ip, port))
        return httpcore.SyncBackend().connect_tcp("127.0.0.1", server.port, timeout=timeout)

    monkeypatch.setattr(outbound, "_open_tcp", _dial)
    dns.set("localhost", ["127.0.0.1"])
    try:
        assert _send("http://localhost:3000/hook").status_code == 200
        assert seen == [("127.0.0.1", 3000)]
    finally:
        server.close()


# --- end to end through the delivery worker ---------------------------------


def test_the_worker_counts_a_rebound_destination_as_a_failed_attempt(fake_client, production, dns, dials):
    """Delivery semantics are unchanged: a refused destination is an
    ordinary failed attempt - retried on the usual schedule, nothing sent,
    no response code invented."""
    from app.core.secret_box import encrypt_secret
    from app.services.webhook_delivery import deliver_event
    from tests.factories import create_merchant

    merchant = create_merchant(
        fake_client, webhook_url=URL, webhook_secret_encrypted=encrypt_secret("whsec_test_value")
    )
    event = fake_client.seed(
        "webhook_events",
        {
            "merchant_id": merchant["id"],
            "event_name": "collection.success",
            "payload": {"event": "collection.success"},
            "target_url": URL,
            "status": "pending",
            "attempts": 0,
        },
    )
    dns.set(HOST, ["169.254.169.254"])

    assert deliver_event(fake_client, event) is False
    # Exactly one lookup, made by the send itself. The worker's own
    # pre-check no longer resolves, so the only check is the one whose
    # answer the connection is pinned to.
    assert dns.lookups == [HOST]

    stored = next(r for r in fake_client.table("webhook_events")._table.rows if r["id"] == event["id"])
    assert stored["status"] == "retrying"
    assert stored["attempts"] == 1
    assert stored.get("response_status_code") is None
    assert dials == []


# --- DNS lookups are bounded and isolated -----------------------------------


@pytest.fixture
def fast_lookups(monkeypatch):
    monkeypatch.setattr(url_safety, "_LOOKUP_TIMEOUT_SECONDS", 0.2)


def test_a_name_server_that_never_answers_does_not_stall_other_merchants(
    production, fast_lookups, monkeypatch, receiver, dials
):
    """The review finding: a hung resolver on one merchant's host used to
    fill a shared 4-thread pool, after which every other merchant's send
    failed. Now the hung host only ever holds its own few slots."""
    release = threading.Event()
    good = "good.merchant.test"

    def _resolver(host, port, *args, **kwargs):
        import socket

        if host == HOST:
            release.wait(10)  # a name server that never answers
            raise socket.gaierror("gave up")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_V4, port))]

    monkeypatch.setattr(url_safety, "_system_getaddrinfo", _resolver)
    try:
        for _ in range(12):
            with pytest.raises(httpx.ConnectTimeout):
                _send()
        # Another merchant, immediately afterwards: unaffected. (The test
        # receiver's certificate is for HOST, so only the connection is
        # asserted here, not TLS.)
        with pytest.raises(httpx.ConnectError):
            _send(f"https://{good}/hook")
        assert dials == [(PUBLIC_V4, 443)]
    finally:
        release.set()


def test_lookups_for_one_host_are_capped(fast_lookups, monkeypatch):
    release = threading.Event()

    def _hang(host, port, *args, **kwargs):
        release.wait(10)
        raise OSError("gave up")

    monkeypatch.setattr(url_safety, "_system_getaddrinfo", _hang)
    try:
        for _ in range(url_safety._MAX_LOOKUPS_PER_HOST):
            with pytest.raises(url_safety.ResolutionUnavailable):
                url_safety.resolve_destination(HOST, 443, enforce=True)
        started = time.monotonic()
        with pytest.raises(url_safety.ResolutionUnavailable):
            url_safety.resolve_destination(HOST, 443, enforce=True)
        # Refused straight away rather than waiting out another timeout.
        assert time.monotonic() - started < 0.1
    finally:
        release.set()


def test_an_unexpected_resolver_error_is_an_ordinary_refusal(production, monkeypatch, dials):
    """Anything else escaping would skip the attempt counter, so the event
    would be retried every sweep with no backoff and never give up."""

    def _boom(*_args, **_kwargs):
        raise RuntimeError("resolver exploded")

    monkeypatch.setattr(url_safety, "_system_getaddrinfo", _boom)

    with pytest.raises(WebhookDestinationRefused):
        _send()
    assert dials == []


# --- enforcement fails closed -------------------------------------------------


@pytest.mark.parametrize("environment", ["staging", "sandbox", "Production", "prod"])
def test_any_environment_other_than_development_enforces(environment, monkeypatch, dns, dials):
    monkeypatch.setenv("ENVIRONMENT", environment)
    get_settings.cache_clear()
    try:
        dns.set(HOST, ["10.0.0.1"])
        with pytest.raises(WebhookDestinationRefused):
            _send()
        with pytest.raises(ValidationAPIError):
            validate_outbound_url(URL, field="Webhook URL")
        assert dials == []
    finally:
        get_settings.cache_clear()


# --- nothing of the URL reaches Sentry ----------------------------------------


@pytest.fixture
def sentry_events(monkeypatch):
    """The real init_sentry() configuration, with a transport that keeps
    envelopes in memory instead of sending them anywhere."""
    import sentry_sdk
    from sentry_sdk.transport import Transport

    from app.core import monitoring

    captured: list = []

    class _Keep(Transport):
        def capture_envelope(self, envelope):
            captured.append(envelope.serialize().decode("utf-8", "replace"))

    real_init = sentry_sdk.init
    monkeypatch.setenv("SENTRY_DSN", "https://public@o0.ingest.sentry.io/0")
    get_settings.cache_clear()
    monkeypatch.setattr(sentry_sdk, "init", lambda **kw: real_init(transport=_Keep, **kw))
    assert monitoring.init_sentry()
    try:
        yield captured
    finally:
        sentry_sdk.get_client().close()
        # The SDK falls back to the SENTRY_DSN environment variable when
        # given no DSN, so remove it first; and keep the in-memory
        # transport, so nothing after this test can reach the network.
        monkeypatch.delenv("SENTRY_DSN", raising=False)
        real_init(dsn="", transport=_Keep, default_integrations=False)
        assert not sentry_sdk.get_client().dsn  # nothing configured to send to
        get_settings.cache_clear()


def test_a_webhook_url_and_query_never_reach_sentry(production, sentry_events, dns, receiver, dials):
    """The review finding: httpx breadcrumbs carried the full URL and its
    query into the next Sentry event - the "delivery exhausted" alert sends
    one right after a failed POST."""
    import sentry_sdk

    dns.set(HOST, [PUBLIC_V4])
    receiver.status = 500

    _send(f"https://{HOST}/hooks/tok-PATHSECRET?token=QUERYSECRET&order=ORD-77")
    sentry_sdk.capture_message("webhook delivery exhausted - merchant will not receive this event")
    sentry_sdk.flush()

    blob = "\n".join(sentry_events)
    assert "webhook delivery exhausted" in blob  # the event really was captured
    assert "QUERYSECRET" not in blob
    assert "ORD-77" not in blob
    assert "PATHSECRET" not in blob
