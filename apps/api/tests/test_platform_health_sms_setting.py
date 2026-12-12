"""platform_health._workers reads the SMS sweep's settings by name, and it
was added to main after the OasisTech -> Upesi rename was written. A stale
attribute name there is an AttributeError the first time anyone opens the
platform-health view, so pin it to the settings that actually exist."""

from datetime import datetime, timezone

from app.config.settings import Settings
from app.services import platform_health


def test_workers_reads_the_upesi_sms_settings(fake_client):
    settings = Settings(UPESI_SMS_ENABLED=True, UPESI_SMS_DISPATCH_INTERVAL_SECONDS=30)

    workers = platform_health._workers(fake_client, settings, datetime.now(timezone.utc))

    sms = next(w for w in workers if w["name"] == "SMS dispatch")
    assert sms["status"] != "not_configured"


def test_sms_sweep_is_not_configured_while_upesi_is_off(fake_client):
    settings = Settings(UPESI_SMS_ENABLED=False, UPESI_SMS_DISPATCH_INTERVAL_SECONDS=30)

    workers = platform_health._workers(fake_client, settings, datetime.now(timezone.utc))

    assert next(w for w in workers if w["name"] == "SMS dispatch")["status"] == "not_configured"
