"""Expiring an abandoned mobile money push.

A customer who dismisses the prompt or mistypes their PIN used to leave
the collection `processing` forever — no terminal webhook to the
integrator, and a permanent slice of the shared Selcom budget spent
re-polling it. The oldest on this platform is from 2026-08-16.

The dangerous half is not the expiry, it is being wrong about it.
`resolve_collection()` no-ops on anything that is not `processing`, so a
collection marked failed and later paid would never credit: the debit
leaves the customer's wallet and the merchant is never paid. Most of what
is pinned here is that guard, not the happy path.
"""

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from app.config import get_settings
from app.services.collection_expiry import expire_stale_pushes
from tests.test_checkout_reconciliation import _seed_pending_collection

_REFRESH = "app.services.collection_expiry.refresh_checkout_collection_status"
_PAID = "app.services.collection_expiry._provider_now_reports_paid"


@pytest.fixture(autouse=True)
def _expiry_settings(monkeypatch):
    monkeypatch.setenv("COLLECTION_PUSH_EXPIRY_MINUTES", "30")
    monkeypatch.setenv("COLLECTION_PUSH_EXPIRY_BATCH_SIZE", "25")
    monkeypatch.setenv("COLLECTION_PUSH_EXPIRY_GRACE_HOURS", "24")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _age(fake_client, collection, *, minutes):
    """Backdates a collection so the sweep sees it as abandoned."""
    when = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
    row = _row(fake_client, collection["id"])
    row["created_at"] = when
    return row


def _row(fake_client, collection_id):
    return next(r for r in fake_client.table("collections")._table.rows if r["id"] == str(collection_id))


def _merchant_row(fake_client, merchant_id):
    return next(r for r in fake_client.table("merchants")._table.rows if r["id"] == str(merchant_id))


def _backdate_failure(fake_client, collection, *, minutes):
    """Simulates time passing since we gave up. A collection expired in
    the current sweep is deliberately not re-queried in that same sweep."""
    row = _row(fake_client, collection["id"])
    row["failed_at"] = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
    return row


def _sweep(fake_client):
    return asyncio.run(expire_stale_pushes(fake_client))


# --- the basic behaviour ----------------------------------------------------


def test_an_abandoned_push_is_given_a_terminal_answer(fake_client, monkeypatch):
    collection, _ctx = _seed_pending_collection(fake_client, monkeypatch)
    _age(fake_client, collection, minutes=90)

    # The provider is still saying nothing useful — the whole problem.
    with patch(_REFRESH, return_value={"status": "processing"}):
        summary = _sweep(fake_client)

    assert summary["expired"] == 1
    row = _row(fake_client, collection["id"])
    assert row["status"] == "failed"
    assert row["failure_reason_code"] == "expired"
    assert row["failed_at"]


def test_the_partner_is_told(fake_client, monkeypatch):
    """The point of the whole feature: a terminal event actually reaches
    the integrator, rather than silence forever."""
    collection, ctx = _seed_pending_collection(fake_client, monkeypatch)
    _merchant_row(fake_client, ctx["merchant_id"])["webhook_url"] = "https://partner.example.com/hooks"
    _age(fake_client, collection, minutes=90)

    with patch(_REFRESH, return_value={"status": "processing"}):
        _sweep(fake_client)

    events = fake_client.table("webhook_events")._table.rows
    assert [e["event_name"] for e in events] == ["collection.failed"]
    assert events[0]["payload"]["failure_reason_code"] == "expired"


def test_a_push_inside_the_window_is_left_alone(fake_client, monkeypatch):
    """Someone reading the prompt is not someone who abandoned it."""
    collection, _ctx = _seed_pending_collection(fake_client, monkeypatch)
    _age(fake_client, collection, minutes=5)

    with patch(_REFRESH, return_value={"status": "processing"}):
        summary = _sweep(fake_client)

    assert summary["candidates"] == 0
    assert _row(fake_client, collection["id"])["status"] == "processing"


def test_expiry_can_be_switched_off_entirely(fake_client, monkeypatch):
    monkeypatch.setenv("COLLECTION_PUSH_EXPIRY_MINUTES", "0")
    get_settings.cache_clear()
    collection, _ctx = _seed_pending_collection(fake_client, monkeypatch)
    _age(fake_client, collection, minutes=600)

    with patch(_REFRESH, return_value={"status": "processing"}):
        summary = _sweep(fake_client)

    assert summary == {"candidates": 0, "expired": 0, "resolved_instead": 0, "recovered": 0, "errors": 0}
    assert _row(fake_client, collection["id"])["status"] == "processing"


