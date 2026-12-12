"""Who controls whether a merchant gets an SMS, and what it costs.

Two things that are easy to get subtly wrong and expensive to discover
late: a settings endpoint that switches SMS off for a merchant simply
because the caller did not mention it, and a cost figure presented as a
quote when it is really our own arithmetic.
"""

import uuid

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.services import sms_provider
from tests.factories import (
    TEST_JWT_SECRET,
    auth_headers,
    create_merchant,
    make_merchant_member,
    make_super_admin,
)

client = TestClient(app)


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setenv("SUPABASE_JWT_SECRET", TEST_JWT_SECRET)
    monkeypatch.setenv("UPESI_SMS_ENABLED", "true")
    monkeypatch.setenv("UPESI_SMS_SENDER_ID", "INFINITYPAY")
    monkeypatch.setenv("UPESI_SMS_API_KEY", "test-key-not-real")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _no_balance_calls(monkeypatch):
    monkeypatch.setattr("app.routers.admin_sms.get_balance", lambda: 1000.0)


def _merchant(fake_client, phone="255712000001"):
    merchant = create_merchant(fake_client, contact_phone=phone)
    user_id = uuid.uuid4()
    make_merchant_member(fake_client, uuid.UUID(merchant["id"]), user_id, "MERCHANT_ADMIN")
    return merchant, user_id


def _settings_row(fake_client, merchant_id):
    return next(
        r
        for r in fake_client.table("merchant_notification_settings")._table.rows
        if r["merchant_id"] == merchant_id
    )


# --- the merchant's own control ----------------------------------------


def test_a_merchant_cannot_turn_on_their_own_sms(fake_client):
    """Policy, 2026-10-17: SMS costs money from a shared provider account,
    so it is a Super Admin control. Refused rather than ignored - a
    caller who sent the field and got a 200 would reasonably believe it
    took effect. Checked at the endpoint, because hiding the UI is not a
    permission."""
    merchant, user_id = _merchant(fake_client)

    response = client.patch(
        "/v1/merchant/notification-settings",
        json={
            "primary_notification_email": "owner@example.com",
            "secondary_notification_email": None,
            "collection_notifications_enabled": True,
            "collection_sms_enabled": True,
            "sms_notification_phone": "0713111222",
        },
        headers=auth_headers(user_id),
    )

    assert response.status_code == 403
    rows = [
        r
        for r in fake_client.table("merchant_notification_settings")._table.rows
        if r["merchant_id"] == merchant["id"]
    ]
    assert not rows or not rows[0].get("collection_sms_enabled")


def test_a_merchant_cannot_change_their_email_preferences_either(fake_client):
    """This used to assert the opposite, and the assertion was right at
    the time: when SMS became a Super Admin control on 2026-10-17 the
    refusal was deliberately narrow, and the email fields on the same
    card kept working.

    The email fields followed on 2026-11-01, so the whole body is now an
    InfinityPay control and the endpoint refuses outright. Rewritten
    rather than deleted, because the thing worth pinning is that the
    refusal is still explicit — a caller that sent these and got a 200
    would believe they had taken effect.

    What a merchant may still do is READ, which the portal's read-only
    summary depends on; see tests/test_merchant_notification_settings.py.
    """
    _merchant_id, user_id = _merchant(fake_client)

    response = client.patch(
        "/v1/merchant/notification-settings",
        json={
            "primary_notification_email": "finance@example.com",
            "secondary_notification_email": None,
            "collection_notifications_enabled": True,
        },
        headers=auth_headers(user_id),
    )

    assert response.status_code == 403
    assert "managed by InfinityPay" in response.json()["error"]["message"]

    # And reading still works.
    assert client.get("/v1/merchant/notification-settings", headers=auth_headers(user_id)).status_code == 200






# --- Super Admin turning it on merchant by merchant --------------------


def test_a_super_admin_can_enable_sms_for_one_merchant(fake_client):
    """How the rollout in docs/SMS_NOTIFICATIONS.md actually happens."""
    merchant, _user_id = _merchant(fake_client)
    admin_id = uuid.uuid4()
    make_super_admin(fake_client, admin_id)

    response = client.patch(
        f"/v1/admin/merchants/{merchant['id']}/notification-settings",
        json={
            "primary_notification_email": "owner@example.com",
            "secondary_notification_email": None,
            "collection_notifications_enabled": True,
            "collection_sms_enabled": True,
            "sms_notification_phone": "0713111222",
        },
        headers=auth_headers(admin_id),
    )

    assert response.status_code == 200
    row = next(
        r
        for r in fake_client.table("merchant_notification_settings")._table.rows
        if r["merchant_id"] == merchant["id"]
    )
    assert row["collection_sms_enabled"] is True
    # Normalised on the way in, so the worker can trust what it reads.
    assert row["sms_notification_phone"] == "255713111222"


