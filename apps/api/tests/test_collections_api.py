"""The external developer Collections API — POST/GET /v1/collections...
(app/routers/collections_api.py). Real fixture setup (a real merchant,
a real API key), same convention as test_unified_pay_endpoint.py — only
the Selcom Checkout HTTP client is faked.
"""

import uuid

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from tests.factories import TEST_JWT_SECRET, create_merchant, make_api_key

client = TestClient(app)

CREATE_ORDER_SUCCESS_RESPONSE = {
    "reference": "S20690900000",
    "resultcode": "000",
    "result": "SUCCESS",
    "message": "Payment notification logged",
    "data": [
        {
            "payment_token": "80008000",
            "qr": "00020101021226580014COM.SELCOM.WWW",
            "payment_gateway_url": "aHR0cHM6Ly9leGFtcGxlLmNvbS9wYXk=",
        }
    ],
}

WALLET_PAYMENT_PENDING_RESPONSE = {
    "reference": "0289999288",
    "resultcode": "111",
    "result": "PENDING",
    "message": "Request in progress.",
    "data": [],
}

SELCOMPESA_PAYMENT_PENDING_RESPONSE = {
    "reference": "0289999333",
    "resultcode": "111",
    "result": "PENDING",
    "message": "Request in progress. You will receive a callback shortly.",
    "data": [],
}


@pytest.fixture(autouse=True)
def _configure_settings(monkeypatch):
    monkeypatch.setenv("SUPABASE_JWT_SECRET", TEST_JWT_SECRET)
    monkeypatch.setenv("SELCOM_CHECKOUT_BASE_URL", "https://checkout.example.selcommobile.com")
    monkeypatch.setenv("SELCOM_CHECKOUT_API_KEY", "test-key")
    monkeypatch.setenv("SELCOM_CHECKOUT_API_SECRET", "test-secret")
    monkeypatch.setenv("SELCOM_CHECKOUT_VENDOR", "VENDORTEST")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


class _FakeSelcomCheckoutClient:
    def __init__(self, *, credentials=None):
        pass

    async def create_order_minimal(self, **kwargs):
        from app.services.selcom_checkout.parsing import (
            parse_create_order_minimal_response,
        )

        return parse_create_order_minimal_response(CREATE_ORDER_SUCCESS_RESPONSE)

    async def process_wallet_payment(self, **kwargs):
        from app.services.selcom_checkout.parsing import parse_wallet_payment_response

        return parse_wallet_payment_response(WALLET_PAYMENT_PENDING_RESPONSE)

    async def selcompesa_payment(self, **kwargs):
        from app.services.selcom_checkout.parsing import (
            parse_selcompesa_payment_response,
        )

        return parse_selcompesa_payment_response(SELCOMPESA_PAYMENT_PENDING_RESPONSE)


def _patch_checkout_client(monkeypatch):
    import app.services.checkout_orders as checkout_orders_module
    import app.services.selcompesa_push as selcompesa_push_module
    import app.services.wallet_push as wallet_push_module

    fake = _FakeSelcomCheckoutClient()
    monkeypatch.setattr(checkout_orders_module, "SelcomCheckoutHTTPClient", lambda **kw: fake)
    monkeypatch.setattr(wallet_push_module, "SelcomCheckoutHTTPClient", lambda **kw: fake)
    monkeypatch.setattr(selcompesa_push_module, "SelcomCheckoutHTTPClient", lambda **kw: fake)
    return fake


def _merchant_and_key(fake_client, monkeypatch):
    _patch_checkout_client(monkeypatch)
    merchant = create_merchant(fake_client)
    merchant_id = uuid.UUID(merchant["id"])
    raw_key, _ = make_api_key(fake_client, merchant_id)
    return merchant_id, raw_key


def _headers(raw_key: str) -> dict:
    return {"X-API-Key": raw_key, "Idempotency-Key": str(uuid.uuid4())}


# --- POST /v1/collections (Infinity Payment Page) --------------------------------------


