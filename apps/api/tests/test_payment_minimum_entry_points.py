"""Every external push entry point returns the Mixx by Yas minimum error
unchanged, before anything is created and before any provider is called.

test_payment_minimums.py proves the rule itself and the
/v1/collections/wallet-push route. A billing integration can reach a push
through four more doors - /v1/collections/selcom-pesa and the legacy
/v1/collections/ussd-push, /stk-push and /selcom-pesa-push - and each of
them runs its own router, its own idempotency wrapper and its own service.
Any one of those could catch the error and turn it into a 202 "pending",
which is exactly what a merchant's billing screen showed customers in
production: a spinner that never ended for a payment that could never
start. These tests pin the contract at the HTTP boundary for all of them.

They also pin the other side: QR and hosted checkout keep only the TZS 200
baseline, because there the payer picks their network at the moment of
paying, and a Mixx-shaped phone on the request says nothing about how
they will actually pay.

Mocked providers only. Nothing here can reach Selcom.
"""

import uuid

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from tests.factories import TEST_JWT_SECRET, create_merchant, make_api_key

client = TestClient(app)

MIXX_PHONE = "0713000000"
VODACOM_PHONE = "0754000000"
AIRTEL_PHONE = "0784000000"

# The published contract, byte for byte. A billing system renders
# error.message to the payer and branches on error.code; neither may drift.
EXPECTED_MIXX_ERROR = {
    "success": False,
    "error": {
        "code": "AMOUNT_BELOW_OPERATOR_MINIMUM",
        "message": (
            "Minimum amount for Tigo / Mixx by Yas is TZS 1,000. "
            "Please enter TZS 1,000 or more, or use another mobile money network."
        ),
        "details": None,
    },
}

# (path, name of the phone field) for every external endpoint that pushes
# a prompt to a phone. The v1 routes take merchant_id from the key; the
# legacy ones require it in the body.
PUSH_ENDPOINTS = [
    pytest.param("/v1/collections/wallet-push", "phone", False, id="v1-wallet-push"),
    pytest.param("/v1/collections/selcom-pesa", "phone", False, id="v1-selcom-pesa"),
    pytest.param("/v1/collections/ussd-push", "customer_phone", True, id="legacy-ussd-push"),
    pytest.param("/v1/collections/stk-push", "customer_phone", True, id="legacy-stk-push"),
    pytest.param("/v1/collections/selcom-pesa-push", "customer_phone", True, id="legacy-selcom-pesa-push"),
]

_RECORD_TABLES = ("collections", "transactions", "checkout_orders")


@pytest.fixture(autouse=True)
def _configure_settings(monkeypatch):
    monkeypatch.setenv("SUPABASE_JWT_SECRET", TEST_JWT_SECRET)
    monkeypatch.setenv("MOCK_PROVIDER_FAILURE_RATE", "0")
    monkeypatch.setenv("MOCK_PROVIDER_LATENCY_SECONDS", "0")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


class _ProviderSpy:
    """Stands in for both provider clients and records every call.

    Answers like a provider that accepted the request, so the at-or-above
    minimum cases can run to completion; the below-minimum cases assert
    the call list stayed empty.
    """

    def __init__(self):
        self.calls: list[str] = []

    # Selcom Checkout (v1 wallet-push, selcom-pesa, qr)
    async def create_order_minimal(self, **kwargs):
        from app.services.selcom_checkout.parsing import parse_create_order_minimal_response

        self.calls.append("create_order_minimal")
        return parse_create_order_minimal_response(
            {
                "resultcode": "000",
                "result": "SUCCESS",
                "message": "Order created",
                "data": [{"order_id": "ORD-TEST-1", "payment_token": "tok", "payment_gateway_url": "https://x"}],
            }
        )

    async def process_wallet_payment(self, **kwargs):
        from app.services.selcom_checkout.parsing import parse_wallet_payment_response

        self.calls.append("process_wallet_payment")
        return parse_wallet_payment_response(
            {"resultcode": "111", "result": "PENDING", "message": "Request accepted", "reference": "REF-1"}
        )

    async def selcompesa_payment(self, **kwargs):
        from app.services.selcom_checkout.parsing import parse_selcompesa_payment_response

        self.calls.append("selcompesa_payment")
        return parse_selcompesa_payment_response(
            {"resultcode": "111", "result": "PENDING", "message": "Request accepted", "reference": "REF-1"}
        )

    # Legacy provider (ussd-push, stk-push, selcom-pesa-push, dynamic-qr)
    async def initiate_collection(self, **kwargs):

        self.calls.append("initiate_collection")
        return await _mock_legacy_provider().initiate_collection(**kwargs)

    async def generate_dynamic_qr(self, **kwargs):

        self.calls.append("generate_dynamic_qr")
        return await _mock_legacy_provider().generate_dynamic_qr(**kwargs)


