"""An in-memory stand-in for the supabase-py client, covering the subset of
the fluent query builder app/services and app/routers actually use:
select/insert/update/delete, .eq()/.is_()/.in_(), .order(), .range(),
.maybe_single(), count="exact". Good enough to exercise real router/service
code end-to-end in tests without a real Supabase project.
"""

import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

# A timestamp-ish string starts with a calendar date. Narrow on purpose:
# see _FakeQuery._as_instant for why a looser test would be worse than
# none.
_ISO_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}([T ]|$)")

POSTGREST_DEFAULT_PAGE = 1000


# Rendered characters allowed inside one `.in_(...)`. The real limit is on
# the whole URL; this is the share of it an id list can take before the
# request stops being answerable.
_IN_LIST_CHAR_BUDGET = 25_000


_LAST_NOW: list[datetime] = []


def _monotonic_now() -> str:
    """A created_at that is strictly later on every payouts insert.

    `datetime.now()` is not enough for this one table. On Windows its
    resolution is coarse enough that a loop inserting four rows gives all
    four the SAME timestamp, and real Postgres never does that for
    separate requests: each one is its own transaction with its own
    `now()`.

    It matters because ordering decides money here. authorize_payout sums
    earlier payouts with `(created_at, id) < (this.created_at, this.id)`;
    with identical timestamps that tie-break falls through to random
    uuids, so a payout counts only the half of its predecessors that
    happen to sort below it and a daily limit silently lets through
    roughly twice what it should. The bug would be in the fake, the green
    test would be in CI, and the overspend would be in production.

    Ties are still possible in production for genuinely simultaneous
    requests, and the uuid tie-break handles those correctly - it only
    has to be deterministic, so that two concurrent payouts cannot both
    count themselves as earlier. What it must not do is stand in for
    ordinary sequential inserts, which is what this prevents.

    Deliberately NOT applied to every table. Doing that made the suite
    forty times slower and broke four tests that compare fake rows
    against the real clock, because the high-water mark drifts rows into
    the future once enough inserts share a tick.
    """
    current = datetime.now(timezone.utc)
    if _LAST_NOW and current <= _LAST_NOW[0]:
        current = _LAST_NOW[0] + timedelta(microseconds=1)
    _LAST_NOW[:] = [current]
    return current.isoformat()


# Account purposes post_ledger_entries refuses to take negative. Kept as a
# named set, and in step with the SQL, because the whole value of the fake
# here is that an overdraw fails in tests for the same reason it fails in
# Postgres. If these drift, a test suite goes green over a wallet the
# database would never have let go below zero.
# Source: supabase/migrations/20261116090000_payout_wallet_ledger_accounts.sql
_NO_NEGATIVE_PURPOSES = frozenset({"merchant_wallet", "payout_available", "payout_reserved"})


def _url_too_long_error(table: str, column: str, count: int, rendered: int):
    """What the server in front of PostgREST really does with an `.in_()`
    list long enough to blow the URL limit: a 400 whose body is the plain
    text "Bad Request", which postgrest-py reports as "JSON could not be
    generated"."""
    from postgrest.exceptions import APIError

    return APIError(
        {
            "message": "JSON could not be generated",
            "code": 400,
            "hint": "Refer to full message for details",
            "details": (
                f"Fake client: .in_({column!r}, ...) on {table!r} rendered {count} values "
                f"into ~{rendered} characters of URL, past the ~25,000 a real request "
                f"survives. Batch it - see app/services/crud.py::fetch_in_chunks."
            ),
        }
    )


def _multiple_rows_error(table: str, mode: str, count: int):
    """What PostgREST really does when `.single()`/`.maybe_single()` match
    more than one row — it refuses, rather than picking one.

    The fake used to return `rows[0]`, so a query that matched several
    rows looked fine here and failed in production. That is not
    hypothetical: payout retry reverses a withdrawal's transaction and
    reserves a new one, both on the same disbursement_id, and
    _find_transaction_for_disbursement asked for `.maybe_single()`. Every
    test passed; two real withdrawals were left stuck PROCESSING and
    could not be refreshed at all.

    The message mirrors what the application actually sees, which is the
    detail that makes this worth replicating faithfully. postgrest-py's
    maybe_single() catches the PGRST116 error, checks it for "contains 0
    rows", does not match, falls through and raises a bare
    APIError("Missing response") — discarding the real cause. So
    "Missing response" in a traceback means "a single-row query hit an
    error that was not zero rows", and in practice that means too many.
    """
    from postgrest.exceptions import APIError

    if mode == "maybe_single":
        return APIError(
            {
                "message": "Missing response",
                "code": "204",
                "hint": "Please check traceback of the code",
                "details": (
                    f"Fake client: .maybe_single() on {table!r} matched {count} rows. "
                    "Real PostgREST answers PGRST116 and postgrest-py reports it as "
                    "this. Filter to one row, or use .order(...).limit(1)."
                ),
            }
        )
    return APIError(
        {
            "message": "JSON object requested, multiple (or no) rows returned",
            "code": "PGRST116",
            "hint": None,
            "details": f"The result contains {count} rows",
        }
    )


class _Result:
    def __init__(self, data, count=None):
        self.data = data
        self.count = count


