"""Double-entry ledger posting for successful collections/disbursements.

Every posting here traces back to a transactions row and is enforced
balanced (debits == credits per transaction_id) by a deferred constraint
trigger in the database itself — see
supabase/migrations/20260814090013_ledger_entries.sql. This module just has
to get the debit/credit split right; the database refuses to commit if it
doesn't.
"""

import logging
import uuid
from datetime import date, datetime
from decimal import Decimal

from supabase import Client

logger = logging.getLogger("infinity.ledger")

from app.core.cache import invalidate_merchant_display
from app.core.errors import InsufficientBalanceError
from app.core.pagination import PaginationParams
from app.core.time import dar_es_salaam_day_bounds_utc
from app.services.crud import (
    execute_maybe_single,
    fetch_in_chunks,
    get_by_id,
    insert_row,
)
from app.services.customer_lookup import customer_phones_for_collections


def _get_or_create_ledger_account(
    client: Client,
    *,
    merchant_id: uuid.UUID | None,
    purpose: str,
    account_type: str,
    currency: str,
    environment: str = "live",
) -> uuid.UUID:
    """`environment` defaults to 'live' so every pre-existing caller keeps
    resolving the account it always did - that is what the backfill in
    20261116090000 set every existing row to, and it is accurate: sandbox
    collections have never reached the ledger. Only the payout wallet
    passes it explicitly, because a sandbox payout wallet must hold a
    balance to be testable and must not be the live one."""
    query = (
        client.table("ledger_accounts")
        .select("id")
        .eq("purpose", purpose)
        .eq("currency", currency)
        .eq("environment", environment)
    )
    query = query.eq("merchant_id", str(merchant_id)) if merchant_id else query.is_("merchant_id", "null")
    existing = execute_maybe_single(query.maybe_single())

    if existing:
        return uuid.UUID(existing["id"])

    try:
        row = insert_row(
            client,
            "ledger_accounts",
            {
                "merchant_id": str(merchant_id) if merchant_id else None,
                "name": _account_name(purpose, merchant_id),
                "account_type": account_type,
                "purpose": purpose,
                "currency": currency,
                "environment": environment,
                "balance": "0",
            },
        )
    except Exception:
        # Lost a race with a concurrent get-or-create for the same account —
        # the unique index on ledger_accounts guarantees only one row can
        # exist, so re-fetch rather than fail the whole request.
        existing = execute_maybe_single(query.maybe_single())
        if existing:
            return uuid.UUID(existing["id"])
        raise

    return uuid.UUID(row["id"])


def _account_name(purpose: str, merchant_id: uuid.UUID | None) -> str:
    label = purpose.replace("_", " ").title()
    return f"{label} ({merchant_id})" if merchant_id else f"{label} (Platform)"


def _invalidate_display_after_ledger_write(merchant_id: uuid.UUID) -> None:
    """Every ledger write changes what the merchant's dashboard should
    say, so every ledger write drops their cached display.

    Called from the five public posting functions rather than from
    _post_entries, which does not know whose money it is moving.

    Freshness only. invalidate_merchant_display cannot raise, and nothing
    about the correctness of a ledger write depends on it succeeding - a
    failed invalidation means a figure is up to twenty seconds stale, not
    that money was handled wrongly.
    """
    invalidate_merchant_display(merchant_id)


def invalidate_display_after_finalization(merchant_id: uuid.UUID) -> None:
    """For payout_dispatch: finalize_payout posts its ledger entries inside
    the database, so no posting function here ran to drop the display.
    Kept in this module so the cache import stays out of the payout path
    (tests/test_cache_never_reaches_money.py)."""
    _invalidate_display_after_ledger_write(merchant_id)


def _post_entries(client: Client, entries: list[dict]) -> list[dict]:
    """Posts a batch of ledger_entries and updates each account's cached
    balance atomically, via the post_ledger_entries Postgres function —
    supabase-py can't wrap multiple inserts/updates in one client-side
    transaction, and the deferred debits=credits trigger needs the whole
    batch to land in a single transaction to check correctly. The same
    function also rejects the whole batch, atomically, if it would take a
    merchant_wallet balance negative — see
    supabase/migrations/20260814140001_post_ledger_entries_balance_check.sql.

    Returns the inserted rows exactly as the database wrote them — each one
    carries its own balance_before/balance_after snapshot (see
    supabase/migrations/20260828020000_post_ledger_entries_balance_snapshot.sql),
    captured atomically under the same row lock used for the balance-check
    above, not re-derived here. Callers use this to denormalize the
    merchant-wallet leg's snapshot onto the transactions row — see
    _record_wallet_snapshot below.
    """
    try:
        result = client.rpc("post_ledger_entries", {"p_entries": entries}).execute()
    except InsufficientBalanceError:
        raise
    except Exception as exc:
        if "INSUFFICIENT_BALANCE" in str(exc):
            raise InsufficientBalanceError("Insufficient balance for this operation") from exc
        raise
    return result.data or []