# --- not being wrong about it -----------------------------------------------


def test_the_provider_gets_the_last_word_before_anything_is_failed(fake_client, monkeypatch):
    """A collection the provider has quietly settled must resolve, never
    expire. Without this check we would fail a payment that succeeded."""
    collection, _ctx = _seed_pending_collection(fake_client, monkeypatch)
    _age(fake_client, collection, minutes=90)

    def _settles_it(client, *, collection_id):
        _row(client, collection_id)["status"] = "successful"
        return {"status": "successful"}

    with patch(_REFRESH, side_effect=_settles_it):
        summary = _sweep(fake_client)

    assert summary["expired"] == 0
    assert summary["resolved_instead"] == 1
    assert _row(fake_client, collection["id"])["status"] == "successful"


def test_a_late_payment_is_recovered_and_credited(fake_client, monkeypatch):
    """The money-safety case. The customer paid after we had given up, so
    the debit left their wallet. resolve_collection() no-ops on a failed
    collection, so it has to be reopened before it can settle."""
    collection, _ctx = _seed_pending_collection(fake_client, monkeypatch)
    _age(fake_client, collection, minutes=90)

    with patch(_REFRESH, return_value={"status": "processing"}):
        _sweep(fake_client)
    assert _row(fake_client, collection["id"])["status"] == "failed"
    _backdate_failure(fake_client, collection, minutes=60)

    settled = []
    status_when_settled = []

    def _settles_it(client, *, collection_id):
        # What the row looked like at the moment settlement was attempted
        # is the whole assertion: resolve_collection() silently no-ops on
        # anything that is not "processing", so a recovery that forgets to
        # reopen the collection first looks successful here and credits
        # nobody.
        status_when_settled.append(_row(client, collection_id)["status"])
        _row(client, collection_id)["status"] = "successful"
        settled.append(collection_id)
        return {"status": "successful"}

    with patch(_PAID, return_value=True), patch(_REFRESH, side_effect=_settles_it):
        summary = _sweep(fake_client)

    assert summary["recovered"] == 1
    assert settled == [uuid.UUID(collection["id"])]
    assert status_when_settled == ["processing"], "settlement ran against a failed row and would have no-opped"
    assert _row(fake_client, collection["id"])["status"] == "successful"


def test_an_expired_push_the_provider_still_calls_pending_stays_failed(fake_client, monkeypatch):
    """The recheck must not flap a collection back to processing on a
    provider answer that has not changed."""
    collection, _ctx = _seed_pending_collection(fake_client, monkeypatch)
    _age(fake_client, collection, minutes=90)

    with patch(_REFRESH, return_value={"status": "processing"}):
        _sweep(fake_client)
    _backdate_failure(fake_client, collection, minutes=60)

    with patch(_PAID, return_value=False) as asked, patch(_REFRESH) as refresh:
        summary = _sweep(fake_client)

    assert asked.called
    refresh.assert_not_called()
    assert summary["recovered"] == 0
    assert _row(fake_client, collection["id"])["status"] == "failed"


def test_an_unpaid_recheck_does_not_block_the_queue_behind_it(fake_client, monkeypatch):
    """The regression this queue was rewritten for.

    The recheck used to order by `failed_at` and take the oldest N with
    no other filter. An unpaid answer wrote nothing, so the same oldest
    row came back at the head of the very next sweep and newer ones were
    never reached. Found in production on 2026-11-18: the 25 rows being
    re-asked had all expired ~24h earlier, 520 were overdue, and a
    payment expired that morning was not in the first 1,000 rows.

    With a batch of 1, two sweeps must ask about two DIFFERENT
    collections. Before the fix the second sweep re-asked the first.
    """
    monkeypatch.setenv("COLLECTION_PUSH_EXPIRY_BATCH_SIZE", "1")

    older, _ = _seed_pending_collection(fake_client, monkeypatch)
    newer, _ = _seed_pending_collection(fake_client, monkeypatch)
    for collection in (older, newer):
        _age(fake_client, collection, minutes=90)
    with patch(_REFRESH, return_value={"status": "processing"}):
        _sweep(fake_client)
        _sweep(fake_client)

    _backdate_failure(fake_client, older, minutes=120)
    _backdate_failure(fake_client, newer, minutes=60)
    for collection in (older, newer):
        _row(fake_client, collection["id"])["next_check_at"] = None

    asked_in_order = []
    with patch(_PAID, side_effect=lambda row: asked_in_order.append(row["id"]) or False):
        _sweep(fake_client)
        first_pass = list(asked_in_order)
        _sweep(fake_client)

    assert first_pass == [str(older["id"])], "the oldest due row goes first"
    assert asked_in_order[1] != asked_in_order[0], (
        "the second sweep re-asked the same collection — the queue is head-of-line blocked again"
    )
    assert asked_in_order[1] == str(newer["id"])

    # The unpaid answer must leave a schedule behind; that write is what
    # moves the row off the head of the queue.
    assert _row(fake_client, older["id"])["next_check_at"] is not None


