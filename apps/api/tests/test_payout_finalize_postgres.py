"""finalize_payout on a real Postgres.

The fake mirrors the decision; it cannot show that four writes are one
transaction, that a row lock makes two outcomes for one payout serialise,
or who may execute the function. These do, on independent connections.

What they pin:

1. A settlement posts the ledger, marks the payout and its parent
   transaction, and queues the webhook - together.
2. A refusal at any stage (bad entries, a missing reserve, a failing
   outbox insert) leaves all of it unchanged.
3. Two outcomes racing for one payout: exactly one applies; the other is
   reported back as not applied and posts nothing.
4. A finalized payout is never finalized again.
5. Only service_role may execute it.

Runs only when TEST_PAYOUT_DATABASE_URL points at a disposable database
holding the full migration set. **A skip is not a pass.**
"""

import json
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest

psycopg2 = pytest.importorskip("psycopg2", reason="psycopg2 not installed")

DATABASE_URL = os.environ.get("TEST_PAYOUT_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="TEST_PAYOUT_DATABASE_URL is not set; finalize_payout is NOT exercised in this run",
)


def _guard(url: str) -> None:
    lowered = url.lower()
    for marker in ("supabase.co", "supabase.com", "pooler."):
        if marker in lowered:
            pytest.fail(f"TEST_PAYOUT_DATABASE_URL points at {marker}. Use a disposable local database.")
    name = lowered.rstrip("/").rsplit("/", 1)[-1].split("?")[0]
    if "test" not in name:
        pytest.fail(f"database name {name!r} does not contain 'test'.")


def _connect():
    conn = psycopg2.connect(DATABASE_URL)
    conn.autocommit = True
    return conn


@pytest.fixture(scope="module")
def admin():
    _guard(DATABASE_URL)
    conn = _connect()
    with conn.cursor() as cur:
        cur.execute("select to_regproc('public.finalize_payout')")
        if cur.fetchone()[0] is None:
            conn.close()
            pytest.fail("finalize_payout is missing; apply the full migration set first.")
        # Platform accounts are unique per (purpose, currency, environment).
        for purpose, kind in (("settlement_clearing", "asset"), ("platform_revenue", "revenue")):
            cur.execute(
                "insert into public.ledger_accounts (merchant_id, name, account_type, purpose, currency, environment) "
                "values (null, %s, %s, %s, 'TZS', 'live') on conflict do nothing",
                (purpose, kind, purpose),
            )
    yield conn
    conn.close()


def _one(conn, sql, params=()):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        row = cur.fetchone()
        return row[0] if row else None


@pytest.fixture
def world(admin):
    """A merchant with 10,000 in the payout wallet and one 5,000 + 100 fee
    payout authorised (reserved) and in `processing`."""
    suffix = uuid.uuid4().hex[:8]
    code = "27" + f"{uuid.uuid4().int % 1000000:06d}"
    merchant_id = _one(
        admin,
        "insert into public.merchants (business_name, contact_email, merchant_code, webhook_url) "
        "values (%s, %s, %s, 'https://merchant.example.invalid/hooks') returning id",
        (f"Finalize {suffix}", f"fin-{suffix}@example.test", code),
    )
    beneficiary_id = _one(
        admin,
        "insert into public.payout_beneficiaries "
        "(merchant_id, environment, name, method, destination_code, destination_identifier) "
        "values (%s, 'live', 'Dest', 'MOBILE_MONEY', 'VODACOM', '255700000000') returning id",
        (merchant_id,),
    )
    accounts = {}
    for purpose, balance in (("payout_available", "10000.00"), ("payout_reserved", "0")):
        accounts[purpose] = _one(
            admin,
            "insert into public.ledger_accounts (merchant_id, name, account_type, purpose, currency, environment, balance) "
            "values (%s, %s, 'liability', %s, 'TZS', 'live', %s) returning id",
            (merchant_id, f"{purpose} {suffix}", purpose, balance),
        )
    for purpose in ("settlement_clearing", "platform_revenue"):
        accounts[purpose] = _one(
            admin,
            "select id from public.ledger_accounts where merchant_id is null and purpose = %s "
            "and currency = 'TZS' and environment = 'live'",
            (purpose,),
        )
    payout_id = _one(
        admin,
        "insert into public.payouts (merchant_id, environment, beneficiary_id, amount, fee_amount, total_debit, "
        "currency, status, provider_reference) values (%s, 'live', %s, 5000, 100, 5100, 'TZS', 'queued', %s) "
        "returning id",
        (merchant_id, beneficiary_id, f"PO-{uuid.uuid4().hex[:16]}"),
    )
    outcome = _one(admin, "select public.authorize_payout(%s, null)", (str(payout_id),))
    assert outcome["outcome"] == "authorized", outcome
    assert _status(admin, payout_id) == "processing"
    transaction_id = _one(admin, "select id from public.transactions where payout_id = %s", (payout_id,))
    return {
        "merchant_id": merchant_id,
        "payout_id": payout_id,
        "transaction_id": transaction_id,
        "accounts": accounts,
    }


