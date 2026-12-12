"""Platform and provider health, from telemetry InfinityPay already records.

Built for two readers:

* **Super Admins** get `build_platform_health`: API, database, background
  workers, webhook delivery, reconciliation backlog and per-operator
  payment outcomes, each with its evidence, window, sample size and when it
  was checked.
* **Merchants** get `merchant_safe_status`: one word per payment network
  and nothing else. No counts, no infrastructure, no other merchant's
  traffic, no configuration.

Rules this module keeps, because a health page that overstates is worse
than none:

* **Evidence or "unknown".** A section with no data in its window says
  unknown or not_configured. It never defaults to "operational".
* **Inferred is labelled inferred.** InfinityPay has no official status
  feed from Selcom or the mobile networks. Every provider status here is
  `basis: inferred_from_infinitypay_telemetry`, and `official_status` is
  `not_configured`.
* **Never "down" from telemetry.** The worst inferred state is
  `elevated_failures`, and only above MIN_SAMPLE finished payments. A
  handful of failures is a quiet hour, not an outage.
* **Customer-caused failures are not provider failures.** Insufficient
  balance, a wrong PIN or a cancelled prompt say nothing about the network.
* **Nothing is probed.** No payment is created and no provider is called.
  The database check is one indexed read. The circuit breaker is read
  without being touched (selcom.outbound_guard.breaker_snapshot).

There are no provider routing controls in this codebase. This module is
status only; see docs/INFINITY_AI.md for the gap.
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from app.config import Settings
from app.core.payment_minimums import detect_network
from app.schemas.enums import DESTINATION_CODE_LABELS
from app.services.ai.readonly import ReadOnlyClient
from app.services.failure_reasons import refine_stored_reason
from app.services.selcom.outbound_guard import breaker_snapshot

logger = logging.getLogger("infinity.platform_health")

WINDOW_MINUTES = 60
# Below this many FINISHED payments for an operator, no inference is made.
MIN_SAMPLE = 20
# Share of finished payments failing for provider-side reasons that marks
# an operator as elevated. Customer-side reasons do not count.
ELEVATED_PROVIDER_FAILURE_RATE = 0.30
# A payment still pending this long has not been resolved by the provider
# callback and is waiting on reconciliation.
STALE_PENDING_MINUTES = 30
STALE_PENDING_LOOKBACK_HOURS = 24
# A webhook event pending longer than this is a delivery delay.
WEBHOOK_DELAY_MINUTES = 15
# Hard cap on rows read per section, so a busy hour cannot turn a health
# check into a heavy query. Hitting it is reported as `sample_truncated`.
MAX_ROWS = 5000

PROVIDER_SIDE_CODES = frozenset({"provider_unavailable", "unknown_provider_error"})
CUSTOMER_SIDE_CODES = frozenset({"insufficient_balance", "wrong_pin", "user_cancelled", "timeout", "expired"})

_METHOD_LABELS = {
    "USSD_PUSH": "Mobile money push",
    "STK_PUSH": "Mobile money push",
    "SELCOM_PESA_PUSH": "Selcom Pesa",
    "DYNAMIC_QR": "QR payments",
}


def _parse(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _operator_label(row: dict) -> str:
    network = detect_network(row.get("customer_phone"))
    if network is not None:
        return DESTINATION_CODE_LABELS.get(network, str(network))
    return _METHOD_LABELS.get(str(row.get("method") or ""), "Other")


# --- sections ---------------------------------------------------------------


def _database(db: ReadOnlyClient, now: datetime) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        db.table("collections").select("id").limit(1).execute()
    except Exception:  # noqa: BLE001 - the outage is the answer, not an error
        logger.warning("platform_health_db_probe_failed")
        return {
            "status": "unreachable",
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "evidence": "One indexed read from this API instance failed.",
            "checked_at": _iso(now),
        }
    return {
        "status": "operational",
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "evidence": "One indexed read from this API instance succeeded.",
        "checked_at": _iso(now),
    }


# When a sweep is not scheduled in THIS process but a heartbeat exists, it
# runs on another service: since 2026-12-12 production runs every sweep on
# a separate api-worker and sets the intervals to 0 on the public API, which
# is the process answering this request. Its own settings then say nothing
# about whether the sweep runs, so the heartbeat decides, against this
# threshold. A heartbeat older than SWEEP_RETIRED_AFTER is a sweep that has
# been switched off everywhere, not one that is stuck.
REMOTE_SWEEP_STALE_SECONDS = 300
SWEEP_RETIRED_AFTER = timedelta(hours=24)


def _read_leases(db: ReadOnlyClient) -> dict[str, dict] | None:
    try:
        rows = db.table("scheduler_leases").select("name, acquired_at").execute().data or []
    except Exception:  # noqa: BLE001
        return None
    return {r.get("name"): r for r in rows}


def _sweep_status(name: str, interval: int, leases: dict[str, dict] | None, now: datetime) -> dict[str, Any]:
    if leases is None:
        return {"status": "unknown", "evidence": "The worker heartbeat table could not be read."}
    last = _parse((leases.get(name) or {}).get("acquired_at"))
    local = interval > 0
    if last is None or (not local and now - last > SWEEP_RETIRED_AFTER):
        if local:
            return {"status": "unknown", "evidence": "No heartbeat has been recorded for this sweep."}
        return {"status": "not_configured", "evidence": "No service has run this sweep in the last 24 hours."}
    age = (now - last).total_seconds()
    threshold = max(interval * 5, 300) if local else REMOTE_SWEEP_STALE_SECONDS
    where = "" if local else " It runs on a separate worker service."
    return {
        "status": "operational" if age <= threshold else "stale",
        "last_heartbeat_at": _iso(last),
        "heartbeat_age_seconds": int(age),
        "evidence": f"Last sweep start recorded {int(age)}s ago; stale after {int(threshold)}s.{where}",
    }


def _workers(
    db: ReadOnlyClient, settings: Settings, now: datetime, leases: dict[str, dict] | None = None
) -> list[dict[str, Any]]:
    sweeps = [
        ("webhook_delivery", "Webhook delivery", settings.webhook_delivery_interval_seconds),
        (
            "sms_dispatch",
            "SMS dispatch",
            settings.upesi_sms_dispatch_interval_seconds if settings.upesi_sms_enabled else 0,
        ),
    ]
    if leases is None:
        leases = _read_leases(db)
    return [
        {"name": label, "checked_at": _iso(now), **_sweep_status(name, interval, leases, now)}
        for name, label, interval in sweeps
    ]


def _webhooks(db: ReadOnlyClient, now: datetime, window_start: datetime) -> dict[str, Any]:
    base = {"window_minutes": WINDOW_MINUTES, "checked_at": _iso(now)}
    try:
        rows = (
            db.table("webhook_events")
            .select("status, created_at")
            .gte("created_at", _iso(window_start))
            .limit(MAX_ROWS)
            .execute()
            .data
            or []
        )
    except Exception:  # noqa: BLE001
        return {**base, "status": "unknown", "evidence": "Webhook delivery records could not be read."}
    counts: dict[str, int] = defaultdict(int)
    delayed = 0
    for row in rows:
        status = str(row.get("status") or "unknown")
        counts[status] += 1
        created = _parse(row.get("created_at"))
        if status in ("pending", "retrying") and created and now - created > timedelta(minutes=WEBHOOK_DELAY_MINUTES):
            delayed += 1
    if not rows:
        return {**base, "status": "unknown", "sample_size": 0, "evidence": "No webhook events in the window."}
    return {
        **base,
        "status": "delayed" if delayed else "operational",
        "sample_size": len(rows),
        "sample_truncated": len(rows) >= MAX_ROWS,
        "delivered": counts.get("delivered", 0),
        "pending_or_retrying": counts.get("pending", 0) + counts.get("retrying", 0),
        "failed_after_all_attempts": counts.get("failed", 0),
        "pending_longer_than_minutes": {"minutes": WEBHOOK_DELAY_MINUTES, "count": delayed},
        "evidence": (
            "Outbound webhook events created in the window, by delivery status. Failures usually "
            "mean the merchant's endpoint refused or timed out, not an InfinityPay fault."
        ),
    }


def _reconciliation(
    db: ReadOnlyClient, settings: Settings, now: datetime, leases: dict[str, dict] | None = None
) -> dict[str, Any]:
    # Scheduled here, or running on another service (see _sweep_status).
    if leases is None:
        leases = _read_leases(db)
    configured = any(
        _sweep_status(name, interval, leases, now)["status"] in ("operational", "stale")
        for name, interval in (
            ("checkout_reconciliation", settings.selcom_checkout_reconcile_interval_seconds),
            ("disbursement_reconciliation", settings.selcom_disbursement_reconcile_interval_seconds),
        )
    ) or (
        settings.selcom_checkout_reconcile_interval_seconds > 0
        or settings.selcom_disbursement_reconcile_interval_seconds > 0
    )
    base = {"checked_at": _iso(now), "reconciliation_scheduled": configured}
    oldest = now - timedelta(hours=STALE_PENDING_LOOKBACK_HOURS)
    newest = now - timedelta(minutes=STALE_PENDING_MINUTES)
    try:
        rows = (
            db.table("collections")
            .select("id, status, created_at")
            .in_("status", ["pending", "processing"])
            .gte("created_at", _iso(oldest))
            .lte("created_at", _iso(newest))
            .limit(MAX_ROWS)
            .execute()
            .data
            or []
        )
    except Exception:  # noqa: BLE001
        return {**base, "status": "unknown", "evidence": "Pending payments could not be read."}
    count = len(rows)
    return {
        **base,
        "status": "operational" if count == 0 else "attention",
        "unresolved_payments": count,
        "sample_truncated": count >= MAX_ROWS,
        "evidence": (
            f"Payments still pending or processing {STALE_PENDING_MINUTES} minutes to "
            f"{STALE_PENDING_LOOKBACK_HOURS} hours after they started. Their outcome is not known yet; "
            "none of them should be treated as paid or failed until resolved."
        ),
    }


def _providers(db: ReadOnlyClient, now: datetime, window_start: datetime) -> dict[str, Any]:
    base: dict[str, Any] = {
        "window_minutes": WINDOW_MINUTES,
        "minimum_sample": MIN_SAMPLE,
        "basis": "inferred_from_infinitypay_telemetry",
        "official_status": "not_configured",
        "official_status_note": "No official status feed from Selcom or the mobile networks is integrated.",
        "checked_at": _iso(now),
    }
    try:
        rows = (
            db.table("collections")
            .select("*")
            .gte("created_at", _iso(window_start))
            .limit(MAX_ROWS)
            .execute()
            .data
            or []
        )
    except Exception:  # noqa: BLE001
        return {**base, "status": "unknown", "operators": [], "evidence": "Payment records could not be read."}

    groups: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    latest: datetime | None = None
    for row in rows:
        g = groups[_operator_label(row)]
        g["attempts"] += 1
        created = _parse(row.get("created_at"))
        if created and (latest is None or created > latest):
            latest = created
        status = row.get("status")
        if status == "successful":
            g["successful"] += 1
        elif status in ("pending", "processing"):
            g["pending"] += 1
        elif status in ("failed", "cancelled"):
            code, _ = refine_stored_reason(
                failure_reason_code=row.get("failure_reason_code"),
                provider_resultcode=row.get("provider_resultcode"),
            )
            if code in PROVIDER_SIDE_CODES:
                g["failed_provider_side"] += 1
            elif code in CUSTOMER_SIDE_CODES:
                g["failed_customer_side"] += 1
            else:
                g["failed_other"] += 1
        else:
            g["other"] += 1

    operators: list[dict[str, Any]] = []
    for label in sorted(groups):
        g = groups[label]
        finished = g["successful"] + g["failed_provider_side"] + g["failed_customer_side"] + g["failed_other"]
        rate = (g["failed_provider_side"] / finished) if finished else None
        if finished < MIN_SAMPLE:
            status = "insufficient_data"
        elif rate is not None and rate >= ELEVATED_PROVIDER_FAILURE_RATE:
            status = "elevated_failures"
        else:
            status = "operating_normally"
        operators.append(
            {
                "name": label,
                "status": status,
                "attempts": g["attempts"],
                "finished": finished,
                "successful": g["successful"],
                "failed_provider_side": g["failed_provider_side"],
                "failed_customer_side": g["failed_customer_side"],
                "failed_other": g["failed_other"],
                "pending": g["pending"],
                "provider_failure_rate": round(rate, 3) if rate is not None else None,
            }
        )

    return {
        **base,
        "status": "unknown" if not rows else "reported",
        "sample_size": len(rows),
        "sample_truncated": len(rows) >= MAX_ROWS,
        "latest_payment_at": _iso(latest) if latest else None,
        "operators": operators,
        "selcom_circuit_breaker": {**breaker_snapshot(), "scope": "this API instance only"},
        "evidence": (
            "Collections started in the window, grouped by the customer's network (from the phone "
            "prefix). Only provider-side failure reasons count toward elevated_failures; customer "
            "reasons such as insufficient balance do not. This is an inference, not a provider statement."
            if rows
            else "No payments were started in the window, so nothing can be inferred."
        ),
    }


# --- public -----------------------------------------------------------------


def build_platform_health(
    db: ReadOnlyClient, *, settings: Settings, now: datetime | None = None
) -> dict[str, Any]:
    """The Super Admin health summary. Aggregates only: no customer, payment
    or merchant-level detail appears anywhere in it."""
    now = now or datetime.now(timezone.utc)
    window_start = now - timedelta(minutes=WINDOW_MINUTES)
    leases = _read_leases(db)
    return {
        "generated_at": _iso(now),
        "window_minutes": WINDOW_MINUTES,
        "api": {
            "status": "operational",
            "evidence": "This API instance answered the request.",
            "checked_at": _iso(now),
        },
        "database": _database(db, now),
        "workers": _workers(db, settings, now, leases),
        "webhook_delivery": _webhooks(db, now, window_start),
        "reconciliation": _reconciliation(db, settings, now, leases),
        "providers": _providers(db, now, window_start),
        "route_controls": {
            "available": False,
            "note": (
                "InfinityPay has no provider routing switch. This summary is status only and "
                "changes nothing about how payments are processed."
            ),
        },
    }


_MERCHANT_WORDS = {
    "operating_normally": "operating_normally",
    "elevated_failures": "some_failures",
    "insufficient_data": "unknown",
}


def merchant_safe_status(db: ReadOnlyClient, *, now: datetime | None = None) -> dict[str, Any]:
    """What a merchant may see: one status word per payment network.

    Derived from the same telemetry, with every number, infrastructure
    component and configuration detail removed. A network with too little
    recent traffic to judge is `unknown`, never "operating normally"."""
    now = now or datetime.now(timezone.utc)
    providers = _providers(db, now, now - timedelta(minutes=WINDOW_MINUTES))
    networks = [
        {"name": op["name"], "status": _MERCHANT_WORDS.get(op["status"], "unknown")}
        for op in providers.get("operators", [])
    ]
    if not networks:
        overall = "unknown"
    elif any(n["status"] == "some_failures" for n in networks):
        overall = "some_failures"
    elif all(n["status"] == "operating_normally" for n in networks):
        overall = "operating_normally"
    else:
        overall = "partly_unknown"
    return {
        "overall": overall,
        "networks": networks,
        "checked_at": _iso(now),
        "window_minutes": WINDOW_MINUTES,
        "basis": "inferred_from_infinitypay_telemetry",
        "note": (
            "Based on InfinityPay's own recent payment outcomes across the platform. It is not an "
            "official statement from Selcom or the mobile networks."
        ),
    }
