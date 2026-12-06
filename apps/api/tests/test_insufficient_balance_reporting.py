"""Insufficient customer balance, reported the same way everywhere.

A billing system's captive portal needs one thing when a customer's
mobile-money wallet is short: a stable code it can switch on and a
sentence it can show. The code is the existing `insufficient_balance`,
claimed only on Selcom resultcode 9009 (see app/services/failure_reasons.py
for the evidence). These tests hold every surface to that one answer:

  * the push create response, when the provider refuses the push outright;
  * GET /v1/collections/{id};
  * the `collection.failed` webhook, when the failure arrives later through
    a verified callback or a reconciliation lookup;
  * the public payment page's pay and status responses.

All provider traffic is mocked. Nothing here calls Selcom or reads real data.
"""

import asyncio
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.services.failure_reasons import (
    INSUFFICIENT_BALANCE,
    PROVIDER_DECLINED,
    USER_CANCELLED,
    customer_messages_for,
    failure_fields_for_row,
    normalize_failure_reason,
)
from tests.factories import TEST_JWT_SECRET, create_merchant
from tests.test_selcom_checkout_webhook import (
    _post_webhook,
    _seed_pending_collection,
    _signed_headers,
    _stub_order_status,
    _webhook_body,
)
from tests.test_selcom_checkout_webhook import _configure_settings as _checkout_settings  # noqa: F401 (autouse)

client = TestClient(app)

EN = (
    "You do not have enough balance to complete this payment. "
    "Please top up your mobile-money wallet and try again."
)
SW = "Huna salio la kutosha kukamilisha malipo. Tafadhali ongeza salio, kisha jaribu tena."
# The wording Selcom sends with resultcode 9009 in production. It must never
# reach a merchant or a customer: we send our own sentences instead.
PROVIDER_TEXT = "The balance of customer is not enough for the payment"

CREATE_ORDER_SUCCESS_RESPONSE = {
    "reference": "S20690900000",
    "resultcode": "000",
    "result": "SUCCESS",
    "message": "Payment notification logged",
    "data": [{"payment_token": "TOKEN", "payment_gateway_url": "aHR0cHM6Ly9leGFtcGxlLmNvbQ==", "qr": "QR"}],
}
WALLET_PAYMENT_INSUFFICIENT = {
    "reference": "0289999301",
    "resultcode": "9009",
    "result": "FAIL",
    "message": PROVIDER_TEXT,
    "data": [],
}
WALLET_PAYMENT_PENDING = {
    "reference": "0289999288",
    "resultcode": "111",
    "result": "PENDING",
    "message": "Request in progress.",
    "data": [],
}
# An unmapped code whose free text happens to mention balance. Text is not
# evidence: this must stay a plain decline.
WALLET_PAYMENT_GENERIC_DECLINE = {
    "reference": "0289999299",
    "resultcode": "651",
    "result": "FAIL",
    "message": "Insufficient balance.",
    "data": [],
}


@pytest.fixture(autouse=True)
def _collections_enabled(monkeypatch):
    monkeypatch.setenv("SUPABASE_JWT_SECRET", TEST_JWT_SECRET)
    monkeypatch.setenv("ENABLE_COLLECTIONS", "true")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


class _FakeCheckoutClient:
    def __init__(self, wallet_payment_response: dict):
        self._response = wallet_payment_response
        self.wallet_payment_calls = 0

    async def create_order_minimal(self, **kwargs):
        from app.services.selcom_checkout.parsing import parse_create_order_minimal_response

        return parse_create_order_minimal_response(CREATE_ORDER_SUCCESS_RESPONSE)

    async def process_wallet_payment(self, **kwargs):
        from app.services.selcom_checkout.parsing import parse_wallet_payment_response

        self.wallet_payment_calls += 1
        return parse_wallet_payment_response(self._response)


