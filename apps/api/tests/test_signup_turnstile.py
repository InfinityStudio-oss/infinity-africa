"""Cloudflare Turnstile on the public merchant signup (2026-12-12).

Bots used POST /v1/onboarding/signup to register strangers' email
addresses with spam in the name field. With TURNSTILE_SECRET_KEY set, a
signup needs a token Cloudflare confirms; without it the check is off.
"""

import uuid

import httpx
import pytest
import resend
from fastapi.testclient import TestClient

import app.services.turnstile as turnstile_module
from app.config import get_settings
from app.main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def _configure_settings(monkeypatch):
    monkeypatch.setenv("SUPABASE_JWT_SECRET", "test-secret-do-not-use")
    monkeypatch.setenv("RESEND_API_KEY", "test-resend-key-do-not-use-in-production")
    monkeypatch.setenv("CEO_EMAIL", "ceo@infinitypay.me")
    monkeypatch.setenv("APP_URL", "https://infinitypay.me")
    monkeypatch.setattr(resend.Emails, "send", lambda params: {"id": "resend-test-message-id"})
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _enable(monkeypatch, secret="cf-secret-test"):
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", secret)
    get_settings.cache_clear()


class _FakeCloudflare:
    def __init__(self, *, answer=None, error: Exception | None = None):
        self.answer = answer if answer is not None else {"success": True}
        self.error = error
        self.calls: list[dict] = []

    def client(self, *args, **kwargs):
        fake = self

        class _Client:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def post(self, url, data=None, **_kw):
                fake.calls.append({"url": url, "data": data})
                if fake.error:
                    raise fake.error
                return httpx.Response(200, json=fake.answer)

        return _Client()


def _install(monkeypatch, fake: _FakeCloudflare) -> _FakeCloudflare:
    monkeypatch.setattr(turnstile_module.httpx, "AsyncClient", fake.client)
    return fake


def _form(**overrides) -> dict:
    data = {
        "full_name": "Amani Mushi",
        "email": f"amani-{uuid.uuid4().hex[:8]}@example.com",
        "password": "Str0ng!pass",
        "contact_phone": "+255700000000",
        "nida_number": "19900101-12345-12345-12",
        "business_name": "Amani Traders Ltd",
        "nature_of_business": "Online retail",
        "business_category": "Retail",
        "accepted_terms": "true",
        "accepted_privacy": "true",
    }
    data.update(overrides)
    return data


def _users(fake_client) -> int:
    return len(fake_client.auth.admin._users)


def test_signup_works_without_a_token_while_turnstile_is_not_configured(fake_client, monkeypatch):
    cloudflare = _install(monkeypatch, _FakeCloudflare())

    response = client.post("/v1/onboarding/signup", data=_form())

    assert response.status_code == 201, response.text
    assert cloudflare.calls == []


def test_signup_without_a_token_is_refused_before_any_account_exists(fake_client, monkeypatch):
    _enable(monkeypatch)
    cloudflare = _install(monkeypatch, _FakeCloudflare())
    before = _users(fake_client)

    response = client.post("/v1/onboarding/signup", data=_form())

    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "captcha_failed"
    assert _users(fake_client) == before, "a login was created for a signup that failed the bot check"
    assert cloudflare.calls == [], "Cloudflare was asked about an empty token"


def test_a_token_cloudflare_rejects_is_refused(fake_client, monkeypatch):
    _enable(monkeypatch)
    _install(monkeypatch, _FakeCloudflare(answer={"success": False, "error-codes": ["invalid-input-response"]}))
    before = _users(fake_client)

    response = client.post("/v1/onboarding/signup", data=_form(turnstile_token="forged"))

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "captcha_failed"
    assert _users(fake_client) == before


def test_a_token_cloudflare_confirms_lets_the_signup_through(fake_client, monkeypatch):
    _enable(monkeypatch, secret="cf-secret-xyz")
    cloudflare = _install(monkeypatch, _FakeCloudflare(answer={"success": True}))

    response = client.post("/v1/onboarding/signup", data=_form(turnstile_token="real-token"))

    assert response.status_code == 201, response.text
    assert len(cloudflare.calls) == 1
    call = cloudflare.calls[0]
    assert call["url"] == turnstile_module.SITEVERIFY_URL
    assert call["data"]["secret"] == "cf-secret-xyz"
    assert call["data"]["response"] == "real-token"


def test_an_unreachable_cloudflare_fails_closed(fake_client, monkeypatch):
    _enable(monkeypatch)
    _install(monkeypatch, _FakeCloudflare(error=httpx.ConnectTimeout("down")))
    before = _users(fake_client)

    response = client.post("/v1/onboarding/signup", data=_form(turnstile_token="real-token"))

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "captcha_failed"
    assert _users(fake_client) == before
