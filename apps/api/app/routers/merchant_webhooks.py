"""Self-service webhook configuration — /v1/merchant/webhook-config* and
/v1/merchant/webhook-events.

merchants.webhook_url already existed (services/webhooks.py's
enqueue_webhook_event reads it) but had no API surface for a merchant to set
it themselves. This adds that surface, plus a synchronous "send a test
delivery now" endpoint — deliberately separate from the real outbound queue
(webhook_events, status='pending'): no delivery/retry worker exists yet for
that queue (future work), so a test send is a direct, immediate HTTP POST
that reports its own result rather than pretending to be part of a delivery
pipeline that isn't built.

The signing secret is stored encrypted (merchants.webhook_secret_encrypted,
app/core/secret_box.py) — never plaintext — and returned to the merchant
exactly once, immediately after generation; every other read only ever
reports has_secret: bool. Decrypted only right here, at the moment a real
HMAC signature needs to be computed (send_test_webhook), never logged, never
sent to Super Admin.
"""

import json
import time
import uuid
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends

from app.auth import require_own_merchant_role
from app.core.errors import ValidationAPIError
from app.core.outbound_webhook_http import send_webhook_request
from app.core.pagination import PaginationParams, build_page_meta, pagination_params
from app.core.rate_limit import enforce_rate_limit, rate_limit
from app.core.secret_box import decrypt_secret, encrypt_secret
from app.core.url_safety import validate_outbound_url
from app.database.session import get_supabase_admin
from app.schemas.auth import MerchantMembership
from app.schemas.common import APIResponse
from app.schemas.enums import UserRole
from app.schemas.webhook_config import (
    WebhookConfigResponse,
    WebhookConfigUpdate,
    WebhookConfigUpdateResponse,
    WebhookEventResponse,
    WebhookTestResult,
)
from app.services.crud import get_by_id, list_for_merchant, update_row
from app.services.webhooks import last_webhook_delivery, sign_outbound_payload

router = APIRouter(prefix="/merchant", tags=["merchant-webhooks"])

_ADMIN_AND_STAFF = (UserRole.MERCHANT_ADMIN, UserRole.MERCHANT_STAFF)
_ADMIN_AND_DEVELOPER = (UserRole.MERCHANT_ADMIN, UserRole.DEVELOPER)

def _sample_test_payload(merchant: dict | None) -> dict:
    """Same shape a real collection.success delivery gets once
    enqueue_webhook_event's `event`/`merchant_code` stamping runs — built
    from the caller's own merchant row so a test delivery shows their real
    Merchant ID, not a placeholder."""
    return {
        "event": "collection.success",
        "test": True,
        "merchant_code": merchant.get("merchant_code") if merchant else None,
        "collection_id": "00000000-0000-0000-0000-000000000000",
        "transaction_id": "00000000-0000-0000-0000-000000000000",
        "reference": "TXN-TEST0000",
        "merchant_reference": "TXN-TEST0000",
        "amount": "1000.00",
        "fee": "15.00",
        "net_amount": "985.00",
        "currency": "TZS",
        "status": "successful",
        "timestamp": "2026-08-24T09:00:00+03:00",
    }


@router.get("/webhook-config", response_model=APIResponse[WebhookConfigResponse])
def get_webhook_config(
    membership: Annotated[MerchantMembership, Depends(require_own_merchant_role(*_ADMIN_AND_STAFF))],
):
    client = get_supabase_admin()
    merchant = get_by_id(client, "merchants", membership.merchant_id)
    return APIResponse(
        data=WebhookConfigResponse(
            webhook_url=merchant.get("webhook_url") if merchant else None,
            subscribed_events=merchant.get("webhook_subscribed_events") if merchant else None,
            has_secret=bool(merchant and merchant.get("webhook_secret_encrypted")),
            last_delivery=last_webhook_delivery(client, membership.merchant_id),
        )
    )