def _patch_selcom(monkeypatch, response: dict) -> _FakeCheckoutClient:
    import app.services.checkout_orders as checkout_orders_module
    import app.services.wallet_push as wallet_push_module

    fake = _FakeCheckoutClient(response)
    monkeypatch.setattr(checkout_orders_module, "SelcomCheckoutHTTPClient", lambda **kwargs: fake)
    monkeypatch.setattr(wallet_push_module, "SelcomCheckoutHTTPClient", lambda **kwargs: fake)
    return fake


def _merchant(fake_client) -> dict:
    merchant = create_merchant(fake_client, webhook_url="https://billing.example.com/hooks")
    fake_client.seed(
        "ledger_accounts",
        {
            "merchant_id": merchant["id"],
            "name": "Merchant Wallet (test)",
            "account_type": "liability",
            "purpose": "merchant_wallet",
            "currency": "TZS",
            "balance": "0",
        },
    )
    return merchant


def _live_key(fake_client, merchant_id) -> str:
    from app.auth import hash_api_key

    secret = f"sk_live_{uuid.uuid4().hex}"
    fake_client.seed(
        "api_keys",
        {
            "merchant_id": str(merchant_id),
            "name": "Billing partner",
            "public_key": f"pk_live_{uuid.uuid4().hex}",
            "environment": "live",
            "key_prefix": secret[:16],
            "key_last4": secret[-4:],
            "hashed_key": hash_api_key(secret),
            "scopes": ["collections:write", "collections:read"],
            "status": "active",
            "ip_whitelist_enabled": False,
            "continue_without_ip_whitelist": True,
        },
    )
    return secret


def _push(secret: str, merchant_id) -> dict:
    response = client.post(
        "/v1/collections/wallet-push",
        headers={"Authorization": f"Bearer {secret}", "Idempotency-Key": str(uuid.uuid4())},
        json={
            "merchant_id": str(merchant_id),
            "amount": "5000.00",
            "currency": "TZS",
            "phone": "+255754000111",
            "reference": "INV-1001",
        },
    )
    assert response.status_code == 202, response.text
    return response.json()["data"]


def _rows(fake_client, table: str) -> list[dict]:
    return fake_client.table(table)._table.rows


def _events(fake_client, name: str) -> list[dict]:
    return [e for e in _rows(fake_client, "webhook_events") if e["event_name"] == name]


def _balance(fake_client) -> Decimal:
    return Decimal(str(_rows(fake_client, "ledger_accounts")[0]["balance"]))


def _assert_insufficient(fields: dict) -> None:
    assert fields["failure_reason_code"] == INSUFFICIENT_BALANCE
    assert fields["failure_customer_message_en"] == EN
    assert fields["failure_customer_message_sw"] == SW


# --- the vocabulary -----------------------------------------------------------


def test_the_customer_sentences_are_exactly_the_agreed_wording():
    assert customer_messages_for(INSUFFICIENT_BALANCE) == (EN, SW)


@pytest.mark.parametrize("code", [PROVIDER_DECLINED, USER_CANCELLED, "expired", "timeout", None, "made_up"])
def test_codes_without_customer_wording_get_none_not_a_borrowed_sentence(code):
    assert customer_messages_for(code) == (None, None)


def test_a_generic_rejected_status_does_not_hide_a_9009():
    """The order fields arrive in must not decide what a partner is told."""
    assert normalize_failure_reason(payment_status="REJECTED", resultcode="9009")[0] == INSUFFICIENT_BALANCE


def test_a_status_that_names_its_own_cause_still_wins_over_9009():
    assert normalize_failure_reason(payment_status="USERCANCELLED", resultcode="9009")[0] == USER_CANCELLED


