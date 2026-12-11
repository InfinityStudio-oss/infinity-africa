"""Super Admin SMS — /v1/admin/sms/*.

Every route here is Super Admin only, including the read-only ones: an
SMS list carries merchant phone numbers and message bodies, which is not
something a merchant should see about other merchants.

There is no provider callback route. The previous provider's
HMAC-signed /v1/sms/callbacks/oasis was removed with the move to Upesi
SMS, whose documentation describes no delivery callback and no way to
verify one. An unauthenticated endpoint that changes message state on the
word of an unsigned POST is not something to keep "just in case".

Nothing in this router can change a payment. The retry endpoint requeues
a message; the send endpoint queues messages. Neither touches a ledger,
transaction or collection row.
"""

import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field

from app.auth import require_super_admin
from app.config import get_settings
from app.core.errors import NotFoundError, ValidationAPIError
from app.core.time import utc_now_iso
from app.database.session import get_supabase_admin
from app.schemas.auth import AuthenticatedUser
from app.schemas.common import APIResponse
from app.services.audit import write_audit_log
from app.services.sms_campaigns import (
    create_draft,
    delete_draft,
    dispatch_campaign,
    duplicate_draft,
    preview_campaign,
    update_draft,
)
from app.services.sms_dispatch import MAX_ATTEMPTS
from app.services.sms_provider import MAX_PARTS, get_balance
from app.services.sms_text import message_cost

logger = logging.getLogger("infinity.sms")

router = APIRouter(prefix="/admin/sms", tags=["admin-sms"])


def _mask_phone(value: str | None) -> str:
    """``255712345678`` -> ``2557****5678``.

    The Super Admin list shows enough to recognise a number without
    putting 60 merchants' phone numbers on one screen in full. The
    unmasked value is still available on the single-message view, where
    somebody is looking at one merchant deliberately.
    """
    digits = (value or "").strip()
    if len(digits) < 8:
        return "****" if digits else "—"
    return f"{digits[:4]}{'*' * (len(digits) - 8)}{digits[-4:]}"


class CampaignInput(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=1600)
    # None means every eligible merchant. An explicit list still goes
    # through the same eligibility and opt-out rules server-side.
    merchant_ids: list[uuid.UUID] | None = None


class PreviewInput(BaseModel):
    body: str = Field(min_length=1, max_length=1600)
    merchant_ids: list[uuid.UUID] | None = None


@router.get("/overview", response_model=APIResponse[dict])
def sms_overview(admin: Annotated[AuthenticatedUser, Depends(require_super_admin)]):
    """Queue health at a glance: how many messages are in each state, how
    long the oldest has been waiting, and the provider credit balance if
    we can read it."""
    client = get_supabase_admin()
    rows = (
        client.table("sms_messages")
        .select("status,purpose,created_at,skipped_reason,last_error")
        .order("created_at", desc=True)
        .limit(1000)
        .execute()
        .data
        or []
    )
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1

    waiting = [r["created_at"] for r in rows if r["status"] in ("queued", "sending")]
    settings = get_settings()
    return APIResponse(
        data={
            "enabled": settings.upesi_sms_enabled,
            "sender_id": settings.upesi_sms_sender_id or None,
            "dispatch_interval_seconds": settings.upesi_sms_dispatch_interval_seconds,
            "counts": counts,
            "oldest_waiting_at": min(waiting) if waiting else None,
            "queue_depth": len(waiting),
            # None when no key is configured or the provider is
            # unreachable — a missing number here is not an error.
            "provider_credits": get_balance(),
            "recent_errors": [
                {"error": r["last_error"], "at": r["created_at"]}
                for r in rows
                if r.get("last_error")
            ][:10],
            "recent_skips": [
                {"reason": r["skipped_reason"], "at": r["created_at"]}
                for r in rows
                if r.get("skipped_reason")
            ][:10],
        }
    )


@router.get("/messages", response_model=APIResponse[list[dict]])
def list_sms_messages(
    admin: Annotated[AuthenticatedUser, Depends(require_super_admin)],
    status_filter: str | None = None,
    purpose: str | None = None,
    campaign_id: uuid.UUID | None = None,
    limit: int = 100,
):
    client = get_supabase_admin()
    query = client.table("sms_messages").select("*").order("created_at", desc=True)
    if status_filter:
        query = query.eq("status", status_filter)
    if purpose:
        query = query.eq("purpose", purpose)
    if campaign_id:
        query = query.eq("campaign_id", str(campaign_id))
    rows = query.limit(min(limit, 500)).execute().data or []

    merchants = {
        m["id"]: m
        for m in (
            client.table("merchants").select("id,business_name,merchant_code").execute().data or []
        )
    }
    return APIResponse(
        data=[
            {
                "id": r["id"],
                "merchant_id": r["merchant_id"],
                "business_name": (merchants.get(r["merchant_id"]) or {}).get("business_name"),
                "merchant_code": (merchants.get(r["merchant_id"]) or {}).get("merchant_code"),
                "purpose": r["purpose"],
                "status": r["status"],
                "recipient_phone": _mask_phone(r.get("recipient_phone")),
                "body": r.get("body"),
                "skipped_reason": r.get("skipped_reason"),
                "last_error": r.get("last_error"),
                "attempts": r.get("attempts"),
                "segments": r.get("segments"),
                "credits_used": r.get("credits_used"),
                "provider_ref": r.get("provider_ref"),
                "provider_status": r.get("provider_status"),
                "reference": r.get("reference"),
                "created_at": r["created_at"],
                "sent_at": r.get("sent_at"),
            }
            for r in rows
        ]
    )


