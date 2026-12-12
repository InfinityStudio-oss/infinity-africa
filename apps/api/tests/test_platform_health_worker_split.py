"""Platform health after the worker split (2026-12-12).

The public API process, which answers the health request, has every sweep
interval at 0; a separate api-worker runs them. The health view must judge
those sweeps by their heartbeats, not by this process's settings, or it
reports a working platform as "not configured"."""

from datetime import datetime, timedelta, timezone

from app.config.settings import Settings
from app.services import platform_health

NOW = datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc)
API_ONLY = Settings(
    WEBHOOK_DELIVERY_INTERVAL_SECONDS=0,
    UPESI_SMS_ENABLED=False,
    SELCOM_CHECKOUT_RECONCILE_INTERVAL_SECONDS=0,
    SELCOM_DISBURSEMENT_RECONCILE_INTERVAL_SECONDS=0,
)


def _lease(fake_client, name, ago):
    fake_client.seed("scheduler_leases", {"name": name, "holder": "worker-1", "acquired_at": (NOW - ago).isoformat()})


def _worker(fake_client, label, settings=API_ONLY):
    return next(w for w in platform_health._workers(fake_client, settings, NOW) if w["name"] == label)


def test_a_sweep_running_on_the_worker_is_operational(fake_client):
    _lease(fake_client, "webhook_delivery", timedelta(seconds=20))

    webhook = _worker(fake_client, "Webhook delivery")

    assert webhook["status"] == "operational"
    assert "separate worker" in webhook["evidence"]


def test_a_worker_sweep_that_stopped_is_stale_not_hidden(fake_client):
    _lease(fake_client, "sms_dispatch", timedelta(minutes=20))

    assert _worker(fake_client, "SMS dispatch")["status"] == "stale"


def test_a_sweep_nobody_has_run_for_a_day_is_not_configured(fake_client):
    _lease(fake_client, "sms_dispatch", timedelta(days=3))

    assert _worker(fake_client, "SMS dispatch")["status"] == "not_configured"


def test_a_sweep_with_no_heartbeat_and_no_local_schedule_is_not_configured(fake_client):
    assert _worker(fake_client, "Webhook delivery")["status"] == "not_configured"


def test_a_locally_scheduled_sweep_keeps_its_own_threshold(fake_client):
    settings = Settings(WEBHOOK_DELIVERY_INTERVAL_SECONDS=30)
    _lease(fake_client, "webhook_delivery", timedelta(hours=2))

    webhook = _worker(fake_client, "Webhook delivery", settings)

    assert webhook["status"] == "stale"
    assert "separate worker" not in webhook["evidence"]


def test_reconciliation_counts_as_running_when_the_worker_runs_it(fake_client):
    _lease(fake_client, "checkout_reconciliation", timedelta(seconds=15))

    result = platform_health._reconciliation(fake_client, API_ONLY, NOW)

    assert result["reconciliation_scheduled"] is True


def test_reconciliation_is_not_running_without_a_schedule_or_heartbeat(fake_client):
    assert platform_health._reconciliation(fake_client, API_ONLY, NOW)["reconciliation_scheduled"] is False