@pytest.mark.parametrize(
    "kwargs",
    [
        {"payment_status": "REJECTED", "resultcode": "651"},
        {"payment_status": "FAIL", "resultcode": "651"},
        {"payment_status": "FAIL", "resultcode": "103"},
        {"internal_reason": "expired"},
        {"internal_reason": "timeout"},
        {"internal_reason": "provider_unavailable"},
        {},
    ],
)
def test_declines_timeouts_and_unknowns_are_not_called_insufficient_balance(kwargs):
    assert normalize_failure_reason(**kwargs)[0] != INSUFFICIENT_BALANCE


def test_an_old_row_stored_as_declined_reads_as_insufficient_balance():
    """13,007 production rows were stored as provider_declined before 9009
    was mapped. The status lookup now refines them, as the transactions
    endpoint already did."""
    _assert_insufficient(
        failure_fields_for_row(
            {"status": "failed", "failure_reason_code": PROVIDER_DECLINED, "provider_resultcode": "9009"}
        )
    )


@pytest.mark.parametrize("status", ["successful", "processing", "pending", "pending_review"])
def test_a_row_that_did_not_fail_never_shows_a_failure(status):
    """A late-paid collection can still carry an earlier failure's fields.
    A customer who paid must never be told they had no balance."""
    fields = failure_fields_for_row(
        {"status": status, "failure_reason_code": INSUFFICIENT_BALANCE, "provider_resultcode": "9009"}
    )
    assert set(fields.values()) == {None}


# --- immediate provider result -------------------------------------------------


def test_an_immediate_9009_is_reported_in_the_create_response(fake_client, monkeypatch):
    fake = _patch_selcom(monkeypatch, WALLET_PAYMENT_INSUFFICIENT)
    merchant = _merchant(fake_client)
    secret = _live_key(fake_client, merchant["id"])

    data = _push(secret, merchant["id"])

    assert data["status"] == "failed"
    _assert_insufficient(data)
    assert data["failure_reason_message"] == "The customer does not have enough balance."
    assert PROVIDER_TEXT not in str(data)
    # Exactly one push: nothing retried it on the customer's behalf.
    assert fake.wallet_payment_calls == 1


def test_an_immediate_9009_credits_nothing_and_sends_no_success(fake_client, monkeypatch):
    _patch_selcom(monkeypatch, WALLET_PAYMENT_INSUFFICIENT)
    merchant = _merchant(fake_client)
    secret = _live_key(fake_client, merchant["id"])

    _push(secret, merchant["id"])

    assert _balance(fake_client) == 0
    assert _rows(fake_client, "ledger_entries") == []
    assert _events(fake_client, "collection.success") == []
    # Documented: an immediate refusal is reported in the create response
    # only. No collection.failed webhook is sent for it.
    assert _events(fake_client, "collection.failed") == []


def test_the_status_lookup_reports_the_same_failure(fake_client, monkeypatch):
    _patch_selcom(monkeypatch, WALLET_PAYMENT_INSUFFICIENT)
    merchant = _merchant(fake_client)
    secret = _live_key(fake_client, merchant["id"])
    created = _push(secret, merchant["id"])

    response = client.get(
        f"/v1/collections/{created['collection_id']}", headers={"Authorization": f"Bearer {secret}"}
    )

    # A failed payment is still a found resource.
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["status"] == "failed"
    _assert_insufficient(data)
    assert PROVIDER_TEXT not in str(data)
    # As the partner doc's example shows.
    assert data["failure_reason"] == "The customer does not have enough balance."
    assert data["failed_at"] is None
    assert data["provider_payment_status"] is None


def test_a_push_still_processing_says_nothing_about_failure(fake_client, monkeypatch):
    """Accepted for processing is not an outcome. Nothing is guessed."""
    _patch_selcom(monkeypatch, WALLET_PAYMENT_PENDING)
    merchant = _merchant(fake_client)
    secret = _live_key(fake_client, merchant["id"])

    data = _push(secret, merchant["id"])

    assert data["status"] == "processing"
    for key in (
        "failure_reason_code",
        "failure_reason_message",
        "failure_customer_message_en",
        "failure_customer_message_sw",
    ):
        assert data[key] is None, key


