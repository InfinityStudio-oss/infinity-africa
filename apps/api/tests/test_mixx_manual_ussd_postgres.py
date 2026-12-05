"""The manual-USSD one-open-order guarantee, against a real Postgres.

The in-memory fake can only show the index for calls made one after
another. What actually stops a customer being handed two payable tokens
for one purchase is Postgres refusing the second of two *simultaneous*
`preparing` inserts, so that is exercised here with real connections:

1. Of many concurrent manual-USSD orders for one payment link, exactly one
   is stored; every other insert fails with SQLSTATE 23505 naming
   checkout_orders_one_open_manual_ussd_per_link - the code and name
   app/services/checkout_orders.py matches on to stop before Selcom.
2. An order that is no longer open (completed, failed, cancelled, expired)
   releases the slot; a new one can then be prepared.
3. Different payment links, link-less API orders, and orders of every
   other route (payment_route NULL) are unaffected.
4. Only 'manual_ussd' is accepted as a route.
5. The migration builds over existing rows, including several open
   non-manual orders on one link.

Runs only when TEST_DATABASE_URL points at a disposable database, and
refuses anything that looks real. **A skip is not a pass.**
"""

import os
import pathlib
import threading
import uuid

import pytest

from tests.sql_statements import replayable_statements

psycopg2 = pytest.importorskip("psycopg2", reason="psycopg2 not installed; database checks skipped")
from psycopg2 import errors as pg_errors

DATABASE_URL = os.environ.get("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="TEST_DATABASE_URL is not set; manual-USSD database guarantees are NOT exercised in this run",
)

MIGRATIONS = pathlib.Path(__file__).resolve().parents[3] / "supabase" / "migrations"
CHECKOUT_ORDERS_MIGRATION = MIGRATIONS / "20260822180000_checkout_orders.sql"
RECOVERY_MIGRATION = MIGRATIONS / "20261205100000_payment_recovery_references.sql"
MANUAL_USSD_MIGRATION = MIGRATIONS / "20261206090000_checkout_orders_manual_ussd_route.sql"
INDEX = "checkout_orders_one_open_manual_ussd_per_link"

ROLES = """
do $$
begin
  if not exists (select 1 from pg_roles where rolname = 'anon') then create role anon; end if;
  if not exists (select 1 from pg_roles where rolname = 'authenticated') then create role authenticated; end if;
  if not exists (select 1 from pg_roles where rolname = 'service_role') then create role service_role; end if;
end
$$;
"""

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


def _prepare_base(conn) -> None:
    with conn.cursor() as cur:
        cur.execute(ROLES)
        cur.execute(SCHEMA)
        cur.execute(replayable_statements(CHECKOUT_ORDERS_MIGRATION.read_text(encoding="utf-8")))
        cur.execute(COLLECTIONS)
        cur.execute(replayable_statements(RECOVERY_MIGRATION.read_text(encoding="utf-8")))


def _apply_manual_ussd_migration(conn) -> None:
    with conn.cursor() as cur:
        cur.execute(replayable_statements(MANUAL_USSD_MIGRATION.read_text(encoding="utf-8")))


@pytest.fixture
def db():
    _guard_against_a_real_database(DATABASE_URL)
    conn = _connect()
    _prepare_base(conn)
    _apply_manual_ussd_migration(conn)
    yield conn
    conn.close()


def _one(conn, sql, params=()):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchone()


def _merchant(conn) -> str:
    return _one(conn, "insert into public.merchants default values returning id")[0]


def _link(conn) -> str:
    return _one(conn, "insert into public.payment_links default values returning id")[0]


def _order(conn, merchant_id, link_id, *, status="preparing", route="manual_ussd"):
    return _one(
        conn,
        """
        insert into public.checkout_orders
          (merchant_id, payment_link_id, order_id, buyer_email, buyer_name, buyer_phone,
           amount, currency, no_of_items, status, payment_route)
        values (%s, %s, %s, 'b@example.tz', 'B', '255715123456', 500, 'TZS', 1, %s, %s)
        returning id
        """,
        (merchant_id, link_id, f"ORD-{uuid.uuid4().hex[:10]}", status, route),
    )[0]


def _count(conn, sql, params=()):
    return _one(conn, sql, params)[0]


# --- 1. concurrency -------------------------------------------------------------------