def test_create_collection_returns_payment_url(fake_client, monkeypatch):
    merchant_id, raw_key = _merchant_and_key(fake_client, monkeypatch)

    response = client.post(
        "/v1/collections",
        headers=_headers(raw_key),
        json={
            "merchant_id": str(merchant_id),
            "amount": 50000,
            "currency": "TZS",
            "customer_name": "Grace Mwakalinga",
            "customer_phone": "255747730270",
            "reference": "ORDER-4821",
            "description": "Payment for order ORDER-4821",
            "redirect_url": "https://merchantstore.co.tz/thank-you",
            "cancel_url": "https://merchantstore.co.tz/payment-failed",
        },
    )

    assert response.status_code == 202, response.text
    data = response.json()["data"]
    assert data["reference"] == "ORDER-4821"
    assert data["status"] == "created"
    assert data["payment_url"].endswith(f"/pay/{fake_client.table('payment_links')._table.rows[0]['public_slug']}")

    # No collection or ledger movement yet — no method has been chosen.
    assert fake_client.table("collections")._table.rows == []
    assert fake_client.table("ledger_entries")._table.rows == []


def test_create_collection_blocked_when_collections_disabled(fake_client, monkeypatch):
    """ENABLE_COLLECTIONS=false (app/core/feature_flags.py) must block new
    collection creation without touching auth/idempotency — the check
    runs first in every collection-creating endpoint."""
    merchant_id, raw_key = _merchant_and_key(fake_client, monkeypatch)
    monkeypatch.setenv("ENABLE_COLLECTIONS", "false")
    get_settings.cache_clear()

    response = client.post(
        "/v1/collections",
        headers=_headers(raw_key),
        json={
            "merchant_id": str(merchant_id),
            "amount": 50000,
            "currency": "TZS",
            "customer_name": "Grace Mwakalinga",
            "customer_phone": "255747730270",
            "reference": "ORDER-4822",
        },
    )

    assert response.status_code == 503, response.text
    assert response.json()["error"]["code"] == "feature_disabled"
    assert fake_client.table("payment_links")._table.rows == []


def test_create_collection_wires_redirect_urls(fake_client, monkeypatch):
    merchant_id, raw_key = _merchant_and_key(fake_client, monkeypatch)

    client.post(
        "/v1/collections",
        headers=_headers(raw_key),
        json={
            "merchant_id": str(merchant_id),
            "amount": 1000,
            "redirect_url": "https://merchantstore.co.tz/thank-you",
            "cancel_url": "https://merchantstore.co.tz/payment-failed",
        },
    )

    link = fake_client.table("payment_links")._table.rows[0]
    assert link["success_redirect_url"] == "https://merchantstore.co.tz/thank-you"
    assert link["failure_redirect_url"] == "https://merchantstore.co.tz/payment-failed"


# --- POST /v1/collections/wallet-push ---------------------------------------------------


def test_wallet_push_sends_prompt_and_does_not_credit(fake_client, monkeypatch):
    merchant_id, raw_key = _merchant_and_key(fake_client, monkeypatch)

    response = client.post(
        "/v1/collections/wallet-push",
        headers=_headers(raw_key),
        json={
            "merchant_id": str(merchant_id),
            "amount": 50000,
            "phone": "255747730270",
            "customer_name": "Grace Mwakalinga",
            "reference": "ORDER-4821",
        },
    )

    assert response.status_code == 202, response.text
    data = response.json()["data"]
    assert data["status"] == "processing"
    assert data["message"] == "Payment prompt sent. Please approve on your phone."
    assert fake_client.table("ledger_entries")._table.rows == []

    collection = fake_client.table("collections")._table.rows[0]
    assert collection["method"] == "STK_PUSH"
    assert collection["merchant_reference"] == "ORDER-4821"


def test_wallet_push_requires_phone(fake_client, monkeypatch):
    merchant_id, raw_key = _merchant_and_key(fake_client, monkeypatch)

    response = client.post(
        "/v1/collections/wallet-push",
        headers=_headers(raw_key),
        json={"merchant_id": str(merchant_id), "amount": 50000},
    )
    assert response.status_code == 422, response.text


