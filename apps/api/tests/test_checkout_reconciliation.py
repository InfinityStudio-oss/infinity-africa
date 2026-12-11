"""app/services/checkout_reconciliation.py — the shared completion path
both the webhook and the manual refresh endpoints use. Sets up a real
"processing" wallet-push collection (via the actual
execute_wallet_push_for_payment_link() flow, same as test_wallet_push.py)
so these tests exercise the true fixture shape (linked transaction,
checkout_order, payment_link) rather than a hand-rolled approximation.

Credit rule under test: a collection is only ever credited when
result == "SUCCESS" and resultcode == "000" and payment_status ==
"COMPLETED" all agree — see checkout_reconciliation.py's module
docstring.
"""

import asyncio
import uuid
from decimal import Decimal
from pathlib import Path

import pytest

from app.services.checkout_reconciliation import (
    _amount_and_currency_agree,
    complete_checkout_collection_once,
    map_checkout_status_to_provider_status,
    reconcile_pending_checkout_collections,
    refresh_checkout_collection_status,
)
from app.services.wallet_push import execute_wallet_push_for_payment_link
from tests.factories import create_merchant, make_merchant_member

WALLET_PAYMENT_PENDING_RESPONSE = {
    "reference": "0289999288",
    "resultcode": "111",
    "result": "PENDING",
    "message": "Request in progress.",
    "data": [],
}

CREATE_ORDER_SUCCESS_RESPONSE = {
    "reference": "S20690427372",
    "resultcode": "000",
    "result": "SUCCESS",
    "message": "Payment notification logged",
    "data": [{"payment_token": "TOKEN", "payment_gateway_url": "aHR0cHM6Ly9leGFtcGxlLmNvbS9wYXk=", "qr": "QR"}],
}


class _FakeSelcomCheckoutClient:
    def __init__(self, *, credentials=None, order_response=None, payment_response=None):
        self._order_response = order_response or CREATE_ORDER_SUCCESS_RESPONSE
        self._payment_response = payment_response or WALLET_PAYMENT_PENDING_RESPONSE

    async def create_order_minimal(self, **kwargs):
        from app.services.selcom_checkout.parsing import (
            parse_create_order_minimal_response,
        )

        return parse_create_order_minimal_response(self._order_response)

    async def process_wallet_payment(self, **kwargs):
        from app.services.selcom_checkout.parsing import parse_wallet_payment_response

        return parse_wallet_payment_response(self._payment_response)


def _patch_checkout_client(monkeypatch):
    import app.services.checkout_orders as checkout_orders_module
    import app.services.wallet_push as wallet_push_module

    fake = _FakeSelcomCheckoutClient()
    monkeypatch.setattr(checkout_orders_module, "SelcomCheckoutHTTPClient", lambda **kwargs: fake)
    monkeypatch.setattr(wallet_push_module, "SelcomCheckoutHTTPClient", lambda **kwargs: fake)


def _seed_pending_collection(fake_client, monkeypatch, *, with_invoice: bool = False) -> tuple[dict, dict]:
    """Real setup, not a shortcut: creates a merchant, a payment link (and
    optionally a linked invoice), then runs the actual wallet-push flow
    to get a genuine "processing" collection with its transaction/
    checkout_order links intact."""
    _patch_checkout_client(monkeypatch)
    merchant = create_merchant(fake_client)
    merchant_id = uuid.UUID(merchant["id"])
    user_id = uuid.uuid4()
    make_merchant_member(fake_client, merchant_id, user_id, "MERCHANT_ADMIN")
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

    payment_link = fake_client.seed(
        "payment_links",
        {
            "merchant_id": str(merchant_id),
            "amount": "1000.00",
            "currency": "TZS",
            "status": "ACTIVE",
            "allowed_payment_methods": ["STK_PUSH"],
            "public_slug": "test-slug-" + uuid.uuid4().hex[:8],
        },
    )

    if with_invoice:
        invoice = fake_client.seed(
            "invoices",
            {
                "merchant_id": str(merchant_id),
                "payment_link_id": payment_link["id"],
                "invoice_number": "INV-TEST-1",
                "total_amount": "1000.00",
                "amount_paid": "0",
                "status": "SENT",
            },
        )
    else:
        invoice = None

    collection = asyncio.run(
        execute_wallet_push_for_payment_link(fake_client, payment_link=payment_link, buyer_phone="255747730270")
    )
    assert collection["status"] == "processing"
    return collection, {"merchant_id": merchant_id, "payment_link": payment_link, "invoice": invoice}


