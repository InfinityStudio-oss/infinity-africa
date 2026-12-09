"""GET /v1/merchants/{id}/webhooks and /{event_id}: require_role lets a
Super Admin in, but a Super Admin who is not a member of the business gets
delivery status only, never the stored target URL nor the payload. A
member still sees their own deliveries in full."""

import uuid
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from tests.factories import (
    TEST_JWT_SECRET,
    auth_headers,
    create_merchant,
    make_merchant_member,
    make_super_admin,
)

client = TestClient(app)

FULL_URL = "https://user:pa55word@hooks.merchant.example/in/AbC123xYz789Q?token=leakme#frag"
PAYLOAD = {"event": "collection.successful", "amount": "15000.00", "reference": "REF-PRIVATE-123"}
LEAKS = (FULL_URL, "pa55word", "leakme", "#frag", "AbC123xYz789Q", "REF-PRIVATE-123", "15000.00")


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setenv("SUPABASE_JWT_SECRET", TEST_JWT_SECRET)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _seed(fake_client) -> tuple[str, str]:
    merchant_id = create_merchant(fake_client, webhook_url=FULL_URL)["id"]
    now = datetime.now(timezone.utc).isoformat()
    event_id = str(uuid.uuid4())
    fake_client.table("webhook_events").insert(
        {
            "id": event_id,
            "merchant_id": merchant_id,
            "event_name": "collection.successful",
            "payload": PAYLOAD,
            "target_url": FULL_URL,
            "status": "delivered",
            "attempts": 1,
            "response_status_code": 200,
            "created_at": now,
            "updated_at": now,
        }
    ).execute()
    return merchant_id, event_id


def _super_admin(fake_client) -> dict:
    admin_id = uuid.uuid4()
    make_super_admin(fake_client, admin_id)
    return auth_headers(admin_id)


def _assert_redacted(event: dict, text: str) -> None:
    assert event["target_url"] is None
    assert event["payload"] is None
    assert event["target_endpoint_display"].startswith("https://hooks.merchant.example/")
    # Delivery status is still there for support.
    assert event["status"] == "delivered"
    assert event["response_status_code"] == 200
    for leaked in LEAKS:
        assert leaked not in text


def test_super_admin_list_gets_status_without_url_or_payload(fake_client):
    merchant_id, _ = _seed(fake_client)
    response = client.get(f"/v1/merchants/{merchant_id}/webhooks", headers=_super_admin(fake_client))
    assert response.status_code == 200, response.text
    events = response.json()["data"]
    assert len(events) == 1
    _assert_redacted(events[0], response.text)


def test_super_admin_single_event_gets_status_without_url_or_payload(fake_client):
    merchant_id, event_id = _seed(fake_client)
    response = client.get(f"/v1/merchants/{merchant_id}/webhooks/{event_id}", headers=_super_admin(fake_client))
    assert response.status_code == 200, response.text
    _assert_redacted(response.json()["data"], response.text)


@pytest.mark.parametrize("path_suffix", ["", "/{event_id}"])
def test_member_still_sees_their_own_delivery_in_full(fake_client, path_suffix):
    merchant_id, event_id = _seed(fake_client)
    user_id = uuid.uuid4()
    make_merchant_member(fake_client, uuid.UUID(merchant_id), user_id, "MERCHANT_ADMIN")
    url = f"/v1/merchants/{merchant_id}/webhooks" + path_suffix.format(event_id=event_id)
    response = client.get(url, headers=auth_headers(user_id))
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    event = data[0] if isinstance(data, list) else data
    assert event["target_url"] == FULL_URL
    assert event["payload"] == PAYLOAD


def test_outsider_is_still_refused(fake_client):
    merchant_id, _ = _seed(fake_client)
    response = client.get(f"/v1/merchants/{merchant_id}/webhooks", headers=auth_headers(uuid.uuid4()))
    assert response.status_code == 403
