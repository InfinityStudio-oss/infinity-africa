"""Greeting, today's figures and "needs attention" for the InfinityPay AI panel.

Deterministic figures from InfinityPay's own records. Nothing here calls
the AI provider, so the briefing works (and costs nothing) even when the
assistant itself is not configured.

Merchant briefing: the caller's own business only (merchant_id comes from
the verified session, as everywhere in InfinityPay AI). Super Admin
briefing: platform-wide aggregates and health, never a single merchant's or
customer's detail.

All counts are for "today" in Africa/Dar_es_Salaam. A day with more than
MAX_DAY_ROWS payments is reported as a lower bound (`truncated`), never as
an exact figure.
"""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from app.config import Settings
from app.core.time import dar_es_salaam_day_bounds_utc
from app.services.ai.readonly import ReadOnlyClient
from app.services.platform_health import build_platform_health, merchant_safe_status

MAX_DAY_ROWS = 5000
STALE_PENDING_MINUTES = 30

TimeOfDay = Literal["morning", "afternoon", "evening"]


def dar_now(now: datetime) -> datetime:
    return now.astimezone(timezone(timedelta(hours=3)))


def time_of_day(now: datetime) -> TimeOfDay:
    hour = dar_now(now).hour
    if hour < 12:
        return "morning"
    if hour < 17:
        return "afternoon"
    return "evening"


def first_name(full_name: str | None) -> str | None:
    """The first word of the profile name, for "Good morning, Neema"."""
    parts = (full_name or "").strip().split()
    return parts[0][:40] if parts else None


def _category(status: str | None) -> str:
    if status in ("successful", "failed", "cancelled", "reversed"):
        return status
    return "pending"


def _parse(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def day_activity(db: ReadOnlyClient, *, merchant_id: str | None, now: datetime, day=None) -> dict[str, Any]:
    """Counts and successful totals for one Dar es Salaam day. Aggregates
    only: no payment, phone or reference leaves this function.

    merchant_id None means platform-wide, and only the Super Admin
    briefing and tool pass None."""
    day = day or dar_now(now).date()
    start, end = dar_es_salaam_day_bounds_utc(day, day)
    query = (
        db.table("collections")
        .select("merchant_id, status, amount, currency, created_at")
        .gte("created_at", start.isoformat())
        .lt("created_at", end.isoformat())
    )
    if merchant_id is not None:
        query = query.eq("merchant_id", str(merchant_id))
    rows = query.order("created_at", desc=True).limit(MAX_DAY_ROWS).execute().data or []
    if merchant_id is not None:
        # Belt and braces: a row for another merchant never counts.
        rows = [r for r in rows if str(r.get("merchant_id")) == str(merchant_id)]

    counts: dict[str, int] = defaultdict(int)
    revenue: dict[str, Decimal] = defaultdict(Decimal)
    stale_pending = 0
    stale_before = now - timedelta(minutes=STALE_PENDING_MINUTES)
    for row in rows:
        category = _category(row.get("status"))
        counts[category] += 1
        if category == "successful":
            try:
                revenue[str(row.get("currency") or "TZS")] += Decimal(str(row.get("amount") or "0"))
            except InvalidOperation:
                pass
        elif category == "pending":
            created = _parse(row.get("created_at"))
            if created and created < stale_before:
                stale_pending += 1

    currencies = sorted(revenue, key=lambda c: (c != "TZS", c)) or ["TZS"]
    return {
        "date": day.isoformat(),
        "timezone": "Africa/Dar_es_Salaam",
        "revenue": [{"currency": c, "amount": f"{revenue.get(c, Decimal(0)):.2f}"} for c in currencies],
        "successful": counts["successful"],
        "failed": counts["failed"],
        "pending": counts["pending"],
        "pending_over_30_minutes": stale_pending,
        "cancelled": counts["cancelled"],
        "reversed": counts["reversed"],
        "total": len(rows),
        "truncated": len(rows) >= MAX_DAY_ROWS,
        "basis": "InfinityPay's recorded payment statuses",
    }


def merchant_briefing(db: ReadOnlyClient, *, merchant_id: str, now: datetime) -> dict[str, Any]:
    activity = day_activity(db, merchant_id=merchant_id, now=now)
    network = merchant_safe_status(db, now=now)
    attention = [
        {"code": code, "count": activity[key]}
        for code, key in (("failed_payments_today", "failed"), ("pending_payments_today", "pending"))
        if activity[key]
    ]
    if network["overall"] == "some_failures":
        attention.append({"code": "networks_with_failures", "count": sum(n["status"] == "some_failures" for n in network["networks"])})
    return {
        "scope": "merchant",
        "time_of_day": time_of_day(now),
        "cards": {
            "revenue_today": activity["revenue"],
            "successful_payments_today": activity["successful"],
            "failed_payments_today": activity["failed"],
            "pending_payments_today": activity["pending"],
            "network_status": network["overall"],
        },
        "truncated": activity["truncated"],
        "attention": attention,
        # No official status feed from Selcom or the networks is integrated;
        # network status is inferred from InfinityPay's own payments.
        "official_network_status_connected": False,
    }


_TROUBLE = {"stale", "delayed", "attention", "degraded", "slow", "down", "error", "elevated_failures"}


def _health_overall(health: dict[str, Any]) -> str:
    statuses = [
        health["database"].get("status"),
        health["webhook_delivery"].get("status"),
        health["reconciliation"].get("status"),
        *[w.get("status") for w in health["workers"] if w.get("status") != "not_configured"],
    ]
    if any(s in _TROUBLE for s in statuses):
        return "attention"
    if any(s == "unknown" or s is None for s in statuses):
        return "partly_unknown"
    return "operational"


def admin_briefing(db: ReadOnlyClient, *, settings: Settings, now: datetime) -> dict[str, Any]:
    activity = day_activity(db, merchant_id=None, now=now)
    health = build_platform_health(db, settings=settings, now=now)
    stale_workers = sum(1 for w in health["workers"] if w.get("status") == "stale")
    webhooks = health["webhook_delivery"]
    elevated = sum(1 for op in health["providers"].get("operators", []) if op.get("status") == "elevated_failures")
    attention = [
        {"code": code, "count": count}
        for code, count in (
            ("failed_payments_today", activity["failed"]),
            ("stale_pending_payments", activity["pending_over_30_minutes"]),
            ("stale_workers", stale_workers),
            ("failed_webhooks", webhooks.get("failed_after_all_attempts") or 0),
            ("delayed_webhooks", (webhooks.get("pending_longer_than_minutes") or {}).get("count") or 0),
            ("unresolved_reconciliation", health["reconciliation"].get("unresolved_payments") or 0),
            ("networks_with_failures", elevated),
        )
        if count
    ]
    return {
        "scope": "super_admin",
        "time_of_day": time_of_day(now),
        "cards": {
            "collections_today": activity["revenue"],
            "successful_payments_today": activity["successful"],
            "failed_payments_today": activity["failed"],
            "pending_payments_today": activity["pending"],
            "platform_health": _health_overall(health),
        },
        "truncated": activity["truncated"],
        "attention": attention,
        "official_network_status_connected": False,
        "health_checked_at": health["generated_at"],
    }