# --- pure mapping function ----------------------------------------------------------


@pytest.mark.parametrize(
    ("payment_status", "result", "resultcode", "expected"),
    [
        ("COMPLETED", "SUCCESS", "000", "successful"),
        ("COMPLETED", "FAIL", "651", "processing"),  # inconsistent — never silently credited or failed
        ("PENDING", None, "111", "processing"),
        ("INPROGRESS", None, "927", "processing"),
        ("CANCELLED", None, None, "failed"),
        ("USERCANCELLED", None, None, "failed"),
        ("REJECTED", None, None, "failed"),
        (None, "SUCCESS", "000", "successful"),  # bare wallet-payment result, no payment_status yet
        (None, None, "111", "processing"),
        (None, None, "999", "processing"),
        (None, None, "651", "failed"),
    ],
)
def test_map_checkout_status_to_provider_status(payment_status, result, resultcode, expected):
    assert (
        map_checkout_status_to_provider_status(payment_status=payment_status, result=result, resultcode=resultcode)
        == expected
    )


# --- complete_checkout_collection_once: crediting ------------------------------------


def test_completed_status_credits_merchant_exactly_once(fake_client, monkeypatch):
    collection, _ctx = _seed_pending_collection(fake_client, monkeypatch)

    resolved = asyncio.run(
        complete_checkout_collection_once(
            fake_client,
            collection_id=uuid.UUID(collection["id"]),
            payment_status="COMPLETED",
            result="SUCCESS",
            resultcode="000",
            reference="S20690471578",
            transid=collection["provider_transid"],
            channel="TIGOPESA",
            raw_response={"payment_status": "COMPLETED"},
        )
    )

    assert resolved["status"] == "successful"
    balance = fake_client.table("ledger_accounts")._table.rows[0]["balance"]
    assert Decimal(str(balance)) == Decimal("985.00")

    link = fake_client.table("payment_links")._table.rows[0]
    assert link["status"] == "PAID"
    assert link["paid_at"] is not None

    order = fake_client.table("checkout_orders")._table.rows[0]
    assert order["status"] == "completed"

    notifications = fake_client.table("notifications")._table.rows
    assert any(n["notification_type"] == "payment_received" for n in notifications)


def test_duplicate_completion_does_not_double_credit(fake_client, monkeypatch):
    collection, _ctx = _seed_pending_collection(fake_client, monkeypatch)
    collection_id = uuid.UUID(collection["id"])

    kwargs = {
        "payment_status": "COMPLETED",
        "result": "SUCCESS",
        "resultcode": "000",
        "reference": "S20690471578",
        "transid": collection["provider_transid"],
        "channel": "TIGOPESA",
        "raw_response": {"payment_status": "COMPLETED"},
    }
    asyncio.run(complete_checkout_collection_once(fake_client, collection_id=collection_id, **kwargs))
    asyncio.run(complete_checkout_collection_once(fake_client, collection_id=collection_id, **kwargs))
    asyncio.run(complete_checkout_collection_once(fake_client, collection_id=collection_id, **kwargs))

    balance = fake_client.table("ledger_accounts")._table.rows[0]["balance"]
    assert Decimal(str(balance)) == Decimal("985.00")  # not 2000, not 3000
    notifications = [
        n for n in fake_client.table("notifications")._table.rows if n["notification_type"] == "payment_received"
    ]
    assert len(notifications) == 1  # not re-notified on the repeat calls


def test_invoice_becomes_paid_when_linked(fake_client, monkeypatch):
    collection, _ctx = _seed_pending_collection(fake_client, monkeypatch, with_invoice=True)

    asyncio.run(
        complete_checkout_collection_once(
            fake_client,
            collection_id=uuid.UUID(collection["id"]),
            payment_status="COMPLETED",
            result="SUCCESS",
            resultcode="000",
            reference="S20690471578",
            transid=collection["provider_transid"],
            channel="TIGOPESA",
            raw_response={},
        )
    )

    invoice = fake_client.table("invoices")._table.rows[0]
    assert invoice["status"] == "PAID"
    assert Decimal(str(invoice["amount_paid"])) == Decimal("1000.00")


