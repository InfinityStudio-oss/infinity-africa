"""Super Admin webhook endpoint review — /v1/admin/webhook-endpoints.

Covers: who may reach it (role AND MFA, by direct API request), that
search/filter/paging stay inside what was asked for, that the endpoint is
redacted before it leaves the API, that nothing contacts a merchant URL,
and that review changes are attributed and audited without the URL or
the note text.
"""

import logging
import socket
import uuid
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.core.webhook_url_display import (
    REDACTED,
    looks_like_secret,
    sanitize_webhook_url,
)
from app.main import app
from tests.factories import (
    TEST_JWT_SECRET,
    auth_headers,
    create_merchant,
    make_merchant_member,
    make_super_admin,
)

client = TestClient(app)

LIST = "/v1/admin/webhook-endpoints"

SECRET_URL = (
    "https://hookuser:hookpass@api.acme.example/webhooks/T0ABCD1234/"
    "B0XYZ98765/a8F3kQ9zLmN2pR7tVw4Xy6Zb?token=sk_live_QUERYVALUE123&mode=x#frag-secret"
)


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setenv("SUPABASE_JWT_SECRET", TEST_JWT_SECRET)
    monkeypatch.setenv("REQUIRE_SUPER_ADMIN_MFA", "true")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def admin(fake_client):
    user_id = uuid.uuid4()
    make_super_admin(fake_client, user_id)
    fake_client.seed_auth_user(user_id, email="ops@example.com", full_name="Ops Reviewer")
    return user_id


def _admin_headers(user_id):
    return auth_headers(user_id, aal="aal2")


def _review(merchant_id, admin_id, body):
    return client.put(f"{LIST}/{merchant_id}/review", json=body, headers=_admin_headers(admin_id))


# --- Access control -----------------------------------------------------


def test_unauthenticated_request_is_refused(fake_client):
    assert client.get(LIST).status_code in (401, 403)
    assert client.put(f"{LIST}/{uuid.uuid4()}/review", json={"review_state": "escalated"}).status_code in (
        401,
        403,
    )


def test_merchant_admin_is_refused_even_with_mfa(fake_client):
    merchant = create_merchant(fake_client, webhook_url=SECRET_URL)
    user_id = uuid.uuid4()
    make_merchant_member(fake_client, merchant["id"], user_id, "MERCHANT_ADMIN")
    headers = auth_headers(user_id, aal="aal2")

    listed = client.get(LIST, headers=headers)
    assert listed.status_code == 403
    assert "api.acme.example" not in listed.text

    updated = client.put(f"{LIST}/{merchant['id']}/review", json={"review_state": "escalated"}, headers=headers)
    assert updated.status_code == 403
    assert fake_client.table("merchant_webhook_reviews")._table.rows == []


def test_super_admin_without_second_factor_is_refused(fake_client, admin):
    create_merchant(fake_client, webhook_url=SECRET_URL)
    for aal in (None, "aal1"):
        headers = auth_headers(admin, aal=aal)
        response = client.get(LIST, headers=headers)
        assert response.status_code == 403, aal
        assert response.json()["error"]["code"] == "mfa_required"
        assert "api.acme.example" not in response.text
        assert (
            client.put(
                f"{LIST}/{uuid.uuid4()}/review", json={"review_state": "escalated"}, headers=headers
            ).status_code
            == 403
        )
    assert fake_client.table("merchant_webhook_reviews")._table.rows == []


def test_super_admin_with_second_factor_is_allowed(fake_client, admin):
    create_merchant(fake_client)
    assert client.get(LIST, headers=_admin_headers(admin)).status_code == 200


# --- Redaction in the API response -------------------------------------


