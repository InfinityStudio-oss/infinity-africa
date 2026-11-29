"""No RLS policy may hand checkout tables to the anonymous key.

Three policies in 20260814100003_rls_policies.sql let the public anon key
read every payable invoice and every active payment link on the platform,
with the customer's name, email and phone, across all merchants. Measured
against the live project on 2026-11-29: of 52 tables reachable through
PostgREST, exactly these three returned rows to anon - payment_links (77),
invoice_items (8), invoices (6).

They were written for a checkout page reading its own link, but the
predicate is a status and the caller chooses the filter, so dropping the
filter returns everything with that status. It also handed out
public_slug, which is the 128-bit capability URL the link relies on.

Nothing used them: the checkout endpoints run on the service role and
filter by slug server-side, and the browser's supabase-js client only
reads merchant_users and platform_admins. 20261129070000 drops all three.

This test is static on purpose. The Postgres-backed suites need a live
cluster and skip without one; a policy that re-exposes customer contact
details should fail the ordinary test run, on every machine.
"""

import pathlib
import re

MIGRATIONS = pathlib.Path(__file__).resolve().parents[3] / "supabase" / "migrations"

# Tables whose rows carry customer contact details and are reachable
# through PostgREST, so a permissive policy on them is a public leak.
CHECKOUT_TABLES = {"payment_links", "invoices", "invoice_items"}

_CREATE = re.compile(
    r'create\s+policy\s+"(?P<name>[^"]+)"\s+on\s+(?:public\.)?(?P<table>\w+)',
    re.IGNORECASE,
)
_DROP = re.compile(
    r'drop\s+policy\s+(?:if\s+exists\s+)?"(?P<name>[^"]+)"\s+on\s+(?:public\.)?(?P<table>\w+)',
    re.IGNORECASE,
)


def _policy_state() -> dict[tuple[str, str], str]:
    """(table, policy) -> the migration that last created or dropped it.

    Migrations are replayed in filename order, which is the order the
    database applies them, so the last statement wins.
    """
    state: dict[tuple[str, str], str] = {}
    for path in sorted(MIGRATIONS.glob("*.sql")):
        sql = path.read_text(encoding="utf-8")
        events: list[tuple[int, str, tuple[str, str]]] = []
        for m in _CREATE.finditer(sql):
            events.append((m.start(), "create", (m.group("table").lower(), m.group("name"))))
        for m in _DROP.finditer(sql):
            events.append((m.start(), "drop", (m.group("table").lower(), m.group("name"))))
        for _, kind, key in sorted(events):
            if kind == "create":
                state[key] = path.name
            else:
                state.pop(key, None)
    return state


def test_the_anonymous_checkout_read_policies_are_gone():
    """The three named policies must not survive the migration history."""
    state = _policy_state()
    offenders = sorted(
        f"{table}.{name} (still created by {mig})"
        for (table, name), mig in state.items()
        if table in CHECKOUT_TABLES and name.lower().startswith("anyone can view")
    )
    assert offenders == []


def test_no_new_anyone_can_view_policy_on_a_checkout_table():
    """The whole class, not just the three names.

    A policy on these tables whose name offers access to "anyone",
    "public" or "everyone" is the shape of the bug. Scoping belongs on
    the server, which already resolves the link by slug under the
    service role.
    """
    state = _policy_state()
    suspicious = sorted(
        f"{table}.{name} (created by {mig})"
        for (table, name), mig in state.items()
        if table in CHECKOUT_TABLES
        and re.search(r"\b(anyone|public|everyone|anon)\b", name, re.IGNORECASE)
    )
    assert suspicious == []


def test_the_drop_migration_is_present_and_covers_all_three():
    """A guard on the fix itself, so deleting it fails loudly."""
    fix = MIGRATIONS / "20261129070000_drop_anonymous_checkout_read_policies.sql"
    assert fix.is_file()
    sql = fix.read_text(encoding="utf-8").lower()
    for table in CHECKOUT_TABLES:
        assert f"on public.{table}" in sql