# --- complete_checkout_collection_once: no crediting on non-completion ---------------


@pytest.mark.parametrize("payment_status", ["PENDING", "INPROGRESS"])
def test_still_pending_payment_status_does_not_credit(fake_client, monkeypatch, payment_status):
    collection, _ctx = _seed_pending_collection(fake_client, monkeypatch)

    resolved = asyncio.run(
        complete_checkout_collection_once(
            fake_client,
            collection_id=uuid.UUID(collection["id"]),
            payment_status=payment_status,
            result="PENDING",
            resultcode="111",
            reference="0289999288",
            transid=collection["provider_transid"],
            channel="TIGOPESA",
            raw_response={},
        )
    )

    assert resolved["status"] == "processing"
    balance = fake_client.table("ledger_accounts")._table.rows[0]["balance"]
    assert Decimal(str(balance)) == Decimal(0)
    assert fake_client.table("payment_links")._table.rows[0]["status"] == "ACTIVE"


@pytest.mark.parametrize("payment_status", ["CANCELLED", "USERCANCELLED", "REJECTED"])
def test_terminal_non_completed_payment_status_marks_failed_without_crediting(fake_client, monkeypatch, payment_status):
    collection, _ctx = _seed_pending_collection(fake_client, monkeypatch)

    resolved = asyncio.run(
        complete_checkout_collection_once(
            fake_client,
            collection_id=uuid.UUID(collection["id"]),
            payment_status=payment_status,
            result="FAIL",
            resultcode="651",
            reference="0289999288",
            transid=collection["provider_transid"],
            channel="TIGOPESA",
            raw_response={},
        )
    )

    assert resolved["status"] == "failed"
    balance = fake_client.table("ledger_accounts")._table.rows[0]["balance"]
    assert Decimal(str(balance)) == Decimal(0)
    assert fake_client.table("payment_links")._table.rows[0]["status"] == "ACTIVE"


def test_raw_response_stored_safely(fake_client, monkeypatch):
    collection, _ctx = _seed_pending_collection(fake_client, monkeypatch)
    raw = {"payment_status": "COMPLETED", "some_field": "some_value"}

    asyncio.run(
        complete_checkout_collection_once(
            fake_client,
            collection_id=uuid.UUID(collection["id"]),
            payment_status="COMPLETED",
            result="SUCCESS",
            resultcode="000",
            reference="S20690471578",
            transid=collection["provider_transid"],
            channel="TIGOPESA",
            raw_response=raw,
        )
    )

    stored = fake_client.table("collections")._table.rows[0]
    assert stored["raw_response"] == raw
    assert stored["provider_payment_status"] == "COMPLETED"
    assert stored["channel"] == "TIGOPESA"


# --- refresh_checkout_collection_status ----------------------------------------------


def test_refresh_status_completed_credits_merchant_once(fake_client, monkeypatch):
    collection, _ctx = _seed_pending_collection(fake_client, monkeypatch)

    import app.services.checkout_reconciliation as reconciliation_module

    class _FakeStatusClient:
        def __init__(self, *, credentials=None):
            pass

        async def get_order_status(self, *, order_id):
            from app.services.selcom_checkout.parsing import parse_order_status_response

            return parse_order_status_response(
                {
                    "reference": "S20690471578",
                    "resultcode": "000",
                    "result": "SUCCESS",
                    "message": "OK",
                    "data": [{"order_id": order_id, "payment_status": "COMPLETED", "transid": collection["provider_transid"]}],
                }
            )

    monkeypatch.setattr(reconciliation_module, "SelcomCheckoutHTTPClient", lambda **kwargs: _FakeStatusClient())

    resolved = asyncio.run(refresh_checkout_collection_status(fake_client, collection_id=uuid.UUID(collection["id"])))
    assert resolved["status"] == "successful"

    balance = fake_client.table("ledger_accounts")._table.rows[0]["balance"]
    assert Decimal(str(balance)) == Decimal("985.00")

    # A second refresh must not double-credit.
    resolved_again = asyncio.run(
        refresh_checkout_collection_status(fake_client, collection_id=uuid.UUID(collection["id"]))
    )
    assert resolved_again["status"] == "successful"
    balance = fake_client.table("ledger_accounts")._table.rows[0]["balance"]
    assert Decimal(str(balance)) == Decimal("985.00")


