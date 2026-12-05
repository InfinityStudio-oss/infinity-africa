"""Mixx by Yas manual-USSD fallback, InfinityPay's side only.

Mocked Selcom throughout: nothing here can reach a provider, and a passing
test here is not evidence that Mixx by Yas accepts a token at the shortcode,
that Selcom sends its callback for a token payment, or that any customer
got their service. Those need provider sandbox validation and a billing
partner's own tests (docs/MIXX_MANUAL_USSD_FALLBACK.md).

Database-enforced uniqueness under real concurrency is in
test_mixx_manual_ussd_postgres.py; the in-memory fake here enforces the
same index for sequential calls only.
"""

import asyncio
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.services import (
    checkout_orders,
    checkout_reconciliation,
    manual_ussd,
    selcompesa_push,
    wallet_push,
)
from app.services.selcom_checkout.errors import SelcomCheckoutError
from app.services.selcom_checkout.parsing import (
    parse_create_order_minimal_response,
    parse_order_status_response,
    parse_wallet_payment_response,
)
from tests.factories import TEST_JWT_SECRET, create_merchant, make_api_key

client = TestClient(app)

MIXX_PHONE = "0715123456"  # 071 -> Mixx by Yas
VODACOM_PHONE = "0754123456"
AIRTEL_PHONE = "0684123456"
TOKEN = "00412345"  # leading zeros on purpose


# --- fixtures ------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setenv("SUPABASE_JWT_SECRET", TEST_JWT_SECRET)
    monkeypatch.setenv("ENABLE_COLLECTIONS", "true")
    monkeypatch.setenv("MOCK_PROVIDER_FAILURE_RATE", "0")
    monkeypatch.setenv("MOCK_PROVIDER_LATENCY_SECONDS", "0")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _enable(monkeypatch, merchant_id="*", *, enabled=True):
    monkeypatch.setenv("MIXX_MANUAL_USSD_ENABLED", "true" if enabled else "false")
    monkeypatch.setenv("MIXX_MANUAL_USSD_MERCHANT_IDS", str(merchant_id))
    get_settings.cache_clear()


def _rows(fake_client, table):
    return fake_client.table(table)._table.rows


class _Selcom:
    """Stands in for SelcomCheckoutHTTPClient. Records every call; the
    token it hands back is configurable, including malformed ones."""

    def __init__(self, *, token: object = TOKEN, create_fails: Exception | None = None, order_status=None):
        self.token = token
        self.create_fails = create_fails
        self.order_status = order_status
        self.create_calls: list[dict] = []
        self.push_calls: list[dict] = []
        self.status_calls: list[str] = []

    async def create_order_minimal(self, **kwargs):
        self.create_calls.append(kwargs)
        if self.create_fails:
            raise self.create_fails
        data = {"gateway_buyer_uuid": "gb1", "qr": "QRDATA", "payment_gateway_url": "aHR0cHM6Ly94"}
        if self.token is not _MISSING:
            data["payment_token"] = self.token
        response = {
            "reference": f"SEL{len(self.create_calls)}{uuid.uuid4().hex[:4]}",
            "resultcode": "000",
            "result": "SUCCESS",
            "message": "Order created",
            "data": [data],
        }
        if isinstance(self.token, int):
            # A numeric token cannot survive the response model; build the
            # result by hand the way a lax parser would, to prove the
            # service still refuses it.
            parsed = parse_create_order_minimal_response({**response, "data": [{k: v for k, v in data.items() if k != "payment_token"}]})
            return parsed.model_copy(update={"payment_token": self.token})
        return parse_create_order_minimal_response(response)

    async def process_wallet_payment(self, **kwargs):
        self.push_calls.append(kwargs)
        return parse_wallet_payment_response(
            {"resultcode": "111", "result": "PENDING", "message": "Request accepted", "reference": f"W{uuid.uuid4().hex[:8]}"}
        )

    async def selcompesa_payment(self, **kwargs):
        self.push_calls.append(kwargs)
        raise AssertionError("Selcom Pesa push must never be called here")

    async def get_order_status(self, *, order_id: str):
        self.status_calls.append(order_id)
        return parse_order_status_response(self.order_status(order_id))


_MISSING = object()