# --- POST /v1/collections/selcom-pesa ---------------------------------------------------


def test_selcom_pesa_sends_prompt_and_does_not_credit(fake_client, monkeypatch):
    merchant_id, raw_key = _merchant_and_key(fake_client, monkeypatch)

    response = client.post(
        "/v1/collections/selcom-pesa",
        headers=_headers(raw_key),
        json={
            "merchant_id": str(merchant_id),
            "amount": 50000,
            "phone": "255747730270",
            "customer_name": "Grace Mwakalinga",
            "reference": "ORDER-4821",
        },
    )

    assert response.status_code == 202, response.text
    data = response.json()["data"]
    assert data["status"] == "processing"
    assert data["message"] == "Selcom Pesa prompt sent. Please approve in your Selcom Pesa app."
    assert fake_client.table("ledger_entries")._table.rows == []

    collection = fake_client.table("collections")._table.rows[0]
    assert collection["method"] == "SELCOM_PESA_PUSH"


# --- POST /v1/collections/qr ------------------------------------------------------------


def test_qr_collection_returns_selcom_qr_and_token_only(fake_client, monkeypatch):
    merchant_id, raw_key = _merchant_and_key(fake_client, monkeypatch)

    response = client.post(
        "/v1/collections/qr",
        headers=_headers(raw_key),
        json={"merchant_id": str(merchant_id), "amount": 50000, "customer_name": "Grace", "reference": "ORDER-4821"},
    )

    assert response.status_code == 202, response.text
    data = response.json()["data"]
    assert data["status"] == "processing"
    assert data["qr_payload"] == "00020101021226580014COM.SELCOM.WWW"
    assert data["payment_token"] == "80008000"
    assert data["expires_at"] is None  # never fabricated — Selcom's real response has no expiry field
    assert fake_client.table("ledger_entries")._table.rows == []

    collection = fake_client.table("collections")._table.rows[0]
    assert collection["method"] == "DYNAMIC_QR"

    # Backend storage: the checkout_orders row keeps Selcom's raw qr/token.
    order = fake_client.table("checkout_orders")._table.rows[0]
    assert order["qr"] == "00020101021226580014COM.SELCOM.WWW"
    assert order["payment_token"] == "80008000"


def test_qr_collection_does_not_require_phone(fake_client, monkeypatch):
    merchant_id, raw_key = _merchant_and_key(fake_client, monkeypatch)

    response = client.post(
        "/v1/collections/qr",
        headers=_headers(raw_key),
        json={"merchant_id": str(merchant_id), "amount": 50000},
    )
    assert response.status_code == 202, response.text


# --- GET /v1/collections/{collection_id} ------------------------------------------------


def test_get_status_for_payment_page_with_no_method_chosen_yet(fake_client, monkeypatch):
    merchant_id, raw_key = _merchant_and_key(fake_client, monkeypatch)
    create_response = client.post(
        "/v1/collections", headers=_headers(raw_key), json={"merchant_id": str(merchant_id), "amount": 1000}
    )
    collection_id = create_response.json()["data"]["collection_id"]

    response = client.get(f"/v1/collections/{collection_id}", headers={"X-API-Key": raw_key}, params={"merchant_id": str(merchant_id)})

    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "created"
    assert response.json()["data"]["method"] is None


def test_get_status_for_a_real_collection(fake_client, monkeypatch):
    merchant_id, raw_key = _merchant_and_key(fake_client, monkeypatch)
    create_response = client.post(
        "/v1/collections/wallet-push",
        headers=_headers(raw_key),
        json={"merchant_id": str(merchant_id), "amount": 50000, "phone": "255747730270"},
    )
    collection_id = create_response.json()["data"]["collection_id"]

    response = client.get(f"/v1/collections/{collection_id}", headers={"X-API-Key": raw_key}, params={"merchant_id": str(merchant_id)})

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["status"] == "processing"
    assert data["method"] == "wallet_push"


