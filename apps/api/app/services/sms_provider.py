"""The Upesi SMS adapter.

Written against the official documentation at https://upesisms.com/docs
(and its companion https://upesisms.com/ai.md), read 2026-12-11. Everything
this file assumes about the provider is written down here, because the
difference between two of its responses is the difference between a
merchant getting one text and getting two.

**Contract used.**
  POST https://upesisms.com/v1/sms/send        one message, one recipient
  GET  https://upesisms.com/v1/account/balance  credits left (display only)
  Authorization: Bearer <UPESI_SMS_API_KEY>, Content-Type: application/json
  Body: to, message, sender_id, type, reference

The host is a constant here, never configuration and never anything a
browser sends: the bearer key goes to this one host or nowhere. Redirects
are disabled for the same reason - a 3xx must not carry the key on to a
host we did not choose.

**The one rule.** A response we did not understand is never retried with
a fresh reference. The reference is the row's idempotency key, derived
from the subject of the message and stored on the row before the first
attempt (app/services/sms_messages.py). Upesi documents that "sending the
same reference again returns the first result and is not charged twice",
so every retry of one message - after a timeout, a 5xx, a crash, a pause
- carries the identical reference and cannot become a second SMS. Minting
a new reference to "try again cleanly" is the one action that would turn
an uncertain outcome into a duplicate.

**Accepted is not delivered.** A 2xx with status `queued` means Upesi has
taken the message. It says nothing about a handset. Every acceptance maps
to `accepted` (row status 'pending'), never to anything that reads as
delivered. Upesi documents no delivery callback, and this module does not
poll the status endpoints, so delivery stays unconfirmed - see
docs/SMS_NOTIFICATIONS.md.

**Outcomes.**
  accepted    2xx success, message queued/scheduled/submitted. Not delivered.
  duplicate   2xx success with "duplicate": true - the first send with this
              reference stands. Nothing new was sent or charged.
  rejected    2xx, but the message itself came back failed/rejected/expired/
              dnd, or every recipient was skipped. Retrying the same
              reference replays the same answer, so it is parked.
  no_credits  402 insufficient_credits. Nothing sent or charged.
  config      401/403/404/422 and other 4xx: key, permission, sender, number
              or message. A person has to fix something.
  throttled   429. Retried after a wait without spending an attempt.
  paused      503 sending_paused. Nothing sent or charged; retry later with
              the same reference (documented).
  unknown     timeout, network error, 5xx, 3xx, or a response we cannot
              read. Retried with the same reference, never a new one.

**What is kept.** Only the Upesi message_id, a status word from a fixed
list, the credits figure, and an error code from a fixed list mapped to
our own wording. Provider free text (error.message), recipient numbers,
message bodies and the raw payload are never stored, logged or returned.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import get_settings
from app.core.rate_limit import RateLimitExceededError, enforce_rate_limit
from app.services.sms_text import message_cost

logger = logging.getLogger("infinity.sms")

# Fixed, not configurable. See the module docstring.
UPESI_API_BASE = "https://upesisms.com/v1"
SEND_PATH = "/sms/send"
BALANCE_PATH = "/account/balance"

# Documented: up to 5 parts per message (765 GSM-7 / 335 UCS-2 characters).
# Longer is a 422 too_long on every attempt, so it is refused here before
# a request is made.
MAX_PARTS = 5

# Documented default account limit: 10 requests/second. The configured
# rate is clamped below 90% of it.
DOCUMENTED_LIMIT_PER_MINUTE = 600
MAX_RATE_PER_MINUTE = 540

# Anything larger than this is not a response to a one-recipient send and
# is not parsed.
_MAX_RESPONSE_BYTES = 64 * 1024

# Upesi message ids look like msg_8Kx2Lq0aZ1rT. Anything else is dropped
# rather than stored.
_MESSAGE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# A header value must be printable ASCII with no whitespace. A key that
# is not is a deployment fault; httpx would otherwise raise with the
# value in the exception.
_KEY_SHAPE = re.compile(r"^[\x21-\x7e]{8,256}$")

# Per-message status words from the documented table.
_ACCEPTED_STATUSES = frozenset(
    {
        "queued",
        "scheduled",
        "awaiting_approval",
        "submitted",
        "sent",
        # Documented as "network has not answered; we keep asking, never
        # resent". Still not a delivery.
        "unknown",
        # Recorded as the provider's word, but never treated as proof of
        # delivery from a send response.
        "delivered",
    }
)
_REJECTED_STATUSES = frozenset({"failed", "rejected", "expired", "dnd"})

# Every documented error code, mapped to our own wording. Provider text is
# never passed through: it can echo the request, and it is not ours to
# show. A code not in this table is reported by HTTP status only.
_ERROR_TEXT: dict[str, str] = {
    "missing_token": "Upesi did not receive an API key",
    "invalid_token": "Upesi rejected the API key (wrong, revoked or expired)",
    "permission_denied": "The Upesi API key lacks permission to send SMS",
    "ip_not_allowed": "The Upesi API key is restricted to other IP addresses",
    "account_suspended": "The Upesi account is suspended",
    "reseller_suspended": "The Upesi reseller account is suspended",
    "not_reseller": "The Upesi account is not a reseller",
    "insufficient_credits": "Not enough Upesi SMS credits; nothing was sent or charged",
    "not_found": "Upesi did not recognise the endpoint",
    "account_not_found": "Upesi did not recognise the account",
    "sender_not_approved": "The sender ID is not approved on the Upesi account",
    "invalid_sender": "Upesi rejected the sender ID",
    "empty_message": "Upesi rejected an empty message",
    "no_recipients": "Upesi found no recipient",
    "nothing_to_send": "Upesi found nothing to send",
    "too_long": "The message is longer than Upesi allows (5 parts)",
    "too_many": "Too many recipients for one request",
    "invalid_phone": "Upesi rejected the recipient number",
    "invalid_credits": "Upesi rejected the credit amount",
    "invalid_date": "Upesi rejected a date",
    "documents_required": "Upesi requires account documents before sending",
    "rate_limited": "Upesi rate limit reached; will retry",
    "too_many_otps": "Upesi OTP limit reached",
    "server_error": "Upesi reported a server error; outcome unknown, will retry with the same reference",
    "sending_paused": "Upesi has paused sending; nothing was sent, will retry with the same reference",
    # Ours, not Upesi's.
    "timeout": "Timed out waiting for Upesi; outcome unknown, will retry with the same reference",
    "network_error": "Could not reach Upesi; outcome unknown, will retry with the same reference",
    "redirect": "Upesi answered with a redirect, which is not followed; outcome unknown",
    "unrecognised_response": "Upesi's response could not be understood; outcome unknown",
    "recipient_skipped": "Upesi skipped the recipient (invalid, duplicate or opted out)",
    "message_failed": "Upesi reported the message as not sent",
    "message_too_long": "The message is longer than Upesi allows (5 parts); not sent",
    "empty_message_local": "The message is empty; not sent",
}

# Documented codes per HTTP status, used only to recognise a code; the
# status alone decides the outcome.
_KNOWN_CODES = frozenset(_ERROR_TEXT)


@dataclass
class SmsResult:
    outcome: str
    status_code: int | None = None
    # Upesi's message_id, validated. The one identifier we keep.
    provider_ref: str | None = None
    # A word from the documented status table, or None.
    provider_status: str | None = None
    credits_used: float | None = None
    retry_after_seconds: int | None = None
    # A code from _ERROR_TEXT (or http_<status>), never provider text.
    error_code: str | None = None
    # Our own wording for error_code. Safe to store and display.
    error: str | None = None


class SmsNotConfigured(RuntimeError):
    """No usable API key or no sender ID. Raised rather than returned: this
    is a deployment mistake, not a per-message outcome, and it should stop a
    sweep rather than mark 60 messages failed. The message never contains
    the key."""


def _fail(outcome: str, code: str, status_code: int | None = None, **extra: Any) -> SmsResult:
    return SmsResult(
        outcome=outcome,
        status_code=status_code,
        error_code=code,
        error=_ERROR_TEXT.get(code) or f"Upesi rejected the request (HTTP {status_code})",
        **extra,
    )


def _api_key() -> str:
    key = (get_settings().upesi_sms_api_key or "").strip()
    if not key:
        raise SmsNotConfigured("UPESI_SMS_API_KEY is not configured")
    if not _KEY_SHAPE.match(key):
        raise SmsNotConfigured("UPESI_SMS_API_KEY is not a valid header value")
    return key


def _timeout() -> float:
    configured = get_settings().upesi_sms_timeout_seconds
    return float(min(max(configured or 15, 1), 60))


# Replaced in tests with an httpx.MockTransport. None means the real
# network transport.
_transport: httpx.BaseTransport | None = None


def _client(timeout: float) -> httpx.Client:
    return httpx.Client(
        timeout=timeout,
        # Never follow: a redirect would re-send the Authorization header
        # to wherever Location points.
        follow_redirects=False,
        transport=_transport,
    )


def reserve_send_slot() -> None:
    """Take one slot from our in-process send budget.

    Raises RateLimitExceededError when the budget is spent, which stops
    the current batch rather than queueing behind a sleep - the sweep runs
    again shortly and the messages are still there.

    This is an in-process counter, and it is equivalent to an account-wide
    one only because the dispatch sweep holds the 'sms_dispatch' scheduler
    lease and so runs in exactly one replica at a time. That is a real
    coupling: drop the lease and this silently becomes a per-replica
    limit, letting two replicas send twice the budget.
    """
    configured = get_settings().upesi_sms_rate_limit_per_minute
    enforce_rate_limit(
        scope="upesi_sms_send",
        key="account",
        limit=min(max(configured or 1, 1), MAX_RATE_PER_MINUTE),
        window_seconds=60,
    )


def _json_object(response: httpx.Response) -> dict:
    if len(response.content) > _MAX_RESPONSE_BYTES:
        return {}
    try:
        body = response.json()
    except Exception:  # noqa: BLE001 — a non-JSON body is still a status code
        return {}
    return body if isinstance(body, dict) else {}


def _error_code(body: dict) -> str | None:
    error = body.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) and code in _KNOWN_CODES else None


def _status_word(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    word = value.strip().lower()
    return word if word in _ACCEPTED_STATUSES or word in _REJECTED_STATUSES else None


def _bounded_number(value: object, upper: float = 1_000_000) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number < 0 or number > upper:
        return None
    return number


def _retry_after(response: httpx.Response) -> int:
    raw = response.headers.get("Retry-After", "")
    try:
        seconds = int(raw)
    except ValueError:
        return 60
    return min(max(seconds, 1), 3600)


def _classify_success(code: int, body: dict) -> SmsResult:
    if body.get("success") is not True:
        return _fail("unknown", "unrecognised_response", code)

    messages = body.get("messages")
    first = messages[0] if isinstance(messages, list) and messages else None
    if not isinstance(first, dict):
        skipped = body.get("skipped")
        if isinstance(skipped, dict) and any(
            (_bounded_number(v) or 0) > 0 for v in skipped.values()
        ):
            return _fail("rejected", "recipient_skipped", code)
        return _fail("unknown", "unrecognised_response", code)

    message_id = first.get("message_id")
    common: dict[str, Any] = {
        "status_code": code,
        "provider_ref": message_id
        if isinstance(message_id, str) and _MESSAGE_ID.match(message_id)
        else None,
        "credits_used": _bounded_number(first.get("credits"), upper=1000),
    }
    status = _status_word(first.get("status")) or _status_word(body.get("status"))
    common["provider_status"] = status

    # The per-message status decides first. A duplicate replays the first
    # result, so a message that failed the first time reads as failed again
    # rather than as a fresh acceptance.
    if status in _REJECTED_STATUSES:
        return SmsResult(
            outcome="rejected",
            error_code="message_failed",
            error=_ERROR_TEXT["message_failed"],
            **common,
        )
    if status in _ACCEPTED_STATUSES:
        return SmsResult(outcome="duplicate" if body.get("duplicate") is True else "accepted", **common)
    return SmsResult(
        outcome="unknown",
        error_code="unrecognised_response",
        error=_ERROR_TEXT["unrecognised_response"],
        **common,
    )


def _classify(response: httpx.Response) -> SmsResult:
    """Map one Upesi response onto an outcome. All of the care in this
    module is here."""
    code = response.status_code
    body = _json_object(response)

    if 200 <= code < 300:
        return _classify_success(code, body)

    if 300 <= code < 400:
        # Not followed. We cannot tell whether anything was processed.
        return _fail("unknown", "redirect", code)

    error_code = _error_code(body)

    if code == 402:
        return _fail("no_credits", "insufficient_credits", code)

    if code == 429:
        return _fail(
            "throttled", error_code or "rate_limited", code, retry_after_seconds=_retry_after(response)
        )

    if code == 503 and error_code == "sending_paused":
        # Documented: nothing sent or charged; already-accepted messages
        # stay queued; retry later with the same reference.
        return _fail("paused", "sending_paused", code, retry_after_seconds=300)

    if 400 <= code < 500:
        # 401 missing/invalid token, 403 permission/IP/suspension, 404,
        # 422 sender/number/length/... - none improves by being retried.
        return _fail("config", error_code or f"http_{code}", code)

    # 500 server_error, any other 5xx (including a 503 that is not the
    # documented pause), or anything else: we do not know whether it was
    # accepted. The stable reference is what makes retrying it safe.
    return _fail("unknown", error_code or "server_error", code)


def send_sms(*, to: str, sender: str, message: str, idempotency_key: str) -> SmsResult:
    """One message to one recipient, with `idempotency_key` as Upesi's
    `reference`.

    One recipient per request on purpose: a batch returns per-recipient
    results that then have to be reconciled against our rows, and a partial
    failure inside a batch is far easier to mishandle than a failure of a
    request that only ever had one message in it.

    There is no dry run. Upesi documents none, and every call to this
    function is a real, chargeable send.

    Never raises for a provider answer - every outcome comes back as an
    SmsResult. Raises only SmsNotConfigured, which is a deployment fault.
    """
    key = _api_key()
    if not sender or not sender.strip():
        raise SmsNotConfigured("UPESI_SMS_SENDER_ID is not configured")
    if sender.strip() == "-":
        # The placeholder a row gets when it was queued with no sender
        # configured. That row can never be sent as it is; the rest of the
        # queue is unaffected, so it is parked rather than stopping the
        # sweep.
        return _fail("config", "invalid_sender")
    if not idempotency_key:
        # Never send without a reference: without one a retry is a second
        # message.
        raise ValueError("idempotency_key is required")

    parts = message_cost(message or "")["segments"]
    if parts == 0:
        return _fail("config", "empty_message_local")
    if parts > MAX_PARTS:
        return _fail("config", "message_too_long")

    payload = {
        "to": to,
        "message": message,
        "sender_id": sender.strip(),
        # Explicit, although it is Upesi's default: promotional messages
        # are held outside 06:00-21:00 Tanzania time.
        "type": "transactional",
        "reference": idempotency_key,
    }
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    try:
        with _client(_timeout()) as client:
            response = client.post(f"{UPESI_API_BASE}{SEND_PATH}", json=payload, headers=headers)
    except httpx.TimeoutException:
        # Safe to retry *with the same reference*: either it never arrived,
        # or it did and the replay returns the original result.
        result = _fail("unknown", "timeout")
    except httpx.HTTPError:
        result = _fail("unknown", "network_error")
    else:
        result = _classify(response)

    # Outcome and codes only: never the number, the text, the key or the
    # provider's own words.
    logger.info(
        "sms_provider_result outcome=%s http=%s code=%s",
        result.outcome,
        result.status_code,
        result.error_code,
    )
    return result


def get_balance() -> float | None:
    """Remaining Upesi credits, or None if we cannot tell.

    Display only, and kept apart from preview and estimates: a balance is
    not a quote. Never raises - a credit figure is useful context, not
    something worth failing a page over. None means unavailable, and the
    UI says so.
    """
    try:
        key = _api_key()
    except SmsNotConfigured:
        return None
    try:
        with _client(min(_timeout(), 10.0)) as client:
            response = client.get(
                f"{UPESI_API_BASE}{BALANCE_PATH}",
                headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
            )
    except httpx.HTTPError:
        logger.info("sms_balance_unavailable reason=network")
        return None
    if response.status_code != 200:
        logger.info("sms_balance_unavailable reason=http_%s", response.status_code)
        return None
    body = _json_object(response)
    data = body.get("data")
    if body.get("success") is not True or not isinstance(data, dict):
        logger.info("sms_balance_unavailable reason=unrecognised")
        return None
    return _bounded_number(data.get("credits"), upper=1_000_000_000)


__all__ = [
    "MAX_PARTS",
    "UPESI_API_BASE",
    "RateLimitExceededError",
    "SmsNotConfigured",
    "SmsResult",
    "get_balance",
    "reserve_send_slot",
    "send_sms",
]