def wallet_balance_after(posted_entries: list[dict], wallet_account_id: uuid.UUID) -> Decimal | None:
    """The merchant wallet's balance immediately after this posting.

    Read from the posted ledger_entries row, which post_ledger_entries()
    wrote under the same row lock as the balance check
    (20260828020000) - so it is the balance after *this* posting, not
    whatever the wallet holds by the time anyone asks.

    That distinction is the whole reason this exists. The merchant SMS
    quotes a closing balance, and a later withdrawal or a second payment
    must not change the number in a message already composed. It is also
    deliberately not transactions.balance_after, which that column's own
    migration documents as tracking the most recent posting and therefore
    being rewritten by a reversal.

    None for a posting with no merchant-wallet leg, or for an entry
    predating the snapshot columns. Callers must treat None as "not
    available" and never substitute a current balance.
    """
    entry = next(
        (e for e in posted_entries if e.get("ledger_account_id") == str(wallet_account_id)), None
    )
    if not entry or entry.get("balance_after") is None:
        return None
    return Decimal(str(entry["balance_after"]))


def committed_wallet_balance_after(
    client: Client, *, transaction_id: uuid.UUID, merchant_id: uuid.UUID, currency: str
) -> Decimal | None:
    """The merchant wallet balance this transaction's posting produced,
    read back from the committed ledger entry.

    The counterpart to wallet_balance_after above, for callers who were
    not the ones who posted. A withdrawal needs this: the wallet is
    debited at *approval*, when funds are reserved
    (_reserve_and_run_disbursement_provider), and the confirmation
    message is composed later, when the provider confirms the payout. By
    then the balance that withdrawal produced exists only on the entry.

    Deliberately reads ledger_entries, not transactions.balance_after.
    That column is documented (20260828030000) as tracking the *most
    recent* posting for a transaction, so a later reversal rewrites it;
    the ledger entry is immutable and append-only.

    Returns None when there is no wallet leg or no snapshot on it -
    callers must treat that as "not available" and never substitute a
    current balance, which would be the balance at send time rather than
    the balance this movement produced.
    """
    try:
        account_id = _get_or_create_ledger_account(
            client,
            merchant_id=merchant_id,
            purpose="merchant_wallet",
            account_type="liability",
            currency=currency,
        )
        rows = (
            client.table("ledger_entries")
            .select("balance_after,direction,created_at")
            .eq("transaction_id", str(transaction_id))
            .eq("ledger_account_id", str(account_id))
            .order("created_at")
            .execute()
            .data
            or []
        )
    except Exception:  # noqa: BLE001 — a display figure never breaks a payout
        logger.warning("wallet_snapshot_unavailable transaction_id=%s", transaction_id)
        return None

    for row in rows:
        if row.get("balance_after") is not None:
            return Decimal(str(row["balance_after"]))
    return None


def _record_wallet_snapshot(
    client: Client,
    *,
    transaction_id: uuid.UUID,
    wallet_account_id: uuid.UUID,
    posted_entries: list[dict],
) -> None:
    """Denormalizes the merchant-wallet leg's balance_before/after/direction
    (captured atomically by _post_entries, above) onto the transactions row,
    so the merchant/admin Transactions views can display it without an
    extra join per row. Best-effort by design: if this update fails for any
    reason, the authoritative snapshot still exists on the ledger_entries
    row itself (immutable, already committed) — a transactions row simply
    falls back to showing "not available" for these three fields rather
    than blocking the financial posting that already succeeded."""
    wallet_entry = next(
        (e for e in posted_entries if e.get("ledger_account_id") == str(wallet_account_id)), None
    )
    if not wallet_entry:
        return
    try:
        client.table("transactions").update(
            {
                "balance_before": wallet_entry.get("balance_before"),
                "balance_after": wallet_entry.get("balance_after"),
                "direction": wallet_entry.get("direction"),
            }
        ).eq("id", str(transaction_id)).execute()
    except Exception:  # noqa: BLE001, S110 — display-only denormalization, never blocks a posting
        pass


def get_wallet_balance(client: Client, *, merchant_id: uuid.UUID, currency: str) -> Decimal:
    """The merchant's current available balance — used to validate a
    disbursement up front, before even creating its row. Not itself the
    race-proof check (two concurrent reads can both see the same balance);
    that guarantee comes from post_ledger_entries' atomic check at actual
    deduction time, this is just for a fast, friendly rejection."""
    account_id = _get_or_create_ledger_account(
        client, merchant_id=merchant_id, purpose="merchant_wallet", account_type="liability", currency=currency
    )
    account = get_by_id(client, "ledger_accounts", account_id)
    return Decimal(str(account["balance"])) if account else Decimal(0)