def test_a_recheck_ladder_runs_out_so_a_row_stops_costing_provider_calls(fake_client, monkeypatch):
    """The other half of draining: asking forever is as bad as never
    advancing, because every question costs a slot out of
    selcom_outbound_max_per_minute (60/min, shared platform-wide).

    Once the ladder is exhausted the next check is parked past the row's
    own grace window, so it ages out instead of being re-asked for 24h.
    """
    collection, _ = _seed_pending_collection(fake_client, monkeypatch)
    _age(fake_client, collection, minutes=90)
    with patch(_REFRESH, return_value={"status": "processing"}):
        _sweep(fake_client)

    # Expired long enough ago that every rung of the ladder is behind it.
    _backdate_failure(fake_client, collection, minutes=20 * 60)
    _row(fake_client, collection["id"])["next_check_at"] = None

    with patch(_PAID, return_value=False) as asked:
        _sweep(fake_client)
    assert asked.called

    scheduled = _row(fake_client, collection["id"])["next_check_at"]
    failed_at = datetime.fromisoformat(_row(fake_client, collection["id"])["failed_at"])
    grace_hours = 24
    assert datetime.fromisoformat(scheduled) > failed_at + timedelta(hours=grace_hours), (
        "an exhausted row must be parked past its grace window, not re-asked"
    )

    with patch(_PAID) as asked_again:
        _sweep(fake_client)
    asked_again.assert_not_called()


def test_nothing_is_rechecked_once_the_grace_window_closes(fake_client, monkeypatch):
    """This is what bounds the polling cost — otherwise expiry would swap
    one unbounded sweep for another."""
    collection, _ctx = _seed_pending_collection(fake_client, monkeypatch)
    _age(fake_client, collection, minutes=90)

    with patch(_REFRESH, return_value={"status": "processing"}):
        _sweep(fake_client)

    row = _row(fake_client, collection["id"])
    row["failed_at"] = (datetime.now(timezone.utc) - timedelta(hours=48)).isoformat()

    with patch(_PAID) as asked:
        summary = _sweep(fake_client)

    asked.assert_not_called()
    assert summary["recovered"] == 0


# --- not taking the provider budget down with it ----------------------------


def test_one_sweep_expires_at_most_a_batch(fake_client, monkeypatch):
    """Every candidate costs a live provider call on a shared, rate-limited
    budget. A six-week backlog must drain over many sweeps, not saturate
    the provider in one."""
    monkeypatch.setenv("COLLECTION_PUSH_EXPIRY_BATCH_SIZE", "3")
    get_settings.cache_clear()

    for _ in range(7):
        collection, _ctx = _seed_pending_collection(fake_client, monkeypatch)
        _age(fake_client, collection, minutes=90)

    with patch(_REFRESH, return_value={"status": "processing"}):
        summary = _sweep(fake_client)

    assert summary["expired"] == 3


def test_one_bad_row_does_not_stop_the_sweep(fake_client, monkeypatch):
    first, _a = _seed_pending_collection(fake_client, monkeypatch)
    second, _b = _seed_pending_collection(fake_client, monkeypatch)
    _age(fake_client, first, minutes=120)
    _age(fake_client, second, minutes=90)

    calls = {"n": 0}

    def _first_one_explodes(client, *, collection_id):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("provider lookup blew up")
        return {"status": "processing"}

    with patch(_REFRESH, side_effect=_first_one_explodes):
        summary = _sweep(fake_client)

    assert summary["errors"] == 1
    assert summary["expired"] == 1
    assert _row(fake_client, second["id"])["status"] == "failed"