def _status(conn, payout_id):
    return _one(conn, "select status from public.payouts where id = %s", (payout_id,))


def _balance(conn, account_id):
    return _one(conn, "select balance from public.ledger_accounts where id = %s", (account_id,))


def _events(conn, merchant_id):
    return _one(conn, "select count(*) from public.webhook_events where merchant_id = %s", (merchant_id,))


def _entries_for(conn, transaction_id):
    return _one(conn, "select count(*) from public.ledger_entries where transaction_id = %s", (transaction_id,))


def _settlement_entries(w):
    tx, a = str(w["transaction_id"]), w["accounts"]

    def e(account, direction, amount):
        return {
            "transaction_id": tx,
            "ledger_account_id": str(account),
            "direction": direction,
            "amount": amount,
            "currency": "TZS",
        }

    return [
        e(a["payout_reserved"], "debit", "5100.00"),
        e(a["settlement_clearing"], "credit", "5000.00"),
        e(a["platform_revenue"], "credit", "100.00"),
    ]


def _release_entries(w):
    tx, a = str(w["transaction_id"]), w["accounts"]
    return [
        {"transaction_id": tx, "ledger_account_id": str(a["payout_reserved"]), "direction": "debit",
         "amount": "5100.00", "currency": "TZS"},
        {"transaction_id": tx, "ledger_account_id": str(a["payout_available"]), "direction": "credit",
         "amount": "5100.00", "currency": "TZS"},
    ]


def _finalize(conn, w, *, outcome, entries, expected="processing", event=None):
    event = event or ("payout.success" if outcome == "successful" else "payout.failed")
    return _one(
        conn,
        "select public.finalize_payout(%s, %s, %s, %s::jsonb, %s::jsonb, %s, %s::jsonb)",
        (
            str(w["payout_id"]),
            expected,
            outcome,
            json.dumps({"provider_transid": "RCPT-1"} if outcome == "successful" else {"failure_code": "provider_declined"}),
            json.dumps(entries),
            event,
            json.dumps({"payout_id": str(w["payout_id"])}),
        ),
    )


def _assert_untouched(conn, w):
    assert _status(conn, w["payout_id"]) == "processing"
    assert _balance(conn, w["accounts"]["payout_reserved"]) == Decimal("5100.00")
    assert _balance(conn, w["accounts"]["payout_available"]) == Decimal("4900.00")
    assert _one(conn, "select status from public.transactions where id = %s", (w["transaction_id"],)) == "processing"
    assert _events(conn, w["merchant_id"]) == 0


# --- the happy paths ----------------------------------------------------------


def test_settlement_is_one_commit(admin, world):
    before = _entries_for(admin, world["transaction_id"])
    result = _finalize(admin, world, outcome="successful", entries=_settlement_entries(world))

    assert result["applied"] is True and result["webhook"] == "queued"
    assert _status(admin, world["payout_id"]) == "successful"
    assert _balance(admin, world["accounts"]["payout_reserved"]) == 0
    assert _entries_for(admin, world["transaction_id"]) == before + 3
    assert _one(admin, "select status from public.transactions where id = %s", (world["transaction_id"],)) == "successful"
    payload = _one(admin, "select payload from public.webhook_events where id = %s", (result["webhook_event_id"],))
    assert payload["event"] == "payout.success" and payload["status"] == "successful"
    assert _one(admin, "select provider_transid from public.payouts where id = %s", (world["payout_id"],)) == "RCPT-1"


def test_release_returns_the_reserve_and_queues_payout_failed(admin, world):
    result = _finalize(admin, world, outcome="failed", entries=_release_entries(world))

    assert result["applied"] is True
    assert _status(admin, world["payout_id"]) == "failed"
    assert _balance(admin, world["accounts"]["payout_reserved"]) == 0
    assert _balance(admin, world["accounts"]["payout_available"]) == Decimal("10000.00")
    assert _one(admin, "select event_name from public.webhook_events where merchant_id = %s", (world["merchant_id"],)) == "payout.failed"


def test_no_webhook_url_still_finalizes_and_says_so(admin, world):
    _one(admin, "update public.merchants set webhook_url = null where id = %s returning id", (world["merchant_id"],))
    result = _finalize(admin, world, outcome="successful", entries=_settlement_entries(world))
    assert result["applied"] is True and result["webhook"] == "no_webhook_url"
    assert _events(admin, world["merchant_id"]) == 0