def _parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _wallet_ledger_entries(
    client: Client,
    *,
    merchant_id: uuid.UUID,
    currency: str,
    start_date: date | None = None,
    end_date: date | None = None,
) -> list[dict]:
    """Every ledger_entries row for the merchant's wallet account, newest
    first, with a per-row balance_after computed here — ledger_entries
    itself stores no running balance (only ledger_accounts.balance, the
    current cached total; see supabase/migrations/20260814090012_ledger_accounts.sql).
    Credits increase the wallet, debits decrease it (a `merchant_wallet`
    row is a liability account) — same sign convention already used by
    post_collection_entries/post_disbursement_entries/reverse_disbursement_entries
    above.

    Always replays the COMPLETE, unfiltered history first to compute
    correct running balances, then applies start_date/end_date afterward —
    filtering before the replay would make the first entry inside the
    window look like it opened at balance 0, which is wrong. Fetches
    everything before paginating in Python — acceptable at merchant-portal
    scale, the same tradeoff app/services/merchant_overview.py already
    makes; revisit with a real query/materialized view if this ever needs
    to scale past that.

    Joins each entry onto its transactions row (type/reference/provider_
    reference/method/fee_amount/net_amount/status) for the Wallet Ledger's
    audit columns — batched in one query, not per-row.

    The customer's phone comes through a second hop, transactions.collection_id
    -> collections.customer_phone, resolved on read rather than copied onto
    ledger_entries at posting time. Two reasons. Writing it would mean
    changing post_ledger_entries (see supabase/migrations/
    20260828020000_post_ledger_entries_balance_snapshot.sql), which is the
    function that also performs the balance check and snapshot — the single
    riskiest piece of SQL in the system, for a field that is presentational.
    And a copy can drift from the collection it was copied from, whereas
    collections is already the record of who paid. Reading it also means
    every historic entry shows a phone immediately, with no backfill.

    Null for anything that is not a customer collection — a withdrawal has
    no paying customer, and a DYNAMIC_QR scan has no phone to capture.
    Never guessed."""
    account_id = _get_or_create_ledger_account(
        client, merchant_id=merchant_id, purpose="merchant_wallet", account_type="liability", currency=currency
    )
    entries = (
        client.table("ledger_entries")
        .select("*")
        .eq("ledger_account_id", str(account_id))
        .order("created_at", desc=False)
        .execute()
        .data
        or []
    )

    # Chunked, because this list grows with the merchant's whole trading
    # history and `.in_()` is rendered into the URL. At 883 entries the
    # single-request version produced a 32,750-character URL, which the
    # server in front of PostgREST refused outright - so the Wallet Ledger
    # returned 500 for exactly the merchants who had used the platform
    # most. See fetch_in_chunks.
    txn_rows = fetch_in_chunks(
        lambda batch: client.table("transactions").select("*").in_("id", batch),
        {e["transaction_id"] for e in entries if e.get("transaction_id")},
    )
    transactions_by_id: dict[str, dict] = {t["id"]: t for t in txn_rows}

    # Second hop for the customer's phone. Batched the same way, and only for
    # the transactions that actually reference a collection — withdrawals
    # never will.
    customer_phone_by_collection = customer_phones_for_collections(
        client, {t["collection_id"] for t in transactions_by_id.values() if t.get("collection_id")}
    )

    running = Decimal(0)
    enriched = []
    for entry in entries:
        amount = Decimal(str(entry["amount"]))
        opening = running
        running += amount if entry["direction"] == "credit" else -amount
        # Newer rows already carry their own balance_before/after, captured
        # atomically at posting time (see
        # supabase/migrations/20260828020000_post_ledger_entries_balance_snapshot.sql)
        # — prefer those; older rows (posted before that column existed)
        # fall back to this replay, which is exactly as reliable since
        # ledger_entries is immutable and this scans the complete history.
        balance_before = entry.get("balance_before")
        balance_after = entry.get("balance_after")
        txn = transactions_by_id.get(entry.get("transaction_id")) or {}
        enriched.append(
            {
                "id": entry["id"],
                "transaction_id": entry.get("transaction_id"),
                "date": entry["created_at"],
                "description": entry.get("description"),
                "direction": entry["direction"],
                "amount": str(amount),
                "balance_before": str(balance_before) if balance_before is not None else str(opening),
                "balance_after": str(balance_after) if balance_after is not None else str(running),
                "type": txn.get("type"),
                "reference": txn.get("reference"),
                "provider_reference": txn.get("provider_reference"),
                "method": txn.get("method"),
                "fee_amount": txn.get("fee_amount"),
                "net_amount": txn.get("net_amount"),
                "status": txn.get("status"),
                "customer_phone": customer_phone_by_collection.get(txn.get("collection_id")),
            }
        )
    enriched.reverse()  # newest first, matching every other list endpoint's convention

    start_utc, end_utc = dar_es_salaam_day_bounds_utc(start_date, end_date)
    if start_utc is not None or end_utc is not None:
        enriched = [
            e
            for e in enriched
            if (start_utc is None or _parse_iso(e["date"]) >= start_utc)
            and (end_utc is None or _parse_iso(e["date"]) < end_utc)
        ]

    return enriched