def test_a_merchant_cannot_change_another_merchants_settings(fake_client):
    victim, _victim_user = _merchant(fake_client, phone="255712000777")
    _other, attacker_user = _merchant(fake_client, phone="255712000888")

    response = client.patch(
        f"/v1/admin/merchants/{victim['id']}/notification-settings",
        json={
            "primary_notification_email": "owner@example.com",
            "secondary_notification_email": None,
            "collection_notifications_enabled": True,
            "collection_sms_enabled": True,
        },
        headers=auth_headers(attacker_user),
    )

    assert response.status_code in (401, 403)


# --- cost, and the difference between an estimate and a quote ----------


@pytest.fixture
def no_provider(monkeypatch):
    """Any HTTP request to Upesi fails the test. Upesi has no dry run, so a
    cost check that reached it would be a real, chargeable SMS."""
    calls: list[str] = []

    def _handler(request):
        calls.append(str(request.url))
        raise AssertionError("a cost estimate must never call the provider")

    monkeypatch.setattr(sms_provider, "_transport", httpx.MockTransport(_handler))
    monkeypatch.setattr(
        "app.routers.admin_sms.send_sms",
        lambda **_: (_ for _ in ()).throw(AssertionError("send_sms called")),
        raising=False,
    )
    return calls


def test_the_cost_check_is_a_local_estimate_never_a_provider_call(fake_client, no_provider):
    merchant, _user_id = _merchant(fake_client)
    fake_client.seed(
        "merchant_notification_settings",
        {"merchant_id": merchant["id"], "announcement_sms_enabled": True},
    )
    admin_id = uuid.uuid4()
    make_super_admin(fake_client, admin_id)

    body = client.post(
        "/v1/admin/sms/dry-run",
        json={"body": "Habari njema"},
        headers=auth_headers(admin_id),
    ).json()["data"]

    assert no_provider == []
    assert body["estimate_only"] is True
    assert body["confirmed_by_provider"] is False
    assert body["credits_per_message"] == 1
    assert body["credits_total"] == 1
    # An estimate cannot know the balance or the sender's approval.
    assert body["enough_credits"] is None


def test_the_cost_check_flags_a_message_over_the_provider_part_limit(fake_client, no_provider):
    admin_id = uuid.uuid4()
    make_super_admin(fake_client, admin_id)

    body = client.post(
        "/v1/admin/sms/dry-run", json={"body": "x" * 800}, headers=auth_headers(admin_id)
    ).json()["data"]

    assert body["segments_per_message"] == 6
    assert body["within_provider_part_limit"] is False
    assert no_provider == []


def test_a_cost_check_with_nobody_to_send_to_is_still_only_arithmetic(fake_client, no_provider):
    admin_id = uuid.uuid4()
    make_super_admin(fake_client, admin_id)

    response = client.post(
        "/v1/admin/sms/dry-run", json={"body": "x"}, headers=auth_headers(admin_id)
    )

    assert response.status_code == 200
    assert response.json()["data"]["recipient_count"] == 0
    assert no_provider == []


def test_a_non_admin_cannot_spend_provider_calls_on_a_dry_run(fake_client):
    _merchant_row, user_id = _merchant(fake_client)

    response = client.post(
        "/v1/admin/sms/dry-run", json={"body": "x"}, headers=auth_headers(user_id)
    )

    assert response.status_code in (401, 403)


def test_the_estimate_is_labelled_as_one(fake_client):
    """The preview figure is our arithmetic over the rendered text. Upesi
    has no quote endpoint, so nothing confirms a price, and the figure
    must never be presented as anything but an estimate."""
    merchant, _user_id = _merchant(fake_client)
    fake_client.seed(
        "merchant_notification_settings",
        {"merchant_id": merchant["id"], "announcement_sms_enabled": True},
    )
    admin_id = uuid.uuid4()
    make_super_admin(fake_client, admin_id)

    body = client.post(
        "/v1/admin/sms/preview", json={"body": "Habari"}, headers=auth_headers(admin_id)
    ).json()["data"]

    assert body["estimate_only"] is True
    assert "estimated_credits" in body


def test_preview_never_calls_the_provider(fake_client, no_provider):
    admin_id = uuid.uuid4()
    make_super_admin(fake_client, admin_id)

    response = client.post(
        "/v1/admin/sms/preview", json={"body": "Habari"}, headers=auth_headers(admin_id)
    )

    assert response.status_code == 200
    assert no_provider == []