def test_refresh_status_wrong_amount_does_not_credit(fake_client, monkeypatch):
    """Defense-in-depth: even a live, authenticated Selcom answer must
    agree on amount before anything credits — protects against Selcom's
    own order-status response somehow describing the wrong order."""
    collection, _ctx = _seed_pending_collection(fake_client, monkeypatch)

    import app.services.checkout_reconciliation as reconciliation_module

    class _FakeWrongAmountClient:
        def __init__(self, *, credentials=None):
            pass

        async def get_order_status(self, *, order_id):
            from app.services.selcom_checkout.parsing import parse_order_status_response

            return parse_order_status_response(
                {
                    "reference": "S20690471578",
                    "resultcode": "000",
                    "result": "SUCCESS",
                    "message": "OK",
                    "data": [
                        {
                            "order_id": order_id,
                            "payment_status": "COMPLETED",
                            "transid": collection["provider_transid"],
                            "amount": "1.00",  # collection actually expects 1000.00
                        }
                    ],
                }
            )

    monkeypatch.setattr(reconciliation_module, "SelcomCheckoutHTTPClient", lambda **kwargs: _FakeWrongAmountClient())

    resolved = asyncio.run(refresh_checkout_collection_status(fake_client, collection_id=uuid.UUID(collection["id"])))
    assert resolved["status"] == "processing"
    balance = fake_client.table("ledger_accounts")._table.rows[0]["balance"]
    assert Decimal(str(balance)) == Decimal(0)

    mismatches = [
        log for log in fake_client.table("audit_logs")._table.rows if log["action"] == "collection.checkout_amount_mismatch"
    ]
    assert len(mismatches) == 1


# --- _amount_and_currency_agree (pure function) ---------------------------------------


def test_amount_and_currency_agree_when_nothing_is_reported():
    """No counter-value to contradict — never blocks crediting just
    because the provider didn't report a field."""
    assert _amount_and_currency_agree(
        expected_amount=Decimal("1000.00"), expected_currency="TZS", reported_amount=None, reported_currency=None
    )


def test_amount_and_currency_agree_when_amount_matches():
    assert _amount_and_currency_agree(
        expected_amount=Decimal("1000.00"), expected_currency="TZS", reported_amount="1000.00", reported_currency=None
    )


def test_amount_mismatch_rejected():
    assert not _amount_and_currency_agree(
        expected_amount=Decimal("1000.00"), expected_currency="TZS", reported_amount="1.00", reported_currency=None
    )


def test_currency_mismatch_rejected():
    """Selcom's Checkout order-status response never actually reports a
    currency today (see this module's docstring) — this proves the
    comparison logic itself is correct and ready for the day a provider
    does report one, even though the live integration can't exercise it
    yet."""
    assert not _amount_and_currency_agree(
        expected_amount=Decimal("1000.00"), expected_currency="TZS", reported_amount=None, reported_currency="USD"
    )


def test_currency_match_case_insensitive():
    assert _amount_and_currency_agree(
        expected_amount=Decimal("1000.00"), expected_currency="TZS", reported_amount=None, reported_currency="tzs"
    )


# --- reconcile_pending_checkout_collections (scheduled sweep) --------------------------


def _patch_get_order_status(monkeypatch, *, payment_status: str, resultcode: str = "000", result: str = "SUCCESS"):
    import app.services.checkout_reconciliation as reconciliation_module

    class _FakeStatusClient:
        def __init__(self, *, credentials=None):
            pass

        async def get_order_status(self, *, order_id):
            from app.services.selcom_checkout.parsing import parse_order_status_response

            return parse_order_status_response(
                {
                    "reference": "S20690471578",
                    "resultcode": resultcode,
                    "result": result,
                    "message": "OK",
                    "data": [{"order_id": order_id, "payment_status": payment_status}],
                }
            )

    monkeypatch.setattr(reconciliation_module, "SelcomCheckoutHTTPClient", lambda **kwargs: _FakeStatusClient())


def test_reconcile_pending_sweep_credits_a_processing_collection(fake_client, monkeypatch):
    _collection, _ctx = _seed_pending_collection(fake_client, monkeypatch)
    _patch_get_order_status(monkeypatch, payment_status="COMPLETED")

    summary = asyncio.run(reconcile_pending_checkout_collections(fake_client))

    assert summary == {"checked": 1, "resolved": 1, "still_pending": 0}
    resolved = fake_client.table("collections")._table.rows[0]
    assert resolved["status"] == "successful"
    balance = fake_client.table("ledger_accounts")._table.rows[0]["balance"]
    assert Decimal(str(balance)) == Decimal("985.00")