def list_wallet_ledger(
    client: Client,
    *,
    merchant_id: uuid.UUID,
    currency: str,
    pagination: PaginationParams,
    start_date: date | None = None,
    end_date: date | None = None,
) -> tuple[list[dict], int]:
    enriched = _wallet_ledger_entries(
        client, merchant_id=merchant_id, currency=currency, start_date=start_date, end_date=end_date
    )
    total = len(enriched)
    page = enriched[pagination.start : pagination.end + 1]
    return page, total


def export_wallet_ledger_rows(
    client: Client,
    *,
    merchant_id: uuid.UUID,
    currency: str,
    start_date: date | None = None,
    end_date: date | None = None,
) -> list[dict]:
    """Same rows list_wallet_ledger's callers page through, but complete
    and unpaginated — for a one-shot Excel export of the whole filtered
    range."""
    return _wallet_ledger_entries(
        client, merchant_id=merchant_id, currency=currency, start_date=start_date, end_date=end_date
    )


def post_collection_entries(
    client: Client,
    *,
    transaction_id: uuid.UUID,
    merchant_id: uuid.UUID,
    gross_amount: Decimal,
    fee_amount: Decimal,
    net_amount: Decimal,
    currency: str,
) -> Decimal | None:
    """A customer's payment lands in InfinityPay's settlement account; the
    merchant's wallet balance grows by the net amount, and the fee becomes
    platform revenue. Debit (settlement_clearing) == credits (wallet + fee).

    Returns the merchant wallet's balance immediately after this posting,
    or None if it was not captured. Nothing financial depends on the
    return value - it exists so the merchant's SMS alert can quote a
    closing balance that belongs to this transaction.
    """
    settlement_account_id = _get_or_create_ledger_account(
        client, merchant_id=None, purpose="settlement_clearing", account_type="asset", currency=currency
    )
    wallet_account_id = _get_or_create_ledger_account(
        client,
        merchant_id=merchant_id,
        purpose="merchant_wallet",
        account_type="liability",
        currency=currency,
    )

    entries = [
        {
            "transaction_id": str(transaction_id),
            "ledger_account_id": str(settlement_account_id),
            "direction": "debit",
            "amount": str(gross_amount),
            "currency": currency,
            "description": "Customer payment received into settlement",
        },
        {
            "transaction_id": str(transaction_id),
            "ledger_account_id": str(wallet_account_id),
            "direction": "credit",
            "amount": str(net_amount),
            "currency": currency,
            "description": "Merchant wallet credited (net of fee)",
        },
    ]

    if fee_amount > 0:
        revenue_account_id = _get_or_create_ledger_account(
            client, merchant_id=None, purpose="platform_revenue", account_type="revenue", currency=currency
        )
        entries.append(
            {
                "transaction_id": str(transaction_id),
                "ledger_account_id": str(revenue_account_id),
                "direction": "credit",
                "amount": str(fee_amount),
                "currency": currency,
                "description": "Platform fee revenue",
            }
        )

    posted = _post_entries(client, entries)
    _record_wallet_snapshot(
        client, transaction_id=transaction_id, wallet_account_id=wallet_account_id, posted_entries=posted
    )
    _invalidate_display_after_ledger_write(merchant_id)
    # Returned, not stored anywhere new: the merchant SMS needs the
    # balance *this* posting produced, and the only place it exists
    # untouched is the row we just wrote.
    return wallet_balance_after(posted, wallet_account_id)


def post_disbursement_entries(
    client: Client,
    *,
    transaction_id: uuid.UUID,
    merchant_id: uuid.UUID,
    amount: Decimal,
    currency: str,
    fee_amount: Decimal = Decimal(0),
) -> None:
    """A payout draws down the merchant's wallet by `amount + fee_amount`
    (the total reserved), sends `amount` out through InfinityPay's
    settlement account to the recipient, and books `fee_amount` (when > 0)
    as platform revenue — the withdrawal-side mirror of
    post_collection_entries' existing fee leg. Debit (wallet) == credits
    (settlement + revenue)."""
    wallet_account_id = _get_or_create_ledger_account(
        client,
        merchant_id=merchant_id,
        purpose="merchant_wallet",
        account_type="liability",
        currency=currency,
    )
    settlement_account_id = _get_or_create_ledger_account(
        client, merchant_id=None, purpose="settlement_clearing", account_type="asset", currency=currency
    )

    entries = [
        {
            "transaction_id": str(transaction_id),
            "ledger_account_id": str(wallet_account_id),
            "direction": "debit",
            "amount": str(amount + fee_amount),
            "currency": currency,
            "description": "Merchant wallet debited for payout + fees",
        },
        {
            "transaction_id": str(transaction_id),
            "ledger_account_id": str(settlement_account_id),
            "direction": "credit",
            "amount": str(amount),
            "currency": currency,
            "description": "Payout disbursed from settlement",
        },
    ]

    if fee_amount > 0:
        revenue_account_id = _get_or_create_ledger_account(
            client, merchant_id=None, purpose="platform_revenue", account_type="revenue", currency=currency
        )
        entries.append(
            {
                "transaction_id": str(transaction_id),
                "ledger_account_id": str(revenue_account_id),
                "direction": "credit",
                "amount": str(fee_amount),
                "currency": currency,
                "description": "Withdrawal fee revenue",
            }
        )

    posted = _post_entries(client, entries)
    _record_wallet_snapshot(
        client, transaction_id=transaction_id, wallet_account_id=wallet_account_id, posted_entries=posted
    )
    _invalidate_display_after_ledger_write(merchant_id)