# --- when the provider check itself fails -----------------------------------


def test_a_provider_outage_does_not_expire_recent_pushes(fake_client, monkeypatch):
    """Every check failing at once is what an outage looks like. Closing
    payments because we could not ask about them would be the worst
    possible reading of that."""
    collection, _ctx = _seed_pending_collection(fake_client, monkeypatch)
    _age(fake_client, collection, minutes=90)

    with patch(_REFRESH, side_effect=RuntimeError("selcom unreachable")):
        summary = _sweep(fake_client)

    assert summary["expired"] == 0
    assert summary["errors"] == 1
    assert _row(fake_client, collection["id"])["status"] == "processing"


def test_a_push_whose_check_has_failed_for_weeks_is_finally_closed(fake_client, monkeypatch):
    """The real row this came from: a collection whose Selcom-reported
    provider_reference collides with another row's raises on every single
    attempt, so it can never resolve. Found live 2026-08-28 and still
    erroring every tick a month later, its merchant never told anything.
    Unresolvable is what expiry is for."""
    collection, _ctx = _seed_pending_collection(fake_client, monkeypatch)
    _age(fake_client, collection, minutes=60 * 24 * 30)

    duplicate_key = RuntimeError('duplicate key value violates unique constraint "collections_provider_reference_key"')
    with patch(_REFRESH, side_effect=duplicate_key):
        summary = _sweep(fake_client)

    assert summary["expired"] == 1
    assert summary["errors"] == 0, "a permanently stuck row should stop being reported as a fresh error"
    row = _row(fake_client, collection["id"])
    assert row["status"] == "failed"
    assert row["failure_reason_code"] == "expired"


def test_closing_an_unresolvable_push_does_not_rewrite_provider_fields(fake_client, monkeypatch):
    """The collision is on provider_reference, so the expiry write must
    not touch it — otherwise closing the row would hit the very
    constraint that made it unresolvable."""
    collection, _ctx = _seed_pending_collection(fake_client, monkeypatch)
    _age(fake_client, collection, minutes=60 * 24 * 30)
    before = _row(fake_client, collection["id"]).get("provider_reference")

    with patch(_REFRESH, side_effect=RuntimeError("duplicate key value violates unique constraint")):
        _sweep(fake_client)

    assert _row(fake_client, collection["id"]).get("provider_reference") == before


# --- asking Selcom about the right order ------------------------------------
#
# The sweep used to send collections.checkout_order_id - our own row id -
# to Selcom's order-status call. Selcom only knows the "ORD-..." order_id
# we created the order with, so the late-payment recheck could never find
# a payment on any route. These tests run the real _provider_now_reports_paid
# against a fake Selcom client, so the id that would go over the wire is
# what gets asserted.


def _fake_selcom_status(monkeypatch, *, payment_status="COMPLETED"):
    import app.services.collection_expiry as expiry_module
    from app.services.selcom_checkout.parsing import parse_order_status_response

    asked_about = []

    class _FakeStatusClient:
        async def get_order_status(self, *, order_id):
            asked_about.append(order_id)
            return parse_order_status_response(
                {
                    "reference": "S-TEST",
                    "resultcode": "000",
                    "result": "SUCCESS",
                    "message": "OK",
                    "data": [{"order_id": order_id, "payment_status": payment_status}],
                }
            )

    monkeypatch.setattr(expiry_module, "SelcomCheckoutHTTPClient", lambda **kwargs: _FakeStatusClient())
    monkeypatch.setattr(expiry_module, "get_selcom_checkout_credentials", lambda: None)
    return asked_about


def _order_row(fake_client, checkout_order_id):
    return next(r for r in fake_client.table("checkout_orders")._table.rows if r["id"] == str(checkout_order_id))


def _expired_and_due(fake_client, monkeypatch):
    collection, ctx = _seed_pending_collection(fake_client, monkeypatch)
    _age(fake_client, collection, minutes=90)
    with patch(_REFRESH, return_value={"status": "processing"}):
        _sweep(fake_client)
    assert _row(fake_client, collection["id"])["status"] == "failed"
    _backdate_failure(fake_client, collection, minutes=60)
    return collection, ctx