@router.post("/messages/{message_id}/retry", response_model=APIResponse[dict])
def retry_sms_message(
    message_id: uuid.UUID,
    admin: Annotated[AuthenticatedUser, Depends(require_super_admin)],
):
    """Requeue a message that failed.

    Only 'failed' is eligible. 'sent', 'pending' and 'unknown' are all
    states where the provider may already have the message, and requeuing
    one of those is how a merchant gets the same payment alert twice. The
    stable idempotency key would most likely save us, but "most likely" is
    not a reason to offer the button.
    """
    client = get_supabase_admin()
    rows = client.table("sms_messages").select("*").eq("id", str(message_id)).execute().data or []
    if not rows:
        raise NotFoundError("Message not found")
    message = rows[0]

    if message["status"] != "failed":
        raise ValidationAPIError(
            f"Only a failed message can be retried. This one is '{message['status']}'."
        )

    updated = (
        client.table("sms_messages")
        .update(
            {
                "status": "queued",
                "attempts": 0,
                "next_attempt_at": utc_now_iso(),
                "last_error": None,
            }
        )
        .eq("id", str(message_id))
        .eq("status", "failed")
        .execute()
        .data
    )
    write_audit_log(
        client,
        actor_id=admin.id,
        actor_type="user",
        merchant_id=uuid.UUID(message["merchant_id"]),
        action="sms.message_retried",
        resource_type="sms_message",
        resource_id=message_id,
    )
    return APIResponse(data=(updated or [{}])[0])


@router.post("/preview", response_model=APIResponse[dict])
def preview(
    payload: PreviewInput,
    admin: Annotated[AuthenticatedUser, Depends(require_super_admin)],
):
    """Recipients, exclusions, parts and estimated credits — before
    anything is saved or sent. Resolves recipients server-side from
    merchant records; the client never supplies phone numbers."""
    client = get_supabase_admin()
    ids = [str(m) for m in payload.merchant_ids] if payload.merchant_ids is not None else None
    return APIResponse(data=preview_campaign(client, body=payload.body, merchant_ids=ids))


@router.post("/dry-run", response_model=APIResponse[dict])
def dry_run(
    payload: PreviewInput,
    admin: Annotated[AuthenticatedUser, Depends(require_super_admin)],
):
    """A local cost estimate. Never calls the provider.

    Upesi documents no dry-run or quote endpoint - every call to its send
    endpoint is a real, chargeable SMS - so nothing here can be confirmed
    by the provider. This returns the same arithmetic as /preview, labelled
    as an estimate: parts from our own GSM-7/UCS-2 count, one credit per
    part per recipient, and TZS at the configured estimate-only tariff.

    It does not check the credit balance or sender approval. The balance
    is a separate, display-only lookup on /overview and /settings.
    """
    client = get_supabase_admin()
    ids = [str(m) for m in payload.merchant_ids] if payload.merchant_ids is not None else None
    resolved = preview_campaign(client, body=payload.body, merchant_ids=ids)
    segments = resolved["segments_per_message"]
    count = resolved["recipient_count"]
    return APIResponse(
        data={
            "estimate_only": True,
            "confirmed_by_provider": False,
            "recipient_count": count,
            "segments_per_message": segments,
            "credits_per_message": segments,
            "credits_total": segments * count,
            "estimated_cost_tzs": resolved["estimated_cost_tzs"],
            "within_provider_part_limit": segments <= MAX_PARTS,
            # Deliberately unknown: an estimate cannot say whether the
            # account has enough credits or whether the sender is approved.
            "enough_credits": None,
        }
    )


@router.get("/campaigns", response_model=APIResponse[list[dict]])
def list_campaigns(admin: Annotated[AuthenticatedUser, Depends(require_super_admin)]):
    client = get_supabase_admin()
    return APIResponse(
        data=client.table("sms_campaigns")
        .select("*")
        .order("created_at", desc=True)
        .limit(200)
        .execute()
        .data
        or []
    )


@router.post("/campaigns", response_model=APIResponse[dict], status_code=status.HTTP_201_CREATED)
def create_campaign(
    payload: CampaignInput,
    admin: Annotated[AuthenticatedUser, Depends(require_super_admin)],
):
    """Saves a draft. Sends nothing — dispatch is a separate, explicit
    action, which is the whole point of drafts existing."""
    client = get_supabase_admin()
    filters = {
        "merchant_ids": [str(m) for m in payload.merchant_ids]
        if payload.merchant_ids is not None
        else None
    }
    draft = create_draft(
        client, title=payload.title, body=payload.body, created_by=admin.id, filters=filters
    )
    write_audit_log(
        client,
        actor_id=admin.id,
        actor_type="user",
        action="sms.campaign_drafted",
        resource_type="sms_campaign",
        resource_id=uuid.UUID(draft["id"]),
    )
    return APIResponse(data=draft)


