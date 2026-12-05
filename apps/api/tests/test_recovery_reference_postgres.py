"""Payment recovery references, against a real Postgres.

The in-memory fake cannot run triggers, check constraints or two
transactions at once, and those are exactly what this feature leans on:

1. The registry's primary key is the uniqueness guarantee - including
   under concurrent reservation.
2. Its unique-violation reaches the application with the code and
   constraint name app/services/recovery_references.py matches on.
3. A reference must be well-formed to be stored at all.
4. checkout_orders accepts 'preparing' (and still nothing invented), and
   holds each reference once.
5. A reference, once set, cannot be changed - on either table.
6. collections.recovery_reference is always its checkout order's value,
   whatever the application sends; an old order with none yields NULL,
   never an invented value.
7. A collection keeps its reference when its order is deleted.
8. The registry is closed to anon/authenticated and RLS is on.

Runs only when TEST_DATABASE_URL points at a disposable database, and
refuses anything that looks real. **A skip is not a pass**: if this file
skipped, none of the above was exercised.
"""

import os
import pathlib
import threading
import uuid

import pytest

from tests.sql_statements import replayable_statements

psycopg2 = pytest.importorskip("psycopg2", reason="psycopg2 not installed; database checks skipped")
from psycopg2 import errors as pg_errors  # noqa: E402

DATABASE_URL = os.environ.get("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="TEST_DATABASE_URL is not set; recovery-reference database guarantees are NOT exercised in this run",
)

MIGRATIONS = pathlib.Path(__file__).resolve().parents[3] / "supabase" / "migrations"
CHECKOUT_ORDERS_MIGRATION = MIGRATIONS / "20260822180000_checkout_orders.sql"
RECOVERY_MIGRATION = MIGRATIONS / "20261205100000_payment_recovery_references.sql"

ROLES = """
do $$
begin
  if not exists (select 1 from pg_roles where rolname = 'anon') then create role anon; end if;
  if not exists (select 1 from pg_roles where rolname = 'authenticated') then create role authenticated; end if;
  if not exists (select 1 from pg_roles where rolname = 'service_role') then create role service_role; end if;
end
$$;
"""

# Stand-ins for what the two real migrations depend on. Smaller than the
# real tables; every column they do keep has the real type.
SCHEMA = """
drop table if exists public.collections cascade;
drop table if exists public.checkout_orders cascade;
drop table if exists public.payment_recovery_references cascade;
drop table if exists public.payment_links cascade;
drop table if exists public.merchants cascade;

create or replace function public.set_updated_at() returns trigger
language plpgsql as $$ begin new.updated_at := now(); return new; end; $$;

create table public.merchants (id uuid primary key default gen_random_uuid());
create table public.payment_links (id uuid primary key default gen_random_uuid());
"""

# Created after checkout_orders exists, before the recovery migration adds
# its column - the order real migrations ran in.
COLLECTIONS = """
create table public.collections (
  id uuid primary key default gen_random_uuid(),
  merchant_id uuid not null references public.merchants (id) on delete cascade,
  checkout_order_id uuid references public.checkout_orders (id) on delete set null,
  environment text not null default 'live' check (environment in ('sandbox', 'live')),
  status text not null default 'processing',
  created_at timestamptz not null default now()
);
"""


def _guard_against_a_real_database(url: str) -> None:
    lowered = url.lower()
    for marker in ("supabase.co", "supabase.com", "pooler."):
        if marker in lowered:
            pytest.fail(f"TEST_DATABASE_URL points at {marker}. Use a disposable local database.")
    name = lowered.rstrip("/").rsplit("/", 1)[-1].split("?")[0]
    if "test" not in name:
        pytest.fail(
            f"TEST_DATABASE_URL database name {name!r} does not contain 'test'. "
            "This file drops and recreates tables; point it at a disposable database."
        )


def _connect():
    conn = psycopg2.connect(DATABASE_URL)
    conn.autocommit = True
    return conn


@pytest.fixture
def db():
    _guard_against_a_real_database(DATABASE_URL)
    conn = _connect()
    with conn.cursor() as cur:
        cur.execute(ROLES)
        cur.execute(SCHEMA)
        cur.execute(replayable_statements(CHECKOUT_ORDERS_MIGRATION.read_text(encoding="utf-8")))
        cur.execute(COLLECTIONS)
        cur.execute(replayable_statements(RECOVERY_MIGRATION.read_text(encoding="utf-8")))
    yield conn
    conn.close()


def _one(conn, sql, params=()):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchone()


def _merchant(conn) -> str:
    return _one(conn, "insert into public.merchants default values returning id")[0]


def _reserve(conn, ref, merchant_id, environment="live"):
    with conn.cursor() as cur:
        cur.execute(
            "insert into public.payment_recovery_references (recovery_reference, merchant_id, environment) "
            "values (%s, %s, %s)",
            (ref, merchant_id, environment),
        )