def _mock_legacy_provider():
    from app.services.selcom.mock_client import MockSelcomClient

    return MockSelcomClient(failure_rate=0, latency_seconds=0)


@pytest.fixture
def provider(monkeypatch) -> _ProviderSpy:
    import app.services.checkout_orders as checkout_orders
    import app.services.collections as collections
    import app.services.selcompesa_push as selcompesa_push
    import app.services.wallet_push as wallet_push

    spy = _ProviderSpy()
    for module in (checkout_orders, wallet_push, selcompesa_push):
        monkeypatch.setattr(module, "SelcomCheckoutHTTPClient", lambda **_kw: spy)
    monkeypatch.setattr(collections, "get_selcom_client", lambda: spy)
    return spy


def _merchant_with_key(fake_client):
    merchant = create_merchant(fake_client)
    merchant_id = uuid.UUID(merchant["id"])
    raw_key, _ = make_api_key(fake_client, merchant_id)
    return merchant_id, raw_key


def _push(path, phone_field, needs_merchant_id, *, raw_key, merchant_id, amount, phone, idempotency_key=None):
    body = {"amount": amount, phone_field: phone, "currency": "TZS"}
    if needs_merchant_id:
        body["merchant_id"] = str(merchant_id)
    return client.post(
        path,
        headers={"X-API-Key": raw_key, "Idempotency-Key": idempotency_key or str(uuid.uuid4())},
        json=body,
    )


def _rows(fake_client, table, merchant_id):
    return [r for r in fake_client.table(table)._table.rows if r.get("merchant_id") == str(merchant_id)]


# --- 1, 4, 5: below the Mixx floor, on every push entry point --------------


@pytest.mark.parametrize("amount", ["500", "999", "999.99"])
@pytest.mark.parametrize(("path", "phone_field", "needs_merchant_id"), PUSH_ENDPOINTS)
def test_mixx_below_one_thousand_returns_the_published_error_unchanged(
    fake_client, provider, path, phone_field, needs_merchant_id, amount
):
    merchant_id, raw_key = _merchant_with_key(fake_client)

    response = _push(
        path, phone_field, needs_merchant_id, raw_key=raw_key, merchant_id=merchant_id, amount=amount, phone=MIXX_PHONE
    )

    # Not a 202 "pending", not a generic 500, not a 422: the exact body.
    assert response.status_code == 400, response.text
    assert response.json() == EXPECTED_MIXX_ERROR

    assert provider.calls == [], f"provider was reached: {provider.calls}"
    for table in _RECORD_TABLES:
        assert _rows(fake_client, table, merchant_id) == [], f"{table} row created for a refused payment"


@pytest.mark.parametrize(("path", "phone_field", "needs_merchant_id"), PUSH_ENDPOINTS)
def test_a_refusal_still_leaves_one_masked_audit_record(fake_client, provider, path, phone_field, needs_merchant_id):
    merchant_id, raw_key = _merchant_with_key(fake_client)

    _push(path, phone_field, needs_merchant_id, raw_key=raw_key, merchant_id=merchant_id, amount="500", phone=MIXX_PHONE)

    records = [
        r for r in fake_client.table("audit_logs")._table.rows if r.get("action") == "payment.below_operator_minimum"
    ]
    assert len(records) == 1
    metadata = records[0]["metadata"]
    assert metadata["customer_phone_masked"] == "•••• 0000"
    assert metadata["minimum_required"] == "1000"
    assert "713000000" not in str(records[0])


@pytest.mark.parametrize(("path", "phone_field", "needs_merchant_id"), PUSH_ENDPOINTS)
def test_a_failed_audit_write_does_not_change_the_response(
    fake_client, provider, monkeypatch, path, phone_field, needs_merchant_id
):
    import app.services.payment_rejections as payment_rejections

    def _broken(*_args, **_kwargs):
        raise RuntimeError("audit store unavailable")

    monkeypatch.setattr(payment_rejections, "write_audit_log_best_effort", _broken)
    merchant_id, raw_key = _merchant_with_key(fake_client)

    response = _push(
        path, phone_field, needs_merchant_id, raw_key=raw_key, merchant_id=merchant_id, amount="500", phone=MIXX_PHONE
    )

    assert response.status_code == 400, response.text
    assert response.json() == EXPECTED_MIXX_ERROR