def test_list_never_returns_credentials_query_fragment_or_token_segments(fake_client, admin):
    create_merchant(
        fake_client,
        business_name="Acme",
        webhook_url=SECRET_URL,
        webhook_secret_encrypted="gAAAAA-ciphertext-should-never-leave",
    )

    response = client.get(LIST, headers=_admin_headers(admin))
    assert response.status_code == 200
    body = response.text
    for leaked in (
        "hookuser",
        "hookpass",
        "sk_live_QUERYVALUE123",
        "token=",
        "mode=x",
        "frag-secret",
        "a8F3kQ9zLmN2pR7tVw4Xy6Zb",
        "T0ABCD1234",
        "B0XYZ98765",
        "ciphertext",
        SECRET_URL,
    ):
        assert leaked not in body, leaked

    row = response.json()["data"][0]
    endpoint = row["endpoint"]
    assert endpoint["configured"] is True
    assert endpoint["host"] == "api.acme.example"
    assert endpoint["scheme"] == "https"
    assert endpoint["endpoint_display"].startswith("https://api.acme.example/webhooks/")
    assert endpoint["had_credentials"] is True
    assert endpoint["had_query"] is True
    assert endpoint["had_fragment"] is True
    assert endpoint["has_signing_secret"] is True
    assert endpoint["redacted_segments"] == 3


def test_delivery_health_has_no_payload_or_target_url(fake_client, admin):
    merchant = create_merchant(fake_client, webhook_url="https://hooks.example/in")
    fake_client.seed(
        "webhook_events",
        {
            "merchant_id": merchant["id"],
            "event_name": "payment.succeeded",
            "payload": {"customer_phone": "255700000001", "amount": "5000"},
            "target_url": "https://hooks.example/in?token=deliverysecret",
            "status": "failed",
            "response_status_code": 500,
        },
    )

    response = client.get(LIST, headers=_admin_headers(admin))
    row = response.json()["data"][0]
    assert row["last_delivery"]["status"] == "failed"
    assert row["last_delivery"]["response_code"] == 500
    for leaked in ("255700000001", "deliverysecret", "customer_phone", "payload", "target_url"):
        assert leaked not in response.text, leaked


# --- Search, filters, paging stay inside what was asked ----------------


def _seed_three(fake_client):
    alpha = create_merchant(fake_client, business_name="Alpha Traders", webhook_url="https://alpha.example/hook")
    bravo = create_merchant(fake_client, business_name="Bravo Foods", webhook_url=None)
    charlie = create_merchant(fake_client, business_name="Charlie Pay", webhook_url="https://charlie.example/cb")
    return alpha, bravo, charlie


def _names(response):
    assert response.status_code == 200, response.text
    return [row["business_name"] for row in response.json()["data"]]


def test_search_by_name_code_and_id_returns_only_that_merchant(fake_client, admin):
    alpha, _bravo, charlie = _seed_three(fake_client)
    headers = _admin_headers(admin)

    assert _names(client.get(LIST, params={"search": "bravo"}, headers=headers)) == ["Bravo Foods"]
    assert _names(client.get(LIST, params={"search": charlie["merchant_code"]}, headers=headers)) == [
        "Charlie Pay"
    ]
    assert _names(client.get(LIST, params={"search": alpha["id"]}, headers=headers)) == ["Alpha Traders"]
    assert _names(client.get(LIST, params={"search": "no such business"}, headers=headers)) == []


def test_configured_filter(fake_client, admin):
    _seed_three(fake_client)
    headers = _admin_headers(admin)
    assert _names(client.get(LIST, params={"configured": "configured"}, headers=headers)) == [
        "Alpha Traders",
        "Charlie Pay",
    ]
    assert _names(client.get(LIST, params={"configured": "unconfigured"}, headers=headers)) == ["Bravo Foods"]