@pytest.fixture
def selcom(monkeypatch) -> _Selcom:
    return _install(monkeypatch, _Selcom())


def _install(monkeypatch, spy: _Selcom) -> _Selcom:
    for module in (checkout_orders, wallet_push, selcompesa_push, checkout_reconciliation):
        monkeypatch.setattr(module, "SelcomCheckoutHTTPClient", lambda **_kw: spy)
        monkeypatch.setattr(module, "get_selcom_checkout_credentials", lambda: None, raising=False)
    return spy


def _merchant(fake_client):
    merchant = create_merchant(fake_client, webhook_url="https://billing.example.test/hooks/infinitypay")
    merchant_id = uuid.UUID(merchant["id"])
    fake_client.seed(
        "ledger_accounts",
        {
            "merchant_id": str(merchant_id),
            "name": "Merchant Wallet (test)",
            "account_type": "liability",
            "purpose": "merchant_wallet",
            "currency": "TZS",
            "balance": "0",
        },
    )
    return merchant_id


def _merchant_with_key(fake_client, **key_kwargs):
    merchant_id = _merchant(fake_client)
    raw_key, _row = make_api_key(fake_client, merchant_id, **key_kwargs)
    return merchant_id, raw_key


def _push(raw_key, *, amount="500", phone=MIXX_PHONE, opt_in=True, idem=None, currency="TZS", **extra):
    body = {"amount": amount, "phone": phone, "currency": currency, "reference": "PKG-DAY-500", **extra}
    if opt_in:
        body["accepts_next_actions"] = ["manual_ussd"]
    return client.post(
        "/v1/collections/wallet-push",
        headers={"X-API-Key": raw_key, "Idempotency-Key": idem or str(uuid.uuid4())},
        json=body,
    )


def _completed(amount="500.00"):
    def status(order_id):
        return {
            "resultcode": "000",
            "result": "SUCCESS",
            "message": "Order fetch successful",
            "data": [
                {
                    "order_id": order_id,
                    "amount": amount,
                    "payment_status": "COMPLETED",
                    "transid": "SELCOM-TXN-881",
                    "channel": "TIGOPESATZ",
                    "reference": "S99000111",
                }
            ],
        }

    return status


def _pending(order_id):
    return {"resultcode": "000", "result": "SUCCESS", "message": "ok", "data": [{"order_id": order_id, "payment_status": "PENDING"}]}


# --- 1. the switches ------------------------------------------------------------


def test_feature_off_keeps_the_existing_mixx_minimum_error(fake_client, selcom, monkeypatch):
    _enable(monkeypatch, enabled=False)
    _merchant_id, key = _merchant_with_key(fake_client)

    response = _push(key, amount="500")

    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "AMOUNT_BELOW_OPERATOR_MINIMUM"
    assert selcom.create_calls == [] and selcom.push_calls == []
    assert _rows(fake_client, "collections") == []


def test_feature_on_but_caller_not_opted_in_keeps_the_existing_error(fake_client, selcom, monkeypatch):
    _enable(monkeypatch)
    _merchant_id, key = _merchant_with_key(fake_client)

    response = _push(key, amount="500", opt_in=False)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "AMOUNT_BELOW_OPERATOR_MINIMUM"
    assert selcom.create_calls == []


def test_feature_on_but_merchant_not_on_the_allowlist_keeps_the_existing_error(fake_client, selcom, monkeypatch):
    _enable(monkeypatch, merchant_id=uuid.uuid4())
    _merchant_id, key = _merchant_with_key(fake_client)

    response = _push(key, amount="500")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "AMOUNT_BELOW_OPERATOR_MINIMUM"
    assert selcom.create_calls == []


def test_an_empty_allowlist_allows_nobody_even_with_the_flag_on(monkeypatch):
    _enable(monkeypatch, merchant_id="")
    assert get_settings().mixx_manual_ussd_allowed_for(uuid.uuid4()) is False


def test_the_allowlist_names_merchants_one_by_one(monkeypatch):
    allowed, other = uuid.uuid4(), uuid.uuid4()
    _enable(monkeypatch, merchant_id=f" {str(allowed).upper()} ,")
    settings = get_settings()
    assert settings.mixx_manual_ussd_allowed_for(allowed) is True
    assert settings.mixx_manual_ussd_allowed_for(str(allowed)) is True
    assert settings.mixx_manual_ussd_allowed_for(other) is False