@pytest.mark.parametrize(("path", "phone_field", "needs_merchant_id"), PUSH_ENDPOINTS)
def test_the_idempotency_key_is_released_so_a_corrected_retry_is_not_stuck(
    fake_client, provider, path, phone_field, needs_merchant_id
):
    """A refused request must not leave its Idempotency-Key "in progress".
    Re-sending it gets the same 400 rather than a 409, and nothing is
    cached that could replay as a success."""
    merchant_id, raw_key = _merchant_with_key(fake_client)
    key = str(uuid.uuid4())
    kwargs = {"raw_key": raw_key, "merchant_id": merchant_id, "amount": "500", "phone": MIXX_PHONE, "idempotency_key": key}

    first = _push(path, phone_field, needs_merchant_id, **kwargs)
    second = _push(path, phone_field, needs_merchant_id, **kwargs)

    assert first.json() == second.json() == EXPECTED_MIXX_ERROR
    assert second.status_code == 400
    assert [r for r in fake_client.table("idempotency_keys")._table.rows if r.get("key") == key] == []
    assert provider.calls == []


# --- 2: exactly TZS 1,000 passes ------------------------------------------


@pytest.mark.parametrize(("path", "phone_field", "needs_merchant_id"), PUSH_ENDPOINTS)
def test_mixx_at_exactly_one_thousand_passes_the_minimum(fake_client, provider, path, phone_field, needs_merchant_id):
    merchant_id, raw_key = _merchant_with_key(fake_client)

    response = _push(
        path, phone_field, needs_merchant_id, raw_key=raw_key, merchant_id=merchant_id, amount="1000", phone=MIXX_PHONE
    )

    assert response.status_code == 202, response.text
    assert provider.calls, "an allowed amount should reach the (mocked) provider"
    assert len(_rows(fake_client, "collections", merchant_id)) == 1


# --- 3: other networks keep their own rules -------------------------------


@pytest.mark.parametrize(("phone", "amount"), [(VODACOM_PHONE, "500"), (AIRTEL_PHONE, "999"), (VODACOM_PHONE, "200")])
@pytest.mark.parametrize(("path", "phone_field", "needs_merchant_id"), PUSH_ENDPOINTS)
def test_other_networks_are_not_held_to_the_mixx_floor(
    fake_client, provider, path, phone_field, needs_merchant_id, phone, amount
):
    merchant_id, raw_key = _merchant_with_key(fake_client)

    response = _push(
        path, phone_field, needs_merchant_id, raw_key=raw_key, merchant_id=merchant_id, amount=amount, phone=phone
    )

    assert response.status_code == 202, response.text


@pytest.mark.parametrize(("path", "phone_field", "needs_merchant_id"), PUSH_ENDPOINTS)
def test_other_networks_keep_the_two_hundred_baseline(fake_client, provider, path, phone_field, needs_merchant_id):
    merchant_id, raw_key = _merchant_with_key(fake_client)

    response = _push(
        path, phone_field, needs_merchant_id, raw_key=raw_key, merchant_id=merchant_id, amount="199", phone=VODACOM_PHONE
    )

    assert response.status_code == 400, response.text
    assert response.json() == {
        "success": False,
        "error": {
            "code": "AMOUNT_BELOW_OPERATOR_MINIMUM",
            "message": "Minimum payment amount is TZS 200.",
            "details": None,
        },
    }
    assert provider.calls == []


# --- QR and hosted checkout: the payer chooses the network ----------------


def test_v1_qr_with_a_mixx_phone_is_not_held_to_the_mixx_floor(fake_client, provider):
    merchant_id, raw_key = _merchant_with_key(fake_client)

    response = client.post(
        "/v1/collections/qr",
        headers={"X-API-Key": raw_key, "Idempotency-Key": str(uuid.uuid4())},
        json={"amount": "500", "currency": "TZS", "customer_phone": MIXX_PHONE},
    )

    assert response.status_code == 202, response.text


