"""PATCH /v1/merchants/{id} applies the same save-time URL check as
/v1/merchant/webhooks. It used to store any webhook_url, so an address
inside our own network was accepted here and only refused at delivery."""

import uuid

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from tests.factories import TEST_JWT_SECRET, auth_headers, create_merchant, make_merchant_member

client = TestClient(app)


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setenv("SUPABASE_JWT_SECRET", TEST_JWT_SECRET)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _admin_of(fake_client):
    merchant_id = create_merchant(fake_client)["id"]
    user_id = uuid.uuid4()
    make_merchant_member(fake_client, uuid.UUID(merchant_id), user_id, "MERCHANT_ADMIN")
    return merchant_id, user_id


@pytest.mark.parametrize(
    "url",
    ["http://127.0.0.1/hook", "http://169.254.169.254/latest/meta-data", "http://10.0.0.5/hook", "file:///etc/passwd"],
)
def test_internal_webhook_url_is_refused(fake_client, url, monkeypatch):
    # validate_outbound_url enforces only in production; switch just its
    # view of the environment rather than the whole app's settings.
    import types

    import app.core.url_safety as url_safety

    monkeypatch.setattr(url_safety, "get_settings", lambda: types.SimpleNamespace(environment="production"))
    merchant_id, user_id = _admin_of(fake_client)
    response = client.patch(f"/v1/merchants/{merchant_id}", json={"webhook_url": url}, headers=auth_headers(user_id))
    assert 400 <= response.status_code < 500, response.text
    row = next(r for r in fake_client.table("merchants")._table.rows if r["id"] == merchant_id)
    assert row.get("webhook_url") != url


def test_other_profile_fields_still_update(fake_client):
    merchant_id, user_id = _admin_of(fake_client)
    response = client.patch(
        f"/v1/merchants/{merchant_id}", json={"business_name": "Renamed"}, headers=auth_headers(user_id)
    )
    assert response.status_code == 200
    assert response.json()["data"]["business_name"] == "Renamed"