def test_review_state_filter_treats_no_row_as_unreviewed(fake_client, admin):
    alpha, _bravo, charlie = _seed_three(fake_client)
    headers = _admin_headers(admin)
    assert _review(alpha["id"], admin, {"review_state": "escalated"}).status_code == 200
    assert _review(charlie["id"], admin, {"review_state": "legitimate_confirmed"}).status_code == 200

    assert _names(client.get(LIST, params={"review_state": "escalated"}, headers=headers)) == ["Alpha Traders"]
    assert _names(client.get(LIST, params={"review_state": "unreviewed"}, headers=headers)) == ["Bravo Foods"]
    assert client.get(LIST, params={"review_state": "suspended"}, headers=headers).status_code == 422


def test_filters_combine_rather_than_widen(fake_client, admin):
    alpha, _bravo, _charlie = _seed_three(fake_client)
    _review(alpha["id"], admin, {"review_state": "escalated"})
    headers = _admin_headers(admin)
    assert _names(
        client.get(LIST, params={"review_state": "escalated", "search": "charlie"}, headers=headers)
    ) == []
    assert _names(
        client.get(LIST, params={"review_state": "escalated", "configured": "unconfigured"}, headers=headers)
    ) == []


def test_pagination_is_server_side_and_reports_totals(fake_client, admin):
    for i in range(5):
        create_merchant(fake_client, business_name=f"Merchant {i}")
    headers = _admin_headers(admin)

    first = client.get(LIST, params={"page": 1, "page_size": 2}, headers=headers).json()
    third = client.get(LIST, params={"page": 3, "page_size": 2}, headers=headers).json()
    assert [r["business_name"] for r in first["data"]] == ["Merchant 0", "Merchant 1"]
    assert [r["business_name"] for r in third["data"]] == ["Merchant 4"]
    assert first["meta"] == {"page": 1, "page_size": 2, "total": 5, "total_pages": 3}
    assert client.get(LIST, params={"page_size": 101}, headers=headers).status_code == 422


def test_search_wildcards_are_literal(fake_client, admin):
    _seed_three(fake_client)
    assert _names(client.get(LIST, params={"search": "%"}, headers=_admin_headers(admin))) == []


# --- Review workflow and audit -----------------------------------------


NOTE = "Called the owner; TIN 123-456-789 matches BRELA certificate."


def test_review_change_is_attributed_and_audited_without_note_or_url(fake_client, admin, caplog):
    merchant = create_merchant(fake_client, webhook_url=SECRET_URL)
    caplog.set_level(logging.DEBUG)

    response = _review(merchant["id"], admin, {"review_state": "needs_more_information", "note": NOTE})
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["review_state"] == "needs_more_information"
    assert data["reviewed_by"] == str(admin)
    assert data["reviewed_at"]

    stored = fake_client.table("merchant_webhook_reviews")._table.rows
    assert len(stored) == 1 and stored[0]["note"] == NOTE

    audits = [
        r for r in fake_client.table("audit_logs")._table.rows if r["resource_type"] == "merchant_webhook_review"
    ]
    assert sorted(a["action"] for a in audits) == [
        "webhook_endpoint_review.note_changed",
        "webhook_endpoint_review.state_changed",
    ]
    for audit in audits:
        assert audit["actor_id"] == str(admin)
        assert audit["merchant_id"] == str(merchant["id"])
        assert audit["resource_id"] == str(merchant["id"])
        assert audit["created_at"]
        serialized = repr(audit)
        assert "BRELA" not in serialized and "123-456-789" not in serialized
        assert "acme" not in serialized and "hookpass" not in serialized
    state_audit = next(a for a in audits if a["action"].endswith("state_changed"))
    assert state_audit["metadata"] == {
        "change_type": "review_state",
        "from_state": "unreviewed",
        "to_state": "needs_more_information",
    }
    note_audit = next(a for a in audits if a["action"].endswith("note_changed"))
    assert note_audit["metadata"] == {"change_type": "note", "note_change": "added"}

    for record in caplog.records:
        message = record.getMessage()
        assert "BRELA" not in message and "api.acme.example" not in message and "hookpass" not in message