def test_the_defaults_are_off():
    settings = get_settings()
    assert settings.mixx_manual_ussd_enabled is False
    assert settings.mixx_manual_ussd_merchant_ids == ""
    assert settings.mixx_manual_ussd_allowed_for(uuid.uuid4()) is False


# --- 2. eligible payments -------------------------------------------------------


@pytest.mark.parametrize("amount", ["200", "500", "999", "999.99"])
def test_an_eligible_mixx_amount_gets_a_tracked_manual_ussd_action(fake_client, selcom, monkeypatch, amount):
    _enable(monkeypatch)
    merchant_id, key = _merchant_with_key(fake_client)

    response = _push(key, amount=amount)

    assert response.status_code == 202, response.text
    data = response.json()["data"]
    assert data["status"] == "processing"
    assert data["reference"] == "PKG-DAY-500"
    assert Decimal(data["amount"]) == Decimal(amount)
    assert data["currency"] == "TZS"
    # Never claims a push: the only mention of a prompt is that none was sent.
    assert data["message"] == manual_ussd.MESSAGE
    assert "No prompt was sent" in data["message"]
    action = data["next_action"]
    assert action["type"] == "manual_ussd"
    assert action["reason"] == "MIXX_BELOW_PUSH_MINIMUM"
    assert action["network"] == "MIXXBYYAS"
    assert action["shortcode"] == "*150*50*1#"
    assert action["payment_token"] == TOKEN
    assert action["expires_at"] is None
    assert action["instructions_sw"][0].startswith("Piga *150*50*1#")
    assert action["instructions_en"][0].startswith("Dial *150*50*1#")
    assert not any("pin" in line.lower() and "infinitypay" in line.lower() for line in action["instructions_en"])

    # Exactly one order, and never a push.
    assert len(selcom.create_calls) == 1
    assert selcom.push_calls == []

    (order,) = _rows(fake_client, "checkout_orders")
    assert order["payment_route"] == "manual_ussd"
    assert order["status"] == "created"
    assert order["payment_token"] == TOKEN

    (collection,) = _rows(fake_client, "collections")
    assert collection["id"] == data["collection_id"]
    assert collection["status"] == "processing"
    assert collection["method"] == "DYNAMIC_QR"
    assert collection["checkout_order_id"] == order["id"]
    assert collection["merchant_reference"] == "PKG-DAY-500"
    assert collection["merchant_id"] == str(merchant_id)
    assert collection.get("environment", "live") == "live"
    assert collection["source"] == "API_WALLET_PUSH"
    assert collection["metadata"]["payment_route"] == "manual_ussd"
    assert collection.get("provider_transid") is None

    (transaction,) = _rows(fake_client, "transactions")
    assert transaction["collection_id"] == collection["id"]
    assert transaction["status"] == "processing"


def test_creating_a_token_credits_nothing_and_notifies_nobody(fake_client, selcom, monkeypatch):
    _enable(monkeypatch)
    merchant_id, key = _merchant_with_key(fake_client)

    assert _push(key).status_code == 202

    assert _rows(fake_client, "ledger_entries") == []
    (wallet,) = [r for r in _rows(fake_client, "ledger_accounts") if r["merchant_id"] == str(merchant_id)]
    assert Decimal(str(wallet["balance"])) == 0
    assert _rows(fake_client, "webhook_events") == []
    assert all(t["status"] == "processing" for t in _rows(fake_client, "transactions"))


@pytest.mark.parametrize("phone", ["0715123456", "+255715123456", "255715123456", "0655123456", "0677123456", "0705123456", "0775123456"])
def test_every_mixx_prefix_and_phone_format_qualifies(fake_client, selcom, monkeypatch, phone):
    _enable(monkeypatch)
    _merchant_id, key = _merchant_with_key(fake_client)

    response = _push(key, phone=phone)

    assert response.status_code == 202, response.text
    assert response.json()["data"]["next_action"]["payment_token"] == TOKEN