@router.patch("/webhook-config", response_model=APIResponse[WebhookConfigUpdateResponse])
def update_webhook_config(
    payload: WebhookConfigUpdate,
    membership: Annotated[MerchantMembership, Depends(require_own_merchant_role(*_ADMIN_AND_DEVELOPER))],
    # Saving resolves the merchant's hostname (validate_outbound_url), and
    # the merchant controls that name server. Bounded per lookup, and now
    # bounded in how often it can be asked for.
    _rate_limit: Annotated[None, Depends(rate_limit(scope="webhook_config_update", limit=20, window_seconds=60))],
):
    client = get_supabase_admin()

    # Read the prior state before writing: whether this merchant already has
    # an endpoint is what separates "setting one up for the first time" from
    # "adjusting one a receiver is already live against", and those two cases
    # get deliberately different treatment below.
    existing = get_by_id(client, "merchants", membership.merchant_id)
    had_endpoint = bool(existing.get("webhook_url")) if existing else False
    had_secret = bool(existing.get("webhook_secret_encrypted")) if existing else False

    update_data: dict = {}
    if payload.webhook_url is not None:
        # The server fetches this URL on every event, so a merchant
        # choosing it is choosing where our infrastructure makes
        # requests. HttpUrl only checks the shape.
        update_data["webhook_url"] = validate_outbound_url(
            str(payload.webhook_url), field="Webhook URL"
        )
    if payload.subscribed_events is not None:
        update_data["webhook_subscribed_events"] = payload.subscribed_events

    new_secret: str | None = None
    if payload.regenerate_secret:
        new_secret = uuid.uuid4().hex + uuid.uuid4().hex  # 64 hex chars, shown once, never stored raw
        update_data["webhook_secret_encrypted"] = encrypt_secret(new_secret)

    # A webhook endpoint created from here on must be signed from its first
    # delivery. Without a secret the delivery carries no X-Infinity-Signature
    # at all, so the receiver cannot tell our event from any other POST to
    # the same URL - and for a receiver that activates service on a payment
    # event, that is the whole security of the integration.
    #
    # Scoped to *new* endpoints on purpose. Merchants already live without a
    # secret keep working: they are mid-migration, their receivers are
    # running, and refusing their next save - to add an event, or correct a
    # URL - would break a working integration to improve a different one.
    # They are warned in the portal instead, and can add a secret whenever
    # they are ready without losing their endpoint or subscribed events.
    if update_data.get("webhook_url") and not had_endpoint and not had_secret and not new_secret:
        raise ValidationAPIError(
            "Generate a signing secret before saving a webhook URL. Without one we cannot "
            "sign deliveries, and your server has no way to verify an event came from "
            "InfinityPay."
        )

    merchant = update_row(client, "merchants", membership.merchant_id, update_data) if update_data else existing

    return APIResponse(
        data=WebhookConfigUpdateResponse(
            webhook_url=merchant.get("webhook_url") if merchant else None,
            subscribed_events=merchant.get("webhook_subscribed_events") if merchant else None,
            has_secret=bool(merchant and merchant.get("webhook_secret_encrypted")),
            last_delivery=last_webhook_delivery(client, membership.merchant_id),
            secret=new_secret,
        )
    )


@router.post("/webhook-config/test", response_model=APIResponse[WebhookTestResult])
def send_test_webhook(
    membership: Annotated[MerchantMembership, Depends(require_own_merchant_role(*_ADMIN_AND_DEVELOPER))],
    _rate_limit: Annotated[None, Depends(rate_limit(scope="webhook_test_send", limit=10, window_seconds=60))],
):
    # Each test send is a DNS lookup and an outbound request to a
    # merchant-chosen host. Unlimited, it was a way to keep the platform's
    # shared lookup capacity busy with a name server that never answers.
    # Per merchant as well as per IP, so rotating addresses does not help.
    enforce_rate_limit(scope="webhook_test_send_merchant", key=str(membership.merchant_id), limit=5, window_seconds=60)
    client = get_supabase_admin()
    merchant = get_by_id(client, "merchants", membership.merchant_id)
    webhook_url = merchant.get("webhook_url") if merchant else None
    encrypted_secret = merchant.get("webhook_secret_encrypted") if merchant else None
    webhook_secret = decrypt_secret(encrypted_secret) if encrypted_secret else None

    if not webhook_url:
        raise ValidationAPIError("Configure a webhook URL before sending a test delivery")

    raw_body = json.dumps(_sample_test_payload(merchant)).encode("utf-8")
    # Header set kept identical to a real delivery
    # (app/services/webhook_delivery.py) — a receiver whose verification
    # passes against this test must not then fail against live traffic.
    headers = {
        "Content-Type": "application/json",
        "X-Infinity-Event": "webhook.test",
        # X-Infinity-Delivery was missing here while every real delivery
        # sends it (app/services/webhook_delivery.py). A receiver that
        # deduplicates on it - which the integration guide tells them to do -
        # would reject or mishandle the test while passing live traffic,
        # which is exactly the mismatch the comment below promises not to
        # create. A fresh id per test: each one is a genuinely new delivery,
        # so a receiver that has already seen the previous test does not
        # discard this one as a duplicate.
        "X-Infinity-Delivery": str(uuid.uuid4()),
        "X-Infinity-Timestamp": str(int(time.time())),
    }
    if webhook_secret:
        headers["X-Infinity-Signature"] = sign_outbound_payload(raw_body=raw_body, secret=webhook_secret)

    started = time.monotonic()
    try:
        # Same pinned, rebinding-safe client as real deliveries. A URL saved
        # as public can resolve somewhere internal by the time it is tested.
        response = send_webhook_request(webhook_url, content=raw_body, headers=headers, timeout=8.0)
        latency_ms = int((time.monotonic() - started) * 1000)
        return APIResponse(
            data=WebhookTestResult(delivered=response.is_success, http_status=response.status_code, latency_ms=latency_ms)
        )
    except httpx.HTTPError:
        latency_ms = int((time.monotonic() - started) * 1000)
        return APIResponse(data=WebhookTestResult(delivered=False, http_status=None, latency_ms=latency_ms))


@router.get("/webhook-events", response_model=APIResponse[list[WebhookEventResponse]])
def list_my_webhook_events(
    membership: Annotated[MerchantMembership, Depends(require_own_merchant_role(*_ADMIN_AND_STAFF))],
    pagination: Annotated[PaginationParams, Depends(pagination_params)],
):
    client = get_supabase_admin()
    rows, total = list_for_merchant(client, "webhook_events", merchant_id=membership.merchant_id, pagination=pagination)
    data = [WebhookEventResponse(**row) for row in rows]
    return APIResponse(data=data, meta=build_page_meta(pagination, total))