@router.patch("/campaigns/{campaign_id}", response_model=APIResponse[dict])
def edit_campaign(
    campaign_id: uuid.UUID,
    payload: CampaignInput,
    admin: Annotated[AuthenticatedUser, Depends(require_super_admin)],
):
    """Editing never dispatches, and is refused once a campaign has left
    draft."""
    client = get_supabase_admin()
    filters = {
        "merchant_ids": [str(m) for m in payload.merchant_ids]
        if payload.merchant_ids is not None
        else None
    }
    return APIResponse(
        data=update_draft(
            client, campaign_id=campaign_id, title=payload.title, body=payload.body, filters=filters
        )
    )


@router.post("/campaigns/{campaign_id}/duplicate", response_model=APIResponse[dict])
def copy_campaign(
    campaign_id: uuid.UUID,
    admin: Annotated[AuthenticatedUser, Depends(require_super_admin)],
):
    client = get_supabase_admin()
    return APIResponse(data=duplicate_draft(client, campaign_id=campaign_id, created_by=admin.id))


@router.delete("/campaigns/{campaign_id}", response_model=APIResponse[dict])
def remove_campaign(
    campaign_id: uuid.UUID,
    admin: Annotated[AuthenticatedUser, Depends(require_super_admin)],
):
    client = get_supabase_admin()
    delete_draft(client, campaign_id=campaign_id)
    write_audit_log(
        client,
        actor_id=admin.id,
        actor_type="user",
        action="sms.campaign_deleted",
        resource_type="sms_campaign",
        resource_id=campaign_id,
    )
    return APIResponse(data={"deleted": True})


@router.post("/campaigns/{campaign_id}/send", response_model=APIResponse[dict])
def send_campaign(
    campaign_id: uuid.UUID,
    admin: Annotated[AuthenticatedUser, Depends(require_super_admin)],
):
    """The explicit Send. Freezes recipients and queues messages.

    A second click is refused rather than ignored: the campaign is no
    longer a draft, and saying so is more useful than silently doing
    nothing.
    """
    client = get_supabase_admin()
    campaign = dispatch_campaign(client, campaign_id=campaign_id, dispatched_by=admin.id)
    write_audit_log(
        client,
        actor_id=admin.id,
        actor_type="user",
        action="sms.campaign_sent",
        resource_type="sms_campaign",
        resource_id=campaign_id,
        metadata={"recipient_count": campaign.get("recipient_count")},
    )
    return APIResponse(data=campaign)


@router.get("/settings", response_model=APIResponse[dict])
def sms_settings(admin: Annotated[AuthenticatedUser, Depends(require_super_admin)]):
    """Operational settings, read-only.

    Deliberately exposes no key material: whether a key is configured,
    never the key itself. These are environment variables on the API
    service, so changing them is a deployment action rather than a form.
    """
    settings = get_settings()
    return APIResponse(
        data={
            "enabled": settings.upesi_sms_enabled,
            # The two automatic messages, each switchable on its own.
            # Collection alerts are absent because they no longer exist -
            # retired 2026-10-17 for cost, not switched off.
            "welcome_enabled": settings.upesi_sms_welcome_enabled,
            "withdrawal_enabled": settings.upesi_sms_withdrawal_enabled,
            "provider": "Upesi SMS",
            # Estimate-only tariff; never confirmed by the provider.
            "credit_cost_tzs": str(settings.upesi_sms_estimated_credit_cost_tzs),
            "credit_cost_is_estimate": True,
            "sender_id": settings.upesi_sms_sender_id or None,
            "api_key_configured": bool(settings.upesi_sms_api_key),
            # Upesi documents no delivery callback, and delivery-status
            # polling is not implemented, so an accepted message is never
            # confirmed as delivered.
            "delivery_status_available": False,
            "dispatch_interval_seconds": settings.upesi_sms_dispatch_interval_seconds,
            "rate_limit_per_minute": settings.upesi_sms_rate_limit_per_minute,
            "batch_size": settings.upesi_sms_batch_size,
            "announcement_batch_size": settings.upesi_sms_announcement_batch_size,
            "max_attempts": MAX_ATTEMPTS,
            "max_parts": MAX_PARTS,
            "provider_credits": get_balance(),
        }
    )


@router.post("/segments", response_model=APIResponse[dict])
def segments(
    payload: PreviewInput,
    admin: Annotated[AuthenticatedUser, Depends(require_super_admin)],
):
    """Encoding and part count for an arbitrary body, so the Compose box
    can show the cost as it is typed without resolving recipients."""
    return APIResponse(data=message_cost(payload.body))