def test_review_changes_audit_one_row_per_kind_and_none_for_no_op(fake_client, admin):
    merchant = create_merchant(fake_client)
    _review(merchant["id"], admin, {"review_state": "escalated"})
    _review(merchant["id"], admin, {"review_state": "escalated"})  # no change
    _review(merchant["id"], admin, {"note": "first"})
    _review(merchant["id"], admin, {"note": "second"})
    _review(merchant["id"], admin, {"note": ""})

    actions = [
        (r["action"], r["metadata"])
        for r in fake_client.table("audit_logs")._table.rows
        if r["resource_type"] == "merchant_webhook_review"
    ]
    assert actions == [
        ("webhook_endpoint_review.state_changed", {"change_type": "review_state", "from_state": "unreviewed", "to_state": "escalated"}),
        ("webhook_endpoint_review.note_changed", {"change_type": "note", "note_change": "added"}),
        ("webhook_endpoint_review.note_changed", {"change_type": "note", "note_change": "edited"}),
        ("webhook_endpoint_review.note_changed", {"change_type": "note", "note_change": "removed"}),
    ]
    row = fake_client.table("merchant_webhook_reviews")._table.rows[0]
    assert row["review_state"] == "escalated" and row["note"] is None


def test_review_does_not_touch_merchant_or_webhook_configuration(fake_client, admin):
    merchant = create_merchant(
        fake_client, webhook_url=SECRET_URL, webhook_secret_encrypted="enc", status="active"
    )
    before = dict(fake_client.table("merchants")._table.rows[0])

    _review(merchant["id"], admin, {"review_state": "escalated", "note": "abuse report #42"})

    assert fake_client.table("merchants")._table.rows[0] == before
    assert fake_client.table("webhook_events")._table.rows == []


def test_review_rejects_unknown_merchant_state_and_long_note(fake_client, admin):
    merchant = create_merchant(fake_client)
    assert _review(uuid.uuid4(), admin, {"review_state": "escalated"}).status_code == 404
    assert _review(merchant["id"], admin, {"review_state": "fraudulent"}).status_code == 422
    assert _review(merchant["id"], admin, {"note": "x" * 2001}).status_code == 422
    assert _review(merchant["id"], admin, {}).status_code == 422
    assert fake_client.table("merchant_webhook_reviews")._table.rows == []


def test_list_shows_reviewer_name(fake_client, admin):
    merchant = create_merchant(fake_client)
    _review(merchant["id"], admin, {"review_state": "legitimate_confirmed"})
    row = client.get(LIST, headers=_admin_headers(admin)).json()["data"][0]
    assert row["review_state"] == "legitimate_confirmed"
    assert row["reviewed_by_name"] == "Ops Reviewer"


# --- No network requests to merchant endpoints ------------------------


def test_listing_and_reviewing_make_no_network_requests(fake_client, admin, monkeypatch):
    attempts: list[str] = []
    loopback = {"127.0.0.1", "::1", "localhost"}

    real_getaddrinfo = socket.getaddrinfo
    real_create_connection = socket.create_connection
    real_connect = socket.socket.connect

    def _host(address):
        return address[0] if isinstance(address, tuple) else str(address)

    def guarded_getaddrinfo(host, *args, **kwargs):
        if str(host) not in loopback:
            attempts.append(f"resolve {host}")
            raise OSError("network access refused in test")
        return real_getaddrinfo(host, *args, **kwargs)

    def guarded_create_connection(address, *args, **kwargs):
        if _host(address) not in loopback:
            attempts.append(f"connect {_host(address)}")
            raise OSError("network access refused in test")
        return real_create_connection(address, *args, **kwargs)

    def guarded_connect(sock, address):
        # asyncio on Windows builds its self-pipe from a loopback socket
        # pair; that is in-process plumbing, not a request.
        if _host(address) not in loopback:
            attempts.append(f"connect {_host(address)}")
            raise OSError("network access refused in test")
        return real_connect(sock, address)

    def refuse_transport(*args, **kwargs):
        attempts.append("httpx transport")
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)
    monkeypatch.setattr(socket, "create_connection", guarded_create_connection)
    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    # Real-network httpx transports. TestClient uses its own in-process
    # transport, so neither is needed to serve these requests.
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse_transport)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", refuse_transport)

    merchant = create_merchant(fake_client, webhook_url="https://merchant-endpoint.example/hook")
    assert client.get(LIST, headers=_admin_headers(admin)).status_code == 200
    assert _review(merchant["id"], admin, {"review_state": "escalated"}).status_code == 200
    assert attempts == []