def test_reconcile_pending_sweep_leaves_still_pending_collections_alone(fake_client, monkeypatch):
    _collection, _ctx = _seed_pending_collection(fake_client, monkeypatch)
    _patch_get_order_status(monkeypatch, payment_status="PENDING", result="PENDING", resultcode="111")

    summary = asyncio.run(reconcile_pending_checkout_collections(fake_client))

    assert summary == {"checked": 1, "resolved": 0, "still_pending": 1}
    balance = fake_client.table("ledger_accounts")._table.rows[0]["balance"]
    assert Decimal(str(balance)) == Decimal(0)


def test_reconcile_pending_sweep_ignores_collections_without_a_checkout_order(fake_client, monkeypatch):
    """Only ever touches collections actually linked to a Selcom Checkout
    order — never a bare/other-method processing collection."""
    fake_client.seed(
        "collections",
        {
            "merchant_id": str(uuid.uuid4()),
            "status": "processing",
            "amount": "500.00",
            "currency": "TZS",
            "method": "USSD_PUSH",
            "checkout_order_id": None,
        },
    )

    summary = asyncio.run(reconcile_pending_checkout_collections(fake_client))

    assert summary == {"checked": 0, "resolved": 0, "still_pending": 0}


def test_reconcile_pending_sweep_is_idempotent_across_multiple_runs(fake_client, monkeypatch):
    _collection, _ctx = _seed_pending_collection(fake_client, monkeypatch)
    _patch_get_order_status(monkeypatch, payment_status="COMPLETED")

    asyncio.run(reconcile_pending_checkout_collections(fake_client))
    second_summary = asyncio.run(reconcile_pending_checkout_collections(fake_client))

    # Already "successful" after the first sweep — second sweep finds
    # nothing left "processing" to even check.
    assert second_summary == {"checked": 0, "resolved": 0, "still_pending": 0}
    balance = fake_client.table("ledger_accounts")._table.rows[0]["balance"]
    assert Decimal(str(balance)) == Decimal("985.00")


def test_reconcile_pending_sweep_survives_an_unexpected_error_on_one_row(fake_client, monkeypatch):
    """A single row raising anything other than NotFoundError/ConflictError
    must never abort the whole sweep and block every other collection from
    being checked. Regression test for a live incident (2026-08-28): one
    collection's Selcom-reported provider_reference collided with another
    row's (a postgrest.exceptions.APIError unique-constraint violation),
    which — before this fix — silently aborted the entire sweep on every
    tick, so no collection ever got auto-credited again."""
    collection_one, _ = _seed_pending_collection(fake_client, monkeypatch)
    collection_two, _ = _seed_pending_collection(fake_client, monkeypatch)
    _patch_get_order_status(monkeypatch, payment_status="COMPLETED")

    import app.services.checkout_reconciliation as reconciliation_module

    real_refresh = reconciliation_module.refresh_checkout_collection_status

    async def _flaky_refresh(client, *, collection_id):
        if str(collection_id) == collection_one["id"]:
            raise RuntimeError("simulated unique-constraint violation")
        return await real_refresh(client, collection_id=collection_id)

    monkeypatch.setattr(reconciliation_module, "refresh_checkout_collection_status", _flaky_refresh)

    summary = asyncio.run(reconcile_pending_checkout_collections(fake_client))

    assert summary == {"checked": 2, "resolved": 1, "still_pending": 0}
    statuses = {row["id"]: row["status"] for row in fake_client.table("collections")._table.rows}
    assert statuses[collection_one["id"]] == "processing"  # untouched by the failed row
    assert statuses[collection_two["id"]] == "successful"  # still resolved despite row 1's failure


