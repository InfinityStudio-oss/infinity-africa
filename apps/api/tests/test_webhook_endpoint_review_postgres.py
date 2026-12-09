"""admin_list_webhook_endpoints and the webhook_url_updated_at trigger,
against a real Postgres.

The in-memory fake (tests/fakes.py::_admin_list_webhook_endpoints)
mirrors what the function is meant to return, so the API tests prove the
API layer. Only this file proves the SQL itself: the join that makes "no
row" mean unreviewed, literal wildcards in search, paging and totals, the
trigger that fires only when the URL changes, and that anon/authenticated
cannot execute the function or read the review table.

Runs only when TEST_DATABASE_URL points at a disposable database whose
name contains "test", and refuses Supabase hosts. **A skip is not a
pass**: if this file skipped, the SQL was not exercised.
"""

import os
import pathlib
import uuid
from urllib.parse import urlparse

import pytest

psycopg2 = pytest.importorskip("psycopg2", reason="psycopg2 not installed; SQL checks skipped")

DATABASE_URL = os.environ.get("TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="TEST_DATABASE_URL is not set; admin_list_webhook_endpoints SQL is NOT exercised in this run",
)

MIGRATION = (
    pathlib.Path(__file__).resolve().parents[3]
    / "supabase"
    / "migrations"
    / "20261209100000_merchant_webhook_endpoint_review.sql"
)

# Just enough of the real schema for the migration to apply.
SCHEMA = """
drop function if exists public.admin_list_webhook_endpoints(text, text, boolean, integer, integer);
drop table if exists public.merchant_webhook_reviews cascade;
drop table if exists public.webhook_events cascade;
drop table if exists public.merchants cascade;
create schema if not exists auth;
create table if not exists auth.users (id uuid primary key);

do $$
begin
  if not exists (select 1 from pg_roles where rolname = 'anon') then create role anon; end if;
  if not exists (select 1 from pg_roles where rolname = 'authenticated') then create role authenticated; end if;
  if not exists (select 1 from pg_roles where rolname = 'service_role') then create role service_role; end if;
end $$;

create or replace function public.set_updated_at() returns trigger language plpgsql as $$
begin new.updated_at := now(); return new; end; $$;

create table public.merchants (
  id uuid primary key default gen_random_uuid(),
  business_name text not null,
  merchant_code varchar(8),
  status text not null default 'active',
  kyc_status text not null default 'verified',
  webhook_url text,
  webhook_secret_encrypted text,
  updated_at timestamptz not null default now()
);

create table public.webhook_events (
  id uuid primary key default gen_random_uuid(),
  merchant_id uuid not null references public.merchants (id),
  payload jsonb not null default '{}'::jsonb,
  target_url text not null default '',
  status text not null default 'pending',
  response_status_code int,
  created_at timestamptz not null default now()
);
"""


def _guard(url: str) -> None:
    for marker in ("supabase.co", "supabase.com", "pooler."):
        if marker in url:
            pytest.fail(f"TEST_DATABASE_URL points at {marker}. Use a disposable local database.")
    if "test" not in (urlparse(url).path or "").lstrip("/"):
        pytest.fail("TEST_DATABASE_URL database name must contain 'test'.")


@pytest.fixture
def db():
    _guard(DATABASE_URL)
    conn = psycopg2.connect(DATABASE_URL)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(SCHEMA)
        cur.execute(MIGRATION.read_text(encoding="utf-8"))
    yield conn
    conn.close()


def _merchant(cur, name, url=None, code=None, secret=None):
    cur.execute(
        "insert into public.merchants (business_name, webhook_url, merchant_code, webhook_secret_encrypted)"
        " values (%s, %s, %s, %s) returning id",
        (name, url, code, secret),
    )
    return cur.fetchone()[0]


def _list(cur, **kwargs):
    params = {"p_search": None, "p_review_state": None, "p_configured": None, "p_limit": 20, "p_offset": 0}
    params.update(kwargs)
    cur.execute(
        "select business_name, review_state, total_count, has_signing_secret, last_delivery_status"
        " from public.admin_list_webhook_endpoints(%(p_search)s, %(p_review_state)s, %(p_configured)s,"
        " %(p_limit)s, %(p_offset)s)",
        params,
    )
    return cur.fetchall()