def test_only_one_of_many_simultaneous_orders_for_a_link_is_stored(db):
    merchant_id, link_id = _merchant(db), _link(db)
    workers = 8
    barrier = threading.Barrier(workers)
    stored, refused, other = [], [], []
    lock = threading.Lock()

    def attempt():
        conn = _connect()
        try:
            barrier.wait()
            try:
                order = _order(conn, merchant_id, link_id)
                with lock:
                    stored.append(order)
            except pg_errors.UniqueViolation as exc:
                with lock:
                    refused.append(exc)
            except Exception as exc:  # noqa: BLE001 - recorded and asserted on below
                with lock:
                    other.append(exc)
        finally:
            conn.close()

    threads = [threading.Thread(target=attempt) for _ in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert other == []
    assert len(stored) == 1
    assert len(refused) == workers - 1
    # What the application matches on to stop before calling Selcom.
    for exc in refused:
        assert exc.pgcode == "23505"
        assert INDEX in str(exc)
    assert _count(db, "select count(*) from public.checkout_orders where payment_link_id = %s", (link_id,)) == 1


def test_the_application_recognises_the_real_error():
    """The matcher in checkout_orders.py, fed what supabase-py would carry:
    PostgREST passes Postgres' code and message through unchanged."""
    from app.services.checkout_orders import _is_open_manual_ussd_clash

    class _PostgrestError(Exception):
        code = "23505"
        message = f'duplicate key value violates unique constraint "{INDEX}"'

    class _OtherUnique(Exception):
        code = "23505"
        message = 'duplicate key value violates unique constraint "checkout_orders_provider_reference_key"'

    assert _is_open_manual_ussd_clash(_PostgrestError())
    assert not _is_open_manual_ussd_clash(_OtherUnique())


# --- 2. open vs closed --------------------------------------------------------------


def test_a_created_order_also_holds_the_slot(db):
    merchant_id, link_id = _merchant(db), _link(db)
    _order(db, merchant_id, link_id, status="created")
    with pytest.raises(pg_errors.UniqueViolation):
        _order(db, merchant_id, link_id)


@pytest.mark.parametrize("closed", ["completed", "failed", "cancelled", "expired"])
def test_a_closed_order_releases_the_slot(db, closed):
    merchant_id, link_id = _merchant(db), _link(db)
    first = _order(db, merchant_id, link_id, status="created")
    with db.cursor() as cur:
        cur.execute("update public.checkout_orders set status = %s where id = %s", (closed, first))

    _order(db, merchant_id, link_id)

    assert _count(db, "select count(*) from public.checkout_orders where payment_link_id = %s", (link_id,)) == 2


def test_an_open_order_cannot_be_reopened_beside_another(db):
    merchant_id, link_id = _merchant(db), _link(db)
    first = _order(db, merchant_id, link_id, status="created")
    with db.cursor() as cur:
        cur.execute("update public.checkout_orders set status = 'failed' where id = %s", (first,))
    _order(db, merchant_id, link_id, status="created")

    with pytest.raises(pg_errors.UniqueViolation), db.cursor() as cur:
        cur.execute("update public.checkout_orders set status = 'created' where id = %s", (first,))


# --- 3. what is untouched -----------------------------------------------------------


def test_different_links_do_not_interfere(db):
    merchant_id = _merchant(db)
    _order(db, merchant_id, _link(db))
    _order(db, merchant_id, _link(db))


def test_link_less_api_orders_are_not_limited(db):
    merchant_id = _merchant(db)
    for _ in range(3):
        _order(db, merchant_id, None)
    assert _count(db, "select count(*) from public.checkout_orders where payment_link_id is null") == 3


def test_orders_of_every_other_route_are_untouched(db):
    merchant_id, link_id = _merchant(db), _link(db)
    _order(db, merchant_id, link_id, route=None)
    _order(db, merchant_id, link_id, route=None)
    # And a manual order can still sit beside them.
    _order(db, merchant_id, link_id)
    assert _count(db, "select count(*) from public.checkout_orders where payment_link_id = %s", (link_id,)) == 3


def test_only_the_known_route_is_accepted(db):
    merchant_id, link_id = _merchant(db), _link(db)
    with pytest.raises(pg_errors.CheckViolation):
        _order(db, merchant_id, link_id, route="push")


# --- 4. the migration over existing data ------------------------------------------


def test_the_migration_builds_over_existing_rows():
    _guard_against_a_real_database(DATABASE_URL)
    conn = _connect()
    try:
        _prepare_base(conn)
        merchant_id, link_id = _merchant(conn), _link(conn)
        # Several open orders on one link, as production can already have:
        # the index must ignore them, because none is a manual-USSD order.
        with conn.cursor() as cur:
            for status in ("created", "created", "preparing", "completed"):
                cur.execute(
                    """
                    insert into public.checkout_orders
                      (merchant_id, payment_link_id, order_id, buyer_email, buyer_name, buyer_phone,
                       amount, currency, no_of_items, status)
                    values (%s, %s, %s, 'b@example.tz', 'B', '255715123456', 1500, 'TZS', 1, %s)
                    """,
                    (merchant_id, link_id, f"ORD-{uuid.uuid4().hex[:10]}", status),
                )

        _apply_manual_ussd_migration(conn)

        assert _count(conn, "select count(*) from public.checkout_orders where payment_route is not null") == 0
        assert _one(
            conn,
            "select indexdef from pg_indexes where indexname = %s",
            (INDEX,),
        )[0].startswith("CREATE UNIQUE INDEX")
    finally:
        conn.close()
