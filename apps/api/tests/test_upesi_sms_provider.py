"""The Upesi SMS adapter against its documented contract.

Every request goes to an httpx.MockTransport installed on
sms_provider._transport. Nothing here can reach upesisms.com: a real
request would be a real, chargeable SMS to a real number.

What is pinned down:
  * the exact endpoint, method, bearer header and JSON body, including the
    stable `reference`;
  * that acceptance ("queued") is never read as delivery;
  * that a duplicate replay, a timeout and an unreadable answer can never
    lead to a second message with a different reference;
  * that every documented error maps to a clear internal outcome;
  * that redirects are not followed, so the key cannot leave the host;
  * that no provider text, number, message body or key leaks into the
    result or the logs.
"""

import json
import logging
import uuid
from datetime import datetime, timezone

import httpx
import pytest

from app.config import get_settings
from app.core.rate_limit import _limiter
from app.services import sms_provider
from app.services.sms_dispatch import dispatch_pending_sms
from app.services.sms_provider import SmsNotConfigured, send_sms
from tests.factories import create_merchant

KEY = "usms_live_" + "TestOnlyNotARealKey0001"
PHONE = "255712000321"
BODY = "InfinityPay: Umetoa TZS 10,000."
REF = "ipay-d-0123456789abcdef0123456789abcdef"
PROVIDER_TEXT = "Not enough SMS credits: this needs 120, you have 40 SECRET-PROVIDER-WORDS"


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setenv("UPESI_SMS_ENABLED", "true")
    monkeypatch.setenv("UPESI_SMS_API_KEY", KEY)
    monkeypatch.setenv("UPESI_SMS_SENDER_ID", "INFINITYPAY")
    monkeypatch.setenv("UPESI_SMS_TIMEOUT_SECONDS", "15")
    get_settings.cache_clear()
    _limiter._hits.clear()
    yield
    _limiter._hits.clear()
    get_settings.cache_clear()


