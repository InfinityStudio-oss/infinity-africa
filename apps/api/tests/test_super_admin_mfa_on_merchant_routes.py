"""A super admin's second factor applies on merchant-scoped routes too.

require_super_admin demanded an aal2 session for /v1/admin/*, but the
three places that let a super admin past a merchant check -
require_role, get_merchant_actor and authorize_merchant_action -
returned early without asking. So a super admin's password alone acted
on any merchant through /v1/merchants/{id}/... and the flat routes.

Pinned both ways: blocked without a second factor when
REQUIRE_SUPER_ADMIN_MFA is on, allowed with one, unchanged when the
setting is off, and merchant members are unaffected throughout.
"""

import uuid

import pytest
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.testclient import TestClient

from app.auth import dependencies
from app.config import get_settings
from app.core.errors import MfaRequiredError
from app.main import app
from app.schemas.auth import AuthenticatedCaller, AuthenticatedUser
from app.schemas.enums import UserRole
from tests.factories import (
    TEST_JWT_SECRET,
    auth_headers,
    create_merchant,
    make_merchant_member,
    make_super_admin,
)

client = TestClient(app)


@pytest.fixture
def mfa(monkeypatch):
    def _set(on: bool):
        monkeypatch.setenv("SUPABASE_JWT_SECRET", TEST_JWT_SECRET)
        monkeypatch.setenv("REQUIRE_SUPER_ADMIN_MFA", "true" if on else "false")
        get_settings.cache_clear()

    yield _set
    get_settings.cache_clear()


def _admin(fake_client):
    user_id = uuid.uuid4()
    make_super_admin(fake_client, user_id)
    return user_id


# --- require_role, over HTTP --------------------------------------------------


def test_super_admin_without_second_factor_is_blocked_on_merchant_route(fake_client, mfa):
    mfa(True)
    merchant_id = create_merchant(fake_client)["id"]
    response = client.get(f"/v1/merchants/{merchant_id}", headers=auth_headers(_admin(fake_client), aal="aal1"))
    assert response.status_code == 403
    assert "mfa_required" in response.text


def test_super_admin_with_second_factor_passes(fake_client, mfa):
    mfa(True)
    merchant_id = create_merchant(fake_client)["id"]
    response = client.get(f"/v1/merchants/{merchant_id}", headers=auth_headers(_admin(fake_client), aal="aal2"))
    assert response.status_code == 200


def test_setting_off_leaves_super_admin_access_unchanged(fake_client, mfa):
    mfa(False)
    merchant_id = create_merchant(fake_client)["id"]
    response = client.get(f"/v1/merchants/{merchant_id}", headers=auth_headers(_admin(fake_client), aal="aal1"))
    assert response.status_code == 200


def test_merchant_member_needs_no_second_factor(fake_client, mfa):
    mfa(True)
    merchant_id = create_merchant(fake_client)["id"]
    user_id = uuid.uuid4()
    make_merchant_member(fake_client, uuid.UUID(merchant_id), user_id, "MERCHANT_ADMIN")
    response = client.get(f"/v1/merchants/{merchant_id}", headers=auth_headers(user_id, aal="aal1"))
    assert response.status_code == 200


# --- authorize_merchant_action and get_merchant_actor, directly ----------------


def _caller(user_id, aal):
    user = AuthenticatedUser(id=user_id, assurance_level=aal)
    return AuthenticatedCaller(actor_type="user", actor_id=user_id, user=user)


def test_flat_route_check_blocks_super_admin_without_second_factor(fake_client, mfa):
    mfa(True)
    with pytest.raises(MfaRequiredError):
        dependencies.authorize_merchant_action(_caller(_admin(fake_client), "aal1"), uuid.uuid4())


def test_flat_route_check_passes_super_admin_with_second_factor(fake_client, mfa):
    mfa(True)
    dependencies.authorize_merchant_action(_caller(_admin(fake_client), "aal2"), uuid.uuid4())


def test_merchant_actor_blocks_super_admin_without_second_factor(fake_client, mfa, monkeypatch):
    mfa(True)
    admin_id = _admin(fake_client)
    monkeypatch.setattr(
        dependencies, "get_current_user", lambda _c: AuthenticatedUser(id=admin_id, assurance_level="aal1")
    )
    dependency = dependencies.get_merchant_actor()
    request = type("R", (), {"url": type("U", (), {"path": "/x"})(), "headers": {}, "client": None})()
    with pytest.raises(MfaRequiredError):
        dependency(request=request, merchant_id=uuid.uuid4(), api_key=None, credentials=HTTPAuthorizationCredentials(scheme="Bearer", credentials="jwt"))
