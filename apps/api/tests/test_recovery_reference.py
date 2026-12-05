"""Payment recovery references - InfinityPay's side only.

What these tests cover is the reference's life inside InfinityPay: how
it is generated, reserved, persisted before Selcom is called, carried into
the remarks Selcom signs, returned to integrators, and looked up.

What they do NOT cover, and cannot: a billing partner's activation logic,
its idempotency, or its handling of a webhook and a manual recovery
racing each other. Those are documented requirements in
docs/PAYMENT_RECOVERY_REFERENCE_PARTNER_GUIDE.md, not tested behaviour.

Database guarantees (uniqueness under concurrency, the copy trigger,
immutability) are in test_recovery_reference_postgres.py, which needs a
real Postgres. The in-memory fake here enforces the registry's primary
key, but triggers and real concurrency are out of its reach.

Mocked providers only. Nothing here can reach Selcom.
"""

import base64
import hashlib
import hmac
import json
import re
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

import app.core.recovery_reference as recovery_reference_module
import app.services.checkout_orders as checkout_orders
import app.services.recovery_references as recovery_references
from app.config import get_settings
from app.core.recovery_reference import (
    RECOVERY_REFERENCE_ALPHABET,
    generate_recovery_reference,
    is_valid_recovery_reference,
    normalize_recovery_reference,
)
from app.main import app
from app.services.selcom_checkout.errors import SelcomCheckoutError
from tests.factories import TEST_JWT_SECRET, create_merchant, make_api_key

client = TestClient(app)

VODACOM_PHONE = "0754123456"
PATTERN = re.compile(r"^[23456789ABCDEFGHJKMNPQRSTUVWXYZ]{10}$")


@pytest.fixture(autouse=True)
def _configure_settings(monkeypatch):
    monkeypatch.setenv("SUPABASE_JWT_SECRET", TEST_JWT_SECRET)
    monkeypatch.setenv("MOCK_PROVIDER_FAILURE_RATE", "0")
    monkeypatch.setenv("MOCK_PROVIDER_LATENCY_SECONDS", "0")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _set(monkeypatch, **env):
    for key, value in env.items():
        monkeypatch.setenv(key, str(value))
    get_settings.cache_clear()


def _rows(fake_client, table):
    return fake_client.table(table)._table.rows


# --- 1. format and generator ------------------------------------------------


def test_a_reference_is_exactly_ten_unambiguous_uppercase_characters():
    for _ in range(2000):
        ref = generate_recovery_reference()
        assert PATTERN.fullmatch(ref), ref
    assert not set("01ILO") & set(RECOVERY_REFERENCE_ALPHABET)
    assert len(RECOVERY_REFERENCE_ALPHABET) == 31


def test_references_do_not_repeat_in_a_large_sample():
    sample = {generate_recovery_reference() for _ in range(20000)}
    assert len(sample) == 20000


def test_the_generator_uses_the_secrets_module(monkeypatch):
    calls = []
    real_choice = recovery_reference_module.secrets.choice

    def spy(seq):
        calls.append(seq)
        return real_choice(seq)

    monkeypatch.setattr(recovery_reference_module.secrets, "choice", spy)
    generate_recovery_reference()
    assert len(calls) == 10
    assert all(seq == RECOVERY_REFERENCE_ALPHABET for seq in calls)


def test_the_example_from_the_brief_is_not_hardcoded():
    source = open(recovery_reference_module.__file__, encoding="utf-8").read()
    assert "IP7K3M9R2X" not in source


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("ABCDEFGHJK", "ABCDEFGHJK"),
        ("abcdefghjk", "ABCDEFGHJK"),
        ("  aBcDeFgHjK \n", "ABCDEFGHJK"),
        ("23456789AB", "23456789AB"),
    ],
)
def test_harmless_case_and_outer_whitespace_are_normalised(raw, expected):
    assert normalize_recovery_reference(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [None, "", "ABCDEFGHJ", "ABCDEFGHJKM", "ABCDE FGHJK", "ABCDEFGHJ0", "ABCDEFGHJO", "ABCDEFGHJI",
     "ABCDEFGHJ1", "ABCDEFGHJL", "ABCDEFGHJ-", "ABCDEFGHJ%", "ÄBCDEFGHJK"],
)
def test_anything_else_is_not_a_reference(raw):
    assert normalize_recovery_reference(raw) is None
    assert not is_valid_recovery_reference(raw)