def test_an_unmapped_decline_mentioning_balance_stays_a_plain_decline(fake_client, monkeypatch):
    _patch_selcom(monkeypatch, WALLET_PAYMENT_GENERIC_DECLINE)
    merchant = _merchant(fake_client)
    secret = _live_key(fake_client, merchant["id"])

    data = _push(secret, merchant["id"])

    assert data["status"] == "failed"
    assert data["failure_reason_code"] == PROVIDER_DECLINED
    assert data["failure_customer_message_en"] is None
    assert data["failure_customer_message_sw"] is None


# --- learned later: verified callback and reconciliation -----------------------


def _with_webhook_url(fake_client, collection: dict) -> None:
    for merchant in _rows(fake_client, "merchants"):
        if merchant["id"] == collection["merchant_id"]:
            merchant["webhook_url"] = "https://billing.example.com/hooks"


def _collection_row(fake_client, collection_id: str) -> dict:
    return next(r for r in _rows(fake_client, "collections") if r["id"] == collection_id)


def test_a_verified_callback_reports_it_through_collection_failed(fake_client, monkeypatch):
    collection = _seed_pending_collection(fake_client, monkeypatch)
    _with_webhook_url(fake_client, collection)
    _stub_order_status(monkeypatch, payment_status="REJECTED", result="FAIL", resultcode="9009")
    body = _webhook_body(collection, payment_status="REJECTED", result="FAIL", resultcode="9009")

    response = _post_webhook(body, _signed_headers(body))

    assert response.status_code == 200, response.text
    row = _collection_row(fake_client, collection["id"])
    assert row["status"] == "failed"
    assert row["failure_reason_code"] == INSUFFICIENT_BALANCE

    failed = _events(fake_client, "collection.failed")
    assert len(failed) == 1
    payload = failed[0]["payload"]
    assert payload["status"] == "failed"
    _assert_insufficient(payload)
    assert PROVIDER_TEXT not in str(payload)

    assert _events(fake_client, "collection.success") == []
    assert _balance(fake_client) == 0


def test_a_duplicate_callback_sends_no_second_failure_event(fake_client, monkeypatch):
    collection = _seed_pending_collection(fake_client, monkeypatch)
    _with_webhook_url(fake_client, collection)
    _stub_order_status(monkeypatch, payment_status="REJECTED", result="FAIL", resultcode="9009")
    body = _webhook_body(collection, payment_status="REJECTED", result="FAIL", resultcode="9009")
    headers = _signed_headers(body)

    assert _post_webhook(body, headers).status_code == 200
    second = _post_webhook(body, headers)

    assert second.status_code == 200
    assert len(_events(fake_client, "collection.failed")) == 1


def test_an_unsigned_callback_changes_nothing(fake_client, monkeypatch):
    collection = _seed_pending_collection(fake_client, monkeypatch)
    _stub_order_status(monkeypatch, payment_status="REJECTED", result="FAIL", resultcode="9009")
    body = _webhook_body(collection, payment_status="REJECTED", result="FAIL", resultcode="9009")

    assert _post_webhook(body).status_code == 401
    assert _collection_row(fake_client, collection["id"])["status"] == "processing"


def test_reconciliation_maps_the_same_result_the_same_way(fake_client, monkeypatch):
    """The refresh endpoints and the sweep apply results through
    complete_checkout_collection_once, with no callback involved."""
    from app.services.checkout_reconciliation import complete_checkout_collection_once

    collection = _seed_pending_collection(fake_client, monkeypatch)
    _with_webhook_url(fake_client, collection)

    resolved = asyncio.run(
        complete_checkout_collection_once(
            fake_client,
            collection_id=uuid.UUID(collection["id"]),
            payment_status=None,
            result="FAIL",
            resultcode="9009",
            reference=None,
            transid=None,
            channel=None,
            raw_response={"message": PROVIDER_TEXT},
        )
    )

    assert resolved["status"] == "failed"
    _assert_insufficient(failure_fields_for_row(resolved))
    _assert_insufficient(_events(fake_client, "collection.failed")[0]["payload"])


