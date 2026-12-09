"""A database client that can only read, for InfinityPay AI tools.

The API's Supabase client uses the service role, which bypasses RLS and can
write anything. Tools must not hold that. They get `ReadOnlyClient`, which
exposes `.table(name).select(...)` and nothing else:

* no insert / update / upsert / delete on a table;
* no `.rpc()` (a function can write), no `.storage`, no `.auth`;
* only tables on READABLE_TABLES, so a bug cannot reach credentials, API
  keys, webhook secrets or another feature's private data.

This is enforced in code, so a prompt cannot talk its way past it. Merchant
scoping is a separate, second check made by each tool (see tools.py).
"""

from typing import Any

from supabase import Client

# Everything InfinityPay AI tools may read. Deliberately excludes merchants
# (webhook URLs and secrets), api_keys, merchant_users, platform_admins,
# webhook_events payloads beyond status columns, and audit_logs.
READABLE_TABLES: frozenset[str] = frozenset(
    {
        "collections",
        "transactions",
        "ledger_entries",
        "ledger_accounts",
        "webhook_events",
        "scheduler_leases",
        # Facts a business wrote for the assistant (Infinity AI Knowledge).
        "ai_knowledge_entries",
    }
)


class ReadOnlyViolation(PermissionError):
    """A tool tried to write, call a function, or read a table it may not."""


class _ReadOnlyTable:
    __slots__ = ("_name", "_table")

    def __init__(self, name: str, table: Any) -> None:
        self._name = name
        self._table = table

    def select(self, *args: Any, **kwargs: Any) -> Any:
        return self._table.select(*args, **kwargs)

    def __getattr__(self, attr: str) -> Any:
        raise ReadOnlyViolation(f"InfinityPay AI tools may only select from {self._name}; {attr} is not allowed")


class ReadOnlyClient:
    __slots__ = ("_client",)

    def __init__(self, client: Client) -> None:
        self._client = client

    def table(self, name: str) -> _ReadOnlyTable:
        if name not in READABLE_TABLES:
            raise ReadOnlyViolation(f"InfinityPay AI tools may not read {name}")
        return _ReadOnlyTable(name, self._client.table(name))

    # supabase-py spells it both ways.
    from_ = table

    def __getattr__(self, attr: str) -> Any:
        raise ReadOnlyViolation(f"InfinityPay AI tools may not use client.{attr}")