def test_below_the_baseline_minimum_stays_rejected(fake_client, selcom, monkeypatch):
    _enable(monkeypatch)
    _merchant_id, key = _merchant_with_key(fake_client)

    response = _push(key, amount="199")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "AMOUNT_BELOW_OPERATOR_MINIMUM"
    assert selcom.create_calls == []


@pytest.mark.parametrize("amount", ["1000", "1001", "5000"])
def test_from_one_thousand_up_the_existing_push_is_sent(fake_client, selcom, monkeypatch, amount):
    _enable(monkeypatch)
    _merchant_id, key = _merchant_with_key(fake_client)

    response = _push(key, amount=amount)

    assert response.status_code == 202, response.text
    data = response.json()["data"]
    assert data["next_action"] is None
    assert data["message"] == "Payment prompt sent. Please approve on your phone."
    assert len(selcom.push_calls) == 1
    (collection,) = _rows(fake_client, "collections")
    assert collection["method"] == "STK_PUSH"
    assert (collection.get("metadata") or {}).get("payment_route") is None


def test_other_networks_keep_their_behaviour(fake_client, selcom, monkeypatch):
    _enable(monkeypatch)
    _merchant_id, key = _merchant_with_key(fake_client)

    vodacom = _push(key, amount="500", phone=VODACOM_PHONE)
    assert vodacom.status_code == 202
    assert vodacom.json()["data"]["next_action"] is None
    assert len(selcom.push_calls) == 1

    airtel_too_low = _push(key, amount="150", phone=AIRTEL_PHONE)
    assert airtel_too_low.status_code == 400
    assert airtel_too_low.json()["error"]["code"] == "AMOUNT_BELOW_OPERATOR_MINIMUM"


def test_a_non_tzs_currency_cannot_enter_this_path(fake_client, selcom, monkeypatch):
    _enable(monkeypatch)
    assert not manual_ussd.manual_ussd_eligible(
        merchant_id=uuid.uuid4(),
        amount=Decimal(500),
        currency="KES",
        customer_phone="255715123456",
        accepts_next_actions=["manual_ussd"],
    )
    assert manual_ussd.manual_ussd_eligible(
        merchant_id=uuid.uuid4(),
        amount=Decimal(500),
        currency="tzs",
        customer_phone="255715123456",
        accepts_next_actions=["manual_ussd"],
    )


def test_an_unknown_capability_is_refused_not_ignored(fake_client, selcom, monkeypatch):
    _enable(monkeypatch)
    _merchant_id, key = _merchant_with_key(fake_client)

    response = client.post(
        "/v1/collections/wallet-push",
        headers={"X-API-Key": key, "Idempotency-Key": str(uuid.uuid4())},
        json={"amount": "500", "phone": MIXX_PHONE, "accepts_next_actions": ["redirect"]},
    )

    assert response.status_code == 422
    assert selcom.create_calls == []


def test_a_blank_shortcode_disables_the_route(monkeypatch):
    _enable(monkeypatch)
    monkeypatch.setenv("MIXX_MANUAL_USSD_SHORTCODE", " ")
    get_settings.cache_clear()
    assert manual_ussd.route_enabled_for(uuid.uuid4()) is False


# --- 3. the token -----------------------------------------------------------------


@pytest.mark.parametrize("bad_token", [_MISSING, None, "", "12 34", "123", "80-08", 80008000])
def test_no_usable_token_never_yields_a_payable_action(fake_client, monkeypatch, bad_token):
    spy = _install(monkeypatch, _Selcom(token=bad_token))
    _enable(monkeypatch)
    _merchant_id, key = _merchant_with_key(fake_client)

    response = _push(key)

    assert response.status_code == 202, response.text
    data = response.json()["data"]
    assert data["status"] == "failed"
    assert data["next_action"] is None
    assert spy.push_calls == []
    (collection,) = _rows(fake_client, "collections")
    assert collection["status"] == "failed"
    assert _rows(fake_client, "transactions") == []
    # The order that came back unusable is closed, so it does not hold a slot.
    (order,) = _rows(fake_client, "checkout_orders")
    assert order["status"] == "failed"