def test_filters_search_and_paging(db):
    with db.cursor() as cur:
        a = _merchant(cur, "Alpha", "https://a.example/h", "27000001", secret="enc")
        _merchant(cur, "Bravo", None, "27000002")
        c = _merchant(cur, "Charlie 100%", "https://c.example/h", "27000003")
        reviewer = uuid.uuid4()
        cur.execute("insert into auth.users (id) values (%s)", (str(reviewer),))
        cur.execute(
            "insert into public.merchant_webhook_reviews (merchant_id, review_state, reviewed_by)"
            " values (%s, 'escalated', %s)",
            (a, str(reviewer)),
        )
        cur.execute(
            "insert into public.webhook_events (merchant_id, status, response_status_code, created_at)"
            " values (%s, 'delivered', 200, now() - interval '1 hour'), (%s, 'failed', 500, now())",
            (c, c),
        )

        assert [r[0] for r in _list(cur)] == ["Alpha", "Bravo", "Charlie 100%"]
        assert [r[0] for r in _list(cur, p_configured=True)] == ["Alpha", "Charlie 100%"]
        assert [r[0] for r in _list(cur, p_configured=False)] == ["Bravo"]
        assert [r[0] for r in _list(cur, p_review_state="escalated")] == ["Alpha"]
        assert [r[0] for r in _list(cur, p_review_state="unreviewed")] == ["Bravo", "Charlie 100%"]
        assert [r[0] for r in _list(cur, p_search="brav")] == ["Bravo"]
        assert [r[0] for r in _list(cur, p_search="27000003")] == ["Charlie 100%"]
        assert [r[0] for r in _list(cur, p_search=str(a))] == ["Alpha"]
        # % is a literal character, not "match everything".
        assert [r[0] for r in _list(cur, p_search="100%")] == ["Charlie 100%"]
        assert [r[0] for r in _list(cur, p_search="%")] == ["Charlie 100%"]
        assert _list(cur, p_search="_") == []

        page = _list(cur, p_limit=2, p_offset=2)
        assert [(r[0], r[2]) for r in page] == [("Charlie 100%", 3)]
        assert len(_list(cur, p_limit=1000)) == 3  # clamped, not an error

        by_name = {r[0]: r for r in _list(cur)}
        assert by_name["Alpha"][3] is True and by_name["Bravo"][3] is False
        assert by_name["Charlie 100%"][4] == "failed"  # newest delivery only


def test_webhook_url_updated_at_moves_only_when_the_url_changes(db):
    with db.cursor() as cur:
        m = _merchant(cur, "Delta", "https://d.example/one")
        cur.execute("select webhook_url_updated_at from public.merchants where id = %s", (m,))
        assert cur.fetchone()[0] is None

        cur.execute("update public.merchants set business_name = 'Delta Ltd' where id = %s", (m,))
        cur.execute("select webhook_url_updated_at from public.merchants where id = %s", (m,))
        assert cur.fetchone()[0] is None

        cur.execute("update public.merchants set webhook_url = 'https://d.example/two' where id = %s", (m,))
        cur.execute("select webhook_url_updated_at from public.merchants where id = %s", (m,))
        assert cur.fetchone()[0] is not None


def test_only_service_role_can_execute_and_review_table_is_closed(db):
    with db.cursor() as cur:
        for role in ("anon", "authenticated"):
            cur.execute(
                "select has_function_privilege(%s,"
                " 'public.admin_list_webhook_endpoints(text, text, boolean, integer, integer)', 'execute')",
                (role,),
            )
            assert cur.fetchone()[0] is False, role
            cur.execute("select has_table_privilege(%s, 'public.merchant_webhook_reviews', 'select')", (role,))
            assert cur.fetchone()[0] is False, role
        cur.execute(
            "select has_function_privilege('service_role',"
            " 'public.admin_list_webhook_endpoints(text, text, boolean, integer, integer)', 'execute')"
        )
        assert cur.fetchone()[0] is True
        cur.execute("select relrowsecurity from pg_class where oid = 'public.merchant_webhook_reviews'::regclass")
        assert cur.fetchone()[0] is True


def test_review_state_is_constrained(db):
    with db.cursor() as cur:
        m = _merchant(cur, "Echo")
        with pytest.raises(psycopg2.errors.CheckViolation):
            cur.execute(
                "insert into public.merchant_webhook_reviews (merchant_id, review_state) values (%s, 'fraud')", (m,)
            )