def test_the_recheck_asks_selcom_about_its_order_id_not_our_row_id(fake_client, monkeypatch):
    collection, _ctx = _expired_and_due(fake_client, monkeypatch)
    row = _row(fake_client, collection["id"])
    order = _order_row(fake_client, row["checkout_order_id"])
    asked_about = _fake_selcom_status(monkeypatch, payment_status="PENDING")

    with patch(_REFRESH) as refresh:
        summary = _sweep(fake_client)

    assert asked_about == [order["order_id"]]
    assert asked_about[0] != row["checkout_order_id"]
    refresh.assert_not_called()
    assert summary["recovered"] == 0
    assert _row(fake_client, collection["id"])["status"] == "failed"


def test_a_late_payment_selcom_reports_is_recovered_end_to_end(fake_client, monkeypatch):
    """Nothing patched between the sweep and the Selcom client: the only
    way this recovers is if the real order_id reached get_order_status."""
    collection, _ctx = _expired_and_due(fake_client, monkeypatch)
    order = _order_row(fake_client, _row(fake_client, collection["id"])["checkout_order_id"])
    asked_about = _fake_selcom_status(monkeypatch, payment_status="COMPLETED")

    status_when_settled = []

    def _settles_it(client, *, collection_id):
        status_when_settled.append(_row(client, collection_id)["status"])
        _row(client, collection_id)["status"] = "successful"
        return {"status": "successful"}

    with patch(_REFRESH, side_effect=_settles_it):
        summary = _sweep(fake_client)

    assert asked_about == [order["order_id"]]
    assert summary["recovered"] == 1
    assert status_when_settled == ["processing"]


def test_an_order_already_paid_through_another_collection_is_not_settled_twice(fake_client, monkeypatch):
    """A payment page can reuse an open order for a retry. If the retry was
    paid, Selcom says COMPLETED for the order whichever collection asks -
    so the older, expired one must not be reopened on that answer."""
    collection, _ctx = _expired_and_due(fake_client, monkeypatch)
    row = _row(fake_client, collection["id"])
    fake_client.seed(
        "collections",
        {
            "merchant_id": row["merchant_id"],
            "checkout_order_id": row["checkout_order_id"],
            "status": "successful",
            "amount": row.get("amount"),
            "currency": row.get("currency", "TZS"),
        },
    )
    asked_about = _fake_selcom_status(monkeypatch, payment_status="COMPLETED")

    with patch(_REFRESH) as refresh:
        summary = _sweep(fake_client)

    assert asked_about == [], "no reason to ask Selcom about money already accounted for"
    refresh.assert_not_called()
    assert summary["recovered"] == 0
    assert _row(fake_client, collection["id"])["status"] == "failed"

    # And it leaves the queue for good rather than being re-examined every sweep.
    parked = datetime.fromisoformat(_row(fake_client, collection["id"])["next_check_at"])
    failed = datetime.fromisoformat(_row(fake_client, collection["id"])["failed_at"])
    assert parked > failed + timedelta(hours=24)


def test_an_order_marked_completed_is_not_reopened(fake_client, monkeypatch):
    collection, _ctx = _expired_and_due(fake_client, monkeypatch)
    _order_row(fake_client, _row(fake_client, collection["id"])["checkout_order_id"])["status"] = "completed"
    asked_about = _fake_selcom_status(monkeypatch, payment_status="COMPLETED")

    with patch(_REFRESH) as refresh:
        summary = _sweep(fake_client)

    assert asked_about == []
    refresh.assert_not_called()
    assert summary["recovered"] == 0
    assert _row(fake_client, collection["id"])["status"] == "failed"


def test_a_collection_whose_order_is_missing_is_not_asked_about(fake_client, monkeypatch):
    collection, _ctx = _expired_and_due(fake_client, monkeypatch)
    _row(fake_client, collection["id"])["checkout_order_id"] = str(uuid.uuid4())
    asked_about = _fake_selcom_status(monkeypatch)

    with patch(_REFRESH) as refresh:
        summary = _sweep(fake_client)

    assert asked_about == []
    refresh.assert_not_called()
    assert summary["recovered"] == 0
    assert summary["errors"] == 0
    assert _row(fake_client, collection["id"])["status"] == "failed"