# --- 2. reservation: Postgres-backed uniqueness, bounded retries -------------


def test_a_reservation_is_persisted_with_its_merchant_and_environment(fake_client):
    merchant_id = uuid.uuid4()
    ref = recovery_references.reserve_recovery_reference(fake_client, merchant_id=merchant_id, environment="live")

    assert PATTERN.fullmatch(ref)
    (row,) = _rows(fake_client, "payment_recovery_references")
    assert row["recovery_reference"] == ref
    assert row["merchant_id"] == str(merchant_id)
    assert row["environment"] == "live"


def test_a_collision_is_retried_with_a_fresh_value(fake_client, monkeypatch):
    taken = recovery_references.reserve_recovery_reference(
        fake_client, merchant_id=uuid.uuid4(), environment="live"
    )
    candidates = iter([taken, "ZZZZZZZZZZ"])
    monkeypatch.setattr(recovery_references, "generate_recovery_reference", lambda: next(candidates))

    ref = recovery_references.reserve_recovery_reference(fake_client, merchant_id=uuid.uuid4(), environment="live")

    assert ref == "ZZZZZZZZZZ"
    assert [r["recovery_reference"] for r in _rows(fake_client, "payment_recovery_references")] == [
        taken,
        "ZZZZZZZZZZ",
    ]


def test_collisions_stop_after_a_bounded_number_of_attempts(fake_client, monkeypatch):
    taken = recovery_references.reserve_recovery_reference(
        fake_client, merchant_id=uuid.uuid4(), environment="live"
    )
    tries = []

    def always_taken():
        tries.append(1)
        return taken

    monkeypatch.setattr(recovery_references, "generate_recovery_reference", always_taken)

    with pytest.raises(recovery_references.RecoveryReferenceUnavailableError) as exc:
        recovery_references.reserve_recovery_reference(fake_client, merchant_id=uuid.uuid4(), environment="live")

    assert len(tries) == recovery_references.MAX_RESERVATION_ATTEMPTS
    assert exc.value.status_code == 503


def test_an_error_that_is_not_a_collision_is_not_retried(fake_client, monkeypatch):
    tries = []

    def broken_insert(*_args, **_kwargs):
        tries.append(1)
        raise RuntimeError("connection reset")

    monkeypatch.setattr(recovery_references, "insert_row", broken_insert)

    with pytest.raises(RuntimeError):
        recovery_references.reserve_recovery_reference(fake_client, merchant_id=uuid.uuid4(), environment="live")
    assert len(tries) == 1


# --- 3. checkout order lifecycle: persisted before Selcom, never re-sent -----


class _SelcomSpy:
    """Stands in for SelcomCheckoutHTTPClient. Records each call and the
    database state at the moment of the call."""

    def __init__(self, fake_client, *, fail_with: Exception | None = None):
        self.fake_client = fake_client
        self.fail_with = fail_with
        self.create_calls: list[dict] = []
        self.rows_at_call: list[list[dict]] = []
        self.wallet_calls: list[dict] = []

    async def create_order_minimal(self, **kwargs):
        from app.services.selcom_checkout.parsing import parse_create_order_minimal_response

        self.create_calls.append(kwargs)
        self.rows_at_call.append([dict(r) for r in _rows(self.fake_client, "checkout_orders")])
        if self.fail_with:
            raise self.fail_with
        return parse_create_order_minimal_response(
            {
                "reference": f"SEL{len(self.create_calls)}",
                "resultcode": "000",
                "result": "SUCCESS",
                "message": "Order created",
                "data": [{"payment_token": "tok", "payment_gateway_url": "aHR0cHM6Ly94"}],
            }
        )

    async def process_wallet_payment(self, **kwargs):
        from app.services.selcom_checkout.parsing import parse_wallet_payment_response

        self.wallet_calls.append(kwargs)
        return parse_wallet_payment_response(
            {"resultcode": "111", "result": "PENDING", "message": "Request accepted", "reference": f"W{uuid.uuid4().hex[:8]}"}
        )

    async def selcompesa_payment(self, **kwargs):
        from app.services.selcom_checkout.parsing import parse_selcompesa_payment_response

        self.wallet_calls.append(kwargs)
        return parse_selcompesa_payment_response(
            {"resultcode": "111", "result": "PENDING", "message": "Request accepted", "reference": f"P{uuid.uuid4().hex[:8]}"}
        )