def test_a_generic_decline_by_callback_is_not_insufficient_balance(fake_client, monkeypatch):
    collection = _seed_pending_collection(fake_client, monkeypatch)
    _with_webhook_url(fake_client, collection)
    _stub_order_status(monkeypatch, payment_status="REJECTED", result="FAIL", resultcode="651")
    body = _webhook_body(collection, payment_status="REJECTED", result="FAIL", resultcode="651")

    _post_webhook(body, _signed_headers(body))

    payload = _events(fake_client, "collection.failed")[0]["payload"]
    assert payload["failure_reason_code"] == PROVIDER_DECLINED
    assert payload["failure_customer_message_en"] is None
    assert payload["failure_customer_message_sw"] is None


# --- the public payment page ----------------------------------------------------


def _payment_link(fake_client, merchant_id: str) -> dict:
    return fake_client.seed(
        "payment_links",
        {
            "merchant_id": merchant_id,
            "amount": "5000.00",
            "currency": "TZS",
            "status": "ACTIVE",
            "allowed_payment_methods": ["STK_PUSH"],
            "public_slug": "slug-" + uuid.uuid4().hex[:8],
        },
    )


def _public_pay(slug: str):
    return client.post(
        f"/public/payment-links/{slug}/pay",
        headers={"Idempotency-Key": str(uuid.uuid4())},
        json={"method": "WALLET_PUSH", "customer_phone": "+255754000111"},
    )


def test_the_payment_page_gets_the_code_and_customer_wording(fake_client, monkeypatch):
    _patch_selcom(monkeypatch, WALLET_PAYMENT_INSUFFICIENT)
    merchant = _merchant(fake_client)
    link = _payment_link(fake_client, merchant["id"])

    response = _public_pay(link["public_slug"])

    assert response.status_code == 202, response.text
    data = response.json()["data"]
    assert data["status"] == "failed"
    assert data["message"] == EN
    _assert_insufficient(data)
    assert PROVIDER_TEXT not in response.text


def test_the_payment_page_status_poll_agrees(fake_client, monkeypatch):
    _patch_selcom(monkeypatch, WALLET_PAYMENT_INSUFFICIENT)
    merchant = _merchant(fake_client)
    link = _payment_link(fake_client, merchant["id"])
    collection_id = _public_pay(link["public_slug"]).json()["data"]["collection_id"]

    response = client.get(f"/public/payment-links/{link['public_slug']}/collections/{collection_id}/status")

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["status"] == "failed"
    assert data["message"] == EN
    _assert_insufficient(data)
    assert PROVIDER_TEXT not in response.text


def test_the_status_poll_never_shows_stored_provider_text(fake_client):
    """Older rows can hold provider or internal wording in failure_reason.
    The customer's page reads only the normalized fields."""
    merchant = _merchant(fake_client)
    link = _payment_link(fake_client, merchant["id"])
    row = fake_client.seed(
        "collections",
        {
            "merchant_id": merchant["id"],
            "payment_link_id": link["id"],
            "method": "STK_PUSH",
            "amount": "5000.00",
            "currency": "TZS",
            "status": "failed",
            "provider": "selcom",
            "failure_reason": "Selcom payment_status=WEIRD <b>internal</b>",
            "provider_message": "<script>alert(1)</script>",
        },
    )

    response = client.get(f"/public/payment-links/{link['public_slug']}/collections/{row['id']}/status")

    data = response.json()["data"]
    assert data["status"] == "failed"
    assert data["message"] == "This payment could not be completed."
    assert "Selcom" not in response.text
    assert "<script>" not in response.text
    assert data["failure_reason_code"] is None