class _FakeQuery:
    def __init__(self, table: "_FakeTable", op: str, payload=None):
        self._table = table
        self._op = op
        self._payload = payload
        self._filters: list[tuple[str, str, object]] = []
        self._order_col: str | None = None
        self._order_desc = False
        self._range_start: int | None = None
        self._range_end: int | None = None
        self._limit: int | None = None
        self._single: str | None = None

    def eq(self, column, value):
        self._filters.append(("eq", column, value))
        return self

    def ilike(self, column, pattern):
        self._filters.append(("ilike", column, pattern))
        return self

    def or_(self, expression: str):
        """PostgREST's `or=(a.ilike.%x%,b.ilike.%x%)` — a row matches if
        ANY branch does.

        Added for the Super Admin notification-settings search, which
        offers one box matching either the business name or the merchant
        code. Only the operators that search actually uses are
        implemented; anything else raises rather than quietly matching
        nothing, because a filter that silently passes everything is how
        a test proves the opposite of what it says.
        """
        branches = []
        depth = 0
        current = ""
        # Split on top-level commas: a pattern may contain one.
        for char in expression:
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            if char == "," and depth == 0:
                branches.append(current)
                current = ""
            else:
                current += char
        if current:
            branches.append(current)

        parsed = []
        for branch in branches:
            column, _, rest = branch.strip().partition(".")
            op, _, value = rest.partition(".")
            # `is` and `lte` are here for the expired-collection recheck
            # queue (app/services/collection_expiry.py), which selects
            # `next_check_at.is.null,next_check_at.lte.<now>` — a row with
            # no schedule yet is due now, not invisible forever.
            if op not in ("ilike", "eq", "is", "lte", "gte", "lt", "gt"):
                raise NotImplementedError(f"fake or_() does not implement {op!r}")
            parsed.append((op, column, value))
        self._filters.append(("or", None, parsed))
        return self

    def neq(self, column, value):
        self._filters.append(("neq", column, value))
        return self

    def is_(self, column, value):
        self._filters.append(("is", column, value))
        return self

    def in_(self, column, values):
        values = list(values)
        # `.in_()` is rendered into the URL, so the real constraint is the
        # rendered *length*, not the count - which is why this measures
        # characters and a list of short status strings never trips it.
        #
        # Measured against production on 2026-10-13: 675 uuids
        # (25,054 characters of URL) are accepted, 676 (25,091) come back
        # 400 with a plain-text "Bad Request" body. postgrest-py cannot
        # parse that as an error document, so the application sees
        # `APIError: JSON could not be generated` - an error naming
        # neither the table nor the cause.
        #
        # The fake used to accept any length, which is why a merchant's
        # Wallet Ledger could 500 in production on a query that every
        # test here passed. Same lesson as the multi-row .single() rule
        # above and the 1000-row page cap: wherever this fake is more
        # forgiving than PostgREST, a real bug looks fine.
        rendered = sum(len(str(v)) + 1 for v in values)
        if rendered > _IN_LIST_CHAR_BUDGET:
            raise _url_too_long_error(self._table.name, column, len(values), rendered)
        self._filters.append(("in", column, values))
        return self

    def gte(self, column, value):
        self._filters.append(("gte", column, value))
        return self

    def gt(self, column, value):
        self._filters.append(("gt", column, value))
        return self

    def lte(self, column, value):
        self._filters.append(("lte", column, value))
        return self

    def lt(self, column, value):
        self._filters.append(("lt", column, value))
        return self

    def order(self, column, desc=False):
        self._order_col = column
        self._order_desc = desc
        return self

    def range(self, start, end):
        self._range_start = start
        self._range_end = end
        return self

    def limit(self, count):
        self._limit = count
        return self

    def maybe_single(self):
        self._single = "maybe_single"
        return self

    def single(self):
        self._single = "single"
        return self

    @staticmethod
    def _compare(row_value, value):
        """Timestamps as instants, then numbers, then text.
        Returns -1/0/1, or None if row_value is missing.

        Timestamps are compared as INSTANTS, not lexicographically. This
        used to say "ISO8601 timestamps sort correctly as strings", which
        is only true while both sides carry the same offset. Postgres
        compares timestamptz by instant, so the moment a filter bound
        arrived as `2026-11-22T00:00:00+03:00` and the stored value as
        `2026-11-21T21:30:00+00:00` the two disagreed: the same moment,
        but the string form sorts the stored value first.

        That gap matters here specifically. The Super Admin date filters
        are anchored in Dar es Salaam (UTC+3) precisely so a Tanzanian
        day is not read as a UTC one, so an offset-bearing bound against
        a UTC-stored column is the normal case, not an edge one - and a
        fake that got it wrong would have failed correct code and, worse,
        could pass incorrect code.

        A naive value is read as UTC, matching how created_at is stored,
        rather than being left uncomparable against an aware one.
        """
        if row_value is None:
            return None

        a_dt = _FakeQuery._as_instant(row_value)
        b_dt = _FakeQuery._as_instant(value)
        if a_dt is not None and b_dt is not None:
            a, b = a_dt, b_dt
        else:
            try:
                a, b = float(row_value), float(value)
            except (TypeError, ValueError):
                a, b = str(row_value), str(value)
        return -1 if a < b else (1 if a > b else 0)

    @staticmethod
    def _as_instant(value):
        """An ISO date or timestamp as an aware datetime, else None.

        Deliberately narrow: the shape must start YYYY-MM-DD, so a bare
        number or an id is never mistaken for a timestamp and quietly
        compared as one.
        """
        if isinstance(value, datetime):
            return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        if not isinstance(value, str) or not _ISO_PREFIX.match(value):
            return None
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)

    def _or_branch_matches(self, row, op: str, column: str, value) -> bool:
        """One branch of an `or_()`, matching how the real PostgREST
        evaluates it.

        `is.null` is the branch that matters most: a NULL column must
        make the branch TRUE, not be stringified into the text "None"
        and compared. The expired-collection recheck queue relies on
        exactly that — a row with no `next_check_at` yet is due now
        rather than invisible forever.
        """
        row_value = self._value_for(row, column)
        if op == "ilike":
            return self._ilike_matches(row_value, value)
        if op == "is":
            # Python None and the string "null" mean the same thing here.
            # postgrest-py renders `.is_(col, None)` as `is.null`, which
            # was checked against production: on 597 challenge rows,
            # is_(used_at, None) and is_(used_at, "null") both return
            # 133, and 133 + 464 not-null = 597.
            #
            # The fake only understood the string, so `.is_(col, None)`
            # matched NOTHING in its null branch and fell through to a
            # string comparison - which quietly made the filter a no-op
            # for non-null rows. Every test relying on one was passing
            # vacuously, including the supersede that is supposed to
            # leave a merchant exactly one live OTP.
            if value is None or str(value) == "null":
                return row_value is None
            if str(value) in ("true", "false"):
                return bool(row_value) is (str(value) == "true")
            return str(row_value) == str(value)
        if op in ("lte", "gte", "lt", "gt"):
            # A NULL never satisfies an ordering comparison in Postgres.
            if row_value is None:
                return False
            cmp = self._compare(row_value, value)
            return {
                "lte": cmp <= 0,
                "gte": cmp >= 0,
                "lt": cmp < 0,
                "gt": cmp > 0,
            }[op]
        return str(row_value) == str(value)

    @staticmethod
    def _ilike_matches(row_value, pattern: str) -> bool:
        """Mirrors Postgres ILIKE: `%`/`_` are wildcards, `\\` escapes the
        next character — the same default escape rules real Postgres
        uses, so callers that escape a literal string before passing it
        in (app/services/pay_by_link.py's cross-table slug check) get an
        exact, case-insensitive comparison here too."""
        if row_value is None:
            return False

        regex_parts = []
        i = 0
        while i < len(pattern):
            ch = pattern[i]
            if ch == "\\" and i + 1 < len(pattern):
                regex_parts.append(re.escape(pattern[i + 1]))
                i += 2
                continue
            if ch == "%":
                regex_parts.append(".*")
            elif ch == "_":
                regex_parts.append(".")
            else:
                regex_parts.append(re.escape(ch))
            i += 1
        return re.fullmatch("".join(regex_parts), str(row_value), re.IGNORECASE) is not None

    @staticmethod
    def _value_for(row: dict, column: str):
        """A column's value, including PostgREST's `payload->>key` path.

        Real PostgREST can filter on a field *inside* a json column, which
        is how a webhook event is matched back to its collection
        (`payload->>collection_id`) - webhook_events has no collection_id
        column of its own.

        This fake used to resolve any such column to None, so a filter on
        one matched nothing and the test built on it passed for entirely
        the wrong reason: not "the right rows came back" but "no rows did".
        Same lesson as the multi-row .single() rule and the .in_() length
        cap - wherever this fake is more permissive than PostgREST, a bug
        ships green.
        """
        if "->>" in column:
            container_name, _, field = column.partition("->>")
            container = row.get(container_name.strip())
            if isinstance(container, dict):
                return container.get(field.strip())
            return None
        return row.get(column)

    def _matches(self, row: dict) -> bool:
        for kind, column, value in self._filters:
            if kind == "eq" and str(self._value_for(row, column)) != str(value):
                return False
            if kind == "neq" and str(self._value_for(row, column)) == str(value):
                return False
            if kind == "or":
                if not any(self._or_branch_matches(row, op, col, val) for op, col, val in value):
                    return False
                continue
            if kind == "ilike" and not self._ilike_matches(self._value_for(row, column), value):
                return False
            if kind == "is":
                # Python None and the string "null" mean the same thing.
                # postgrest-py renders `.is_(col, None)` as `is.null`,
                # confirmed against production: on 597 OTP challenge
                # rows, is_(used_at, None) and is_(used_at, "null") both
                # return 133, and 133 + 464 not-null = 597.
                #
                # This only honoured the string, so `.is_(col, None)`
                # was a NO-OP and every caller using it filtered
                # nothing. That is most of them - including
                # _supersede_active, whose entire job is to leave a
                # merchant exactly one live OTP.
                if value is None or value == "null":
                    if self._value_for(row, column) is not None:
                        return False
                elif value in (True, False, "true", "false"):
                    if bool(self._value_for(row, column)) is not (value in (True, "true")):
                        return False
                elif str(self._value_for(row, column)) != str(value):
                    return False
            if kind == "in" and str(self._value_for(row, column)) not in [str(v) for v in value]:
                return False
            if kind in ("gte", "gt", "lte", "lt"):
                cmp = self._compare(self._value_for(row, column), value)
                if cmp is None:
                    return False
                if kind == "gte" and cmp < 0:
                    return False
                if kind == "gt" and cmp <= 0:
                    return False
                if kind == "lte" and cmp > 0:
                    return False
                if kind == "lt" and cmp >= 0:
                    return False
        return True

    def execute(self) -> _Result:
        if self._op == "select":
            rows = [row for row in self._table.rows if self._matches(row)]
            if self._order_col:
                rows = sorted(
                    rows, key=lambda r: r.get(self._order_col) or "", reverse=self._order_desc
                )
            total = len(rows)
            if self._range_start is not None:
                rows = rows[self._range_start : self._range_end + 1]
            elif self._limit is not None:
                rows = rows[: self._limit]
            else:
                # PostgREST answers an unbounded select with one page and
                # says nothing about the rest. Without this cap the fake
                # returned every row, so a dashboard that summed a whole
                # table passed here and silently read zero in production
                # once the table outgrew a page - which is exactly how
                # Collections Today reached TZS 0.00. See
                # tests/test_overview_pagination.py.
                rows = rows[:POSTGREST_DEFAULT_PAGE]
            if self._single:
                if len(rows) > 1:
                    raise _multiple_rows_error(self._table.name, self._single, len(rows))
                return _Result(dict(rows[0]) if rows else None)
            return _Result([dict(r) for r in rows], count=total)

        if self._op == "insert":
            payloads = self._payload if isinstance(self._payload, list) else [self._payload]
            return _Result([self._table.insert(p) for p in payloads])

        if self._op == "update":
            matched = [row for row in self._table.rows if self._matches(row)]
            for row in matched:
                _assert_wire_safe(self._table.name, self._payload)
                row.update(self._payload)
                row["updated_at"] = datetime.now(timezone.utc).isoformat()
            return _Result([dict(r) for r in matched])

        if self._op == "delete":
            matched = [row for row in self._table.rows if self._matches(row)]
            self._table.rows = [row for row in self._table.rows if row not in matched]
            return _Result([dict(r) for r in matched])

        raise NotImplementedError(self._op)


