"""A key created from the portal's Payout Keys tab is stored as a payout key.

create_my_api_key validated key_type but never wrote it, so the column's
default ('standard') applied. verify_api_key then narrowed the stored
payouts:* scopes away, and every portal-issued payout key answered 403 -
merchants could not create a working payout key at all.

Driven through the real route, because the existing payout-key tests seed
key rows directly and so never exercised this path.
"""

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


@pytest.fixture
def admin(fake_client):
    merchant = create_merchant(fake_client)
    user_id = uuid.uuid4()
    make_merchant_member(fake_client, uuid.UUID(merchant["id"]), user_id, "MERCHANT_ADMIN")
    return merchant, user_id


def _create(user_id, **body):
    return client.post("/v1/merchant/api-keys", headers=auth_headers(user_id), json=body)


def _stored(fake_client, key_id):
    return next(r for r in fake_client.table("api_keys")._table.rows if r["id"] == key_id)


def test_payout_tab_key_is_stored_as_payout(admin, fake_client):
    _merchant, user_id = admin
    response = _create(
        user_id,
        name="Payouts",
        environment="sandbox",
        key_type="payout",
        scopes=["payouts:create", "payouts:read"],
    )
    assert response.status_code == 201, response.text
    row = _stored(fake_client, response.json()["data"]["id"])
    assert row["key_type"] == "payout"
    assert response.json()["data"]["key_type"] == "payout"


def test_portal_payout_key_keeps_its_payout_scopes_at_authentication(admin, fake_client):
    """End to end: the scopes survive verify_api_key's narrowing."""
    from starlette.requests import Request

    from app.auth.dependencies import verify_api_key

    _merchant, user_id = admin
    created = _create(
        user_id,
        name="Payouts",
        environment="sandbox",
        key_type="payout",
        scopes=["payouts:create", "payouts:read"],
    ).json()["data"]

    request = Request({"type": "http", "method": "POST", "path": "/v1/payouts", "headers": [], "client": ("1.2.3.4", 1)})
    context = verify_api_key(request, created["plaintext_key"])
    assert sorted(context.scopes) == ["payouts:create", "payouts:read"]


def test_standard_key_is_still_standard(admin, fake_client):
    _merchant, user_id = admin
    response = _create(user_id, name="Collections", environment="sandbox", scopes=["collections:write"])
    assert response.status_code == 201, response.text
    assert _stored(fake_client, response.json()["data"]["id"])["key_type"] == "standard"
