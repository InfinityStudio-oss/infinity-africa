"""A webhook target is re-checked when it is sent to, not only when saved.

validate_outbound_url says so itself: it is a save-time check, and DNS can
change afterwards. A merchant could save a hostname that resolved to a
public address, then repoint it at 169.254.169.254 or a private range. The
delivery worker posted to whatever it resolved to at that moment and
recorded the HTTP status, which is a usable oracle for what exists inside
the network. The body is never stored, so this was blind rather than a
read, but it was still a probe anyone onboarded could run.

These tests force `environment=production`, because validate_outbound_url
is deliberately inert elsewhere - a developer pointing a webhook at
localhost is doing something reasonable. Without the override, every one
of these would pass against the unfixed code.
"""

from unittest.mock import patch

import pytest

from app.config import get_settings
from app.services.webhook_delivery import deliver_event
from tests.factories import create_merchant

# The pinned client (app/core/outbound_webhook_http.py); patching it here
# proves nothing was even attempted. Its own rebinding tests are in
# tests/test_outbound_webhook_ssrf.py.
_DELIVERY = "app.services.webhook_delivery.send_webhook_request"


@pytest.fixture(autouse=True)
def _production(monkeypatch):
    """The address checks only run in production; say so explicitly."""
    monkeypatch.setenv("ENVIRONMENT", "production")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _event_for(fake_client, url):
    merchant = create_merchant(fake_client, business_name="Mwanga Networks")
    event = fake_client.seed(
        "webhook_events",
        {
            "merchant_id": merchant["id"],
            "event_name": "collection.success",
            "payload": {"amount": "1000.00"},
            "target_url": url,
            "status": "pending",
            "attempts": 0,
        },
    )
    return event


def _row(fake_client, event_id):
    return fake_client.table("webhook_events").select("*").eq("id", str(event_id)).single().execute().data


@pytest.mark.parametrize(
    "url",
    [
        "https://169.254.169.254/latest/meta-data/",  # cloud metadata
        "https://127.0.0.1/hook",  # loopback
        "https://10.0.0.5/hook",  # private range
        "https://192.168.1.10/hook",  # private range
        "https://[::1]/hook",  # IPv6 loopback
        "https://[fd00::1]/hook",  # IPv6 unique-local
    ],
)
def test_a_target_on_a_non_public_address_is_never_posted_to(fake_client, url):
    event = _event_for(fake_client, url)

    with patch(_DELIVERY) as post:
        delivered = deliver_event(fake_client, _row(fake_client, event["id"]))

    post.assert_not_called()
    assert delivered is False


def test_the_withheld_event_records_no_status_code(fake_client):
    """Nothing was sent, so inventing a reply would be a lie - and a
    recorded status is exactly the signal this is denying an attacker."""
    event = _event_for(fake_client, "https://169.254.169.254/latest/meta-data/")

    with patch(_DELIVERY):
        deliver_event(fake_client, _row(fake_client, event["id"]))

    row = _row(fake_client, event["id"])
    assert row.get("response_status_code") is None
    assert row["attempts"] == 1


def test_a_withheld_target_stops_probing_at_the_attempt_limit(fake_client):
    """Bounded, so the retry ladder is not itself a repeatable probe."""
    event = _event_for(fake_client, "https://10.0.0.5/hook")

    statuses = []
    for _ in range(10):
        with patch(_DELIVERY):
            deliver_event(fake_client, _row(fake_client, event["id"]))
        statuses.append(_row(fake_client, event["id"])["status"])
        if statuses[-1] == "failed":
            break

    assert statuses[-1] == "failed", "a non-public target must stop being retried"


def test_a_public_target_still_delivers(fake_client, monkeypatch):
    """The guard must not break ordinary delivery."""
    import socket

    from app.core import url_safety

    # Answered locally: no real DNS lookup in tests.
    monkeypatch.setattr(
        url_safety,
        "_system_getaddrinfo",
        lambda host, port, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", port))],
    )
    event = _event_for(fake_client, "https://example.com/hooks")

    with patch(_DELIVERY) as post:
        post.return_value.status_code = 200
        post.return_value.is_success = True
        deliver_event(fake_client, _row(fake_client, event["id"]))

    post.assert_called_once()
    assert _row(fake_client, event["id"])["status"] == "delivered"