def _assert_wire_safe(table_name: str, payload) -> None:
    """Rejects anything a real PostgREST write could not send.

    supabase-py serialises the body with json.dumps, so a uuid.UUID,
    Decimal, datetime or enum reaches production as a TypeError even though
    this in-memory store would happily keep the object as-is. That gap let a
    withdrawal-OTP bug (uuid.UUID passed where a str id was expected) pass
    the whole suite and fail on the first real request, after the email had
    already gone out. Failing here keeps that class of bug in the tests.
    """
    for column, value in (payload or {}).items():
        try:
            json.dumps(value)
        except TypeError:
            raise TypeError(
                f"{table_name}.{column} is {type(value).__name__}, which PostgREST cannot "
                f"serialise — pass a JSON-native value (str/int/bool/None/list/dict)."
            ) from None


class _FakeTable:
    def __init__(self, name: str):
        self.name = name
        self.rows: list[dict] = []

    def insert(self, payload: dict) -> dict:
        _assert_wire_safe(self.name, payload)
        row = dict(payload)
        row.setdefault("id", str(uuid.uuid4()))
        # Monotonic for payouts ONLY, not globally. Applying it to every
        # table made the suite 40x slower and broke four unrelated tests
        # that compare fake rows against the real clock: a high-water
        # mark advancing on every insert drifts rows into the future.
        # payouts is where it is actually needed, and where nothing else
        # depends on the timestamp matching wall-clock.
        now = _monotonic_now() if self.name == "payouts" else datetime.now(timezone.utc).isoformat()
        row.setdefault("created_at", now)
        row.setdefault("updated_at", now)
        if self.name == "api_keys":
            # `key_type text not null default 'standard'`
            # (20261116093000_payout_keys_and_merchant_payout_settings.sql).
            # Every key that existed before payout keys is a standard key.
            row.setdefault("key_type", "standard")
        if self.name == "payouts":
            # `dispatch_attempts integer not null default 0`
            # (20261116100000_payouts_and_beneficiaries.sql). Not
            # cosmetic: the worker claims a payout with a conditional
            # update on the attempt count it read, so a row where the
            # column was absent matched nothing and the worker reported
            # "already claimed" for a payout nobody had touched - the
            # dispatch silently never happened.
            row.setdefault("dispatch_attempts", 0)
            row.setdefault("environment", "live")
        if self.name == "ledger_accounts":
            # `environment text not null default 'live'`
            # (20261116090000_payout_wallet_ledger_accounts.sql). The
            # default matters here rather than being cosmetic: every
            # account lookup now filters on environment, so a row seeded
            # without one would be invisible to _get_or_create_ledger_account
            # and it would quietly create a SECOND wallet beside the
            # seeded one. Balances would then be read from an empty
            # account and every balance assertion in the suite would be
            # testing the wrong row.
            row.setdefault("environment", "live")
        if self.name == "webhook_events":
            # collection_id is GENERATED ALWAYS AS ((payload->>'collection_id')
            # ::uuid) STORED. Postgres computes it on write and refuses an
            # explicit value; without that here, a lookup filtering on the
            # column would find nothing in tests and everything in
            # production - or the reverse, which is how this gap bites.
            if "collection_id" in row:
                raise Exception(  # noqa: TRY002
                    "cannot insert a non-DEFAULT value into column "
                    '"collection_id" - column is a generated column'
                )
            raw = (row.get("payload") or {}).get("collection_id")
            row["collection_id"] = str(raw) if raw else None
        if self.name == "sms_messages":
            # Two real constraints from
            # 20261017090000_merchant_sms_notifications.sql. Without them
            # the duplicate-protection tests would pass against a store
            # that cannot duplicate anything, which is the same trap the
            # CHECK-constraint gap left in this fake before: green here,
            # broken in production.
            #
            # 1. the partial unique index on
            #    (collection_id, merchant_id, purpose) for alerts, which
            #    is what stops a Selcom callback and the reconciliation
            #    sweep both alerting on one collection.
            if row.get("purpose") == "collection_alert" and row.get("collection_id"):
                clash = any(
                    r.get("purpose") == "collection_alert"
                    and r.get("collection_id") == row["collection_id"]
                    and r.get("merchant_id") == row.get("merchant_id")
                    for r in self.rows
                )
                if clash:
                    raise Exception(  # noqa: TRY002
                        "duplicate key value violates unique constraint "
                        "sms_messages_one_alert_per_collection"
                    )
            # 2. the unique idempotency key.
            if row.get("idempotency_key") and any(
                r.get("idempotency_key") == row["idempotency_key"] for r in self.rows
            ):
                raise Exception(  # noqa: TRY002
                    "duplicate key value violates unique constraint "
                    "sms_messages_idempotency_key_key"
                )
            # next_attempt_at is `not null default now()` in the migration.
            row.setdefault("next_attempt_at", now)
            row.setdefault("attempts", 0)
        if self.name == "payment_recovery_references":
            # recovery_reference is the PRIMARY KEY
            # (20261205100000_payment_recovery_references.sql). That key is
            # the whole uniqueness guarantee, so the fake raises exactly
            # what Postgres does - code and constraint name - or the
            # collision handling would never be exercised here.
            ref = row.get("recovery_reference")
            if ref and any(r.get("recovery_reference") == ref for r in self.rows):
                error = Exception(
                    'duplicate key value violates unique constraint "payment_recovery_references_pkey"'
                )
                error.code = "23505"
                error.message = 'duplicate key value violates unique constraint "payment_recovery_references_pkey"'
                raise error
        if self.name == "checkout_orders" and row.get("payment_route") == "manual_ussd":
            # checkout_orders_one_open_manual_ussd_per_link
            # (20261206090000_checkout_orders_manual_ussd_route.sql): one
            # open manual-USSD order per payment link. Raised with the
            # code and index name Postgres uses, because that is what the
            # application matches on to stop before calling Selcom.
            open_statuses = ("preparing", "created")
            link = row.get("payment_link_id")
            if link and row.get("status") in open_statuses and any(
                r.get("payment_route") == "manual_ussd"
                and r.get("payment_link_id") == link
                and r.get("status") in open_statuses
                for r in self.rows
            ):
                index = "checkout_orders_one_open_manual_ussd_per_link"
                error = Exception(f'duplicate key value violates unique constraint "{index}"')
                error.code = "23505"
                error.message = f'duplicate key value violates unique constraint "{index}"'
                raise error
        if self.name in ("collections", "transactions"):
            # Partial unique indexes on provider_reference
            # (20260814090009_collections.sql, 20260814090011_transactions.sql),
            # both `where provider_reference is not null`.
            #
            # Without these the fake cannot show what production does when
            # Selcom repeats a reference, and
            # insert_collection_tolerating_repeated_reference never reaches
            # its fallback - so a test proves the de-duplication works while
            # never once exercising it.
            #
            # That gap hid a real bug (INFINITYPAY-API-14): the collection
            # insert tolerated a repeated reference while the linked
            # transactions insert recomputed the value and violated its own
            # index, leaving a processing collection with no transaction.
            #
            # The raised error carries `.code` and the index name because
            # that is exactly what is_duplicate_provider_reference() matches
            # on; a bare Exception would be re-raised as an unknown failure.
            ref = (row.get("provider_reference") or "").strip()
            if ref and any((r.get("provider_reference") or "") == ref for r in self.rows):
                index = f"{self.name}_provider_reference_key"
                error = Exception(
                    f'duplicate key value violates unique constraint "{index}"'
                )
                error.code = "23505"
                error.message = f'duplicate key value violates unique constraint "{index}"'
                raise error
        if self.name == "audit_logs":
            # audit_logs.actor_id is `references auth.users (id)`
            # (20260814090015_audit_logs.sql). This fake enforces no foreign
            # keys, which is precisely how a real bug survived twelve call
            # sites and reached production on 2026-10-20:
            #
            #   APIError: insert or update on table "audit_logs" violates
            #   foreign key constraint "audit_logs_actor_id_fkey"
            #
            # An API-key caller is not a Supabase Auth user - caller.actor_id
            # is the api_keys row id - so every audited money path called
            # with an API key raised *after* doing the work, turning a
            # successful collection or disbursement into a 500.
            #
            # Enforcing the whole foreign key here would mean every test that
            # invents a user uuid had to register an auth user first, which
            # would be churn for no safety. This enforces the part that
            # actually broke and that no legitimate caller needs: an actor
            # that is not a user has no business in a column that means "the
            # auth user who did this".
            if row.get("actor_type") not in (None, "user") and row.get("actor_id") is not None:
                raise Exception(  # noqa: TRY002
                    "insert or update on table \"audit_logs\" violates foreign key "
                    "constraint \"audit_logs_actor_id_fkey\" "
                    f"(actor_type={row.get('actor_type')!r} is not a Supabase Auth user; "
                    "pass actor_id=None and record the identity in metadata)"
                )
        if self.name == "sms_provider_events":
            # event_id is unique in the migration, and that uniqueness is
            # the entire deduplication mechanism for provider callbacks -
            # the provider retries the same event at 1min, 5min, 30min,
            # 2h and 12h. Without it here, the dedupe test would pass
            # against a store that cannot reject anything.
            if any(r.get("event_id") == row.get("event_id") for r in self.rows):
                raise Exception(  # noqa: TRY002
                    "duplicate key value violates unique constraint "
                    "sms_provider_events_event_id_key"
                )
        # unique (merchant_id, summary_date) in migration 20261101010000,
        # and that uniqueness IS the deduplication: the daily sweep claims
        # a day by inserting, so two replicas waking together cannot both
        # send. Without it enforced here the "never sent twice" test would
        # pass on the application's own check alone and prove nothing
        # about the race it is actually written for.
        if self.name == "merchant_daily_notification_summaries" and any(
            str(r.get("merchant_id")) == str(row.get("merchant_id"))
            and str(r.get("summary_date")) == str(row.get("summary_date"))
            for r in self.rows
        ):
            error = Exception(
                "duplicate key value violates unique constraint "
                "merchant_daily_notification_summaries_once_per_day"
            )
            error.code = "23505"
            raise error
        if self.name in ("collections", "disbursements"):
            # `not null default now()` in
            # 20261017160000_reconciliation_next_check.sql. Without this
            # every seeded row would be missing the column the sweeps
            # filter on, and the due-only queries would silently match
            # nothing - which reads exactly like "the sweep found no
            # work" rather than like a broken test.
            row.setdefault("next_check_at", now)
        if self.name == "invoice_items":
            # Mirrors invoice_items.line_total, a Postgres
            # `generated always as (quantity * unit_price) stored` column —
            # never supplied by the caller, always derived.
            row["line_total"] = str(Decimal(str(row["quantity"])) * Decimal(str(row["unit_price"])))
        self.rows.append(row)
        return row


