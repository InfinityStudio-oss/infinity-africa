"""What a browser session can do to the database, on a real Postgres.

Supabase exposes the database to clients as `anon` (no session) and
`authenticated` (a signed-in user), each restricted by GRANTs and then by
RLS. Hosted Supabase grants both roles ALL on every public table and
EXECUTE on every function by default; migrations 20261206120000 and
20261206120100 take that back to what the apps use.

These pin the end state, as the roles themselves, on independent
connections:

* anon reads and writes nothing in public, and executes nothing.
* authenticated may SELECT platform_admins and merchant_users - the two
  reads the web app makes - and RLS still limits them to the caller's
  own rows. Nothing else, and no writes, TRUNCATE, TRIGGER or REFERENCES.
* A merchant admin cannot change their merchant's status, an API key or
  their team from the browser.
* A table or function created later by a migration is not granted to
  clients automatically.
* Writes as service_role (the API) still work and triggers still fire.

They do not use the in-memory fake: privileges do not exist there.

Runs only when TEST_PAYOUT_DATABASE_URL points at a disposable database
holding the full migration set, emulating Supabase's roles and default
privileges (see the PR notes). **A skip is not a pass.**
"""

import json
import os
import uuid

import pytest

psycopg2 = pytest.importorskip("psycopg2", reason="psycopg2 not installed")

DATABASE_URL = os.environ.get("TEST_PAYOUT_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="TEST_PAYOUT_DATABASE_URL is not set; client privileges are NOT exercised in this run",
)

DENIED = psycopg2.errors.InsufficientPrivilege if psycopg2 else Exception


def _guard(url: str) -> None:
    lowered = url.lower()
    for marker in ("supabase.co", "supabase.com", "pooler."):
        if marker in lowered:
            pytest.fail(f"TEST_PAYOUT_DATABASE_URL points at {marker}. Use a disposable local database.")
    name = lowered.rstrip("/").rsplit("/", 1)[-1].split("?")[0]
    if "test" not in name:
        pytest.fail(f"database name {name!r} does not contain 'test'.")


@pytest.fixture(scope="module")
def admin():
    _guard(DATABASE_URL)
    conn = psycopg2.connect(DATABASE_URL)
    conn.autocommit = True
    yield conn
    conn.close()


def _one(conn, sql, params=()):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        row = cur.fetchone()
        return row[0] if row else None


def _user(admin):
    user_id = uuid.uuid4()
    _one(admin, "insert into auth.users (id) values (%s) returning id", (str(user_id),))
    return user_id


@pytest.fixture
def merchant_admin(admin):
    """A merchant, its active MERCHANT_ADMIN, and an API key."""
    suffix = uuid.uuid4().hex[:8]
    code = "27" + f"{uuid.uuid4().int % 1000000:06d}"
    merchant_id = _one(
        admin,
        "insert into public.merchants (business_name, contact_email, merchant_code) values (%s, %s, %s) returning id",
        (f"Priv {suffix}", f"priv-{suffix}@example.test", code),
    )
    user_id = _user(admin)
    _one(
        admin,
        "insert into public.merchant_users (merchant_id, user_id, role, status) "
        "values (%s, %s, 'MERCHANT_ADMIN', 'active') returning id",
        (merchant_id, str(user_id)),
    )
    return merchant_id, user_id


class _Session:
    """One connection acting as a client role, optionally signed in."""

    def __init__(self, role, user_id=None):
        self.conn = psycopg2.connect(DATABASE_URL)
        self.conn.autocommit = False
        self.cur = self.conn.cursor()
        claims = {"role": role}
        if user_id:
            claims["sub"] = str(user_id)
        self.cur.execute("select set_config('request.jwt.claims', %s, false)", (json.dumps(claims),))
        self.cur.execute(f"set role {role}")

    def denied(self, sql, params=()):
        try:
            self.cur.execute(sql, params)
        except DENIED:
            self.conn.rollback()
            return True
        self.conn.rollback()
        return False

    def close(self):
        self.conn.close()


def _fresh(role, user_id=None):
    """A new session per check: SET ROLE is transactional here, so the
    rollback after a refused statement also undoes it."""
    return _Session(role, user_id)


# --- anon ---------------------------------------------------------------------------


@pytest.mark.parametrize("table", ["merchants", "api_keys", "merchant_users", "platform_admins", "payouts",
                                   "ledger_accounts", "checkout_orders", "webhook_events"])
def test_anon_cannot_read(table):
    s = _fresh("anon")
    try:
        assert s.denied(f"select 1 from public.{table} limit 1")
    finally:
        s.close()