def test_redaction_modules_import_no_network_library():
    import app.core.webhook_url_display as display
    import app.services.webhook_endpoint_review as service

    for module in (display, service):
        source = Path(module.__file__).read_text(encoding="utf-8")
        for lib in ("httpx", "requests", "urllib.request", "socket", "aiohttp"):
            assert f"import {lib}" not in source and f"from {lib}" not in source, (module.__name__, lib)


# --- URL sanitisation (unit) -------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("https://api.example.com/webhooks/payments", "https://api.example.com/webhooks/payments"),
        ("https://API.Example.com:8443/cb", "https://api.example.com/cb"),
        ("https://u:p@host.example/x", "https://host.example/x"),
        ("https://host.example/hook?secret=abc#frag", "https://host.example/hook"),
        ("https://host.example", "https://host.example/"),
        (
            "https://hooks.chat.example/services/T00000000/B00000000/XXXXXXXXXXXXXXXXXXXXXXXX",
            f"https://hooks.chat.example/services/{REDACTED}/{REDACTED}/{REDACTED}",
        ),
        (
            "https://h.example/hooks/123e4567-e89b-12d3-a456-426614174000",
            f"https://h.example/hooks/{REDACTED}",
        ),
        ("https://h.example/token/shortval", f"https://h.example/token/{REDACTED}"),
        ("https://h.example/cb/apikey=abc", f"https://h.example/cb/{REDACTED}"),
        ("https://h.example/cb;jsessionid=XYZ", f"https://h.example/{REDACTED}"),
        ("https://h.example/v1/0123456789abcdef0123", f"https://h.example/v1/{REDACTED}"),
        (
            "https://h.example/eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig_part_here",
            f"https://h.example/{REDACTED}",
        ),
        ("https://h.example/orders/v2/callback", "https://h.example/orders/v2/callback"),
        ("https://h.example/a%20b", "https://h.example/a%20b"),
    ],
)
def test_sanitize_webhook_url(raw, expected):
    assert sanitize_webhook_url(raw).display == expected


def test_sanitize_flags_and_unconfigured():
    assert sanitize_webhook_url(None) is None
    assert sanitize_webhook_url("   ") is None
    result = sanitize_webhook_url("https://u:p@h.example/x?q=1#f")
    assert (result.had_credentials, result.had_query, result.had_fragment) == (True, True, True)
    clean = sanitize_webhook_url("https://h.example/x")
    assert (clean.had_credentials, clean.had_query, clean.had_fragment) == (False, False, False)


@pytest.mark.parametrize(
    "raw",
    [
        "javascript:alert(document.cookie)",
        "ftp://files.example/x",
        "http://[::1",
        "https://<script>/x",
        "not a url at all",
    ],
)
def test_sanitize_unusable_input_returns_nothing_from_it(raw):
    result = sanitize_webhook_url(raw)
    assert result.parse_error is True
    assert result.display is None and result.host is None and result.path is None


def test_sanitize_long_paths_are_truncated():
    raw = "https://h.example/" + "/".join(f"seg{i}" for i in range(20))
    display = sanitize_webhook_url(raw).display
    assert display.endswith("/…")
    assert "seg8" not in display


@pytest.mark.parametrize("segment", ["webhooks", "payment-callback", "v2", "orders", "api.v1", "12345"])
def test_ordinary_segments_are_kept(segment):
    assert looks_like_secret(segment) is False