@pytest.fixture
def selcom(fake_client, monkeypatch) -> _SelcomSpy:
    import app.services.selcompesa_push as selcompesa_push
    import app.services.wallet_push as wallet_push

    spy = _SelcomSpy(fake_client)
    for module in (checkout_orders, wallet_push, selcompesa_push):
        monkeypatch.setattr(module, "SelcomCheckoutHTTPClient", lambda **_kw: spy)
        monkeypatch.setattr(module, "get_selcom_checkout_credentials", lambda: None, raising=False)
    return spy


async def _create_order(fake_client, merchant_id=None, **kwargs):
    return await checkout_orders.create_checkout_order_minimal(
        fake_client,
        merchant_id=merchant_id or uuid.UUID(create_merchant(fake_client)["id"]),
        buyer_email="buyer@example.tz",
        buyer_name="Buyer",
        buyer_phone="255754123456",
        amount=Decimal(5000),
        currency="TZS",
        no_of_items=1,
        **kwargs,
    )


@pytest.mark.asyncio
async def test_the_reference_is_persisted_before_selcom_is_called(fake_client, selcom):
    order = await _create_order(fake_client)

    assert len(selcom.create_calls) == 1
    (row_at_call,) = selcom.rows_at_call[0]
    assert row_at_call["status"] == "preparing"
    assert row_at_call["order_id"] == selcom.create_calls[0]["order_id"]
    assert PATTERN.fullmatch(row_at_call["recovery_reference"])
    # The same row, finished - not a second one.
    assert len(_rows(fake_client, "checkout_orders")) == 1
    assert order["status"] == "created"
    assert order["recovery_reference"] == row_at_call["recovery_reference"]
    assert order["order_id"] == row_at_call["order_id"]


@pytest.mark.asyncio
async def test_no_reference_means_no_order_and_no_selcom_call(fake_client, selcom, monkeypatch):
    def unavailable(*_args, **_kwargs):
        raise recovery_references.RecoveryReferenceUnavailableError("x")

    monkeypatch.setattr(checkout_orders, "reserve_recovery_reference", unavailable)

    with pytest.raises(recovery_references.RecoveryReferenceUnavailableError):
        await _create_order(fake_client)

    assert selcom.create_calls == []
    assert _rows(fake_client, "checkout_orders") == []