def test_get_status_404s_for_unknown_id(fake_client, monkeypatch):
    merchant_id, raw_key = _merchant_and_key(fake_client, monkeypatch)

    response = client.get(
        f"/v1/collections/{uuid.uuid4()}", headers={"X-API-Key": raw_key}, params={"merchant_id": str(merchant_id)}
    )
    assert response.status_code == 404, response.text


def test_get_status_404s_for_a_different_merchants_collection(fake_client, monkeypatch):
    merchant_id, raw_key = _merchant_and_key(fake_client, monkeypatch)
    create_response = client.post(
        "/v1/collections/wallet-push",
        headers=_headers(raw_key),
        json={"merchant_id": str(merchant_id), "amount": 50000, "phone": "255747730270"},
    )
    collection_id = create_response.json()["data"]["collection_id"]

    other_merchant_id, other_raw_key = _merchant_and_key(fake_client, monkeypatch)
    response = client.get(
        f"/v1/collections/{collection_id}",
        headers={"X-API-Key": other_raw_key},
        params={"merchant_id": str(other_merchant_id)},
    )
    assert response.status_code == 404, response.text


# --- POST /v1/collections/{collection_id}/refresh-status --------------------------------


def test_refresh_status_is_idempotent(fake_client, monkeypatch):
    merchant_id, raw_key = _merchant_and_key(fake_client, monkeypatch)
    create_response = client.post(
        "/v1/collections/wallet-push",
        headers=_headers(raw_key),
        json={"merchant_id": str(merchant_id), "amount": 50000, "phone": "255747730270"},
    )
    collection_id = create_response.json()["data"]["collection_id"]

    import app.services.checkout_reconciliation as reconciliation_module

    class _FakeStatusClient:
        def __init__(self, *, credentials=None):
            pass

        async def get_order_status(self, *, order_id):
            from app.services.selcom_checkout.parsing import parse_order_status_response

            return parse_order_status_response(
                {
                    "reference": "S1",
                    "resultcode": "000",
                    "result": "SUCCESS",
                    "message": "OK",
                    "data": [{"order_id": order_id, "payment_status": "COMPLETED"}],
                }
            )

    monkeypatch.setattr(reconciliation_module, "SelcomCheckoutHTTPClient", lambda **kw: _FakeStatusClient())

    first = client.post(f"/v1/collections/{collection_id}/refresh-status", params={"merchant_id": str(merchant_id)}, headers={"X-API-Key": raw_key})
    assert first.status_code == 200, first.text
    assert first.json()["data"]["status"] == "successful"

    wallet = fake_client.table("ledger_accounts")._table.rows[0] if fake_client.table("ledger_accounts")._table.rows else None
    balance_after_first = wallet["balance"] if wallet else None

    second = client.post(f"/v1/collections/{collection_id}/refresh-status", params={"merchant_id": str(merchant_id)}, headers={"X-API-Key": raw_key})
    assert second.status_code == 200, second.text
    assert second.json()["data"]["status"] == "successful"

    wallet_after_second = fake_client.table("ledger_accounts")._table.rows[0]["balance"]
    assert wallet_after_second == balance_after_first  # not double-credited

    # Regression: this endpoint never recorded "who/what triggered this
    # refresh" — found missing during the MVP-readiness audit-log sweep.
    # Logged on every call regardless of whether anything actually changed
    # (matching the existing admin.py::refresh_admin_collection_status
    # pattern) — the underlying resolve_collection() no-op is what keeps
    # the *wallet* from being double-credited, not this audit trail.
    refresh_events = [
        a for a in fake_client.table("audit_logs")._table.rows if a["action"] == "collection.status_refreshed"
    ]
    assert len(refresh_events) == 2


