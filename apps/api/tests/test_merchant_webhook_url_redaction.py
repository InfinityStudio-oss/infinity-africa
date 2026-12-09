"""/v1/merchants reads hand a Super Admin the redacted webhook endpoint,
never the stored URL. A member of the merchant still sees their own URL so
they can check what they configured."""

import uuid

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
LEAKS = (FULL_URL, "pa55word", "leakme", "#frag", "AbC123xYz789Q")


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setenv("SUPABASE_JWT_SECRET", TEST_JWT_SECRET)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _super_admin(fake_client) -> dict:
    admin_id = uuid.uuid4()
    make_super_admin(fake_client, admin_id)
    return auth_headers(admin_id)


def _assert_redacted(body: dict, text: str) -> None:
    assert body["webhook_url"] is None
    assert body["webhook_endpoint_display"].startswith("https://hooks.merchant.example/")
    for leaked in LEAKS:
        assert leaked not in text


def test_super_admin_reading_one_merchant_gets_the_redacted_endpoint(fake_client):
    merchant = create_merchant(fake_client, webhook_url=FULL_URL)
    response = client.get(f"/v1/merchants/{merchant['id']}", headers=_super_admin(fake_client))
    assert response.status_code == 200, response.text
    _assert_redacted(response.json()["data"], response.text)


def test_super_admin_listing_merchants_gets_redacted_endpoints(fake_client):
    create_merchant(fake_client, webhook_url=FULL_URL)
    response = client.get("/v1/merchants", headers=_super_admin(fake_client))
    assert response.status_code == 200, response.text
    rows = [r for r in response.json()["data"] if r.get("webhook_endpoint_display")]
    assert rows, "the merchant with a webhook should be listed"
    for row in rows:
        _assert_redacted(row, response.text)


def test_merchant_member_still_sees_their_own_full_url(fake_client):
    merchant = create_merchant(fake_client, webhook_url=FULL_URL)
    user_id = uuid.uuid4()
    make_merchant_member(fake_client, uuid.UUID(merchant["id"]), user_id, "MERCHANT_ADMIN")
    response = client.get(f"/v1/merchants/{merchant['id']}", headers=auth_headers(user_id))
    assert response.status_code == 200, response.text
    assert response.json()["data"]["webhook_url"] == FULL_URL


def test_merchant_without_webhook_shows_nothing(fake_client):
    merchant = create_merchant(fake_client)
    response = client.get(f"/v1/merchants/{merchant['id']}", headers=_super_admin(fake_client))
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["webhook_url"] is None
    assert data["webhook_endpoint_display"] is None