@pytest.mark.asyncio
async def test_a_local_write_failure_before_selcom_sends_nothing(fake_client, selcom, monkeypatch):
    def broken_insert(*_args, **_kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(checkout_orders, "insert_row", broken_insert)

    with pytest.raises(RuntimeError):
        await _create_order(fake_client)
    assert selcom.create_calls == []


@pytest.mark.asyncio
async def test_a_selcom_timeout_keeps_the_reference_and_sends_nothing_again(fake_client, selcom):
    selcom.fail_with = SelcomCheckoutError("Could not reach Selcom Checkout (ReadTimeout)")

    with pytest.raises(SelcomCheckoutError):
        await _create_order(fake_client)

    assert len(selcom.create_calls) == 1, "a timeout must never trigger a second order"
    (row,) = _rows(fake_client, "checkout_orders")
    assert row["status"] == "failed"
    assert row["recovery_reference"] == selcom.rows_at_call[0][0]["recovery_reference"]
    assert row["order_id"] == selcom.create_calls[0]["order_id"]
    assert len(_rows(fake_client, "payment_recovery_references")) == 1, "no second reference was issued"


@pytest.mark.asyncio
async def test_a_failed_outcome_write_never_creates_a_second_order(fake_client, selcom, monkeypatch):
    def broken_update(*_args, **_kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(checkout_orders, "update_row", broken_update)

    with pytest.raises(RuntimeError):
        await _create_order(fake_client)

    assert len(selcom.create_calls) == 1
    (row,) = _rows(fake_client, "checkout_orders")
    # Still traceable: the order_id Selcom knows and the reference.
    assert row["status"] == "preparing"
    assert row["order_id"] == selcom.create_calls[0]["order_id"]
    assert PATTERN.fullmatch(row["recovery_reference"])


@pytest.mark.asyncio
async def test_a_reused_payment_link_order_keeps_its_reference(fake_client, selcom):
    merchant = create_merchant(fake_client)
    link = {
        "id": str(uuid.uuid4()),
        "merchant_id": merchant["id"],
        "amount": "5000.00",
        "currency": "TZS",
        "merchant_reference": "INV-1",
    }

    first = await checkout_orders.get_or_create_checkout_order_for_payment_link(
        fake_client, payment_link=link, buyer_phone="255754123456"
    )
    second = await checkout_orders.get_or_create_checkout_order_for_payment_link(
        fake_client, payment_link=link, buyer_phone="255754123456"
    )

    assert first["id"] == second["id"]
    assert first["recovery_reference"] == second["recovery_reference"]
    assert len(selcom.create_calls) == 1


@pytest.mark.asyncio
async def test_a_genuinely_new_attempt_gets_a_new_reference(fake_client, selcom):
    merchant_id = uuid.UUID(create_merchant(fake_client)["id"])
    a = await _create_order(fake_client, merchant_id=merchant_id)
    b = await _create_order(fake_client, merchant_id=merchant_id)
    assert a["recovery_reference"] != b["recovery_reference"]


# --- 4. Selcom remarks: off by default, one confirmed field, never lossy -----


@pytest.mark.asyncio
async def test_remarks_are_untouched_until_a_field_is_configured(fake_client, selcom):
    await _create_order(fake_client, merchant_remarks="Invoice 12")

    call = selcom.create_calls[0]
    assert call["buyer_remarks"] is None
    assert call["merchant_remarks"] == "Invoice 12"


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["buyer_remarks", "merchant_remarks"])
async def test_the_configured_field_alone_carries_the_persisted_reference(fake_client, selcom, monkeypatch, field):
    _set(monkeypatch, SELCOM_CHECKOUT_RECOVERY_REMARKS_FIELD=field)

    order = await _create_order(fake_client)

    call = selcom.create_calls[0]
    other = "merchant_remarks" if field == "buyer_remarks" else "buyer_remarks"
    assert call[field] == order["recovery_reference"]
    assert call[other] is None, "never both fields"
    # The row records exactly what was transmitted.
    assert order[field] == order["recovery_reference"]


@pytest.mark.asyncio
async def test_existing_remarks_are_kept_and_the_reference_appended(fake_client, selcom, monkeypatch):
    _set(monkeypatch, SELCOM_CHECKOUT_RECOVERY_REMARKS_FIELD="buyer_remarks")

    order = await _create_order(fake_client, buyer_remarks="March broadband")

    assert selcom.create_calls[0]["buyer_remarks"] == f"March broadband {order['recovery_reference']}"


@pytest.mark.asyncio
async def test_a_confirmed_length_limit_never_cuts_existing_remarks(fake_client, selcom, monkeypatch):
    _set(
        monkeypatch,
        SELCOM_CHECKOUT_RECOVERY_REMARKS_FIELD="buyer_remarks",
        SELCOM_CHECKOUT_REMARKS_MAX_LENGTH=20,
    )

    await _create_order(fake_client, buyer_remarks="A merchant's own longer note")

    assert selcom.create_calls[0]["buyer_remarks"] == "A merchant's own longer note"


@pytest.mark.asyncio
async def test_the_reference_fits_when_the_limit_allows(fake_client, selcom, monkeypatch):
    _set(
        monkeypatch,
        SELCOM_CHECKOUT_RECOVERY_REMARKS_FIELD="merchant_remarks",
        SELCOM_CHECKOUT_REMARKS_MAX_LENGTH=40,
    )

    order = await _create_order(fake_client, merchant_remarks="Inv 7")

    assert selcom.create_calls[0]["merchant_remarks"] == f"Inv 7 {order['recovery_reference']}"


def test_both_fields_is_not_an_accepted_setting(monkeypatch):
    from app.config.settings import Settings

    monkeypatch.setenv("SELCOM_CHECKOUT_RECOVERY_REMARKS_FIELD", "buyer_remarks,merchant_remarks")
    with pytest.raises(Exception):
        Settings()


# --- 5. the signature covers what is actually sent ---------------------------


class _WireCapture:
    """httpx.AsyncClient stand-in: records the request, answers success."""

    calls: list[dict] = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def request(self, method, url, *, json=None, params=None, headers=None):
        _WireCapture.calls.append({"method": method, "url": url, "json": json, "headers": headers})

        class _Response:
            status_code = 200
            content = b'{"reference":"0289","resultcode":"000","result":"SUCCESS","message":"ok","data":[{"payment_token":"t"}]}'

        return _Response()


def _expected_digest(body: dict, timestamp: str, secret: str) -> str:
    signing_string = "&".join([f"timestamp={timestamp}", *(f"{k}={v}" for k, v in body.items())])
    return base64.b64encode(hmac.new(secret.encode(), signing_string.encode(), hashlib.sha256).digest()).decode()


@pytest.mark.asyncio
async def test_the_remark_sent_is_the_remark_signed(fake_client, monkeypatch):
    """End to end through the real client and the real signer: the
    persisted reference appears in the body, in Signed-Fields, and in the
    digest - computed independently here."""
    import app.services.selcom_checkout.client as selcom_client_module

    _set(
        monkeypatch,
        SELCOM_CHECKOUT_RECOVERY_REMARKS_FIELD="buyer_remarks",
        SELCOM_CHECKOUT_BASE_URL="https://checkout.example.test",
        SELCOM_CHECKOUT_API_KEY="test-key",
        SELCOM_CHECKOUT_API_SECRET="test-secret",
        SELCOM_CHECKOUT_VENDOR="VENDORTEST",
    )
    _WireCapture.calls = []
    monkeypatch.setattr(selcom_client_module.httpx, "AsyncClient", _WireCapture)

    order = await _create_order(fake_client, buyer_remarks="Package 30 days")

    (call,) = _WireCapture.calls
    body, headers = call["json"], call["headers"]
    assert body["buyer_remarks"] == f"Package 30 days {order['recovery_reference']}"
    assert "merchant_remarks" not in body
    assert "buyer_remarks" in headers["Signed-Fields"].split(",")
    assert headers["Signed-Fields"].split(",") == list(body.keys())
    assert headers["Digest"] == _expected_digest(body, headers["Timestamp"], "test-secret")
    # Selcom's own identifiers are untouched.
    assert body["order_id"] == order["order_id"]
    assert body["order_id"] != order["recovery_reference"]


@pytest.mark.asyncio
async def test_with_injection_off_no_remark_is_signed(fake_client, monkeypatch):
    import app.services.selcom_checkout.client as selcom_client_module

    _set(
        monkeypatch,
        SELCOM_CHECKOUT_BASE_URL="https://checkout.example.test",
        SELCOM_CHECKOUT_API_KEY="test-key",
        SELCOM_CHECKOUT_API_SECRET="test-secret",
    )
    _WireCapture.calls = []
    monkeypatch.setattr(selcom_client_module.httpx, "AsyncClient", _WireCapture)

    await _create_order(fake_client)

    (call,) = _WireCapture.calls
    assert "buyer_remarks" not in call["json"]
    assert "merchant_remarks" not in call["json"]
    assert "remarks" not in call["headers"]["Signed-Fields"]


# --- 6. integrators get the same value everywhere ----------------------------


def _merchant_with_key(fake_client, **key_kwargs):
    # A webhook URL, so collection.* events are actually queued.
    merchant = create_merchant(fake_client, webhook_url="https://billing.example.test/hooks/infinitypay")
    merchant_id = uuid.UUID(merchant["id"])
    raw_key, row = make_api_key(fake_client, merchant_id, **key_kwargs)
    return merchant_id, raw_key


def _wallet_push(raw_key, *, idempotency_key=None, amount="5000", phone=VODACOM_PHONE):
    return client.post(
        "/v1/collections/wallet-push",
        headers={"X-API-Key": raw_key, "Idempotency-Key": idempotency_key or str(uuid.uuid4())},
        json={"amount": amount, "phone": phone, "currency": "TZS", "reference": "ORDER-77"},
    )


def test_create_status_and_webhook_carry_one_reference(fake_client, selcom):
    from app.services.collections import resolve_collection
    from app.services.selcom.schemas import CollectionResult

    merchant_id, raw_key = _merchant_with_key(fake_client)
    created = _wallet_push(raw_key)
    assert created.status_code == 202, created.text
    data = created.json()["data"]
    ref = data["recovery_reference"]
    assert PATTERN.fullmatch(ref)
    # The merchant's own reference keeps its field and its meaning.
    assert data["reference"] == "ORDER-77"

    (collection,) = _rows(fake_client, "collections")
    (order,) = _rows(fake_client, "checkout_orders")
    assert collection["recovery_reference"] == order["recovery_reference"] == ref

    status = client.get(f"/v1/collections/{data['collection_id']}", headers={"X-API-Key": raw_key})
    assert status.json()["data"]["recovery_reference"] == ref

    resolve_collection(
        fake_client,
        collection_id=uuid.UUID(collection["id"]),
        result=CollectionResult(provider="selcom", provider_reference=collection["provider_reference"], status="successful"),
    )
    (event,) = [e for e in _rows(fake_client, "webhook_events") if e["event_name"] == "collection.success"]
    assert event["payload"]["recovery_reference"] == ref
    assert event["payload"]["reference"] == "ORDER-77"


def test_an_idempotent_replay_returns_the_same_reference_and_sends_nothing(fake_client, selcom):
    _merchant_id, raw_key = _merchant_with_key(fake_client)
    key = str(uuid.uuid4())

    first = _wallet_push(raw_key, idempotency_key=key).json()["data"]
    second = _wallet_push(raw_key, idempotency_key=key).json()["data"]

    assert first["recovery_reference"] == second["recovery_reference"]
    assert first["collection_id"] == second["collection_id"]
    assert len(selcom.create_calls) == 1
    assert len(selcom.wallet_calls) == 1


def test_a_sandbox_attempt_has_a_reference_and_its_webhook_carries_it(fake_client):
    _merchant_id, raw_key = _merchant_with_key(fake_client, environment="sandbox")

    data = _wallet_push(raw_key).json()["data"]

    assert PATTERN.fullmatch(data["recovery_reference"])
    (event,) = _rows(fake_client, "webhook_events")
    assert event["payload"]["recovery_reference"] == data["recovery_reference"]
    (reservation,) = _rows(fake_client, "payment_recovery_references")
    assert reservation["environment"] == "sandbox"


def test_a_refused_amount_reserves_nothing(fake_client, selcom):
    """The minimum-amount check still runs first: nothing is created,
    including a reference."""
    _merchant_id, raw_key = _merchant_with_key(fake_client)

    response = _wallet_push(raw_key, amount="500", phone="0713000000")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "AMOUNT_BELOW_OPERATOR_MINIMUM"
    assert _rows(fake_client, "payment_recovery_references") == []
    assert selcom.create_calls == []


def test_a_hosted_payment_link_has_no_reference_until_someone_pays(fake_client):
    """POST /v1/collections only creates a reusable payment page. No
    attempt exists yet, so no reference is invented."""
    _merchant_id, raw_key = _merchant_with_key(fake_client)

    response = client.post(
        "/v1/collections",
        headers={"X-API-Key": raw_key, "Idempotency-Key": str(uuid.uuid4())},
        json={"amount": "5000", "currency": "TZS"},
    )

    assert response.status_code == 202, response.text
    assert "recovery_reference" not in response.json()["data"]
    assert _rows(fake_client, "payment_recovery_references") == []


def _seed_collection(fake_client, merchant_id, **overrides):
    row = {
        "merchant_id": str(merchant_id),
        "environment": "live",
        "method": "STK_PUSH",
        "amount": "5000.00",
        "currency": "TZS",
        "customer_phone": "255754123456",
        "status": "successful",
        "merchant_reference": "ORDER-1",
        "provider": "selcom",
        "completed_at": "2026-12-01T10:00:00+00:00",
        **overrides,
    }
    return fake_client.table("collections").insert(row).execute().data[0]


def test_a_historical_collection_without_a_reference_stays_readable(fake_client):
    merchant_id, raw_key = _merchant_with_key(fake_client)
    old = _seed_collection(fake_client, merchant_id)  # created before the column existed

    response = client.get(f"/v1/collections/{old['id']}", headers={"X-API-Key": raw_key})

    assert response.status_code == 200, response.text
    assert response.json()["data"]["recovery_reference"] is None


# --- 7. the recovery lookup ----------------------------------------------------


def _lookup(raw_key, ref):
    return client.get(f"/v1/collections/recovery/{ref}", headers={"X-API-Key": raw_key} if raw_key else {})


def test_a_confirmed_payment_is_returned_as_evidence_only(fake_client):
    merchant_id, raw_key = _merchant_with_key(fake_client)
    row = _seed_collection(fake_client, merchant_id, recovery_reference="ABCDEFGHJK", invoice_id=None)

    response = _lookup(raw_key, "ABCDEFGHJK")

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    data = response.json()["data"]
    assert data == {
        "collection_id": row["id"],
        "recovery_reference": "ABCDEFGHJK",
        "reference": "ORDER-1",
        "status": "successful",
        "payment_confirmed": True,
        "amount": "5000.00",
        "currency": "TZS",
        "paid_at": "2026-12-01T10:00:00Z",
        "payment_link_id": None,
        "invoice_id": None,
        "created_at": row["created_at"],
        "sandbox": False,
    }
    body = response.text
    assert "754123456" not in body and "customer" not in body and "provider" not in body


def test_a_typed_reference_is_normalised(fake_client):
    merchant_id, raw_key = _merchant_with_key(fake_client)
    _seed_collection(fake_client, merchant_id, recovery_reference="ABCDEFGHJK")

    response = _lookup(raw_key, "%20abcdefghjk%20")

    assert response.status_code == 200, response.text
    assert response.json()["data"]["recovery_reference"] == "ABCDEFGHJK"


@pytest.mark.parametrize("bad", ["ABCDEFGHJ", "ABCDEFGHJKM", "ABCDEFGHJ0", "ABCDE-GHJK"])
def test_a_malformed_reference_is_refused_before_any_query(fake_client, bad):
    _merchant_id, raw_key = _merchant_with_key(fake_client)

    response = _lookup(raw_key, bad)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_recovery_reference"


def test_unknown_other_merchant_and_other_environment_look_identical(fake_client):
    merchant_id, raw_key = _merchant_with_key(fake_client)
    other_merchant, _ = _merchant_with_key(fake_client)
    _seed_collection(fake_client, other_merchant, recovery_reference="BBBBBBBBBB")
    _seed_collection(fake_client, merchant_id, recovery_reference="CCCCCCCCCC", environment="sandbox")

    unknown = _lookup(raw_key, "DDDDDDDDDD")
    foreign = _lookup(raw_key, "BBBBBBBBBB")
    other_env = _lookup(raw_key, "CCCCCCCCCC")

    assert unknown.status_code == foreign.status_code == other_env.status_code == 404
    assert unknown.json() == foreign.json() == other_env.json()


def test_a_sandbox_key_sees_only_sandbox_payments(fake_client):
    merchant = create_merchant(fake_client)
    merchant_id = uuid.UUID(merchant["id"])
    sandbox_key, _ = make_api_key(fake_client, merchant_id, environment="sandbox")
    _seed_collection(fake_client, merchant_id, recovery_reference="EEEEEEEEEE")  # live
    _seed_collection(fake_client, merchant_id, recovery_reference="FFFFFFFFFF", environment="sandbox")

    assert _lookup(sandbox_key, "EEEEEEEEEE").status_code == 404
    found = _lookup(sandbox_key, "FFFFFFFFFF")
    assert found.status_code == 200
    assert found.json()["data"]["sandbox"] is True


def test_an_unauthenticated_lookup_is_refused(fake_client):
    merchant_id, _ = _merchant_with_key(fake_client)
    _seed_collection(fake_client, merchant_id, recovery_reference="ABCDEFGHJK")

    assert _lookup(None, "ABCDEFGHJK").status_code == 401
    assert _lookup("sk_live_not_a_real_key", "ABCDEFGHJK").status_code == 401


def test_a_key_without_collections_read_is_refused(fake_client):
    merchant = create_merchant(fake_client)
    merchant_id = uuid.UUID(merchant["id"])
    write_only, _ = make_api_key(fake_client, merchant_id, scopes=["collections:write"])
    _seed_collection(fake_client, merchant_id, recovery_reference="ABCDEFGHJK")

    response = _lookup(write_only, "ABCDEFGHJK")

    assert response.status_code == 403


def test_a_dashboard_session_cannot_use_the_lookup(fake_client):
    from tests.factories import auth_headers, make_merchant_member

    merchant = create_merchant(fake_client)
    merchant_id = uuid.UUID(merchant["id"])
    user_id = uuid.uuid4()
    make_merchant_member(fake_client, merchant_id, user_id, "OWNER")
    _seed_collection(fake_client, merchant_id, recovery_reference="ABCDEFGHJK")

    response = client.get(
        f"/v1/collections/recovery/ABCDEFGHJK?merchant_id={merchant_id}", headers=auth_headers(user_id)
    )

    assert response.status_code == 403


def test_the_lookup_is_rate_limited_per_key(fake_client, monkeypatch):
    _set(monkeypatch, COLLECTION_RECOVERY_LOOKUP_MAX_PER_MINUTE_PER_KEY=3)
    _merchant_id, raw_key = _merchant_with_key(fake_client)

    statuses = [_lookup(raw_key, "DDDDDDDDDD").status_code for _ in range(4)]

    assert statuses == [404, 404, 404, 429]


def test_malformed_lookups_count_against_the_limit_too(fake_client, monkeypatch):
    _set(monkeypatch, COLLECTION_RECOVERY_LOOKUP_MAX_PER_MINUTE_PER_KEY=2)
    _merchant_id, raw_key = _merchant_with_key(fake_client)

    statuses = [_lookup(raw_key, "bad").status_code for _ in range(3)]

    assert statuses == [400, 400, 429]


@pytest.mark.parametrize(
    ("internal", "external"),
    [
        ("processing", "processing"),
        ("pending", "created"),
        ("pending_review", "pending_clearance"),
        ("failed", "failed"),
        ("cancelled", "cancelled"),
        ("reversed", "reversed"),
    ],
)
def test_an_unconfirmed_payment_is_never_presented_as_paid(fake_client, internal, external):
    merchant_id, raw_key = _merchant_with_key(fake_client)
    _seed_collection(
        fake_client,
        merchant_id,
        recovery_reference="ABCDEFGHJK",
        status=internal,
        # Even if a completion time is on the row, it is not paid evidence.
        completed_at="2026-12-01T10:00:00+00:00",
    )

    data = _lookup(raw_key, "ABCDEFGHJK").json()["data"]

    assert data["payment_confirmed"] is False
    assert data["paid_at"] is None
    assert data["status"] == external


def test_a_confirmed_payment_wins_over_an_earlier_failed_attempt(fake_client):
    merchant_id, raw_key = _merchant_with_key(fake_client)
    _seed_collection(fake_client, merchant_id, recovery_reference="ABCDEFGHJK", status="successful")
    _seed_collection(
        fake_client, merchant_id, recovery_reference="ABCDEFGHJK", status="failed", completed_at=None
    )

    data = _lookup(raw_key, "ABCDEFGHJK").json()["data"]

    assert data["payment_confirmed"] is True


def test_the_lookup_writes_nothing_and_calls_no_provider(fake_client, selcom, monkeypatch):
    import app.services.checkout_reconciliation as checkout_reconciliation

    async def must_not_refresh(*_args, **_kwargs):
        raise AssertionError("the lookup must not refresh status")

    monkeypatch.setattr(checkout_reconciliation, "refresh_checkout_collection_status", must_not_refresh)
    merchant_id, raw_key = _merchant_with_key(fake_client)
    _seed_collection(fake_client, merchant_id, recovery_reference="ABCDEFGHJK", status="processing")

    watched = ("collections", "transactions", "ledger_entries", "checkout_orders", "webhook_events",
               "payouts", "disbursements", "payment_recovery_references", "audit_logs")
    before = {t: json.dumps(_rows(fake_client, t), sort_keys=True, default=str) for t in watched}

    for _ in range(3):
        assert _lookup(raw_key, "ABCDEFGHJK").status_code == 200

    after = {t: json.dumps(_rows(fake_client, t), sort_keys=True, default=str) for t in watched}
    assert before == after
    assert selcom.create_calls == [] and selcom.wallet_calls == []


# --- 8. customer receipt -----------------------------------------------------


def test_the_public_receipt_shows_the_reference(fake_client):
    merchant = create_merchant(fake_client)
    link = fake_client.table("payment_links").insert(
        {"merchant_id": merchant["id"], "amount": "5000", "currency": "TZS", "public_slug": "slug-1",
         "status": "PAID", "allowed_payment_methods": []}
    ).execute().data[0]
    row = _seed_collection(
        fake_client, uuid.UUID(merchant["id"]), recovery_reference="ABCDEFGHJK", payment_link_id=link["id"]
    )

    response = client.get(f"/public/payment-links/slug-1/collections/{row['id']}/receipt")

    assert response.status_code == 200, response.text
    assert response.json()["data"]["recovery_reference"] == "ABCDEFGHJK"