def post_refund_entry(
    client: Client,
    *,
    transaction_id: uuid.UUID,
    merchant_id: uuid.UUID,
    amount: Decimal,
    currency: str,
) -> None:
    """A refund draws down the merchant's wallet back out through
    settlement, same shape as post_disbursement_entries — the difference is
    only in which transactions row it's posted against (a new type='refund'
    row, not the original collection's, so each transaction_id's own
    debits/credits still balance independently). See
    app/services/disputes_service.py.update_refund_status()."""
    wallet_account_id = _get_or_create_ledger_account(
        client,
        merchant_id=merchant_id,
        purpose="merchant_wallet",
        account_type="liability",
        currency=currency,
    )
    settlement_account_id = _get_or_create_ledger_account(
        client, merchant_id=None, purpose="settlement_clearing", account_type="asset", currency=currency
    )

    entries = [
        {
            "transaction_id": str(transaction_id),
            "ledger_account_id": str(wallet_account_id),
            "direction": "debit",
            "amount": str(amount),
            "currency": currency,
            "description": "Merchant wallet debited for refund",
        },
        {
            "transaction_id": str(transaction_id),
            "ledger_account_id": str(settlement_account_id),
            "direction": "credit",
            "amount": str(amount),
            "currency": currency,
            "description": "Refund returned to customer via settlement",
        },
    ]

    posted = _post_entries(client, entries)
    _record_wallet_snapshot(
        client, transaction_id=transaction_id, wallet_account_id=wallet_account_id, posted_entries=posted
    )
    _invalidate_display_after_ledger_write(merchant_id)


def reverse_collection_entries(
    client: Client,
    *,
    transaction_id: uuid.UUID,
    merchant_id: uuid.UUID,
    gross_amount: Decimal,
    fee_amount: Decimal,
    net_amount: Decimal,
    currency: str,
) -> None:
    """The opposite of post_collection_entries(), against the *same*
    transaction_id (same convention as reverse_disbursement_entries below)
    — for a collection that was already marked successful and credited,
    then later reported reversed/rejected by the provider (e.g. Selcom
    reversing an M-Pesa "own till" payment after the fact). Unlike
    reverse_disbursement_entries, this *debits* the wallet, so it can
    raise InsufficientBalanceError if the merchant no longer has the
    funds available (already withdrawn) — callers must handle that case
    explicitly rather than letting it crash the caller."""
    settlement_account_id = _get_or_create_ledger_account(
        client, merchant_id=None, purpose="settlement_clearing", account_type="asset", currency=currency
    )
    wallet_account_id = _get_or_create_ledger_account(
        client,
        merchant_id=merchant_id,
        purpose="merchant_wallet",
        account_type="liability",
        currency=currency,
    )

    entries = [
        {
            "transaction_id": str(transaction_id),
            "ledger_account_id": str(wallet_account_id),
            "direction": "debit",
            "amount": str(net_amount),
            "currency": currency,
            "description": "Merchant wallet credit reversed (collection reversed by provider)",
        },
        {
            "transaction_id": str(transaction_id),
            "ledger_account_id": str(settlement_account_id),
            "direction": "credit",
            "amount": str(gross_amount),
            "currency": currency,
            "description": "Settlement clearing reversed (collection reversed by provider)",
        },
    ]

    if fee_amount > 0:
        revenue_account_id = _get_or_create_ledger_account(
            client, merchant_id=None, purpose="platform_revenue", account_type="revenue", currency=currency
        )
        entries.append(
            {
                "transaction_id": str(transaction_id),
                "ledger_account_id": str(revenue_account_id),
                "direction": "debit",
                "amount": str(fee_amount),
                "currency": currency,
                "description": "Platform fee revenue reversed (collection reversed by provider)",
            }
        )

    posted = _post_entries(client, entries)
    _record_wallet_snapshot(
        client, transaction_id=transaction_id, wallet_account_id=wallet_account_id, posted_entries=posted
    )
    _invalidate_display_after_ledger_write(merchant_id)