def test_legacy_dynamic_qr_with_a_mixx_phone_is_not_held_to_the_mixx_floor(fake_client, provider):
    merchant_id, raw_key = _merchant_with_key(fake_client)

    response = client.post(
        "/v1/collections/dynamic-qr",
        headers={"X-API-Key": raw_key, "Idempotency-Key": str(uuid.uuid4())},
        json={"merchant_id": str(merchant_id), "amount": "500", "currency": "TZS", "customer_phone": MIXX_PHONE},
    )

    assert response.status_code == 202, response.text


def test_hosted_checkout_with_a_mixx_phone_is_not_held_to_the_mixx_floor(fake_client, provider):
    merchant_id, raw_key = _merchant_with_key(fake_client)

    response = client.post(
        "/v1/collections",
        headers={"X-API-Key": raw_key, "Idempotency-Key": str(uuid.uuid4())},
        json={"amount": "500", "currency": "TZS", "customer_phone": MIXX_PHONE},
    )

    assert response.status_code == 202, response.text
    assert response.json()["data"]["payment_url"]


# --- sandbox keys get the same answer a live key would ---------------------
#
# Until this was added a sandbox push below the minimum came back 202
# "successful", so an integrator could finish testing without ever seeing
# this error. The refusal must look identical to live, and leave nothing
# behind: no collection, no simulated webhook.

SANDBOX_PUSH_ENDPOINTS = [
    pytest.param("/v1/collections/wallet-push", id="sandbox-wallet-push"),
    pytest.param("/v1/collections/selcom-pesa", id="sandbox-selcom-pesa"),
]


def _sandbox_post(fake_client, path, body, *, simulate_status=None):
    merchant = create_merchant(fake_client)
    merchant_id = uuid.UUID(merchant["id"])
    raw_key, _ = make_api_key(fake_client, merchant_id, environment="sandbox")
    if simulate_status:
        body = {**body, "simulate_status": simulate_status}
    response = client.post(
        path, headers={"X-API-Key": raw_key, "Idempotency-Key": str(uuid.uuid4())}, json=body
    )
    return merchant_id, response


@pytest.mark.parametrize("simulate_status", [None, "successful", "failed"])
@pytest.mark.parametrize("amount", ["500", "999"])
@pytest.mark.parametrize("path", SANDBOX_PUSH_ENDPOINTS)
def test_sandbox_mixx_below_one_thousand_returns_the_published_error(
    fake_client, provider, path, amount, simulate_status
):
    merchant_id, response = _sandbox_post(
        fake_client, path, {"amount": amount, "phone": MIXX_PHONE}, simulate_status=simulate_status
    )

    assert response.status_code == 400, response.text
    assert response.json() == EXPECTED_MIXX_ERROR
    assert _rows(fake_client, "collections", merchant_id) == []
    assert _rows(fake_client, "webhook_events", merchant_id) == []
    assert provider.calls == []


@pytest.mark.parametrize("path", SANDBOX_PUSH_ENDPOINTS)
def test_a_sandbox_refusal_is_not_counted_as_a_customer_refusal(fake_client, provider, path):
    _sandbox_post(fake_client, path, {"amount": "500", "phone": MIXX_PHONE})

    assert [
        r for r in fake_client.table("audit_logs")._table.rows if r.get("action") == "payment.below_operator_minimum"
    ] == []


@pytest.mark.parametrize(("phone", "amount"), [(MIXX_PHONE, "1000"), (VODACOM_PHONE, "500"), (AIRTEL_PHONE, "999")])
@pytest.mark.parametrize("path", SANDBOX_PUSH_ENDPOINTS)
def test_sandbox_allowed_amounts_still_simulate(fake_client, provider, path, phone, amount):
    merchant_id, response = _sandbox_post(fake_client, path, {"amount": amount, "phone": phone})

    assert response.status_code == 202, response.text
    assert response.json()["data"]["status"] == "successful"
    assert len(_rows(fake_client, "collections", merchant_id)) == 1
    assert provider.calls == []


def test_sandbox_qr_is_not_held_to_the_mixx_floor(fake_client, provider):
    _merchant_id, response = _sandbox_post(
        fake_client, "/v1/collections/qr", {"amount": "500", "customer_phone": MIXX_PHONE}
    )

    assert response.status_code == 202, response.text


def test_sandbox_qr_keeps_the_two_hundred_baseline(fake_client, provider):
    merchant_id, response = _sandbox_post(fake_client, "/v1/collections/qr", {"amount": "199"})

    assert response.status_code == 400, response.text
    assert response.json()["error"]["message"] == "Minimum payment amount is TZS 200."
    assert _rows(fake_client, "collections", merchant_id) == []