def _order(conn, merchant_id, ref, status="preparing"):
    return _one(
        conn,
        """
        insert into public.checkout_orders
          (merchant_id, order_id, buyer_email, buyer_name, buyer_phone, amount, currency,
           no_of_items, status, recovery_reference)
        values (%s, %s, 'b@example.tz', 'Buyer', '255754000000', 5000, 'TZS', 1, %s, %s)
        returning id
        """,
        (merchant_id, f"ORD-{uuid.uuid4().hex[:10]}", status, ref),
    )[0]


def _collection(conn, merchant_id, *, order_id=None, ref=None):
    return _one(
        conn,
        "insert into public.collections (merchant_id, checkout_order_id, recovery_reference) "
        "values (%s, %s, %s) returning id, recovery_reference",
        (merchant_id, order_id, ref),
    )


# 1 & 2 -----------------------------------------------------------------------


def test_a_reference_can_be_reserved_once_and_the_error_is_the_one_the_app_matches(db):
    m = _merchant(db)
    _reserve(db, "ABCDEFGHJK", m)

    with pytest.raises(pg_errors.UniqueViolation) as exc:
        _reserve(db, "ABCDEFGHJK", _merchant(db))

    assert exc.value.pgcode == "23505"
    # app/services/recovery_references.py::_is_reference_collision keys on
    # this exact constraint name.
    assert exc.value.diag.constraint_name == "payment_recovery_references_pkey"
    assert "payment_recovery_references_pkey" in str(exc.value)