def test_reconcile_pending_sweep_ignores_collections_with_a_different_status(fake_client):
    """The sweep's own .eq("status", "processing") filter, proven against
    every other real status value collections.status actually allows
    (supabase/migrations/20260814090009_collections.sql's check
    constraint) — a collection sitting at any of these must never be
    picked up (in particular "pending_review", the self-payment fraud
    hold: Selcom already says it's paid, but crediting it is a deliberate
    human decision this sweep must never make on its own)."""
    other_statuses = ["pending", "successful", "failed", "reversed", "cancelled", "pending_review"]
    for status in other_statuses:
        fake_client.seed(
            "collections",
            {
                "merchant_id": str(uuid.uuid4()),
                "status": status,
                "amount": "500.00",
                "currency": "TZS",
                "method": "STK_PUSH",
                "checkout_order_id": str(uuid.uuid4()),
            },
        )

    summary = asyncio.run(reconcile_pending_checkout_collections(fake_client))

    assert summary == {"checked": 0, "resolved": 0, "still_pending": 0}


def test_processing_is_a_real_allowed_collections_status(fake_client):
    """Regression guard against schema drift: if collections.status's
    check constraint is ever migrated to rename "processing" to
    something else, this fails loudly instead of the sweep silently
    finding nothing forever."""
    migration = (
        Path(__file__).resolve().parents[3]
        / "supabase"
        / "migrations"
        / "20260814090009_collections.sql"
    ).read_text()
    assert "'processing'" in migration


def test_reconcile_pending_sweep_shares_its_batch_across_merchants(fake_client, monkeypatch):
    """One merchant's backlog must not take every slot in the sweep.

    2026-12-11: a single merchant's ~1,000 unanswered pushes sat at the
    head of the due queue, and every other merchant's payments waited
    behind them for up to an hour. Here merchant A has five overdue
    payments, all due before merchant B's two, and the batch holds four:
    B must still get its slots."""
    from app.config import get_settings
    import app.services.checkout_reconciliation as reconciliation_module

    monkeypatch.setattr(get_settings(), "selcom_reconcile_batch_size", 4)
    flooding, quiet = str(uuid.uuid4()), str(uuid.uuid4())

    def _seed(merchant_id, due_at):
        return fake_client.seed(
            "collections",
            {
                "merchant_id": merchant_id,
                "status": "processing",
                "amount": "500.00",
                "currency": "TZS",
                "method": "STK_PUSH",
                "checkout_order_id": str(uuid.uuid4()),
                "created_at": "2026-12-11T16:00:00+00:00",
                "next_check_at": due_at,
            },
        )

    flood_rows = [_seed(flooding, f"2026-12-11T16:0{minute}:00+00:00") for minute in range(5)]
    quiet_rows = [_seed(quiet, f"2026-12-11T16:1{minute}:00+00:00") for minute in range(2)]

    checked: list[str] = []

    async def _record(client, *, collection_id):
        checked.append(str(collection_id))
        return {"status": "processing"}

    monkeypatch.setattr(reconciliation_module, "refresh_checkout_collection_status", _record)

    summary = asyncio.run(reconcile_pending_checkout_collections(fake_client))

    assert summary == {"checked": 4, "resolved": 0, "still_pending": 4}
    assert set(checked) >= {row["id"] for row in quiet_rows}, "the quieter merchant was starved"
    flood_checked = [cid for cid in checked if cid in {row["id"] for row in flood_rows}]
    assert flood_checked == [row["id"] for row in flood_rows[:2]], "a merchant's own rows left oldest-due-first order"


def test_share_batch_gives_a_merchant_alone_in_the_queue_the_whole_batch():
    from app.services.checkout_reconciliation import _share_batch_across_merchants

    rows = [{"id": str(index), "merchant_id": "only"} for index in range(10)]

    assert [row["id"] for row in _share_batch_across_merchants(rows, 4)] == ["0", "1", "2", "3"]
    assert _share_batch_across_merchants([], 4) == []


def test_a_due_row_with_no_checkout_order_is_pushed_back_not_left_at_the_head(fake_client):
    row = fake_client.seed(
        "collections",
        {
            "merchant_id": str(uuid.uuid4()),
            "status": "processing",
            "amount": "500.00",
            "currency": "TZS",
            "method": "STK_PUSH",
            "checkout_order_id": None,
            "created_at": "2026-12-11T16:00:00+00:00",
            "next_check_at": "2026-12-11T16:00:00+00:00",
        },
    )

    asyncio.run(reconcile_pending_checkout_collections(fake_client))

    stored = next(r for r in fake_client.table("collections")._table.rows if r["id"] == row["id"])
    assert stored["next_check_at"] > "2026-12-11T16:00:00+00:00", "an unlinked row stayed due forever"