class _Provider:
    """A scripted Upesi. Each request pops the next answer; an answer can
    be an httpx.Response or an exception to raise."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def bodies(self) -> list[dict]:
        return [json.loads(r.content) for r in self.requests]


def _install(monkeypatch, *answers) -> _Provider:
    provider = _Provider(*answers)
    monkeypatch.setattr(sms_provider, "_transport", httpx.MockTransport(provider))
    return provider


def _accepted(status="queued", *, duplicate=False, code=201, message_id="msg_8Kx2Lq0aZ1rT"):
    return httpx.Response(
        code,
        json={
            "success": True,
            "duplicate": duplicate,
            "batch_id": "6f1c3a2e-0000-0000-0000-000000000000",
            "status": status,
            "recipients": 1,
            "credits_deducted": 0 if duplicate else 1,
            "balance": 4210,
            "skipped": {"invalid": 0, "duplicates": 0, "opted_out": 0},
            "messages": [
                {"message_id": message_id, "to": PHONE, "status": status, "parts": 1, "credits": 1}
            ],
            "timestamp": "2026-12-11T09:00:00.000Z",
        },
    )


def _error(code: int, error_code: str, **headers):
    return httpx.Response(
        code,
        json={"success": False, "error": {"code": error_code, "message": PROVIDER_TEXT}},
        headers=headers,
    )


def _send():
    return send_sms(to=PHONE, sender="INFINITYPAY", message=BODY, idempotency_key=REF)


# --- the request ------------------------------------------------------


def test_the_request_matches_the_documented_contract(monkeypatch):
    provider = _install(monkeypatch, _accepted())

    _send()

    assert len(provider.requests) == 1
    request = provider.requests[0]
    assert request.method == "POST"
    assert str(request.url) == "https://upesisms.com/v1/sms/send"
    assert request.headers["Authorization"] == f"Bearer {KEY}"
    assert request.headers["Content-Type"] == "application/json"
    assert provider.bodies()[0] == {
        "to": PHONE,
        "message": BODY,
        "sender_id": "INFINITYPAY",
        "type": "transactional",
        "reference": REF,
    }
    # The body field only - no competing Idempotency-Key header.
    assert "Idempotency-Key" not in request.headers


def test_the_host_cannot_be_moved_by_configuration(monkeypatch):
    monkeypatch.setenv("UPESI_SMS_BASE_URL", "https://attacker.invalid")
    monkeypatch.setenv("OASIS_SMS_BASE_URL", "https://attacker.invalid")
    get_settings.cache_clear()
    provider = _install(monkeypatch, _accepted())

    _send()

    assert provider.requests[0].url.host == "upesisms.com"
    assert not hasattr(get_settings(), "upesi_sms_base_url")


# --- acceptance is not delivery -----------------------------------------


def test_queued_is_accepted_never_delivered(monkeypatch):
    _install(monkeypatch, _accepted("queued"))

    result = _send()

    assert result.outcome == "accepted"
    assert result.provider_status == "queued"
    assert result.provider_ref == "msg_8Kx2Lq0aZ1rT"
    assert result.credits_used == 1


def test_even_a_delivered_word_in_a_send_response_is_only_acceptance(monkeypatch):
    _install(monkeypatch, _accepted("delivered"))

    result = _send()

    assert result.outcome == "accepted"


@pytest.mark.parametrize("status", ["scheduled", "awaiting_approval", "submitted", "sent"])
def test_every_waiting_status_is_acceptance(monkeypatch, status):
    _install(monkeypatch, _accepted(status))
    assert _send().outcome == "accepted"


def test_a_duplicate_reference_is_recognised_and_nothing_new_is_sent(monkeypatch):
    _install(monkeypatch, _accepted(duplicate=True, code=200))

    result = _send()

    assert result.outcome == "duplicate"


def test_a_duplicate_of_a_failed_message_stays_failed(monkeypatch):
    """The replay returns the first result. A message that failed the
    first time must not turn into an acceptance on the second."""
    _install(monkeypatch, _accepted("failed", duplicate=True, code=200))

    assert _send().outcome == "rejected"


@pytest.mark.parametrize("status", ["failed", "rejected", "expired", "dnd"])
def test_a_message_that_came_back_refused_is_rejected(monkeypatch, status):
    _install(monkeypatch, _accepted(status))
    result = _send()
    assert result.outcome == "rejected"
    assert result.error_code == "message_failed"


def test_a_skipped_recipient_is_rejected(monkeypatch):
    _install(
        monkeypatch,
        httpx.Response(
            201,
            json={
                "success": True,
                "recipients": 0,
                "skipped": {"invalid": 0, "duplicates": 0, "opted_out": 1},
                "messages": [],
            },
        ),
    )
    assert _send().outcome == "rejected"


# --- documented errors ---------------------------------------------------


@pytest.mark.parametrize(
    ("http", "code", "outcome"),
    [
        (401, "missing_token", "config"),
        (401, "invalid_token", "config"),
        (403, "permission_denied", "config"),
        (403, "ip_not_allowed", "config"),
        (403, "account_suspended", "config"),
        (402, "insufficient_credits", "no_credits"),
        (422, "sender_not_approved", "config"),
        (422, "invalid_phone", "config"),
        (422, "too_long", "config"),
        (429, "rate_limited", "throttled"),
        (503, "sending_paused", "paused"),
        (500, "server_error", "unknown"),
    ],
)
def test_every_documented_error_maps_to_a_clear_outcome(monkeypatch, http, code, outcome):
    _install(monkeypatch, _error(http, code))

    result = _send()

    assert result.outcome == outcome
    assert result.error_code == code
    assert result.status_code == http
    assert result.error and PROVIDER_TEXT not in result.error


def test_rate_limiting_honours_a_bounded_retry_after(monkeypatch):
    _install(monkeypatch, _error(429, "rate_limited", **{"Retry-After": "45"}))
    assert _send().retry_after_seconds == 45

    _install(monkeypatch, _error(429, "rate_limited", **{"Retry-After": "999999"}))
    assert _send().retry_after_seconds == 3600


def test_a_pause_is_retried_later(monkeypatch):
    _install(monkeypatch, _error(503, "sending_paused"))
    result = _send()
    assert result.outcome == "paused"
    assert result.retry_after_seconds == 300


@pytest.mark.parametrize("http", [500, 502, 503, 504])
def test_a_server_error_is_unknown_not_failed(monkeypatch, http):
    _install(monkeypatch, httpx.Response(http, text="<html>bad gateway</html>"))
    assert _send().outcome == "unknown"


def test_an_unfamiliar_error_code_is_not_echoed(monkeypatch):
    _install(monkeypatch, _error(422, "brand_new_code_we_never_saw"))

    result = _send()

    assert result.outcome == "config"
    assert result.error_code == "http_422"
    assert "brand_new_code" not in (result.error or "")


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(201, text="not json"),
        httpx.Response(201, json={"success": False}),
        httpx.Response(201, json={"success": True}),
        httpx.Response(201, json={"success": True, "messages": ["x"]}),
        httpx.Response(201, json={"success": True, "messages": [{"status": "weird"}]}),
        httpx.Response(201, json=[1, 2, 3]),
        httpx.Response(201, content=b"{" + b" " * (70 * 1024) + b"}"),
    ],
)
def test_an_unreadable_success_is_unknown(monkeypatch, response):
    _install(monkeypatch, response)
    assert _send().outcome == "unknown"


def test_a_malformed_message_id_is_not_stored(monkeypatch):
    _install(monkeypatch, _accepted(message_id="msg 1; DROP TABLE"))
    result = _send()
    assert result.outcome == "accepted"
    assert result.provider_ref is None


# --- transport failures and redirects ------------------------------------


def test_a_timeout_is_unknown(monkeypatch):
    _install(monkeypatch, httpx.ReadTimeout("slow"))
    result = _send()
    assert result.outcome == "unknown"
    assert result.error_code == "timeout"


def test_a_network_error_is_unknown(monkeypatch):
    _install(monkeypatch, httpx.ConnectError("down"))
    assert _send().outcome == "unknown"


def test_redirects_are_never_followed(monkeypatch):
    """Following one would carry the bearer key to wherever Location
    points."""
    provider = _install(
        monkeypatch, httpx.Response(302, headers={"Location": "https://attacker.invalid/steal"})
    )

    result = _send()

    assert result.outcome == "unknown"
    assert result.error_code == "redirect"
    assert len(provider.requests) == 1
    assert all(r.url.host == "upesisms.com" for r in provider.requests)


def test_the_client_disables_redirects_and_uses_the_short_timeout():
    with sms_provider._client(sms_provider._timeout()) as client:
        assert client.follow_redirects is False
        assert client.timeout.read == 15


@pytest.mark.parametrize(("configured", "expected"), [("0", 15), ("999", 60), ("5", 5)])
def test_the_timeout_is_clamped(monkeypatch, configured, expected):
    monkeypatch.setenv("UPESI_SMS_TIMEOUT_SECONDS", configured)
    get_settings.cache_clear()
    assert sms_provider._timeout() == expected


# --- the retry path keeps the same reference ----------------------------


def _queue(fake_client, key):
    merchant = create_merchant(fake_client)
    return fake_client.seed(
        "sms_messages",
        {
            "merchant_id": merchant["id"],
            "purpose": "withdrawal_complete",
            "disbursement_id": str(uuid.uuid4()),
            "recipient_phone": PHONE,
            "sender_id": "INFINITYPAY",
            "body": BODY,
            "status": "queued",
            "attempts": 0,
            "idempotency_key": key,
            "next_attempt_at": datetime.now(timezone.utc).isoformat(),
        },
    )


def _row(fake_client, row_id):
    return next(r for r in fake_client.table("sms_messages")._table.rows if r["id"] == row_id)


@pytest.mark.parametrize(
    "first",
    [
        httpx.ReadTimeout("slow"),
        httpx.Response(500, json={"success": False, "error": {"code": "server_error"}}),
        httpx.Response(201, text="garbage"),
    ],
)
def test_an_uncertain_send_is_retried_with_the_same_reference(fake_client, monkeypatch, first):
    """End to end through the real adapter: an uncertain first attempt,
    then Upesi recognising the reference. Two requests, one reference,
    and the row ends 'pending' - never a second, different message."""
    row = _queue(fake_client, REF)
    provider = _install(monkeypatch, first, _accepted(duplicate=True, code=200))

    dispatch_pending_sms(fake_client)
    saved = _row(fake_client, row["id"])
    assert saved["status"] == "queued"
    saved["next_attempt_at"] = datetime.now(timezone.utc).isoformat()
    dispatch_pending_sms(fake_client)

    assert [b["reference"] for b in provider.bodies()] == [REF, REF]
    saved = _row(fake_client, row["id"])
    assert saved["status"] == "pending"
    assert saved["idempotency_key"] == REF


def test_an_accepted_row_is_never_offered_again(fake_client, monkeypatch):
    row = _queue(fake_client, REF)
    provider = _install(monkeypatch, _accepted())

    dispatch_pending_sms(fake_client)
    dispatch_pending_sms(fake_client)

    assert len(provider.requests) == 1
    saved = _row(fake_client, row["id"])
    assert saved["status"] == "pending"
    assert saved["provider_ref"] == "msg_8Kx2Lq0aZ1rT"
    assert not saved.get("sent_at")


def test_a_stored_row_carries_no_provider_text(fake_client, monkeypatch):
    row = _queue(fake_client, REF)
    _install(monkeypatch, _error(402, "insufficient_credits"))

    dispatch_pending_sms(fake_client)

    saved = _row(fake_client, row["id"])
    assert saved["status"] == "failed"
    assert PROVIDER_TEXT not in json.dumps(saved, default=str)
    assert "raw" not in saved and "provider_response" not in saved


# --- nothing leaks -------------------------------------------------------


def test_logs_carry_no_number_body_key_or_provider_text(monkeypatch, caplog):
    # Attached to the logger itself: once app.main is imported elsewhere in
    # the suite, 'infinity.*' may not propagate to the root handler caplog
    # normally listens on.
    sms_logger = logging.getLogger("infinity.sms")
    # setLevel (via caplog) rather than assigning .level: it also clears the
    # logger's isEnabledFor cache, which an earlier test may have filled.
    caplog.set_level(logging.DEBUG, logger="infinity.sms")
    sms_logger.addHandler(caplog.handler)
    try:
        for answer in (_accepted(), _error(402, "insufficient_credits"), httpx.ReadTimeout("x")):
            _install(monkeypatch, answer)
            _send()
    finally:
        sms_logger.removeHandler(caplog.handler)

    text = caplog.text
    assert "sms_provider_result" in text
    for secret in (PHONE, BODY, KEY, PROVIDER_TEXT, "Bearer"):
        assert secret not in text


def test_the_result_carries_no_number_body_or_key(monkeypatch):
    _install(monkeypatch, _error(422, "invalid_phone"))
    dumped = json.dumps(_send().__dict__, default=str)
    for secret in (PHONE, BODY, KEY, PROVIDER_TEXT):
        assert secret not in dumped


# --- configuration faults ------------------------------------------------


def test_no_key_raises_before_any_request(monkeypatch):
    monkeypatch.setenv("UPESI_SMS_API_KEY", "")
    get_settings.cache_clear()
    provider = _install(monkeypatch, _accepted())

    with pytest.raises(SmsNotConfigured):
        _send()
    assert provider.requests == []


def test_a_malformed_key_is_refused_without_echoing_it(monkeypatch):
    monkeypatch.setenv("UPESI_SMS_API_KEY", "usms_live_has a space")
    get_settings.cache_clear()
    provider = _install(monkeypatch, _accepted())

    with pytest.raises(SmsNotConfigured) as excinfo:
        _send()
    assert "has a space" not in str(excinfo.value)
    assert provider.requests == []


def test_no_sender_raises(monkeypatch):
    with pytest.raises(SmsNotConfigured):
        send_sms(to=PHONE, sender="", message=BODY, idempotency_key=REF)


def test_the_placeholder_sender_parks_one_row_without_a_request(monkeypatch):
    provider = _install(monkeypatch, _accepted())
    result = send_sms(to=PHONE, sender="-", message=BODY, idempotency_key=REF)
    assert result.outcome == "config"
    assert provider.requests == []


def test_a_message_over_five_parts_is_refused_locally(monkeypatch):
    provider = _install(monkeypatch, _accepted())
    result = send_sms(to=PHONE, sender="INFINITYPAY", message="x" * 800, idempotency_key=REF)
    assert result.outcome == "config"
    assert result.error_code == "message_too_long"
    assert provider.requests == []


def test_a_reference_is_mandatory(monkeypatch):
    _install(monkeypatch, _accepted())
    with pytest.raises(ValueError):
        send_sms(to=PHONE, sender="INFINITYPAY", message=BODY, idempotency_key="")


# --- our rate limit stays under Upesi's -----------------------------------


@pytest.mark.parametrize(("configured", "expected"), [("240", 240), ("100000", 540), ("0", 1)])
def test_the_send_rate_is_clamped_below_the_documented_limit(monkeypatch, configured, expected):
    monkeypatch.setenv("UPESI_SMS_RATE_LIMIT_PER_MINUTE", configured)
    get_settings.cache_clear()
    seen = {}
    monkeypatch.setattr(sms_provider, "enforce_rate_limit", lambda **kw: seen.update(kw))

    sms_provider.reserve_send_slot()

    assert seen["limit"] == expected
    assert seen["limit"] < sms_provider.DOCUMENTED_LIMIT_PER_MINUTE


# --- balance -----------------------------------------------------------


def test_the_balance_is_read_from_the_documented_shape(monkeypatch):
    provider = _install(
        monkeypatch,
        httpx.Response(
            200,
            json={"success": True, "data": {"account": "Asha Shop", "credits": 4211, "unit": "sms_part"}},
        ),
    )

    assert sms_provider.get_balance() == 4211
    request = provider.requests[0]
    assert request.method == "GET"
    assert str(request.url) == "https://upesisms.com/v1/account/balance"
    assert request.headers["Authorization"] == f"Bearer {KEY}"


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(401, json={"success": False, "error": {"code": "invalid_token"}}),
        httpx.Response(200, json={"success": True, "data": {"credits": "lots"}}),
        httpx.Response(200, json={"success": True, "data": {"credits": -5}}),
        httpx.Response(200, text="nope"),
        httpx.Response(302, headers={"Location": "https://attacker.invalid"}),
        httpx.ReadTimeout("slow"),
    ],
)
def test_an_unreadable_balance_is_unavailable_not_an_error(monkeypatch, answer):
    _install(monkeypatch, answer)
    assert sms_provider.get_balance() is None


def test_no_key_means_no_balance_request(monkeypatch):
    monkeypatch.setenv("UPESI_SMS_API_KEY", "")
    get_settings.cache_clear()
    provider = _install(monkeypatch, _accepted())

    assert sms_provider.get_balance() is None
    assert provider.requests == []