def test_concurrent_reservations_of_one_value_admit_exactly_one(db):
    m = _merchant(db)
    workers = 8
    barrier = threading.Barrier(workers)
    outcomes: list[str] = []
    lock = threading.Lock()

    def attempt():
        conn = psycopg2.connect(DATABASE_URL)
        try:
            with conn.cursor() as cur:
                barrier.wait()
                try:
                    cur.execute(
                        "insert into public.payment_recovery_references "
                        "(recovery_reference, merchant_id, environment) values ('QQQQQQQQQQ', %s, 'live')",
                        (m,),
                    )
                    conn.commit()
                    result = "ok"
                except pg_errors.UniqueViolation:
                    conn.rollback()
                    result = "collision"
        finally:
            conn.close()
        with lock:
            outcomes.append(result)

    threads = [threading.Thread(target=attempt) for _ in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(outcomes) == ["collision"] * (workers - 1) + ["ok"]
    assert _one(db, "select count(*) from public.payment_recovery_references")[0] == 1


def test_concurrent_preparations_cannot_share_a_reference(db):
    """Two attempts racing to prepare an order with the same candidate:
    each transaction reserves then writes its order. One commits whole;
    the other leaves nothing behind - no registry row, no order."""
    m = _merchant(db)
    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    lock = threading.Lock()

    def prepare():
        conn = psycopg2.connect(DATABASE_URL)
        try:
            with conn.cursor() as cur:
                barrier.wait()
                try:
                    cur.execute(
                        "insert into public.payment_recovery_references "
                        "(recovery_reference, merchant_id, environment) values ('RRRRRRRRRR', %s, 'live')",
                        (m,),
                    )
                    cur.execute(
                        """
                        insert into public.checkout_orders
                          (merchant_id, order_id, buyer_email, buyer_name, buyer_phone, amount,
                           currency, no_of_items, status, recovery_reference)
                        values (%s, %s, 'b@example.tz', 'B', '255754000000', 5000, 'TZS', 1,
                                'preparing', 'RRRRRRRRRR')
                        """,
                        (m, f"ORD-{uuid.uuid4().hex[:10]}"),
                    )
                    conn.commit()
                    result = "prepared"
                except pg_errors.UniqueViolation:
                    conn.rollback()
                    result = "collision"
        finally:
            conn.close()
        with lock:
            outcomes.append(result)

    threads = [threading.Thread(target=prepare) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(outcomes) == ["collision", "prepared"]
    assert _one(db, "select count(*) from public.checkout_orders where recovery_reference = 'RRRRRRRRRR'")[0] == 1


# 3 ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["ABCDEFGHJ", "ABCDEFGHJKM", "abcdefghjk", "ABCDEFGHJ0", "ABCDEFGHJO", "ABCDEFGHJ-"])
def test_a_malformed_reference_cannot_be_stored(db, bad):
    with pytest.raises(pg_errors.CheckViolation):
        _reserve(db, bad, _merchant(db))


# 4 ---------------------------------------------------------------------------


def test_checkout_orders_accept_preparing_and_still_refuse_unknown_statuses(db):
    m = _merchant(db)
    _reserve(db, "SSSSSSSSSS", m)
    _order(db, m, "SSSSSSSSSS", status="preparing")
    for status in ("created", "completed", "failed", "cancelled", "expired"):
        _order(db, m, None, status=status)

    with pytest.raises(pg_errors.CheckViolation):
        _order(db, m, None, status="pending")


def test_one_reference_belongs_to_one_checkout_order(db):
    m = _merchant(db)
    _reserve(db, "TTTTTTTTTT", m)
    _order(db, m, "TTTTTTTTTT")

    with pytest.raises(pg_errors.UniqueViolation) as exc:
        _order(db, m, "TTTTTTTTTT")
    assert exc.value.diag.constraint_name == "checkout_orders_recovery_reference_key"


def test_an_order_cannot_carry_an_unreserved_reference(db):
    with pytest.raises(pg_errors.ForeignKeyViolation):
        _order(db, _merchant(db), "UUUUUUUUUU")


def test_historical_orders_without_a_reference_remain_valid(db):
    m = _merchant(db)
    _order(db, m, None, status="completed")
    _order(db, m, None, status="completed")
    assert _one(db, "select count(*) from public.checkout_orders where recovery_reference is null")[0] == 2


# 5 ---------------------------------------------------------------------------


def test_an_order_reference_is_immutable(db):
    m = _merchant(db)
    _reserve(db, "VVVVVVVVVV", m)
    _reserve(db, "WWWWWWWWWW", m)
    order_id = _order(db, m, "VVVVVVVVVV")

    with pytest.raises(pg_errors.RaiseException):
        with db.cursor() as cur:
            cur.execute("update public.checkout_orders set recovery_reference = 'WWWWWWWWWW' where id = %s", (order_id,))
    with pytest.raises(pg_errors.RaiseException):
        with db.cursor() as cur:
            cur.execute("update public.checkout_orders set recovery_reference = null where id = %s", (order_id,))

    # The rest of the order's lifecycle is unaffected.
    with db.cursor() as cur:
        cur.execute("update public.checkout_orders set status = 'created' where id = %s", (order_id,))
    assert _one(db, "select recovery_reference, status from public.checkout_orders where id = %s", (order_id,)) == (
        "VVVVVVVVVV",
        "created",
    )


# 6 ---------------------------------------------------------------------------


def test_a_collection_always_carries_its_orders_reference(db):
    m = _merchant(db)
    _reserve(db, "XXXXXXXXXX", m)
    _reserve(db, "YYYYYYYYYY", m)
    order_id = _order(db, m, "XXXXXXXXXX")

    # The application sends nothing, or something else: the order wins.
    assert _collection(db, m, order_id=order_id)[1] == "XXXXXXXXXX"
    assert _collection(db, m, order_id=order_id, ref="YYYYYYYYYY")[1] == "XXXXXXXXXX"


def test_two_collections_on_one_order_share_its_reference(db):
    """A failed push and its retry on the same payment-link order."""
    m = _merchant(db)
    _reserve(db, "ZZZZZZZZZZ", m)
    order_id = _order(db, m, "ZZZZZZZZZZ")
    first = _collection(db, m, order_id=order_id)
    second = _collection(db, m, order_id=order_id)
    assert first[1] == second[1] == "ZZZZZZZZZZ"


def test_a_historical_order_never_gains_an_invented_reference(db):
    m = _merchant(db)
    order_id = _order(db, m, None, status="completed")
    assert _collection(db, m, order_id=order_id)[1] is None


def test_a_collection_reference_is_immutable(db):
    m = _merchant(db)
    _reserve(db, "2222222222", m)
    _reserve(db, "3333333333", m)
    collection_id, _ = _collection(db, m, ref="2222222222")

    with pytest.raises(pg_errors.RaiseException):
        with db.cursor() as cur:
            cur.execute("update public.collections set recovery_reference = '3333333333' where id = %s", (collection_id,))

    # Setting it to null is ignored rather than allowed to erase it.
    with db.cursor() as cur:
        cur.execute("update public.collections set recovery_reference = null where id = %s", (collection_id,))
    assert _one(db, "select recovery_reference from public.collections where id = %s", (collection_id,))[0] == "2222222222"


# 7 ---------------------------------------------------------------------------


def test_a_collection_keeps_its_reference_when_its_order_is_deleted(db):
    m = _merchant(db)
    _reserve(db, "4444444444", m)
    order_id = _order(db, m, "4444444444")
    collection_id, _ = _collection(db, m, order_id=order_id)

    with db.cursor() as cur:
        cur.execute("delete from public.checkout_orders where id = %s", (order_id,))

    assert _one(db, "select checkout_order_id, recovery_reference from public.collections where id = %s", (collection_id,)) == (
        None,
        "4444444444",
    )


def test_a_collection_without_an_order_keeps_its_own_reserved_reference(db):
    m = _merchant(db)
    _reserve(db, "5555555555", m, environment="sandbox")
    assert _collection(db, m, ref="5555555555")[1] == "5555555555"
    with pytest.raises(pg_errors.ForeignKeyViolation):
        _collection(db, m, ref="6666666666")  # never reserved


# 8 ---------------------------------------------------------------------------


def test_the_registry_is_closed_to_anonymous_and_dashboard_roles(db):
    assert _one(
        db, "select relrowsecurity from pg_class where oid = 'public.payment_recovery_references'::regclass"
    )[0] is True
    for role in ("anon", "authenticated"):
        for privilege in ("select", "insert", "update", "delete"):
            assert _one(
                db, "select has_table_privilege(%s, 'public.payment_recovery_references', %s)", (role, privilege)
            )[0] is False, f"{role} has {privilege}"
    assert _one(db, "select has_table_privilege('service_role', 'public.payment_recovery_references', 'insert')")[0]