def reverse_disbursement_entries(
    client: Client,
    *,
    transaction_id: uuid.UUID,
    merchant_id: uuid.UUID,
    amount: Decimal,
    currency: str,
    fee_amount: Decimal = Decimal(0),
) -> None:
    """Reverses a disbursement reservation that didn't go through: the
    opposite entries against the *same* transaction_id (full amount +
    fee_amount credited back to the wallet), so the transaction nets to
    zero — exactly what a reserved-then-failed payout should look like in
    the ledger. Crediting the wallet back only increases its balance, so
    this never trips the insufficient-balance guard."""
    wallet_account_id = _get_or_create_ledger_account(
        client,
        merchant_id=merchant_id,
        purpose="merchant_wallet",
        account_type="liability",
        currency=currency,
    )
    settlement_account_id = _get_or_create_ledger_account(
        client, merchant_id=None, purpose="settlement_clearing", account_type="asset", currency=currency
    )

    entries = [
        {
            "transaction_id": str(transaction_id),
            "ledger_account_id": str(wallet_account_id),
            "direction": "credit",
            "amount": str(amount + fee_amount),
            "currency": currency,
            "description": "Merchant wallet reservation reversed (payout failed)",
        },
        {
            "transaction_id": str(transaction_id),
            "ledger_account_id": str(settlement_account_id),
            "direction": "debit",
            "amount": str(amount),
            "currency": currency,
            "description": "Settlement clearing reversed (payout failed)",
        },
    ]

    if fee_amount > 0:
        revenue_account_id = _get_or_create_ledger_account(
            client, merchant_id=None, purpose="platform_revenue", account_type="revenue", currency=currency
        )
        entries.append(
            {
                "transaction_id": str(transaction_id),
                "ledger_account_id": str(revenue_account_id),
                "direction": "debit",
                "amount": str(fee_amount),
                "currency": currency,
                "description": "Withdrawal fee revenue reversed (payout failed)",
            }
        )

    posted = _post_entries(client, entries)
    _record_wallet_snapshot(
        client, transaction_id=transaction_id, wallet_account_id=wallet_account_id, posted_entries=posted
    )
    _invalidate_display_after_ledger_write(merchant_id)


# --- Prefunded Payout Wallet ------------------------------------------------
#
# A second pocket, deliberately not a flag on the first. Collections money
# lives in `merchant_wallet` and is what Withdrawals spend; payout money
# lives in `payout_available` and is what the Disbursement API spends. They
# are different ledger accounts so the two paths can never reach the same
# shilling, and so a payout key that is compromised cannot drain a
# merchant's collections.
#
# `payout_reserved` holds funds committed to a payout that has not settled.
# Money sits there for exactly as long as the outcome is unknown, which is
# why nothing releases it on a timeout - see the worker.
#
# All three balances are protected against going negative by
# post_ledger_entries itself (20261116090000), under the same row lock the
# collections wallet has always had. The checks in this module are the
# fast, friendly rejection; that function is what makes them safe when two
# requests arrive at once.

PAYOUT_AVAILABLE = "payout_available"
PAYOUT_RESERVED = "payout_reserved"


def _payout_account(
    client: Client, *, merchant_id: uuid.UUID, purpose: str, currency: str, environment: str
) -> uuid.UUID:
    return _get_or_create_ledger_account(
        client,
        merchant_id=merchant_id,
        purpose=purpose,
        account_type="liability",
        currency=currency,
        environment=environment,
    )


def get_payout_wallet_balances(
    client: Client, *, merchant_id: uuid.UUID, currency: str, environment: str
) -> tuple[Decimal, Decimal]:
    """(available, reserved) for this merchant's payout wallet.

    Read straight off the cached balances, the same way get_wallet_balance
    does. Both accounts are created on first read: a merchant who has
    never funded a payout wallet has one showing zero rather than an
    error, which is what the dashboard card needs.
    """
    balances = []
    for purpose in (PAYOUT_AVAILABLE, PAYOUT_RESERVED):
        account_id = _payout_account(
            client, merchant_id=merchant_id, purpose=purpose, currency=currency, environment=environment
        )
        account = get_by_id(client, "ledger_accounts", account_id)
        balances.append(Decimal(str(account["balance"])) if account else Decimal(0))
    return balances[0], balances[1]


