"""The per-merchant payment-creation cap.

One place, called by every API-key creation endpoint - the /v1/collections
endpoints in app/routers/collections_api.py and the older
/v1/collections/*-push and /dynamic-qr ones in app/routers/collections.py -
so a merchant held to a low cap cannot get round it by switching endpoint.

Two sources, in order:

1. COLLECTION_CREATE_MERCHANT_LIMITS, an explicit cap for one merchant.
   Always wins, whether lower or higher than the default.
2. COLLECTION_CREATE_NEW_MERCHANT_LIMIT, the default cap for a merchant
   whose first live API key is younger than
   COLLECTION_CREATE_NEW_MERCHANT_DAYS. A merchant that went live on
   2026-12-11 sent ~22 pushes a minute from its first evening and took the
   platform's provider budget with it; a new integration now ramps up.
"""

import logging
import time
import uuid
from datetime import datetime, timedelta, timezone

from app.config import get_settings
from app.core.rate_limit import enforce_rate_limit
from app.database.session import get_supabase_admin

logger = logging.getLogger(__name__)

# merchant id -> (first live key time or None, when we looked). This runs
# inside async request handlers on a sync client, so the lookup must be
# rare: a merchant past its ramp is remembered for the life of the process
# (it can never become new again), anything else for a few minutes.
_FIRST_LIVE_KEY: dict[str, tuple[datetime | None, float]] = {}
_RECHECK_SECONDS = 600


def _first_live_key_at(merchant_id: str) -> datetime | None:
    cached = _FIRST_LIVE_KEY.get(merchant_id)
    days = get_settings().collection_create_new_merchant_days
    if cached is not None:
        first, looked_at = cached
        settled = first is not None and first <= datetime.now(timezone.utc) - timedelta(days=days)
        if settled or time.monotonic() - looked_at < _RECHECK_SECONDS:
            return first

    rows = (
        get_supabase_admin()
        .table("api_keys")
        .select("created_at")
        .eq("merchant_id", merchant_id)
        .eq("environment", "live")
        .order("created_at")
        .limit(1)
        .execute()
        .data
    )
    first = datetime.fromisoformat(rows[0]["created_at"]) if rows else None
    _FIRST_LIVE_KEY[merchant_id] = (first, time.monotonic())
    return first


def _new_merchant_limit(merchant_id: str) -> int | None:
    settings = get_settings()
    limit = settings.collection_create_new_merchant_limit
    if limit < 1:
        return None
    try:
        first = _first_live_key_at(merchant_id)
    except Exception:
        # A failed lookup must not stop a payment: the explicit caps and
        # the per-key limit still apply, so fail open and say so.
        logger.exception("new_merchant_cap_lookup_failed merchant_id=%s", merchant_id)
        return None
    if first is None:
        # No live key, so no live API traffic to ramp.
        return None
    if first > datetime.now(timezone.utc) - timedelta(days=settings.collection_create_new_merchant_days):
        return limit
    return None


def enforce_merchant_create_limit(merchant_id: uuid.UUID | str) -> None:
    """Raise a 429 if this merchant is over its cap: its explicit one if it
    has one, else the new-merchant default while it is new. A no-op for
    established merchants without an explicit cap, which is almost all."""
    key = str(merchant_id)
    limit = get_settings().collection_create_merchant_limits.get(key)
    if limit is None:
        limit = _new_merchant_limit(key)
    if limit is None:
        return
    enforce_rate_limit(
        scope="collection_create_merchant",
        key=key,
        limit=limit,
        window_seconds=60,
    )