def test_the_token_is_returned_exactly_as_selcom_sent_it(fake_client, monkeypatch):
    _install(monkeypatch, _Selcom(token="0000AB12"))
    _enable(monkeypatch)
    _merchant_id, key = _merchant_with_key(fake_client)

    data = _push(key).json()["data"]

    assert data["next_action"]["payment_token"] == "0000AB12"
    # Never the order id, the merchant's reference, the QR or a transid.
    (order,) = _rows(fake_client, "checkout_orders")
    assert data["next_action"]["payment_token"] not in (order["order_id"], "PKG-DAY-500", order["qr"])


def test_usable_payment_token_never_repairs_a_value():
    assert manual_ussd.usable_payment_token("00412345") == "00412345"
    assert manual_ussd.usable_payment_token(" 00412345") is None
    assert manual_ussd.usable_payment_token(412345) is None
    assert manual_ussd.usable_payment_token(None) is None


# --- 4. ambiguity -------------------------------------------------------------------


def test_a_selcom_timeout_is_recorded_and_never_retried(fake_client, monkeypatch):
    spy = _install(monkeypatch, _Selcom(create_fails=SelcomCheckoutError("timed out")))
    _enable(monkeypatch)
    _merchant_id, key = _merchant_with_key(fake_client)

    response = _push(key)

    # SelcomAPIError's own 502: an upstream failure, surfaced unchanged.
    assert response.status_code == 502, response.text
    assert len(spy.create_calls) == 1
    assert spy.push_calls == []
    # The attempt Selcom may know about stays findable under its order_id.
    (order,) = _rows(fake_client, "checkout_orders")
    assert order["status"] == "failed"
    assert order["order_id"].startswith("ORD-")
    assert "No response from Selcom" in order["provider_message"]
    assert _rows(fake_client, "collections") == []


# --- 5. idempotency ---------------------------------------------------------------


def test_the_same_key_replays_the_same_collection_order_and_token(fake_client, selcom, monkeypatch):
    _enable(monkeypatch)
    _merchant_id, key = _merchant_with_key(fake_client)
    idem = str(uuid.uuid4())

    first = _push(key, idem=idem).json()["data"]
    second = _push(key, idem=idem).json()["data"]

    assert first == second
    assert len(selcom.create_calls) == 1
    assert len(_rows(fake_client, "collections")) == 1


def test_the_same_key_with_a_different_request_is_the_existing_conflict(fake_client, selcom, monkeypatch):
    _enable(monkeypatch)
    _merchant_id, key = _merchant_with_key(fake_client)
    idem = str(uuid.uuid4())

    assert _push(key, idem=idem).status_code == 202
    response = _push(key, idem=idem, opt_in=False)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "idempotency_key_reused"
    assert len(selcom.create_calls) == 1


def test_a_request_without_the_opt_in_hashes_exactly_as_before():
    from app.routers.collections_api import _wallet_push_idempotency_payload
    from app.schemas.collections_api import (
        CollectionPushCreateRequest,
        CollectionWalletPushCreateRequest,
    )

    body = {"amount": "500", "phone": MIXX_PHONE, "reference": "X"}
    assert _wallet_push_idempotency_payload(CollectionWalletPushCreateRequest(**body)) == CollectionPushCreateRequest(
        **body
    ).model_dump(mode="json")


# --- 6. access ------------------------------------------------------------------------


def test_status_shows_the_action_only_to_the_owning_merchant_and_environment(fake_client, selcom, monkeypatch):
    _enable(monkeypatch)
    _merchant_id, key = _merchant_with_key(fake_client)
    collection_id = _push(key).json()["data"]["collection_id"]

    own = client.get(f"/v1/collections/{collection_id}", headers={"X-API-Key": key})
    assert own.status_code == 200
    assert own.json()["data"]["next_action"]["payment_token"] == TOKEN

    _other_merchant, other_key = _merchant_with_key(fake_client)
    assert client.get(f"/v1/collections/{collection_id}", headers={"X-API-Key": other_key}).status_code == 404

    # Same merchant, sandbox key: the live collection does not exist for it.
    sandbox_key, _ = make_api_key(fake_client, _merchant_id, environment="sandbox")
    assert client.get(f"/v1/collections/{collection_id}", headers={"X-API-Key": sandbox_key}).status_code == 404


