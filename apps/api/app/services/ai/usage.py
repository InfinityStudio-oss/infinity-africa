"""The daily InfinityPay AI allowance per user.

Counted from audit_logs, which already records one row per question
(`ai.merchant_assistant.query` / `ai.admin_assistant.query`) with its
outcome and no text. Using it means no new table and no migration, and the
count is shared by every API replica.

What counts: a question that went to the AI provider. Questions refused
before the provider is called, and questions asked while the AI is not
configured, cost nothing and are not counted; the per-minute limits still
apply to them.

Known limit: audit writes are best effort. If one fails, that question is
not counted, so the allowance can be slightly generous, never stricter.
"""

from datetime import datetime, timedelta, timezone
from typing import Any

from supabase import Client

from app.core.time import dar_es_salaam_day_bounds_utc

AI_QUERY_ACTIONS = ("ai.merchant_assistant.query", "ai.admin_assistant.query")
_SCAN_CAP = 2000


def counts_toward_allowance(metadata: dict[str, Any] | None) -> bool:
    metadata = metadata or {}
    return metadata.get("status") != "refused" and metadata.get("provider_error") != "not_configured"


def day_start_utc(now: datetime) -> datetime:
    today = now.astimezone(timezone(timedelta(hours=3))).date()
    start, _ = dar_es_salaam_day_bounds_utc(today, today)
    return start


def used_today(client: Client, *, user_id, now: datetime) -> int:
    rows = (
        client.table("audit_logs")
        .select("action, actor_id, metadata, created_at")
        .eq("actor_id", str(user_id))
        .in_("action", list(AI_QUERY_ACTIONS))
        .gte("created_at", day_start_utc(now).isoformat())
        .limit(_SCAN_CAP)
        .execute()
        .data
        or []
    )
    return sum(
        1
        for r in rows
        if str(r.get("actor_id")) == str(user_id)
        and r.get("action") in AI_QUERY_ACTIONS
        and counts_toward_allowance(r.get("metadata"))
    )