def test_refresh_status_noop_when_no_method_chosen_yet(fake_client, monkeypatch):
    merchant_id, raw_key = _merchant_and_key(fake_client, monkeypatch)
    create_response = client.post(
        "/v1/collections", headers=_headers(raw_key), json={"merchant_id": str(merchant_id), "amount": 1000}
    )
    collection_id = create_response.json()["data"]["collection_id"]

    response = client.post(
        f"/v1/collections/{collection_id}/refresh-status", params={"merchant_id": str(merchant_id)}, headers={"X-API-Key": raw_key}
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "created"


# --- Per-merchant creation limit (2026-12-11) -----------------------------------------


def _push(raw_key: str, merchant_id: uuid.UUID, phone: str):
    return client.post(
        "/v1/collections/wallet-push",
        headers=_headers(raw_key),
        json={"merchant_id": str(merchant_id), "amount": 1000, "phone": phone, "reference": str(uuid.uuid4())},
    )


def test_a_merchant_limit_caps_the_merchant_across_all_of_its_keys(fake_client, monkeypatch):
    merchant_id, first_key = _merchant_and_key(fake_client, monkeypatch)
    second_key, _ = make_api_key(fake_client, merchant_id)
    monkeypatch.setattr(get_settings(), "collection_create_merchant_limits_raw", f"{merchant_id}:2")

    assert _push(first_key, merchant_id, "255747730271").status_code == 202
    assert _push(second_key, merchant_id, "255747730272").status_code == 202

    third = _push(first_key, merchant_id, "255747730273")
    assert third.status_code == 429, "a second API key was a way round the merchant's limit"
    assert int(third.headers["Retry-After"]) >= 1


def test_a_merchant_limit_does_not_touch_other_merchants(fake_client, monkeypatch):
    limited_id, _ = _merchant_and_key(fake_client, monkeypatch)
    other_id, other_key = _merchant_and_key(fake_client, monkeypatch)
    monkeypatch.setattr(get_settings(), "collection_create_merchant_limits_raw", f"{limited_id}:1")

    for index in range(3):
        assert _push(other_key, other_id, f"25574773028{index}").status_code == 202


def test_merchant_limits_skip_malformed_entries_instead_of_failing():
    from app.config.settings import Settings

    merchant = uuid.uuid4()
    settings = Settings(
        COLLECTION_CREATE_MERCHANT_LIMITS=f" {merchant}:15 , not-a-uuid:5, {uuid.uuid4()}:abc, {uuid.uuid4()}:0,"
    )

    assert settings.collection_create_merchant_limits == {str(merchant): 15}


def test_a_merchant_limit_also_covers_the_older_push_endpoints(fake_client, monkeypatch):
    """The cap must not be escapable by switching to /v1/collections/stk-push."""
    merchant_id, raw_key = _merchant_and_key(fake_client, monkeypatch)
    monkeypatch.setattr(get_settings(), "collection_create_merchant_limits_raw", f"{merchant_id}:1")

    assert _push(raw_key, merchant_id, "255747730291").status_code == 202
    legacy = client.post(
        "/v1/collections/stk-push",
        headers=_headers(raw_key),
        json={"merchant_id": str(merchant_id), "amount": 1000, "customer_phone": "255747730292"},
    )
    assert legacy.status_code == 429, legacy.text


def test_a_request_refused_by_the_merchant_cap_does_not_spend_a_key_slot(fake_client, monkeypatch):
    from app.core.rate_limit import _limiter

    merchant_id, raw_key = _merchant_and_key(fake_client, monkeypatch)
    monkeypatch.setattr(get_settings(), "collection_create_merchant_limits_raw", f"{merchant_id}:1")

    assert _push(raw_key, merchant_id, "255747730293").status_code == 202
    for index in range(3):
        assert _push(raw_key, merchant_id, f"25574773030{index}").status_code == 429

    key_hits = [len(hits) for bucket, hits in _limiter._hits.items() if bucket.startswith("collection_create_caller:")]
    assert key_hits == [1]


# --- the default cap for a merchant that has only just gone live ----------


def _set_new_merchant_cap(monkeypatch, limit: int, days: int = 14):
    monkeypatch.setattr(get_settings(), "collection_create_new_merchant_limit", limit)
    monkeypatch.setattr(get_settings(), "collection_create_new_merchant_days", days)


def _backdate_keys(fake_client, merchant_id, days: int):
    from datetime import datetime, timedelta, timezone

    when = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    fake_client.table("api_keys").update({"created_at": when}).eq("merchant_id", str(merchant_id)).execute()


def test_a_merchant_that_just_went_live_gets_the_new_merchant_cap(fake_client, monkeypatch):
    merchant_id, raw_key = _merchant_and_key(fake_client, monkeypatch)
    _set_new_merchant_cap(monkeypatch, 2)

    assert _push(raw_key, merchant_id, "255747730401").status_code == 202
    assert _push(raw_key, merchant_id, "255747730402").status_code == 202
    third = _push(raw_key, merchant_id, "255747730403")
    assert third.status_code == 429, "a brand-new live merchant was not ramped"


def test_an_established_merchant_is_not_held_to_the_new_merchant_cap(fake_client, monkeypatch):
    merchant_id, raw_key = _merchant_and_key(fake_client, monkeypatch)
    _backdate_keys(fake_client, merchant_id, days=30)
    _set_new_merchant_cap(monkeypatch, 1)

    for index in range(3):
        assert _push(raw_key, merchant_id, f"25574773041{index}").status_code == 202


def test_the_ramp_is_counted_from_the_merchants_first_live_key_not_its_newest(fake_client, monkeypatch):
    """Opening a fresh key must not put an established merchant back on the ramp."""
    merchant_id, _first_key = _merchant_and_key(fake_client, monkeypatch)
    _backdate_keys(fake_client, merchant_id, days=30)
    newer_key, _ = make_api_key(fake_client, merchant_id)
    _set_new_merchant_cap(monkeypatch, 1)

    for index in range(3):
        assert _push(newer_key, merchant_id, f"25574773042{index}").status_code == 202


def test_an_explicit_merchant_limit_overrides_the_new_merchant_cap(fake_client, monkeypatch):
    merchant_id, raw_key = _merchant_and_key(fake_client, monkeypatch)
    _set_new_merchant_cap(monkeypatch, 1)
    monkeypatch.setattr(get_settings(), "collection_create_merchant_limits_raw", f"{merchant_id}:3")

    for index in range(3):
        assert _push(raw_key, merchant_id, f"25574773043{index}").status_code == 202
    assert _push(raw_key, merchant_id, "255747730439").status_code == 429


def test_a_new_merchant_cap_of_zero_turns_the_default_off(fake_client, monkeypatch):
    merchant_id, raw_key = _merchant_and_key(fake_client, monkeypatch)
    _set_new_merchant_cap(monkeypatch, 0)

    for index in range(3):
        assert _push(raw_key, merchant_id, f"25574773044{index}").status_code == 202


def test_a_failed_first_key_lookup_lets_the_payment_through(fake_client, monkeypatch):
    from app.services import merchant_create_limit

    merchant_id, raw_key = _merchant_and_key(fake_client, monkeypatch)
    _set_new_merchant_cap(monkeypatch, 1)

    def broken(_merchant_id):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(merchant_create_limit, "_first_live_key_at", broken)
    for index in range(2):
        assert _push(raw_key, merchant_id, f"25574773045{index}").status_code == 202


def test_the_first_key_lookup_is_cached_not_repeated_per_request(fake_client, monkeypatch):
    from app.services import merchant_create_limit

    merchant_id, raw_key = _merchant_and_key(fake_client, monkeypatch)
    _set_new_merchant_cap(monkeypatch, 50)
    calls = []
    real_admin = merchant_create_limit.get_supabase_admin

    def counting_admin():
        calls.append(1)
        return real_admin()

    monkeypatch.setattr(merchant_create_limit, "get_supabase_admin", counting_admin)
    for index in range(3):
        assert _push(raw_key, merchant_id, f"25574773046{index}").status_code == 202
    assert len(calls) == 1
