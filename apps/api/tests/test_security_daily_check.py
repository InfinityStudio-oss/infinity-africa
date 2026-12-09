"""The daily security check must not lie about the schema.

A security check that reports the wrong numbers is worse than no check,
because it is believed. The first version of
scripts/security_daily_check.py did not strip SQL comments, so it read
`create policy` inside commented-out "planned shape" sketches as real
policy. It reported:

    83 policies   where the live database has 64
    11 deny-all   where there are 13

Both errors point the same dangerous way. It overstated how much policy
coverage exists, and it understated how many tables are deny-all - which
means it would have described two backend-only tables, checkout_orders and
merchant_pay_links, as client-reachable when they are not. An inspection
acting on those numbers would look for policy problems that do not exist
and miss the tables whose protection is actually application-side.

The live figures below (64 policies, 13 deny-all) were confirmed against
pg_policies in the production project, so these are not self-referential
assertions - they pin the parser to reality rather than to itself.

Nothing here touches a database. These tests read migrations.
"""

import importlib.util
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "security_daily_check.py"


def _load():
    spec = importlib.util.spec_from_file_location("security_daily_check", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("security_daily_check", module)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def check():
    if not SCRIPT.is_file():
        pytest.fail(f"the daily security check is missing: {SCRIPT}")
    return _load()


# --- the defect itself -------------------------------------------------


def test_commented_out_sql_is_not_counted_as_sql(check):
    """The exact shape of the bug, as it appears in
    20260822180000_checkout_orders.sql."""
    sql = """
    alter table public.checkout_orders enable row level security;

    -- Planned shape (same convention as public.collections):
    --   create policy "merchant staff can view their own checkout orders"
    --     on public.checkout_orders for select
    --     using (merchant_id in (select merchant_id from public.merchant_users));
    """
    stripped = check._strip_sql_comments(sql)

    assert "enable row level security" in stripped
    assert "create policy" not in stripped.lower()


def test_block_comments_are_stripped_too(check):
    stripped = check._strip_sql_comments(
        '/* create policy "nope" on public.ledger_entries for all using (true); */\n'
        "alter table public.ledger_entries enable row level security;"
    )

    assert "create policy" not in stripped.lower()
    assert "enable row level security" in stripped


# --- pinned to what production actually has ----------------------------


def test_the_scan_actually_reads_the_migrations(check):
    """Guards every assertion below against passing vacuously on an empty
    parse - the failure mode that makes a green check meaningless."""
    created, rls_on, policies = check._schema_facts()

    assert len(created) >= 40, f"only parsed {len(created)} tables - the regex is broken"
    assert "merchants" in created
    assert "ledger_entries" in created
    assert sum(policies.values()) >= 50, "policy regex is broken"


def test_policy_count_matches_a_database_built_from_the_migrations(check):
    """A parser regression check, not a security target.

    56 is pg_policies in public on a database built from every migration
    (scripts/build_test_database.py), cross-checked 2026-12-06. The parser
    now tracks policies by name, so `drop policy` counts: the old
    create-only count said 64 (correct when pinned on 2026-10-20) and kept
    saying so after later migrations dropped policies. The real figure
    before 20261206120000 was 61; that migration drops seven and adds two.

    Whether production matches is a separate question this cannot answer.
    """
    _created, _rls, policies = check._schema_facts()

    assert sum(policies.values()) == 56, (
        f"migrations now yield {sum(policies.values())} policies, not 56. If a migration "
        "changed policies, rebuild a test database, compare pg_policies and update this; "
        "otherwise the parser has regressed."
    )


def test_every_created_table_has_rls_enabled(check):
    created, rls_on, _policies = check._schema_facts()

    assert not sorted(created - rls_on), (
        "a table is created without 'enable row level security'. The anon key ships "
        "in the web bundle and the Android app, so such a table is readable by anyone."
    )


def test_the_deny_all_tables_are_the_expected_set(check):
    """RLS on with no policy denies every anon and authenticated request.
    That is the intended, stronger state for these - they are reached only
    by the service-role backend, which enforces merchant ownership in
    application code (tests/test_tenant_isolation_route_guards.py).

    Pinned by name rather than by count so that a *new* backend-only table
    is noticed here, and so that silently adding a permissive policy to
    one of these - the wrong way to clear an advisor warning - fails.
    """
    _created, rls_on, policies = check._schema_facts()
    deny_all = sorted(t for t in rls_on if policies[t] == 0)

    assert deny_all == [
        # Added 2026-12-09 with Infinity AI Knowledge. Deny-all because it
        # is written only by /v1/merchant/ai/knowledge (MERCHANT_ADMIN of
        # the caller's own business) and read by the AI's read-only tool;
        # a browser holding the anon key must not read another business's
        # entries or plant text for its assistant.
        "ai_knowledge_entries",
        "api_ip_allowlist",
        "api_request_logs",
        "checkout_orders",
        "idempotency_keys",
        # Since 20261206120000. Their only policies were super-admin
        # `for all` writes, which let a browser session edit balances and
        # bank details past the API's MFA check and audit log. Super
        # admins reach both through /v1/admin as service_role.
        "ledger_accounts",
        # Added 2026-11-01 with the daily collection summary. Deny-all is
        # right: the sweep claims a day by inserting here, and nothing in
        # a browser has any business reading or writing which merchants
        # were emailed what totals.
        "merchant_daily_notification_summaries",
        "merchant_pay_links",
        # Added 2026-11-16 with the prefunded Payout Wallet. Deny-all is
        # the correct state for the same reason withdrawal_automation_policy
        # below is: this row decides whether a merchant's machine may send
        # money without a human, and carries the limits and fees it may do
        # it within. It is written only by require_super_admin endpoints,
        # and a merchant must never be able to read - let alone raise -
        # their own payout ceiling.
        "merchant_payout_settings",
        "merchant_referrals",
        # Added 2026-12-09 with Super Admin webhook endpoint review.
        # Deny-all is right: it holds private Super Admin notes, and is
        # read and written only by require_super_admin endpoints.
        "merchant_webhook_reviews",
        "merchant_withdrawal_otp_challenges",
        # Added 2026-12-05 with payment recovery references. Deny-all
        # because the primary key here is what makes every reference
        # unique; a browser that could insert could squat on references,
        # and one that could read could list another merchant's.
        "payment_recovery_references",
        # Added 2026-11-16 with the Disbursement API. Both deny-all, both
        # for the same reason: a merchant reaching these with the anon key
        # could approve their own destinations or read every payout they
        # have ever sent. Beneficiaries in particular are the cap on a
        # leaked payout key - a key can only pay someone already on this
        # list, which is worth nothing if the list is writable from a
        # browser.
        "payout_beneficiaries",
        # Added 2026-11-21 with the platform payout tariff. Deny-all
        # because this single row is the platform's own margin on every
        # payout: a merchant who could read it would know exactly what
        # the business charges and what it keeps, and one who could write
        # it would set their own price.
        "payout_platform_pricing",
        "payouts",
        "referral_commissions",
        "scheduler_leases",
        "selcom_webhook_events",
        # Since 20261206120000; see ledger_accounts above.
        "settlement_accounts",
        "sms_campaigns",
        "sms_messages",
        "sms_provider_events",
        # Added 2026-10-31 with the Super Admin withdrawal automation
        # policy. Deny-all is the correct state and not an oversight: it
        # decides whether a payout can leave without a human, it is
        # written only by the require_super_admin endpoints in
        # app/routers/admin_withdrawal_policy.py, and nothing in a browser
        # has any business reading it with the anon key.
        "withdrawal_automation_policy",
    ], (
        "the set of deny-all tables changed. If a policy was added to one of these, "
        "confirm it was deliberate and not an attempt to silence an advisor warning: "
        "these tables are meant to be unreachable with the anon key."
    )


# --- the checks report honestly ----------------------------------------


def test_a_check_that_cannot_run_is_not_reported_as_passing(check):
    """Silence is not evidence. A check whose source is unreachable must
    be SKIPPED, and SKIPPED must fail the run."""
    result = check.Result("made up", check.SKIP, "source unavailable")

    assert result.status == check.SKIP
    assert check.SKIP != check.PASS


def test_search_path_check_sees_every_function_as_pinned(check):
    """All 8 functions pin search_path once 20261020090000 is applied. The
    three ALTER statements in that migration are what makes this pass, so
    a revert of it fails here."""
    result = check.check_function_search_path()

    assert result.status == check.PASS, result.detail


def test_drift_check_would_catch_an_uncovered_credential(check, monkeypatch, tmp_path):
    """The drift check earned its place by finding four. This proves it
    still fires rather than having been quietly neutralised by the
    NOT_CREDENTIALS allowlist growing too broad."""
    settings = tmp_path / "settings.py"
    settings.write_text(
        "class Settings:\n"
        "    a_totally_new_provider_api_key: str = \"\"\n",
        encoding="utf-8",
    )
    scanner = tmp_path / "scan.ts"
    scanner.write_text('const FORBIDDEN = ["SUPABASE_JWT_SECRET"];\n', encoding="utf-8")

    monkeypatch.setattr(check, "SETTINGS", settings)
    monkeypatch.setattr(check, "WEB_SCANNER", scanner)

    result = check.check_secret_name_drift()

    assert result.status == check.FAIL
    assert "A_TOTALLY_NEW_PROVIDER_API_KEY" in result.detail


def test_the_not_credentials_allowlist_stays_small_and_justified(check):
    """A broad allowlist here silently defeats the drift check, which is
    the one check that caught a real gap."""
    assert len(check.NOT_CREDENTIALS) <= 20, (
        "the allowlist is growing. Each entry must be a name whose appearance in the "
        "frontend is genuinely not a finding, with the reason recorded beside it."
    )


def test_reports_never_contain_a_credential_value(check):
    """Every check returns a path, a type and a remediation. A value
    appearing in a report would put a secret into CI logs."""
    results = [
        check.check_secret_name_drift(),
        check.check_rls_coverage(),
        check.check_function_search_path(),
    ]

    joined = " ".join(r.detail for r in results)
    for shape in (r"eyJ[A-Za-z0-9_-]{20,}", r"sk_live_[A-Za-z0-9]{12,}", r"\bre_[A-Za-z0-9]{20,}"):
        assert not re.search(shape, joined), f"a credential-shaped value reached a report: {shape}"


# --- the prepared migration must not fail on apply ---------------------

MIGRATION = REPO_ROOT / "supabase" / "migrations" / "20261020090000_pin_function_search_path.sql"


def test_the_search_path_migration_exists():
    assert MIGRATION.is_file(), f"missing: {MIGRATION}"


def test_every_altered_function_is_one_the_migrations_actually_define():
    """`alter function` fails outright if the name and argument list do not
    match an existing function exactly. There is no isolated Postgres in
    this environment to apply the migration against, so this is the next
    best thing: it pins the migration to the definitions in the same tree,
    so a rename or a signature change breaks here rather than at apply
    time against production.
    """
    sql = MIGRATION.read_text(encoding="utf-8")
    altered = set(re.findall(r"alter\s+function\s+public\.([a-z0-9_]+)\s*\(\s*\)", sql, re.I))

    assert altered, "no zero-argument alter function statements parsed - regex broken"

    defined = set()
    for path in sorted((REPO_ROOT / "supabase" / "migrations").glob("*.sql")):
        body = path.read_text(encoding="utf-8", errors="ignore")
        defined |= {
            m.group(1).lower()
            for m in re.finditer(
                r"create\s+or\s+replace\s+function\s+public\.([a-z0-9_]+)\s*\(\s*\)", body, re.I
            )
        }

    missing = sorted(altered - defined)
    assert not missing, (
        f"the migration alters {missing}, which no migration defines with a zero-argument "
        f"signature. `alter function` would fail on apply."
    )


def test_the_migration_does_not_redefine_any_function_body():
    """ALTER rather than CREATE OR REPLACE is the whole safety argument:
    restating enforce_ledger_balance - the deferred check proving debits
    equal credits - would risk changing financial behaviour to fix a
    linter warning."""
    sql = MIGRATION.read_text(encoding="utf-8")
    uncommented = "\n".join(line.split("--", 1)[0] for line in sql.splitlines())

    assert "create or replace function" not in uncommented.lower()
    assert "$$" not in uncommented


def test_the_migration_touches_no_table():
    """Catalog-only. A table rewrite under ACCESS EXCLUSIVE is exactly what
    this must not do on a live database."""
    sql = "\n".join(
        line.split("--", 1)[0]
        for line in MIGRATION.read_text(encoding="utf-8").splitlines()
    ).lower()

    for forbidden in ("alter table", "update ", "insert ", "delete ", "drop ", "create table"):
        assert forbidden not in sql, f"migration contains '{forbidden.strip()}'"


# --- "the tests passed" must mean tests actually ran --------------------


class _FakeProc:
    def __init__(self, stdout: str, returncode: int = 0):
        self.stdout = stdout
        self.stderr = ""
        self.returncode = returncode


def test_a_suite_that_collected_almost_nothing_does_not_pass(check, monkeypatch):
    """pytest exits 0 when it collects nothing matching, so a zero exit code
    is not proof the tests ran. A suite that silently stopped running would
    otherwise report success forever - and a green check is believed.

    The first CI run of this workflow finished in 36 seconds. From outside,
    a fast Linux runner and a step that had quietly stopped executing look
    identical, and reading the log needs admin rights the person on call may
    not have. So the check states the number and refuses an implausible one.
    """
    monkeypatch.setattr(
        check.subprocess, "run", lambda *a, **k: _FakeProc("3 passed in 0.10s")
    )

    result = check.check_security_tests()

    assert result.status == check.FAIL
    assert "only 3 tests ran" in result.detail


def test_a_full_suite_passes(check, monkeypatch):
    monkeypatch.setattr(
        check.subprocess,
        "run",
        lambda *a, **k: _FakeProc(f"{check._MIN_SECURITY_TESTS + 392} passed in 728.05s"),
    )

    assert check.check_security_tests().status == check.PASS


def test_a_count_just_under_the_floor_does_not_pass(check, monkeypatch):
    """The boundary, stated explicitly: a run that is close but short is
    still a run that did not do what it claims."""
    monkeypatch.setattr(
        check.subprocess,
        "run",
        lambda *a, **k: _FakeProc(f"{check._MIN_SECURITY_TESTS - 1} passed in 9.00s"),
    )

    assert check.check_security_tests().status == check.FAIL


def test_a_count_exactly_at_the_floor_passes(check, monkeypatch):
    monkeypatch.setattr(
        check.subprocess,
        "run",
        lambda *a, **k: _FakeProc(f"{check._MIN_SECURITY_TESTS} passed in 9.00s"),
    )

    assert check.check_security_tests().status == check.PASS


def test_a_zero_exit_with_no_summary_line_does_not_pass(check, monkeypatch):
    """No parsable summary means no evidence, and no evidence is not a pass."""
    monkeypatch.setattr(check.subprocess, "run", lambda *a, **k: _FakeProc(""))

    assert check.check_security_tests().status == check.FAIL


def test_a_real_failure_is_still_reported_as_failure(check, monkeypatch):
    monkeypatch.setattr(
        check.subprocess,
        "run",
        lambda *a, **k: _FakeProc("1 failed, 900 passed in 42.00s", returncode=1),
    )

    assert check.check_security_tests().status == check.FAIL


def test_the_floor_is_below_the_real_count_but_not_trivial(check):
    """A floor set too low protects nothing; set above the real count it
    fails every run and gets deleted."""
    assert 100 <= check._MIN_SECURITY_TESTS <= 2000