def test_a_sandbox_key_never_takes_the_live_token_path(fake_client, selcom, monkeypatch):
    _enable(monkeypatch)
    merchant_id, _live = _merchant_with_key(fake_client)
    sandbox_key, _ = make_api_key(fake_client, merchant_id, environment="sandbox")

    response = _push(sandbox_key)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "AMOUNT_BELOW_OPERATOR_MINIMUM"
    assert selcom.create_calls == []


def test_a_key_without_write_scope_cannot_create_one(fake_client, selcom, monkeypatch):
    _enable(monkeypatch)
    merchant_id = _merchant(fake_client)
    read_only, _ = make_api_key(fake_client, merchant_id, scopes=["collections:read"])

    assert _push(read_only).status_code == 403
    assert selcom.create_calls == []


# --- 7. verified payment ------------------------------------------------------------


def _settle_via_callback_hint(fake_client, collection_id, *, first=True):
    from app.services.checkout_reconciliation import (
        find_collection_by_order_id,
        find_collection_by_transid,
        resolve_checkout_collection_from_webhook_hint,
    )

    collection = next(r for r in _rows(fake_client, "collections") if r["id"] == collection_id)
    order = next(r for r in _rows(fake_client, "checkout_orders") if r["id"] == collection["checkout_order_id"])
    # What the callback handler does: transid first, then the order id.
    # Before the first settlement no collection holds Selcom's transid -
    # no push was ever sent, so ours was never generated - and only the
    # order id can match. Afterwards the settled row carries it.
    by_transid = find_collection_by_transid(fake_client, transid="SELCOM-TXN-881")
    if first:
        assert by_transid is None
    found = by_transid or find_collection_by_order_id(fake_client, order_id=order["order_id"])
    assert found["id"] == collection_id
    return asyncio.run(resolve_checkout_collection_from_webhook_hint(fake_client, collection=found, order_id=order["order_id"]))


def test_a_verified_callback_settles_a_token_only_order_once(fake_client, monkeypatch):
    spy = _install(monkeypatch, _Selcom(order_status=_completed("500.00")))
    _enable(monkeypatch)
    _merchant_id, key = _merchant_with_key(fake_client)
    collection_id = _push(key).json()["data"]["collection_id"]

    resolved = _settle_via_callback_hint(fake_client, collection_id)

    assert resolved["status"] == "successful"
    assert spy.push_calls == []
    entries = list(_rows(fake_client, "ledger_entries"))
    assert entries, "a verified payment posts ledger entries"
    events = [e for e in _rows(fake_client, "webhook_events") if e["event_name"] == "collection.success"]
    assert len(events) == 1
    assert events[0]["payload"]["collection_id"] == collection_id

    # A duplicate callback, then the reconciliation path, then the status
    # refresh: none of them credits again or emits again.
    _settle_via_callback_hint(fake_client, collection_id, first=False)
    asyncio.run(checkout_reconciliation.refresh_checkout_collection_status(fake_client, collection_id=uuid.UUID(collection_id)))
    assert len(_rows(fake_client, "ledger_entries")) == len(entries)
    assert len([e for e in _rows(fake_client, "webhook_events") if e["event_name"] == "collection.success"]) == 1

    # Once paid, the token is no longer presented as payable.
    status = client.get(f"/v1/collections/{collection_id}", headers={"X-API-Key": key}).json()["data"]
    assert status["status"] == "successful"
    assert status["next_action"] is None


def test_a_wrong_amount_from_selcom_is_never_settled(fake_client, monkeypatch):
    _install(monkeypatch, _Selcom(order_status=_completed("50.00")))
    _enable(monkeypatch)
    _merchant_id, key = _merchant_with_key(fake_client)
    collection_id = _push(key).json()["data"]["collection_id"]

    _settle_via_callback_hint(fake_client, collection_id)

    collection = next(r for r in _rows(fake_client, "collections") if r["id"] == collection_id)
    assert collection["status"] != "successful"
    assert _rows(fake_client, "ledger_entries") == []
    assert not [e for e in _rows(fake_client, "webhook_events") if e["event_name"] == "collection.success"]