# --- refusals change nothing ---------------------------------------------------


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda es, w: es[:2], id="unbalanced"),
        pytest.param(lambda es, w: [{**es[0], "amount": "5000.00"}, {**es[1], "amount": "4900.00"}, es[2]],
                     id="reserve_debit_short"),
        pytest.param(lambda es, w: [{**e, "transaction_id": str(uuid.uuid4())} for e in es], id="foreign_transaction"),
        pytest.param(lambda es, w: [{**es[0], "ledger_account_id": str(w["accounts"]["payout_available"])}, *es[1:]],
                     id="debits_another_account"),
        pytest.param(lambda es, w: [{**e, "currency": "KES"} for e in es], id="wrong_currency"),
        pytest.param(lambda es, w: [], id="empty"),
    ],
)
def test_bad_entries_change_nothing(admin, world, mutate):
    with pytest.raises(psycopg2.Error):
        _finalize(admin, world, outcome="successful", entries=mutate(_settlement_entries(world), world))
    _assert_untouched(admin, world)


def test_a_failing_outbox_insert_rolls_back_the_money(admin, world):
    """The outbox write is last. Make it fail - an event name the CHECK
    refuses - and the ledger posting before it must vanish too."""
    with pytest.raises(psycopg2.Error):
        _finalize(admin, world, outcome="successful", entries=_settlement_entries(world), event="payout.bogus")
    _assert_untouched(admin, world)


def test_unknown_outcomes_are_refused(admin, world):
    for outcome in ("processing", "ambiguous", "needs_reconciliation", "reversed"):
        with pytest.raises(psycopg2.Error):
            _finalize(admin, world, outcome=outcome, entries=_settlement_entries(world))
    _assert_untouched(admin, world)


# --- duplicates and races ------------------------------------------------------


def test_a_duplicate_outcome_posts_nothing(admin, world):
    assert _finalize(admin, world, outcome="successful", entries=_settlement_entries(world))["applied"] is True
    entries = _entries_for(admin, world["transaction_id"])

    again = _finalize(admin, world, outcome="successful", entries=_settlement_entries(world))
    contradictory = _finalize(admin, world, outcome="failed", entries=_release_entries(world))

    assert again == {"applied": False, "status": "successful"}
    assert contradictory == {"applied": False, "status": "successful"}
    assert _entries_for(admin, world["transaction_id"]) == entries
    assert _events(admin, world["merchant_id"]) == 1


def test_wrong_expected_status_applies_nothing(admin, world):
    result = _finalize(admin, world, outcome="failed", entries=_release_entries(world), expected="needs_reconciliation")
    assert result == {"applied": False, "status": "processing"}
    _assert_untouched(admin, world)


def test_settle_and_release_racing_exactly_one_wins(admin, world):
    barrier = threading.Barrier(2)

    def run(outcome, entries):
        conn = _connect()
        try:
            barrier.wait(timeout=10)
            return _finalize(conn, world, outcome=outcome, entries=entries)
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(run, "successful", _settlement_entries(world)),
            pool.submit(run, "failed", _release_entries(world)),
        ]
        results = [f.result(timeout=30) for f in futures]

    applied = [r for r in results if r["applied"]]
    assert len(applied) == 1, results
    assert _status(admin, world["payout_id"]) == applied[0]["status"]
    assert _balance(admin, world["accounts"]["payout_reserved"]) == 0
    # Money conserved: either 4,900 available (paid) or 10,000 (released).
    assert _balance(admin, world["accounts"]["payout_available"]) in (Decimal("4900.00"), Decimal("10000.00"))
    assert _events(admin, world["merchant_id"]) == 1


# --- who may call it -------------------------------------------------------------


@pytest.mark.parametrize("role", ["anon", "authenticated"])
def test_client_roles_cannot_execute(admin, world, role):
    conn = psycopg2.connect(DATABASE_URL)
    try:
        with conn.cursor() as cur:
            cur.execute(f"set role {role}")
            with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                cur.execute(
                    "select public.finalize_payout(%s, 'processing', 'failed', '{}'::jsonb, %s::jsonb, 'payout.failed', '{}'::jsonb)",
                    (str(world["payout_id"]), json.dumps(_release_entries(world))),
                )
        conn.rollback()
    finally:
        conn.close()
    _assert_untouched(admin, world)


def test_service_role_can_execute(admin, world):
    conn = psycopg2.connect(DATABASE_URL)
    try:
        with conn.cursor() as cur:
            cur.execute("set role service_role")
            cur.execute(
                "select public.finalize_payout(%s, 'processing', 'failed', '{}'::jsonb, %s::jsonb, 'payout.failed', '{}'::jsonb)",
                (str(world["payout_id"]), json.dumps(_release_entries(world))),
            )
            assert cur.fetchone()[0]["applied"] is True
        conn.commit()
    finally:
        conn.close()