def post_payout_wallet_funding(
    client: Client,
    *,
    transaction_id: uuid.UUID,
    merchant_id: uuid.UUID,
    amount: Decimal,
    currency: str,
    environment: str,
) -> list[dict]:
    """Move settled funds from Collections into the Payout Wallet.

    Both legs are in `environment`. A sandbox payout wallet is funded
    from a sandbox Collections balance and a live one from the live
    balance; the two never cross. See the note on the debit leg below for
    what went wrong when only the credit carried the environment.

    Debit merchant_wallet, credit payout_available. Both are the
    merchant's own liability accounts, so this is a transfer between two
    of their pockets and the platform's position is unchanged - there is
    no fee leg and no revenue leg, and inventing one here would overstate
    platform revenue on money that has not been paid out yet. The fee is
    charged when a payout actually settles, in post_payout_settlement.

    The debit goes through the same locked, no-negative check that a
    withdrawal does, against the same account. That is what stops a
    merchant funding a payout wallet with money a concurrent withdrawal
    is already spending: whichever posting reaches the row lock second
    sees the reduced balance and is rejected outright.
    """
    if environment == "live":
        # Real money: the merchant's own settled Collections balance, and
        # the same locked no-negative check a withdrawal gets.
        source_account_id = _get_or_create_ledger_account(
            client,
            merchant_id=merchant_id,
            purpose="merchant_wallet",
            account_type="liability",
            currency=currency,
            environment="live",
        )
    else:
        # Play money, minted against the platform sandbox float.
        #
        # This leg used to fall through to the live merchant_wallet,
        # because it passed no environment and the default is 'live'. The
        # credit went to the sandbox payout wallet and the debit came out
        # of real settled shillings - money the merchant could no longer
        # withdraw, moved into a wallet whose payouts are make-believe,
        # with no route back.
        #
        # sandbox_float is not in the no-negative guard, by design: it
        # goes more negative with every shilling of play money minted,
        # and that balance is exactly how much sandbox money exists.
        source_account_id = _get_or_create_ledger_account(
            client,
            merchant_id=None,
            purpose="sandbox_float",
            account_type="equity",
            currency=currency,
            environment=environment,
        )
    payout_account_id = _payout_account(
        client, merchant_id=merchant_id, purpose=PAYOUT_AVAILABLE, currency=currency, environment=environment
    )

    posted = _post_entries(
        client,
        [
            {
                "transaction_id": str(transaction_id),
                "ledger_account_id": str(source_account_id),
                "direction": "debit",
                "amount": str(amount),
                "currency": currency,
                "description": (
                    "Transferred to payout wallet"
                    if environment == "live"
                    else "Sandbox payout wallet funded with test money"
                ),
            },
            {
                "transaction_id": str(transaction_id),
                "ledger_account_id": str(payout_account_id),
                "direction": "credit",
                "amount": str(amount),
                "currency": currency,
                "description": (
                    "Payout wallet funded from collections"
                    if environment == "live"
                    else "Sandbox payout wallet funded with test money"
                ),
            },
        ],
    )
    # Only a live transfer has a merchant-wallet leg to denormalize. In
    # sandbox the debit is the platform float, which is nobody's balance
    # and has no business appearing on a merchant's transaction row - the
    # helper finds no matching leg and returns, which is the right
    # outcome, but passing the float id would have been asking it to.
    if environment == "live":
        _record_wallet_snapshot(
            client, transaction_id=transaction_id, wallet_account_id=source_account_id, posted_entries=posted
        )
    _invalidate_display_after_ledger_write(merchant_id)
    return posted


def post_payout_reservation(
    client: Client,
    *,
    transaction_id: uuid.UUID,
    merchant_id: uuid.UUID,
    total_debit: Decimal,
    currency: str,
    environment: str,
) -> list[dict]:
    """Commit funds to a payout that has been accepted but not dispatched.

    `total_debit` is amount + fee: the merchant must have the fee in hand
    at reservation time, not discover at settlement that they cannot
    cover it. Debit payout_available, credit payout_reserved - the money
    stays the merchant's, it is simply no longer spendable.

    This is the real insufficient-funds boundary for the API. A payout
    accepted here is funded; nothing downstream has to ask again.
    """
    available_id = _payout_account(
        client, merchant_id=merchant_id, purpose=PAYOUT_AVAILABLE, currency=currency, environment=environment
    )
    reserved_id = _payout_account(
        client, merchant_id=merchant_id, purpose=PAYOUT_RESERVED, currency=currency, environment=environment
    )
    posted = _post_entries(
        client,
        [
            {
                "transaction_id": str(transaction_id),
                "ledger_account_id": str(available_id),
                "direction": "debit",
                "amount": str(total_debit),
                "currency": currency,
                "description": "Reserved for payout",
            },
            {
                "transaction_id": str(transaction_id),
                "ledger_account_id": str(reserved_id),
                "direction": "credit",
                "amount": str(total_debit),
                "currency": currency,
                "description": "Payout reservation held",
            },
        ],
    )
    _invalidate_display_after_ledger_write(merchant_id)
    return posted