class _FakeTableHandle:
    def __init__(self, table: _FakeTable):
        self._table = table

    def select(self, columns: str = "*", count: str | None = None) -> _FakeQuery:
        return _FakeQuery(self._table, "select")

    def insert(self, payload) -> _FakeQuery:
        return _FakeQuery(self._table, "insert", payload)

    def update(self, payload: dict) -> _FakeQuery:
        return _FakeQuery(self._table, "update", payload)

    def delete(self) -> _FakeQuery:
        return _FakeQuery(self._table, "delete")


class _FakeRpcCall:
    def __init__(self, client: "FakeSupabaseClient", fn_name: str, params: dict):
        self._client = client
        self._fn_name = fn_name
        self._params = params

    def execute(self) -> _Result:
        if self._fn_name == "post_ledger_entries":
            return self._client._post_ledger_entries(self._params.get("p_entries") or [])
        if self._fn_name == "authorize_payout":
            return self._client._authorize_payout(
                self._params.get("p_payout_id"), self._params.get("p_daily_limit")
            )
        if self._fn_name == "finalize_withdrawal_limits":
            return self._client._finalize_withdrawal_limits(self._params)
        if self._fn_name == "admin_overview_money":
            return self._client._admin_overview_money(self._params)
        if self._fn_name == "update_withdrawal_automation_policy":
            return self._client._update_withdrawal_automation_policy(self._params)
        if self._fn_name == "finalize_payout":
            return self._client._finalize_payout(self._params)
        if self._fn_name == "admin_list_webhook_endpoints":
            return self._client._admin_list_webhook_endpoints(self._params)
        raise NotImplementedError(self._fn_name)


class _FakeStorageBucket:
    """In-memory stand-in for a supabase-py storage bucket proxy — covers
    .upload()/.create_signed_url(), the only two calls app/services/
    onboarding.py makes."""

    def __init__(self, objects: dict[str, bytes], bucket_id: str):
        self._objects = objects
        self._bucket_id = bucket_id

    def upload(self, path: str, file, file_options=None):
        self._objects[f"{self._bucket_id}/{path}"] = file
        return {"path": path, "fullPath": f"{self._bucket_id}/{path}"}

    def create_signed_url(self, path: str, expires_in: int, options=None) -> dict:
        url = f"https://fake.storage.test/{self._bucket_id}/{path}?expires_in={expires_in}"
        return {"signedURL": url, "signedUrl": url}


class _FakeStorage:
    def __init__(self, objects: dict[str, bytes]):
        self._objects = objects

    def from_(self, bucket_id: str) -> _FakeStorageBucket:
        return _FakeStorageBucket(self._objects, bucket_id)


class _FakeAuthAdminUser:
    """Mirrors the subset of supabase-py's gotrue User object
    app/services/admin_directory.py actually reads: .email,
    .user_metadata (for "full_name") and .last_sign_in_at."""

    def __init__(
        self,
        user_id: str,
        *,
        email: str | None,
        full_name: str | None,
        email_confirmed_at: str | None = None,
        last_sign_in_at: str | None = None,
    ):
        self.id = user_id
        self.email = email
        self.user_metadata = {"full_name": full_name} if full_name else {}
        self.email_confirmed_at = email_confirmed_at
        # None means "never signed in", which is a real and important
        # state for a backup admin account, not merely missing data.
        self.last_sign_in_at = last_sign_in_at


class _FakeGetUserResult:
    def __init__(self, user: _FakeAuthAdminUser):
        self.user = user


class _FakeGenerateLinkProperties:
    def __init__(self, action_link: str, hashed_token: str, email_otp: str):
        self.action_link = action_link
        # Emailed as a typed fallback beside the link, so the reset still
        # works when something in transit mangles the URL.
        self.email_otp = email_otp
        # The real generate_link returns this alongside action_link, and
        # app/services/email.py::_recovery_link_for prefers it — a query
        # parameter survives the redirects that silently eat action_link's
        # URL fragment. Omitting it here would let that code path go
        # untested while the fallback quietly carried every test.
        self.hashed_token = hashed_token


class _FakeGenerateLinkResult:
    def __init__(self, user: _FakeAuthAdminUser, action_link: str, hashed_token: str, email_otp: str):
        self.user = user
        self.properties = _FakeGenerateLinkProperties(action_link, hashed_token, email_otp)