def test_anon_executes_no_public_function(admin):
    rows = _one(
        admin,
        "select count(*) from pg_proc p join pg_namespace n on n.oid = p.pronamespace "
        "where n.nspname = 'public' and has_function_privilege('anon', p.oid, 'EXECUTE') "
        "and not exists (select 1 from pg_depend d where d.classid = 'pg_proc'::regclass "
        "and d.objid = p.oid and d.deptype = 'e')",
    )
    assert rows == 0


# --- authenticated: the two reads still work, scoped by RLS ---------------------------


def test_member_reads_only_their_own_membership(admin, merchant_admin):
    _merchant_id, user_id = merchant_admin
    other = _user(admin)
    other_merchant = _one(
        admin,
        "insert into public.merchants (business_name, contact_email, merchant_code) values ('Other', %s, %s) returning id",
        (f"o-{uuid.uuid4().hex[:8]}@example.test", "27" + f"{uuid.uuid4().int % 1000000:06d}"),
    )
    _one(admin, "insert into public.merchant_users (merchant_id, user_id, role, status) values (%s, %s, 'MERCHANT_STAFF', 'active') returning id",
         (other_merchant, str(other)))

    s = _fresh("authenticated", user_id)
    try:
        s.cur.execute("select user_id from public.merchant_users")
        seen = {str(r[0]) for r in s.cur.fetchall()}
    finally:
        s.close()
    assert str(user_id) in seen
    assert str(other) not in seen


def test_non_admin_sees_no_admin_rows_and_admin_sees_own(admin):
    plain = _user(admin)
    sa = _user(admin)
    _one(admin, "insert into public.platform_admins (user_id, role) values (%s, 'SUPER_ADMIN') returning id", (str(sa),))

    s = _fresh("authenticated", plain)
    try:
        s.cur.execute("select count(*) from public.platform_admins")
        assert s.cur.fetchone()[0] == 0
    finally:
        s.close()

    s = _fresh("authenticated", sa)
    try:
        s.cur.execute("select user_id from public.platform_admins where user_id = %s", (str(sa),))
        assert [str(r[0]) for r in s.cur.fetchall()] == [str(sa)]
    finally:
        s.close()


# --- authenticated: the write paths are gone -----------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "update public.merchants set status = 'active', kyc_status = 'approved' where id = %(m)s",
        "update public.merchants set webhook_url = 'https://attacker.example.invalid' where id = %(m)s",
        "insert into public.api_keys (merchant_id, name, key_prefix, hashed_key) values (%(m)s, 'x', 'x', 'x')",
        "update public.api_keys set revoked_at = null where merchant_id = %(m)s",
        "insert into public.merchant_users (merchant_id, user_id, role, status) values (%(m)s, %(u)s, 'MERCHANT_ADMIN', 'active')",
        "update public.merchant_users set role = 'MERCHANT_ADMIN' where merchant_id = %(m)s",
        "delete from public.merchant_users where merchant_id = %(m)s",
        "update public.ledger_accounts set balance = 1000000 where merchant_id = %(m)s",
        "insert into public.platform_admins (user_id, role) values (%(u)s, 'SUPER_ADMIN')",
        "select hashed_key from public.api_keys where merchant_id = %(m)s",
        "select webhook_secret from public.merchants where id = %(m)s",
    ],
)
def test_merchant_admin_cannot_change_what_the_api_refuses(merchant_admin, sql):
    merchant_id, user_id = merchant_admin
    s = _fresh("authenticated", user_id)
    try:
        assert s.denied(sql, {"m": str(merchant_id), "u": str(user_id)})
    finally:
        s.close()


@pytest.mark.parametrize("statement", [
    "truncate public.{t}",
    "create trigger x before insert on public.{t} for each row execute function public.set_updated_at()",
])
@pytest.mark.parametrize("table", ["merchants", "merchant_users", "platform_admins", "ledger_entries", "payouts"])
def test_no_truncate_or_trigger_for_clients(merchant_admin, statement, table):
    _merchant_id, user_id = merchant_admin
    for role in ("anon", "authenticated"):
        s = _fresh(role, user_id if role == "authenticated" else None)
        try:
            # TRUNCATE is refused on privilege; CREATE TRIGGER on privilege or
            # ownership - either way, refused.
            try:
                s.cur.execute(statement.format(t=table))
                refused = False
            except (psycopg2.errors.InsufficientPrivilege, psycopg2.errors.UndefinedFunction):
                refused = True
            s.conn.rollback()
            assert refused, (role, statement, table)
        finally:
            s.close()