def post_payout_release(
    client: Client,
    *,
    transaction_id: uuid.UUID,
    merchant_id: uuid.UUID,
    total_debit: Decimal,
    currency: str,
    environment: str,
) -> list[dict]:
    """Give a reservation back: the payout definitively failed, or was
    confirmed never dispatched.

    The exact reverse of post_payout_reservation. "Definitively" is the
    load-bearing word - a timeout is not a failure, and releasing on one
    is how a payout gets paid twice. The caller is responsible for having
    confirmed the outcome; see _assert_provider_did_not_already_pay on
    the withdrawal side for the same rule.
    """
    posted = _post_entries(
        client,
        build_payout_release_entries(
            client,
            transaction_id=transaction_id,
            merchant_id=merchant_id,
            total_debit=total_debit,
            currency=currency,
            environment=environment,
        ),
    )
    _invalidate_display_after_ledger_write(merchant_id)
    return posted


def build_payout_release_entries(
    client: Client,
    *,
    transaction_id: uuid.UUID,
    merchant_id: uuid.UUID,
    total_debit: Decimal,
    currency: str,
    environment: str,
) -> list[dict]:
    """The entries post_payout_release posts, without posting them.

    Payout finalization posts them inside the same database transaction
    as the payout's status change (public.finalize_payout). Resolving the
    accounts may create them; that is idempotent and moves no money.
    """
    available_id = _payout_account(
        client, merchant_id=merchant_id, purpose=PAYOUT_AVAILABLE, currency=currency, environment=environment
    )
    reserved_id = _payout_account(
        client, merchant_id=merchant_id, purpose=PAYOUT_RESERVED, currency=currency, environment=environment
    )
    return [
        {
            "transaction_id": str(transaction_id),
            "ledger_account_id": str(reserved_id),
            "direction": "debit",
            "amount": str(total_debit),
            "currency": currency,
            "description": "Payout reservation released",
        },
        {
            "transaction_id": str(transaction_id),
            "ledger_account_id": str(available_id),
            "direction": "credit",
            "amount": str(total_debit),
            "currency": currency,
            "description": "Returned to payout wallet",
        },
    ]


def post_payout_settlement(
    client: Client,
    *,
    transaction_id: uuid.UUID,
    merchant_id: uuid.UUID,
    amount: Decimal,
    currency: str,
    environment: str,
    fee_amount: Decimal = Decimal(0),
) -> list[dict]:
    """A payout confirmed paid: the reservation becomes a real outflow.

    Debit payout_reserved by amount + fee; credit settlement_clearing
    with the amount that left, and platform_revenue with the fee. The
    same shape post_disbursement_entries uses for a withdrawal, differing
    only in which pocket is debited - which keeps platform-level
    reporting over settlement and revenue identical whichever product
    moved the money.

    Reserved never goes negative (the database refuses), so settling a
    payout twice fails on the second attempt rather than inventing an
    outflow.
    """
    posted = _post_entries(
        client,
        build_payout_settlement_entries(
            client,
            transaction_id=transaction_id,
            merchant_id=merchant_id,
            amount=amount,
            currency=currency,
            environment=environment,
            fee_amount=fee_amount,
        ),
    )
    _invalidate_display_after_ledger_write(merchant_id)
    return posted


def build_payout_settlement_entries(
    client: Client,
    *,
    transaction_id: uuid.UUID,
    merchant_id: uuid.UUID,
    amount: Decimal,
    currency: str,
    environment: str,
    fee_amount: Decimal = Decimal(0),
) -> list[dict]:
    """The entries post_payout_settlement posts, without posting them.
    See build_payout_release_entries."""
    reserved_id = _payout_account(
        client, merchant_id=merchant_id, purpose=PAYOUT_RESERVED, currency=currency, environment=environment
    )
    # The platform legs carry the environment too. Without it they fell
    # through to 'live', so a settled SANDBOX payout booked a fake fee
    # into live platform revenue and a fake outflow into live settlement
    # clearing - play money showing up in the real numbers, in the two
    # accounts the business is actually read from.
    settlement_id = _get_or_create_ledger_account(
        client,
        merchant_id=None,
        purpose="settlement_clearing",
        account_type="asset",
        currency=currency,
        environment=environment,
    )

    entries = [
        {
            "transaction_id": str(transaction_id),
            "ledger_account_id": str(reserved_id),
            "direction": "debit",
            "amount": str(amount + fee_amount),
            "currency": currency,
            "description": "Payout settled from reservation",
        },
        {
            "transaction_id": str(transaction_id),
            "ledger_account_id": str(settlement_id),
            "direction": "credit",
            "amount": str(amount),
            "currency": currency,
            "description": "Payout disbursed from settlement",
        },
    ]
    if fee_amount > 0:
        revenue_id = _get_or_create_ledger_account(
            client,
            merchant_id=None,
            purpose="platform_revenue",
            account_type="revenue",
            currency=currency,
            environment=environment,
        )
        entries.append(
            {
                "transaction_id": str(transaction_id),
                "ledger_account_id": str(revenue_id),
                "direction": "credit",
                "amount": str(fee_amount),
                "currency": currency,
                "description": "Payout fee revenue",
            }
        )
    return entries