def test_an_expired_token_payment_is_no_longer_shown_as_payable(fake_client, monkeypatch):
    from app.services.collection_expiry import expire_stale_pushes

    _install(monkeypatch, _Selcom(order_status=_pending))
    _enable(monkeypatch)
    monkeypatch.setenv("COLLECTION_PUSH_EXPIRY_MINUTES", "30")
    get_settings.cache_clear()
    _merchant_id, key = _merchant_with_key(fake_client)
    collection_id = _push(key).json()["data"]["collection_id"]
    collection = next(r for r in _rows(fake_client, "collections") if r["id"] == collection_id)
    collection["created_at"] = "2026-01-01T00:00:00+00:00"

    asyncio.run(expire_stale_pushes(fake_client))

    status = client.get(f"/v1/collections/{collection_id}", headers={"X-API-Key": key}).json()["data"]
    assert status["status"] == "failed"
    assert status["failure_reason_code"] == "expired"
    assert status["next_action"] is None


# --- 8. the public payment page -------------------------------------------------------


def _payment_link(fake_client, merchant_id, *, amount="500.00", **extra):
    return fake_client.seed(
        "payment_links",
        {
            "merchant_id": str(merchant_id),
            "amount": amount,
            "currency": "TZS",
            "status": "ACTIVE",
            "allowed_payment_methods": [],
            "public_slug": "slug-" + uuid.uuid4().hex[:10],
            "merchant_reference": "HOTSPOT-SESSION-9",
            **extra,
        },
    )


def _pay(slug, *, phone=MIXX_PHONE, opt_in=True, idem=None, method="WALLET_PUSH"):
    body = {"method": method, "customer_phone": phone}
    if opt_in:
        body["accepts_next_actions"] = ["manual_ussd"]
    return client.post(
        f"/public/payment-links/{slug}/pay",
        headers={"Idempotency-Key": idem or str(uuid.uuid4())},
        json=body,
    )


def test_the_public_link_says_whether_the_route_is_available(fake_client, monkeypatch):
    merchant_id = _merchant(fake_client)
    small = _payment_link(fake_client, merchant_id)
    large = _payment_link(fake_client, merchant_id, amount="1500.00")

    assert client.get(f"/public/payment-links/{small['public_slug']}").json()["data"]["manual_ussd_available"] is False

    _enable(monkeypatch, merchant_id=merchant_id)
    assert client.get(f"/public/payment-links/{small['public_slug']}").json()["data"]["manual_ussd_available"] is True
    assert client.get(f"/public/payment-links/{large['public_slug']}").json()["data"]["manual_ussd_available"] is False


def test_the_public_page_gets_a_token_instead_of_a_push(fake_client, selcom, monkeypatch):
    merchant_id = _merchant(fake_client)
    _enable(monkeypatch, merchant_id=merchant_id)
    link = _payment_link(fake_client, merchant_id)

    response = _pay(link["public_slug"])

    assert response.status_code == 202, response.text
    data = response.json()["data"]
    assert data["status"] == "pending"
    assert data["method"] == "WALLET_PUSH"
    assert data["next_action"]["payment_token"] == TOKEN
    assert selcom.push_calls == []
    (collection,) = _rows(fake_client, "collections")
    assert collection["payment_link_id"] == link["id"]
    assert collection["merchant_reference"] == "HOTSPOT-SESSION-9"
    (order,) = _rows(fake_client, "checkout_orders")
    assert order["payment_link_id"] == link["id"]

    # The page's status poll: our own row, no provider call, honest copy.
    status = client.get(f"/public/payment-links/{link['public_slug']}/collections/{collection['id']}/status")
    assert status.json()["data"]["status"] == "pending"
    assert "sent to your phone" not in status.json()["data"]["message"]
    assert selcom.status_calls == []

    # The link is still unpaid: a token is not a payment.
    stored_link = next(r for r in _rows(fake_client, "payment_links") if r["id"] == link["id"])
    assert stored_link["status"] == "ACTIVE"


def test_the_public_page_without_the_opt_in_keeps_the_existing_error(fake_client, selcom, monkeypatch):
    merchant_id = _merchant(fake_client)
    _enable(monkeypatch, merchant_id=merchant_id)
    link = _payment_link(fake_client, merchant_id)

    response = _pay(link["public_slug"], opt_in=False)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "AMOUNT_BELOW_OPERATOR_MINIMUM"
    assert selcom.create_calls == []