class _FakeAuthAdmin:
    def __init__(self):
        self._users: dict[str, _FakeAuthAdminUser] = {}

    def seed_user(
        self,
        user_id: str,
        *,
        email: str | None = None,
        full_name: str | None = None,
        email_confirmed_at: str | None = None,
        last_sign_in_at: str | None = None,
    ) -> None:
        self._users[str(user_id)] = _FakeAuthAdminUser(
            str(user_id),
            email=email,
            full_name=full_name,
            email_confirmed_at=email_confirmed_at,
            last_sign_in_at=last_sign_in_at,
        )

    def create_user(self, attributes: dict) -> _FakeGetUserResult:
        """Mirrors supabase_auth's admin create_user for
        app/services/onboarding.py::signup_merchant: rejects a duplicate
        email the way real Supabase Auth does, otherwise creates a user
        with user_metadata.full_name and honours email_confirm."""
        email = attributes.get("email")
        if email and any(user.email == email for user in self._users.values()):
            raise Exception(f"A user with email {email} already registered")  # noqa: TRY002
        user_id = str(uuid.uuid4())
        full_name = (attributes.get("user_metadata") or {}).get("full_name")
        confirmed_at = "2026-01-01T00:00:00+00:00" if attributes.get("email_confirm") else None
        self.seed_user(user_id, email=email, full_name=full_name, email_confirmed_at=confirmed_at)
        return _FakeGetUserResult(self._users[user_id])

    def update_user_by_id(self, user_id: str, attributes: dict) -> _FakeGetUserResult:
        """Mirrors supabase_auth's admin update_user_by_id for
        app/services/merchant_email_correction.py.

        Two real behaviours matter and both are here: a 404 for an unknown
        user, and refusing an email that already belongs to somebody else
        - which is the one case where the email correction must not go
        ahead, because two merchants would end up fighting over one login.
        """
        user = self._users.get(str(user_id))
        if user is None:
            raise Exception(f"User {user_id} not found")  # noqa: TRY002
        email = attributes.get("email")
        if email is not None:
            if any(u.email == email and u.id != str(user_id) for u in self._users.values()):
                raise Exception(f"A user with email {email} already registered")  # noqa: TRY002
            user.email = email
            # A NEW address starts unverified unless email_confirm says
            # otherwise, exactly as the real API does - the behaviour the
            # correction flow depends on.
            user.email_confirmed_at = (
                "2026-01-01T00:00:00+00:00" if attributes.get("email_confirm") else None
            )
        elif attributes.get("email_confirm"):
            # email_confirm on its OWN, with no address change: the real
            # API confirms the existing address. This branch was missing,
            # so a call that only confirms changed nothing here while
            # working against production - which would have failed the
            # Super Admin "Confirm email" action in tests and, worse,
            # could have passed a version of it that did nothing.
            user.email_confirmed_at = "2026-01-01T00:00:00+00:00"
        return _FakeGetUserResult(user)

    def get_user_by_id(self, user_id: str) -> _FakeGetUserResult:
        user = self._users.get(str(user_id))
        if user is None:
            # Mirrors a real Supabase Auth admin 404 — services/admin_directory.py
            # catches this (and anything else) and degrades to None/None.
            raise Exception(f"User {user_id} not found")  # noqa: TRY002
        return _FakeGetUserResult(user)

    def invite_user_by_email(self, email: str, options: dict | None = None) -> _FakeGetUserResult:
        """Mirrors the real Supabase Auth admin API closely enough for
        app/routers/merchant_portal.py::create_my_merchant_user: rejects an
        email already used by a seeded/invited user (real Supabase Auth
        errors on a duplicate email the same way), otherwise creates a new
        user with user_metadata.full_name from options["data"]["full_name"].
        """
        if any(user.email == email for user in self._users.values()):
            raise Exception(f"A user with email {email} already exists")  # noqa: TRY002
        user_id = str(uuid.uuid4())
        full_name = ((options or {}).get("data") or {}).get("full_name")
        self.seed_user(user_id, email=email, full_name=full_name)
        return _FakeGetUserResult(self._users[user_id])

    def generate_link(self, params: dict) -> "_FakeGenerateLinkResult":
        """Mirrors supabase_auth's admin generate_link closely enough for
        app/services/email.py's staff-invite and password-reset flows:
        never sends Supabase's own email (that's the whole point of using
        it over invite_user_by_email/reset_password_for_email), just
        returns an action_link. type="invite" creates a new user (same
        duplicate-email rejection as invite_user_by_email above);
        type="recovery" requires an *existing* user and raises if none
        matches — the real API's behavior, which
        send_password_reset_email relies on to silently no-op for an
        unregistered email (account enumeration prevention)."""
        link_type = params.get("type")
        email = params["email"]
        options = params.get("options") or {}
        redirect_to = options.get("redirect_to", "")
        token = uuid.uuid4().hex

        if link_type == "invite":
            if any(user.email == email for user in self._users.values()):
                raise Exception(f"A user with email {email} already exists")  # noqa: TRY002
            user_id = str(uuid.uuid4())
            full_name = (options.get("data") or {}).get("full_name")
            self.seed_user(user_id, email=email, full_name=full_name)
            user = self._users[user_id]
        elif link_type in ("recovery", "signup", "magiclink"):
            # "signup" (email-verification link for the combined signup
            # flow), "magiclink" (the link sent when a Super Admin
            # corrects a mistyped signup address - there is no password to
            # pass, so it cannot be a "signup" link) and "recovery" all
            # require an *existing* user and raise if none matches — the
            # real API's behaviour.
            user = next((u for u in self._users.values() if u.email == email), None)
            if user is None:
                raise Exception(f"User {email} not found")  # noqa: TRY002
        else:
            raise NotImplementedError(f"generate_link type={link_type}")

        action_link = f"https://fake.supabase.test/auth/v1/verify?type={link_type}&token={token}&redirect_to={redirect_to}"
        return _FakeGenerateLinkResult(user, action_link, hashed_token=f"pkce_{token}", email_otp="123456")


class _FakeAuth:
    def __init__(self):
        self.admin = _FakeAuthAdmin()