def test_client_table_privileges_are_exactly_two_selects(admin):
    with admin.cursor() as cur:
        cur.execute(
            "select c.relname, g.grantee::regrole::text, g.privilege_type "
            "from pg_class c join pg_namespace n on n.oid = c.relnamespace and n.nspname = 'public' "
            "cross join lateral aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) g "
            "where c.relkind in ('r','p','v','m','S') and (g.grantee = 0 "
            "or g.grantee::regrole::text in ('anon','authenticated')) order by 1, 2, 3"
        )
        rows = cur.fetchall()
    assert rows == [
        ("merchant_users", "authenticated", "SELECT"),
        ("platform_admins", "authenticated", "SELECT"),
    ]


def test_only_identity_helpers_are_executable_by_authenticated(admin):
    with admin.cursor() as cur:
        cur.execute(
            "select p.proname from pg_proc p join pg_namespace n on n.oid = p.pronamespace "
            "where n.nspname = 'public' and has_function_privilege('authenticated', p.oid, 'EXECUTE') "
            "and not exists (select 1 from pg_depend d where d.classid = 'pg_proc'::regclass "
            "and d.objid = p.oid and d.deptype = 'e') order by 1"
        )
        names = [r[0] for r in cur.fetchall()]
    assert names == ["current_user_has_merchant_access", "current_user_is_super_admin", "current_user_merchant_role"]


def test_financial_rpcs_refused_to_authenticated(merchant_admin):
    _merchant_id, user_id = merchant_admin
    for sql in (
        "select public.post_ledger_entries('[]'::jsonb)",
        "select public.authorize_payout(gen_random_uuid(), null)",
    ):
        s = _fresh("authenticated", user_id)
        try:
            assert s.denied(sql), sql
        finally:
            s.close()


# --- future objects ----------------------------------------------------------------


def test_a_future_table_is_not_granted_to_clients(admin):
    """Supabase's default ALL on new tables to anon/authenticated is gone."""
    name = f"zz_future_{uuid.uuid4().hex[:8]}"
    with admin.cursor() as cur:
        cur.execute(f"create table public.{name} (id int)")
        try:
            for role in ("anon", "authenticated"):
                cur.execute(
                    "select has_table_privilege(%s, %s, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER,REFERENCES')",
                    (role, f"public.{name}"),
                )
                assert cur.fetchone()[0] is False, role
            cur.execute("select has_table_privilege('service_role', %s, 'SELECT,INSERT')", (f"public.{name}",))
            assert cur.fetchone()[0] is True
        finally:
            cur.execute(f"drop table public.{name}")


def test_a_future_function_is_still_public_until_its_migration_revokes(admin):
    """Pins the known limit, so nobody relies on default privileges for
    functions: Postgres's global PUBLIC EXECUTE default survives a
    per-schema revoke. A function's own migration must revoke it, and
    test_anon_executes_no_public_function catches one that does not."""
    name = f"zz_future_{uuid.uuid4().hex[:8]}_fn"
    with admin.cursor() as cur:
        cur.execute(f"create function public.{name}() returns int language sql as 'select 1'")
        try:
            cur.execute("select has_function_privilege('anon', %s, 'EXECUTE')", (f"public.{name}()",))
            assert cur.fetchone()[0] is True
            cur.execute(f"revoke execute on function public.{name}() from public, anon, authenticated")
            for role in ("anon", "authenticated"):
                cur.execute("select has_function_privilege(%s, %s, 'EXECUTE')", (role, f"public.{name}()"))
                assert cur.fetchone()[0] is False, role
            cur.execute("select has_function_privilege('service_role', %s, 'EXECUTE')", (f"public.{name}()",))
            assert cur.fetchone()[0] is True
        finally:
            cur.execute(f"drop function public.{name}()")


# --- the API's own role is unaffected -----------------------------------------------


def test_service_role_writes_and_triggers_still_fire(admin, merchant_admin):
    merchant_id, _user_id = merchant_admin
    conn = psycopg2.connect(DATABASE_URL)
    try:
        with conn.cursor() as cur:
            cur.execute("set role service_role")
            cur.execute("select updated_at from public.merchants where id = %s", (str(merchant_id),))
            before = cur.fetchone()[0]
            cur.execute("select pg_sleep(0.01)")
            # merchants_set_updated_at and merchants_lowercase_contact_email
            cur.execute(
                "update public.merchants set contact_email = %s where id = %s returning updated_at, contact_email",
                (f"UPPER-{uuid.uuid4().hex[:6]}@Example.TEST", str(merchant_id)),
            )
            after, email = cur.fetchone()
            assert after > before
            assert email == email.lower()
            # ledger_entries_immutable (forbid_mutation) still refuses.
            cur.execute("select id from public.ledger_entries limit 1")
            row = cur.fetchone()
            if row:
                with pytest.raises(psycopg2.Error):
                    cur.execute("update public.ledger_entries set amount = amount where id = %s", (row[0],))
        conn.rollback()
    finally:
        conn.close()