def test_refreshing_the_page_never_creates_a_second_order(fake_client, selcom, monkeypatch):
    merchant_id = _merchant(fake_client)
    _enable(monkeypatch, merchant_id=merchant_id)
    link = _payment_link(fake_client, merchant_id)

    first = _pay(link["public_slug"]).json()["data"]
    # A reload means a fresh Idempotency-Key in the browser.
    second = _pay(link["public_slug"]).json()["data"]

    assert first["collection_id"] == second["collection_id"]
    assert second["next_action"]["payment_token"] == TOKEN
    assert len(selcom.create_calls) == 1


def test_after_expiry_the_same_open_order_and_token_are_reused(fake_client, selcom, monkeypatch):
    merchant_id = _merchant(fake_client)
    _enable(monkeypatch, merchant_id=merchant_id)
    link = _payment_link(fake_client, merchant_id)
    first = _pay(link["public_slug"]).json()["data"]
    expired = next(r for r in _rows(fake_client, "collections") if r["id"] == first["collection_id"])
    expired["status"] = "failed"

    again = _pay(link["public_slug"]).json()["data"]

    assert again["collection_id"] != first["collection_id"]
    assert again["next_action"]["payment_token"] == first["next_action"]["payment_token"]
    assert len(selcom.create_calls) == 1
    assert len(_rows(fake_client, "checkout_orders")) == 1


def test_an_order_being_prepared_elsewhere_stops_this_request_before_selcom(fake_client, selcom, monkeypatch):
    """The sequential half of the race. The real concurrent version, two
    connections at once, is in test_mixx_manual_ussd_postgres.py."""
    merchant_id = _merchant(fake_client)
    _enable(monkeypatch, merchant_id=merchant_id)
    link = _payment_link(fake_client, merchant_id)
    fake_client.seed(
        "checkout_orders",
        {
            "merchant_id": str(merchant_id),
            "payment_link_id": link["id"],
            "order_id": "ORD-IN-FLIGHT",
            "buyer_email": "x@example.tz",
            "buyer_name": "X",
            "buyer_phone": "255715123456",
            "amount": "500.00",
            "currency": "TZS",
            "no_of_items": 1,
            "status": "preparing",
            "payment_route": "manual_ussd",
        },
    )

    response = _pay(link["public_slug"])

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "payment_already_in_progress"
    assert selcom.create_calls == []
    assert _rows(fake_client, "collections") == []


def test_an_open_attempt_by_another_method_is_not_run_alongside(fake_client, selcom, monkeypatch):
    merchant_id = _merchant(fake_client)
    _enable(monkeypatch, merchant_id=merchant_id)
    link = _payment_link(fake_client, merchant_id)
    fake_client.seed(
        "collections",
        {
            "merchant_id": str(merchant_id),
            "payment_link_id": link["id"],
            "method": "DYNAMIC_QR",
            "amount": "500.00",
            "currency": "TZS",
            "status": "processing",
            "provider": "selcom",
        },
    )

    response = _pay(link["public_slug"])

    assert response.status_code == 409
    assert selcom.create_calls == []


def test_a_collection_id_from_another_link_is_not_found(fake_client, selcom, monkeypatch):
    merchant_id = _merchant(fake_client)
    _enable(monkeypatch, merchant_id=merchant_id)
    link = _payment_link(fake_client, merchant_id)
    other = _payment_link(fake_client, merchant_id)
    collection_id = _pay(link["public_slug"]).json()["data"]["collection_id"]

    response = client.get(f"/public/payment-links/{other['public_slug']}/collections/{collection_id}/status")

    assert response.status_code == 404


def test_the_public_pay_opt_in_is_part_of_the_idempotency_request(fake_client, selcom, monkeypatch):
    merchant_id = _merchant(fake_client)
    _enable(monkeypatch, merchant_id=merchant_id)
    link = _payment_link(fake_client, merchant_id, amount="5000.00")
    idem = str(uuid.uuid4())

    assert _pay(link["public_slug"], idem=idem, phone=VODACOM_PHONE).status_code == 202
    replay = _pay(link["public_slug"], idem=idem, phone=VODACOM_PHONE, opt_in=False)

    assert replay.status_code == 409
    assert replay.json()["error"]["code"] == "idempotency_key_reused"