class FakeSupabaseClient:
    def __init__(self):
        self._tables: dict[str, _FakeTable] = {}
        self._storage_objects: dict[str, bytes] = {}
        self.storage = _FakeStorage(self._storage_objects)
        self.auth = _FakeAuth()
        self._seed_withdrawal_automation_policy()

    def _seed_withdrawal_automation_policy(self) -> None:
        """One disabled policy row, exactly as migration 20261031010000
        creates it.

        Seeded in the constructor rather than by each test because the
        state that matters is the default: every test starts from "every
        withdrawal needs a human", and a test that wants automation has to
        say so. A fake with no row at all would instead exercise the
        AUTO_POLICY_UNAVAILABLE fallback everywhere, which is a different
        thing and would hide the difference between "off" and "unreadable".
        """
        self.seed(
            "withdrawal_automation_policy",
            {
                "id": True,
                "enabled": False,
                "max_amount_tzs": "500000.00",
                "merchant_rolling_24h_limit_tzs": "1000000.00",
                "version": 1,
                "updated_at": None,
                "updated_by": None,
            },
        )

    def enable_withdrawal_automation_policy(
        self, *, max_amount_tzs: str = "500000.00", rolling_24h_limit_tzs: str = "1000000.00"
    ) -> dict:
        """Turn the database half of withdrawal automation on.

        Automation needs BOTH the deployment flags and this policy row (see
        app/services/withdrawal_policy.py for the precedence), so a test
        that sets only the environment variables gets manual approval -
        correctly. This is the other half.
        """
        rows = self.table("withdrawal_automation_policy")._table.rows
        rows[0].update(
            {
                "enabled": True,
                "max_amount_tzs": max_amount_tzs,
                "merchant_rolling_24h_limit_tzs": rolling_24h_limit_tzs,
            }
        )
        return rows[0]

    def break_withdrawal_automation_policy(self) -> None:
        """Leave the policy unreadable, to exercise the fail-closed path.

        Removing the row is the closest in-memory equivalent of the row
        being absent, several rows existing, or a read erroring - all of
        which load_stored_policy collapses to the same answer.
        """
        self.table("withdrawal_automation_policy")._table.rows.clear()

    def table(self, name: str) -> _FakeTableHandle:
        if name not in self._tables:
            self._tables[name] = _FakeTable(name)
        return _FakeTableHandle(self._tables[name])

    def seed(self, table: str, row: dict) -> dict:
        """Directly insert a row, bypassing the query builder — for test setup."""
        return self.table(table)._table.insert(row)

    def seed_auth_user(self, user_id, *, email: str | None = None, full_name: str | None = None) -> None:
        self.auth.admin.seed_user(str(user_id), email=email, full_name=full_name)

    def rpc(self, fn_name: str, params: dict | None = None) -> _FakeRpcCall:
        return _FakeRpcCall(self, fn_name, params or {})

    def _admin_list_webhook_endpoints(self, params: dict) -> _Result:
        """Mirror of public.admin_list_webhook_endpoints.

        Source: supabase/migrations/20261209100000_merchant_webhook_endpoint_review.sql.
        Kept in step with the SQL clause by clause - left join of reviews
        (no row = 'unreviewed'), configured = non-blank webhook_url,
        search by business name / merchant code (case-insensitive,
        wildcards literal) or exact id, ordered by name then id, limit
        clamped to 1..100, and only the newest delivery's status, code and
        time (never payload or target_url).
        """
        term = (params.get("p_search") or "").strip()
        state = params.get("p_review_state")
        configured = params.get("p_configured")
        limit = min(max(int(params.get("p_limit") or 20), 1), 100)
        offset = max(int(params.get("p_offset") or 0), 0)

        reviews = {str(r["merchant_id"]): r for r in self.table("merchant_webhook_reviews")._table.rows}
        events = self.table("webhook_events")._table.rows

        matched = []
        for m in self.table("merchants")._table.rows:
            review = reviews.get(str(m["id"]))
            review_state = (review or {}).get("review_state") or "unreviewed"
            is_configured = bool((m.get("webhook_url") or "").strip())
            if configured is not None and is_configured != configured:
                continue
            if state is not None and review_state != state:
                continue
            if term:
                needle = term.lower()
                name = (m.get("business_name") or "").lower()
                code = (m.get("merchant_code") or "").lower()
                if needle not in name and needle not in code and str(m["id"]) != needle:
                    continue
            matched.append((m, review, review_state))

        matched.sort(key=lambda item: (item[0].get("business_name") or "", str(item[0]["id"])))
        total = len(matched)
        rows = []
        for m, review, review_state in matched[offset : offset + limit]:
            mine = [e for e in events if str(e.get("merchant_id")) == str(m["id"])]
            latest = max(mine, key=lambda e: e.get("created_at") or "", default=None)
            rows.append(
                {
                    "merchant_id": str(m["id"]),
                    "merchant_code": m.get("merchant_code"),
                    "business_name": m.get("business_name"),
                    "account_status": m.get("status"),
                    "kyc_status": m.get("kyc_status"),
                    "webhook_url": m.get("webhook_url"),
                    "webhook_url_updated_at": m.get("webhook_url_updated_at"),
                    "has_signing_secret": m.get("webhook_secret_encrypted") is not None,
                    "review_state": review_state,
                    "review_note": (review or {}).get("note"),
                    "reviewed_by": (review or {}).get("reviewed_by"),
                    "reviewed_at": (review or {}).get("reviewed_at"),
                    "last_delivery_status": (latest or {}).get("status"),
                    "last_delivery_response_code": (latest or {}).get("response_status_code"),
                    "last_delivery_at": (latest or {}).get("created_at"),
                    "total_count": total,
                }
            )
        return _Result(rows)

    def _update_withdrawal_automation_policy(self, params: dict) -> _Result:
        """Mirrors supabase/migrations/20261031040000.

        The point of the real function is that the policy write and its
        audit row are ONE transaction, so this writes both too — and a
        test that makes the audit insert fail must see the policy
        unchanged, which is the behaviour the separate-requests version
        could not offer.
        """
        rows = self.table("withdrawal_automation_policy")._table.rows
        row = next(iter(rows), None)
        if row is None:
            return _Result({"outcome": "unavailable"})

        if row.get("version") != params["p_expected_version"]:
            return _Result(
                {
                    "outcome": "conflict",
                    "current_version": row.get("version"),
                    "current_enabled": row.get("enabled"),
                    "current_max_amount_tzs": str(row.get("max_amount_tzs")),
                    "current_rolling_24h_limit_tzs": str(row.get("merchant_rolling_24h_limit_tzs")),
                }
            )

        before = dict(row)
        money = Decimal("0.01")
        after = {
            "enabled": bool(params["p_enabled"]),
            "max_amount_tzs": str(Decimal(str(params["p_max_amount"])).quantize(money)),
            "merchant_rolling_24h_limit_tzs": str(
                Decimal(str(params["p_rolling_limit"])).quantize(money)
            ),
            "version": before["version"] + 1,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "updated_by": params["p_actor_id"],
        }

        # Written before the policy is mutated, so that a failure here
        # leaves the policy alone — one transaction, as the real function
        # has. A test can make this raise by seeding an audit_logs
        # constraint the fake enforces.
        self.table("audit_logs")._table.insert(
            {
                "actor_id": params["p_actor_id"],
                "actor_type": "user",
                "action": "withdrawal_automation_policy.updated",
                "resource_type": "withdrawal_automation_policy",
                "ip_address": params.get("p_ip"),
                "user_agent": params.get("p_user_agent"),
                "metadata": {
                    "correlation_id": params.get("p_correlation_id"),
                    "confirmed": bool(params.get("p_confirmed")),
                    "previous": {
                        "version": before["version"],
                        "enabled": before["enabled"],
                        "max_amount_tzs": str(
                            Decimal(str(before["max_amount_tzs"])).quantize(Decimal("0.01"))
                        ),
                        "merchant_rolling_24h_limit_tzs": str(
                            Decimal(str(before["merchant_rolling_24h_limit_tzs"])).quantize(
                                Decimal("0.01")
                            )
                        ),
                        "automation_active": bool(params.get("p_deployment_allows"))
                        and bool(before["enabled"]),
                    },
                    "new": {
                        "version": after["version"],
                        "enabled": after["enabled"],
                        "max_amount_tzs": after["max_amount_tzs"],
                        "merchant_rolling_24h_limit_tzs": after["merchant_rolling_24h_limit_tzs"],
                        "automation_active": bool(params.get("p_deployment_allows"))
                        and after["enabled"],
                    },
                    "effective": {
                        "max_amount_tzs": str(
                            min(
                                Decimal(str(params.get("p_deployment_max") or 0)),
                                Decimal(after["max_amount_tzs"]),
                            ).quantize(money)
                        ),
                        "rolling_24h_limit_tzs": str(
                            min(
                                Decimal(str(params.get("p_deployment_rolling") or 0)),
                                Decimal(after["merchant_rolling_24h_limit_tzs"]),
                            ).quantize(money)
                        ),
                    },
                },
            }
        )

        row.update(after)
        return _Result(
            {
                "outcome": "ok",
                "version": after["version"],
                "enabled": after["enabled"],
                "max_amount_tzs": after["max_amount_tzs"],
                "merchant_rolling_24h_limit_tzs": after["merchant_rolling_24h_limit_tzs"],
                "updated_at": after["updated_at"],
                "previous_version": before["version"],
                "previous_enabled": before["enabled"],
            }
        )

    def _admin_overview_money(self, params: dict) -> _Result:
        """Mirrors supabase/migrations/20261031030000_admin_overview_money.sql.

        Six sums over two tables: successful collection transactions by
        gross_amount, and credit entries on the single platform_revenue
        ledger account — each for today, this month, and all time.

        Returns every amount as a STRING, exactly as the real function
        does. That is not cosmetic: the function casts to text so a
        numeric(14,2) does not come back through a JSON number as a
        float, and a fake that handed back Decimals would hide a caller
        that had forgotten to parse.
        """
        day_start = params.get("p_day_start")
        month_start = params.get("p_month_start")

        revenue_account_id = next(
            (
                a["id"]
                for a in self.table("ledger_accounts")._table.rows
                if a.get("purpose") == "platform_revenue" and not a.get("merchant_id")
            ),
            None,
        )

        def total(rows, field: str, since: str | None) -> Decimal:
            running = Decimal(0)
            for row in rows:
                created = row.get("created_at")
                if since is not None and (not created or str(created) < str(since)):
                    continue
                running += Decimal(str(row.get(field) or 0))
            return running

        collections = [
            t
            for t in self.table("transactions")._table.rows
            if t.get("type") == "collection" and t.get("status") == "successful"
        ]
        revenue = [
            e
            for e in self.table("ledger_entries")._table.rows
            if revenue_account_id
            and str(e.get("ledger_account_id")) == str(revenue_account_id)
            # Credits only. Reversals are debits and are deliberately not
            # subtracted — see the migration header.
            and e.get("direction") == "credit"
        ]

        return _Result(
            {
                "collections_today": str(total(collections, "gross_amount", day_start)),
                "collections_this_month": str(total(collections, "gross_amount", month_start)),
                "collections_total": str(total(collections, "gross_amount", None)),
                "revenue_today": str(total(revenue, "amount", day_start)),
                "revenue_this_month": str(total(revenue, "amount", month_start)),
                "revenue_total": str(total(revenue, "amount", None)),
            }
        )

    def _finalize_withdrawal_limits(self, params: dict) -> _Result:
        """Mirrors supabase/migrations/20260922030000_finalize_withdrawal_limits.sql:
        enforces the rolling 24h hard daily limit and decides
        auto-withdrawal eligibility for a just-inserted disbursement,
        returning {"outcome": rejected|auto|manual, "reason": ...} and
        writing status/auto_approved/auto_decision_reason onto the row
        exactly as the real function does.

        The real function does all of this while holding a per-merchant
        advisory lock, which is what makes it race-proof; this in-memory
        mirror is single-threaded, so it reproduces the *decisions* (and
        the (initiated_at, id) "count only rows initiated strictly before
        this one" ordering that makes two simultaneous requests resolve to
        one winner rather than blocking each other) but not the locking
        itself. Tests that care about the ordering rule seed the competing
        rows directly — see tests/test_withdrawal_automation.py.
        """
        table = self.table("disbursements")._table
        row = next((r for r in table.rows if r["id"] == params["p_disbursement_id"]), None)
        if row is None:
            raise Exception(f"DISBURSEMENT_NOT_FOUND: {params['p_disbursement_id']}")  # noqa: TRY002

        daily_limit = Decimal(str(params["p_daily_limit"]))

        # DEPLOYMENT ceiling and permission. Since 20261031040000 the
        # function no longer trusts a caller's view of the live policy:
        # it reads the row itself, in the transaction that authorises the
        # payout, and combines the two with AND and LEAST so runtime can
        # only tighten. p_policy_version is accepted and ignored for the
        # same reason - the version that matters is the one on the row
        # this transaction locked.
        deployment_max = Decimal(str(params["p_auto_max"]))
        deployment_rolling = Decimal(str(params["p_auto_daily_limit"]))
        deployment_allows = bool(params["p_automation_enabled"])

        policy = next(iter(self.table("withdrawal_automation_policy")._table.rows), None)
        if policy is None:
            automation_enabled = False
            auto_max = Decimal(0)
            auto_daily_limit = Decimal(0)
            policy_version = None
        else:
            automation_enabled = deployment_allows and bool(policy.get("enabled"))
            auto_max = min(deployment_max, Decimal(str(policy.get("max_amount_tzs") or 0)))
            auto_daily_limit = min(
                deployment_rolling,
                Decimal(str(policy.get("merchant_rolling_24h_limit_tzs") or 0)),
            )
            policy_version = policy.get("version")

        if auto_max <= 0 or auto_daily_limit <= 0:
            automation_enabled = False

        def _decide(outcome: str, reason: str, code: str, **extra) -> _Result:
            """Writes the decision columns the real function writes, so a
            test can assert on the code and the policy version rather than
            parsing an English sentence."""
            row["auto_decision_reason"] = reason
            row["auto_decision_code"] = code
            row["auto_policy_version"] = policy_version
            row["auto_decided_at"] = datetime.now(timezone.utc).isoformat()
            return _Result({"outcome": outcome, "reason": reason, "code": code, **extra})

        amount = Decimal(str(row["amount"]))
        cutoff = datetime.now(timezone.utc) - timedelta(hours=24)

        def _earlier_rows(*, auto_only: bool) -> Decimal:
            total = Decimal(0)
            for other in table.rows:
                if other["id"] == row["id"] or other["merchant_id"] != row["merchant_id"]:
                    continue
                if other["status"] in ("REJECTED", "FAILED"):
                    continue
                # Mirrors the SQL's "(auto_approved or auto_decision_reason
                # is null)": an earlier row that is still undecided is
                # counted conservatively, because lock order is not
                # (initiated_at, id) order and it may yet become auto.
                if auto_only and not (other.get("auto_approved") or not other.get("auto_decision_reason")):
                    continue
                initiated = other.get("initiated_at")
                if not initiated or datetime.fromisoformat(initiated) < cutoff:
                    continue
                # Strictly-before ordering on (initiated_at, id), same as
                # the real function's row-comparison predicate.
                if (initiated, str(other["id"])) >= (row["initiated_at"], str(row["id"])):
                    continue
                total += Decimal(str(other["amount"]))
            return total

        requested_today = _earlier_rows(auto_only=False)
        if requested_today + amount > daily_limit:
            reason = (
                f"Rejected: would exceed the daily withdrawal limit of {daily_limit} TZS "
                f"(already requested in the last 24 hours: {requested_today} TZS)."
            )
            row["status"] = "REJECTED"
            return _decide(
                "rejected", reason, "DAILY_LIMIT_EXCEEDED", already_requested_today=str(requested_today)
            )

        if not automation_enabled:
            if policy_version is None:
                reason = "Manual approval required: the automation policy could not be read."
                code = "AUTO_POLICY_UNAVAILABLE"
            else:
                reason = "Manual approval required: withdrawal automation is not enabled."
                code = "AUTO_POLICY_DISABLED"
        elif amount > auto_max:
            # `>` and not `>=`: the ceiling is inclusive, so a withdrawal
            # for exactly the maximum is eligible.
            reason = (
                f"Manual approval required: exceeds the {auto_max} TZS "
                "per-transaction limit for automatic processing."
            )
            code = "AUTO_AMOUNT_LIMIT_EXCEEDED"
        else:
            auto_today = _earlier_rows(auto_only=True)
            if auto_today + amount > auto_daily_limit:
                reason = (
                    f"Manual approval required: would exceed the {auto_daily_limit} TZS "
                    f"daily limit for automatic processing (already auto-processed today: {auto_today} TZS)."
                )
                code = "AUTO_ROLLING_LIMIT_EXCEEDED"
            else:
                reason = "Eligible: verified merchant, no open high-risk alerts, within auto-withdrawal limits."
                row["auto_approved"] = True
                return _decide("auto", reason, "AUTO_ELIGIBLE")

        return _decide("manual", reason, code)

    def _authorize_payout(self, payout_id, daily_limit) -> _Result:
        """Mirrors supabase/migrations/20261116100000_payouts_and_beneficiaries.sql.

        What it CANNOT mirror is the advisory lock, because this fake is
        single-threaded: the whole point of pg_advisory_xact_lock is that
        a second caller waits, and here there is never a second caller.
        So these tests prove the DECISION - which payouts the limit
        refuses, that a refusal reserves nothing, that a cancelled payout
        stays cancelled - and prove nothing about the race. The race
        needs real Postgres on two connections.

        The rolling-24h sum, the (created_at, id) tie-break, the statuses
        that count against the allowance, and the delegation to
        post_ledger_entries are all mirrored exactly, because each is a
        way the decision itself can be wrong.
        """
        from datetime import datetime, timedelta, timezone
        from decimal import Decimal

        payouts = self.table("payouts")._table
        row = next((r for r in payouts.rows if r["id"] == str(payout_id)), None)
        if row is None:
            return _Result({"outcome": "not_queued", "reason": "payout not found"})
        if row.get("status") != "queued":
            return _Result(
                {"outcome": "not_queued", "reason": f"payout is {row.get('status')}, not queued"}
            )

        def _finish(code: str, reason: str):
            row["status"] = "cancelled"
            row["failure_code"] = code
            row["failure_reason"] = reason
            row["completed_at"] = datetime.now(timezone.utc).isoformat()

        total_debit = Decimal(str(row["total_debit"]))
        already = Decimal(0)

        if daily_limit is not None:
            limit = Decimal(str(daily_limit))
            cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
            counts = ("queued", "processing", "needs_reconciliation", "successful")
            for other in payouts.rows:
                if other["id"] == row["id"]:
                    continue
                if other.get("merchant_id") != row.get("merchant_id"):
                    continue
                if other.get("environment") != row.get("environment"):
                    continue
                if other.get("status") not in counts:
                    continue
                created = other.get("created_at")
                if not created:
                    continue
                when = datetime.fromisoformat(str(created).replace("Z", "+00:00"))
                if when < cutoff:
                    continue
                # (created_at, id) < (row.created_at, row.id) - the same
                # tie-break the SQL uses, so two payouts created in the
                # same microsecond still have a deterministic order and
                # cannot both count themselves as earlier.
                if (str(created), other["id"]) >= (str(row["created_at"]), row["id"]):
                    continue
                already += Decimal(str(other["total_debit"]))

            if already + total_debit > limit:
                _finish(
                    "daily_limit_exceeded",
                    f"Would exceed the rolling 24-hour payout limit of {limit} "
                    f"(already sent: {already}).",
                )
                return _Result(
                    {
                        "outcome": "daily_limit",
                        "reason": f"limit {limit}, already {already}, this {total_debit}",
                        "already_today": str(already),
                    }
                )

        accounts = self.table("ledger_accounts")._table

        def _account(purpose: str):
            return next(
                (
                    a
                    for a in accounts.rows
                    if a.get("merchant_id") == row["merchant_id"]
                    and a.get("purpose") == purpose
                    and a.get("currency") == row["currency"]
                    and a.get("environment", "live") == row["environment"]
                ),
                None,
            )

        available = _account("payout_available")
        reserved = _account("payout_reserved")
        if available is None or reserved is None:
            _finish("insufficient_funds", "The payout wallet has never been funded.")
            return _Result({"outcome": "insufficient_funds", "reason": "no payout wallet"})

        # Claim the payout before reserving. Without this the row stays
        # `queued` with its funds already held, and a second call
        # reserves the same money again.
        row["status"] = "processing"

        # The transactions row the entries hang off, exactly as the SQL
        # does it. ledger_entries.transaction_id is a foreign key, so a
        # payout id will not do. gross is the whole wallet debit and net
        # is what the beneficiary receives: the real table has a
        # net = gross - fee check constraint, which this fake does not
        # enforce, so getting it wrong here is silent.
        transaction = self.table("transactions")._table.insert(
            {
                "merchant_id": row["merchant_id"],
                "reference": row["provider_reference"],
                "type": "payout",
                "method": "MOBILE_MONEY",
                "payout_id": row["id"],
                "gross_amount": str(total_debit),
                "fee_amount": str(row["fee_amount"]),
                "net_amount": str(row["amount"]),
                "currency": row["currency"],
                "status": "processing",
            }
        )

        try:
            self._post_ledger_entries(
                [
                    {
                        "transaction_id": transaction["id"],
                        "ledger_account_id": available["id"],
                        "direction": "debit",
                        "amount": str(total_debit),
                        "currency": row["currency"],
                        "description": "Reserved for payout",
                    },
                    {
                        "transaction_id": transaction["id"],
                        "ledger_account_id": reserved["id"],
                        "direction": "credit",
                        "amount": str(total_debit),
                        "currency": row["currency"],
                        "description": "Payout reservation held",
                    },
                ]
            )
        except Exception as exc:
            if "INSUFFICIENT_BALANCE" in str(exc):
                # The SQL does this insert inside the block the handler
                # rolls back, so a refusal leaves no transactions row.
                # Here the rollback has to be explicit.
                transactions = self.table("transactions")._table
                transactions.rows = [r for r in transactions.rows if r["id"] != transaction["id"]]
                _finish(
                    "insufficient_funds",
                    "Payout wallet balance could not cover this payout.",
                )
                return _Result({"outcome": "insufficient_funds", "reason": "balance check failed"})
            raise

        row["next_check_at"] = datetime.now(timezone.utc).isoformat()
        return _Result(
            {
                "outcome": "authorized",
                "reserved": str(total_debit),
                "already_today": str(already),
            }
        )

    def _finalize_payout(self, params: dict) -> _Result:
        """Mirrors supabase/migrations/20261206120200_atomic_payout_finalization.sql.

        Validates everything, then posts the entries (which raise before
        mutating anything), and only then touches the payout, the parent
        transaction and the outbox - so a refusal anywhere leaves all four
        unchanged, as the real single transaction does. The row lock is not
        mirrored (single-threaded); concurrency is covered by the real
        Postgres tests.
        """
        from datetime import datetime, timezone
        from decimal import Decimal

        outcome = params["p_outcome"]
        expected = params["p_expected_status"]
        entries = params.get("p_entries") or []
        if outcome not in ("successful", "failed"):
            raise Exception(f"finalize_payout: outcome must be successful or failed, not {outcome}")  # noqa: TRY002
        if expected not in ("processing", "needs_reconciliation"):
            raise Exception(f"finalize_payout: cannot finalize from {expected}")  # noqa: TRY002
        if not isinstance(entries, list) or not entries:
            raise Exception("finalize_payout: no ledger entries")  # noqa: TRY002

        payout_id = str(params["p_payout_id"])
        payout = next((r for r in self.table("payouts")._table.rows if r["id"] == payout_id), None)
        if payout is None:
            raise Exception(f"finalize_payout: payout {payout_id} not found")  # noqa: TRY002
        if payout.get("status") != expected:
            return _Result({"applied": False, "status": payout.get("status")})

        parents = [r for r in self.table("transactions")._table.rows if r.get("payout_id") == payout_id]
        if len(parents) != 1:
            raise Exception(  # noqa: TRY002
                f"finalize_payout: payout {payout_id} has {len(parents)} parent transactions, expected 1"
            )
        parent = parents[0]

        reserved = next(
            (
                a
                for a in self.table("ledger_accounts")._table.rows
                if a.get("merchant_id") == payout.get("merchant_id")
                and a.get("purpose") == "payout_reserved"
                and a.get("environment") == payout.get("environment")
                and a.get("currency") == payout.get("currency")
            ),
            None,
        )
        if reserved is None:
            raise Exception(f"finalize_payout: no payout_reserved account for payout {payout_id}")  # noqa: TRY002

        debits = credits = reserved_debit = Decimal("0")
        for entry in entries:
            if str(entry.get("transaction_id")) != parent["id"]:
                raise Exception("finalize_payout: entry is not on the payout's parent transaction")  # noqa: TRY002
            if (entry.get("currency") or "") != payout.get("currency"):
                raise Exception("finalize_payout: entry currency does not match payout currency")  # noqa: TRY002
            amount = Decimal(str(entry["amount"]))
            if amount <= 0:
                raise Exception("finalize_payout: entry amount must be positive")  # noqa: TRY002
            if entry.get("direction") == "debit":
                debits += amount
                if str(entry.get("ledger_account_id")) != reserved["id"]:
                    raise Exception("finalize_payout: a payout may only debit its own reserve")  # noqa: TRY002
                reserved_debit += amount
            elif entry.get("direction") == "credit":
                credits += amount
            else:
                raise Exception(f"finalize_payout: unknown direction {entry.get('direction')}")  # noqa: TRY002
        if debits != credits:
            raise Exception(f"finalize_payout: entries do not balance ({debits} <> {credits})")  # noqa: TRY002
        if reserved_debit != Decimal(str(payout["total_debit"])):
            raise Exception(  # noqa: TRY002
                f"finalize_payout: reserve debit {reserved_debit} does not equal total_debit {payout['total_debit']}"
            )

        self._post_ledger_entries(entries)

        parent["status"] = outcome
        changes = params.get("p_payout_changes") or {}
        now = datetime.now(timezone.utc).isoformat()
        payout["status"] = outcome
        for key in ("provider_transid", "provider_raw_response", "failure_code", "failure_reason"):
            if key in changes:
                payout[key] = changes[key]
        payout["completed_at"] = now
        payout["next_check_at"] = None
        payout["updated_at"] = now

        merchant = next(
            (m for m in self.table("merchants")._table.rows if m["id"] == payout.get("merchant_id")), None
        ) or {}
        url = merchant.get("webhook_url")
        subscribed = merchant.get("webhook_subscribed_events")
        event_name = params["p_event_name"]
        event_id = None
        if not url or not str(url).strip():
            webhook = "no_webhook_url"
        elif subscribed and event_name not in subscribed:
            webhook = "not_subscribed"
        else:
            row = self.table("webhook_events")._table.insert(
                {
                    "merchant_id": payout.get("merchant_id"),
                    "event_name": event_name,
                    "payload": {
                        "event": event_name,
                        "merchant_code": merchant.get("merchant_code"),
                        **(params.get("p_event_payload") or {}),
                        "status": payout["status"],
                        "failure_code": payout.get("failure_code"),
                        "failure_reason": payout.get("failure_reason"),
                    },
                    "target_url": url,
                    "status": "pending",
                    "attempts": 0,
                }
            )
            event_id = row.get("id")
            webhook = "queued"

        return _Result(
            {
                "applied": True,
                "status": payout["status"],
                "transaction_id": parent["id"],
                "webhook": webhook,
                "webhook_event_id": event_id,
                "payout": dict(payout),
            }
        )

    def _post_ledger_entries(self, entries: list[dict]) -> _Result:
        """Mirrors supabase/migrations/20260814130002_post_ledger_entries_function.sql,
        20260814140001_post_ledger_entries_balance_check.sql,
        20260828020000_post_ledger_entries_balance_snapshot.sql, and
        20261116090000_payout_wallet_ledger_accounts.sql: inserts
        each entry (with its own balance_before/after snapshot) and updates
        its account's cached balance, using the same asset/expense-vs-
        liability/equity/revenue sign convention, and rejects the *whole*
        batch — nothing inserted, nothing updated — if it would take a
        merchant_wallet balance negative.

        Two-phase (validate every resulting balance, and capture each
        entry's before/after snapshot, before mutating anything) to mirror
        the real function's atomicity: a Postgres exception partway through
        rolls back the entire transaction, not just the entry that tripped
        it. Entries are walked in order so an account touched twice in the
        same batch sees the first entry's effect reflected in the second's
        balance_before — exactly like the real function's sequential loop.
        """
        accounts_table = self.table("ledger_accounts")._table

        # ledger_entries.transaction_id REFERENCES transactions(id). The
        # fake does not enforce foreign keys generally, and that gap hid a
        # real bug: authorize_payout posted entries against the PAYOUT id,
        # which is not a transactions id. Twenty-eight tests passed; the
        # first call against Postgres would have failed on the constraint.
        # Enforced here rather than everywhere because this is the table
        # where a dangling parent means money with no record behind it.
        # Scanned with an early exit rather than by materialising every
        # transactions id: a batch names one or two, while the table can
        # hold thousands by the end of a long test, and building that set
        # on every posting put eight minutes on the suite.
        needed = {str(e.get("transaction_id")) for e in entries}
        found: set[str] = set()
        for parent in self.table("transactions")._table.rows:
            if parent["id"] in needed:
                found.add(parent["id"])
                if len(found) == len(needed):
                    break
        missing = needed - found
        if missing:
            raise Exception(  # noqa: TRY002 - mirrors a raw Postgres FK error
                'insert or update on table "ledger_entries" violates foreign key '
                'constraint "ledger_entries_transaction_id_fkey". '
                f"Key (transaction_id)=({min(missing)}) is not present in table "
                '"transactions".'
            )

        running_balances: dict[str, Decimal] = {}
        snapshots: list[tuple[Decimal | None, Decimal | None]] = []
        for entry in entries:
            account = next((a for a in accounts_table.rows if a["id"] == entry["ledger_account_id"]), None)
            if account is None:
                snapshots.append((None, None))
                continue
            account_id = account["id"]
            current = running_balances.get(account_id, Decimal(str(account.get("balance") or "0")))
            amount = Decimal(str(entry["amount"]))
            increases_on_debit = account.get("account_type") in ("asset", "expense")
            is_debit = entry["direction"] == "debit"
            delta = amount if (is_debit == increases_on_debit) else -amount
            new_balance = current + delta
            if account.get("purpose") in _NO_NEGATIVE_PURPOSES and new_balance < 0:
                raise Exception(  # noqa: TRY002 - mirrors a raw postgrest/Postgres error, see services/ledger.py
                    f"INSUFFICIENT_BALANCE: account {account_id} ({account.get('purpose')}) "
                    f"balance {current} cannot cover a {entry['direction']} of {amount} "
                    f"(would be {new_balance})"
                )
            running_balances[account_id] = new_balance
            snapshots.append((current, new_balance))

        entries_table = self.table("ledger_entries")._table
        inserted = []
        for entry, (balance_before, balance_after) in zip(entries, snapshots, strict=True):
            payload = dict(entry)
            payload["balance_before"] = str(balance_before) if balance_before is not None else None
            payload["balance_after"] = str(balance_after) if balance_after is not None else None
            row = entries_table.insert(payload)
            account = next((a for a in accounts_table.rows if a["id"] == entry["ledger_account_id"]), None)
            if account is not None and account["id"] in running_balances:
                account["balance"] = str(running_balances[account["id"]])
            inserted.append(row)

        return _Result(inserted)
