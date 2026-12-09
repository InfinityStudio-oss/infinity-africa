"""Super Admin review of merchant webhook endpoints.

A database-backed review screen and nothing more:

  - It never contacts a merchant URL. No resolving, pinging or fetching;
    this module imports no network library.
  - It never changes webhook configuration, delivery, payment, payout or
    merchant status. The only table it writes is
    merchant_webhook_reviews (plus audit_logs).
  - A review state is a human judgement recorded for other humans. No
    code path reads it to decide anything.

What leaves this module is redacted (app/core/webhook_url_display.py).
What goes into audit_logs is who changed what kind of thing, and the
from/to review state - never the URL and never the note text.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from supabase import Client

from app.core.errors import APIError, NotFoundError, ValidationAPIError
from app.core.pagination import PaginationParams
from app.core.webhook_url_display import sanitize_webhook_url
from app.schemas.webhook_endpoint_review import (
    REVIEW_STATES,
    WebhookDeliveryHealth,
    WebhookEndpointReviewRow,
    WebhookEndpointReviewUpdate,
    WebhookEndpointView,
)
from app.services.admin_directory import batch_user_profiles
from app.services.audit import write_audit_log
from app.services.crud import execute_maybe_single

logger = logging.getLogger("infinity.webhook_endpoint_review")

REVIEW_TABLE = "merchant_webhook_reviews"
LIST_FUNCTION = "admin_list_webhook_endpoints"

AUDIT_RESOURCE_TYPE = "merchant_webhook_review"
AUDIT_STATE_CHANGED = "webhook_endpoint_review.state_changed"
AUDIT_NOTE_CHANGED = "webhook_endpoint_review.note_changed"


class ReviewUnavailableError(APIError):
    """The migration that backs this screen has not been applied."""

    status_code = 503
    code = "webhook_review_unavailable"


def endpoint_view(row: dict) -> WebhookEndpointView:
    sanitized = sanitize_webhook_url(row.get("webhook_url"))
    common = {
        "has_signing_secret": bool(row.get("has_signing_secret")),
        "updated_at": row.get("webhook_url_updated_at"),
    }
    if sanitized is None:
        return WebhookEndpointView(configured=False, **common)
    return WebhookEndpointView(
        configured=True,
        endpoint_display=sanitized.display,
        scheme=sanitized.scheme,
        host=sanitized.host,
        path=sanitized.path,
        had_credentials=sanitized.had_credentials,
        had_query=sanitized.had_query,
        had_fragment=sanitized.had_fragment,
        redacted_segments=sanitized.redacted_segments,
        unparseable=sanitized.parse_error,
        **common,
    )


def merchant_row_for_admin(row: dict) -> dict:
    """A merchant row as a Super Admin may see it: the full webhook URL
    removed, a redacted display in its place. For responses built from the
    raw row (MerchantResponse); the merchant's own members keep the URL."""
    shown = dict(row)
    sanitized = sanitize_webhook_url(row.get("webhook_url"))
    shown["webhook_url"] = None
    shown["webhook_endpoint_display"] = sanitized.display if sanitized else None
    return shown


def to_review_row(row: dict, reviewer_names: dict[str, str | None]) -> WebhookEndpointReviewRow:
    last_delivery = None
    if row.get("last_delivery_status") or row.get("last_delivery_at"):
        last_delivery = WebhookDeliveryHealth(
            status=row.get("last_delivery_status"),
            response_code=row.get("last_delivery_response_code"),
            at=row.get("last_delivery_at"),
        )
    reviewed_by = row.get("reviewed_by")
    return WebhookEndpointReviewRow(
        merchant_id=row["merchant_id"],
        merchant_code=row.get("merchant_code"),
        business_name=row.get("business_name") or "",
        account_status=row.get("account_status"),
        kyc_status=row.get("kyc_status"),
        endpoint=endpoint_view(row),
        last_delivery=last_delivery,
        review_state=row.get("review_state") or "unreviewed",
        review_note=row.get("review_note"),
        reviewed_by=reviewed_by,
        reviewed_by_name=reviewer_names.get(str(reviewed_by)) if reviewed_by else None,
        reviewed_at=row.get("reviewed_at"),
    )


def _reviewer_names(client: Client, rows: list[dict]) -> dict[str, str | None]:
    ids = {str(r["reviewed_by"]) for r in rows if r.get("reviewed_by")}
    profiles = batch_user_profiles(client, ids)
    return {
        user_id: (profile or {}).get("full_name") or (profile or {}).get("email")
        for user_id, profile in profiles.items()
    }


def _call_list(client: Client, params: dict) -> list[dict]:
    try:
        return client.rpc(LIST_FUNCTION, params).execute().data or []
    except Exception as exc:  # noqa: BLE001
        # The parameters are not logged: the search term is operator input.
        logger.warning("webhook_endpoint_review_list_failed error=%s", type(exc).__name__)
        raise ReviewUnavailableError(
            "Webhook endpoint review is unavailable. If this persists, check that migration "
            "20261209100000_merchant_webhook_endpoint_review has been applied."
        ) from None


def list_webhook_endpoints(
    client: Client,
    *,
    pagination: PaginationParams,
    search: str | None = None,
    review_state: str | None = None,
    configured: bool | None = None,
) -> tuple[list[WebhookEndpointReviewRow], int]:
    if review_state is not None and review_state not in REVIEW_STATES:
        raise ValidationAPIError("Unknown review state.")
    term = (search or "").strip()[:100] or None
    rows = _call_list(
        client,
        {
            "p_search": term,
            "p_review_state": review_state,
            "p_configured": configured,
            "p_limit": pagination.page_size,
            "p_offset": pagination.start,
        },
    )
    total = int(rows[0].get("total_count") or 0) if rows else 0
    names = _reviewer_names(client, rows)
    return [to_review_row(row, names) for row in rows], total


def _require_merchant(client: Client, merchant_id: uuid.UUID) -> dict:
    merchant = execute_maybe_single(
        client.table("merchants").select("id").eq("id", str(merchant_id)).maybe_single()
    )
    if not merchant:
        raise NotFoundError("Business not found")
    return merchant


def _current_review(client: Client, merchant_id: uuid.UUID) -> dict | None:
    return execute_maybe_single(
        client.table(REVIEW_TABLE)
        .select("merchant_id, review_state, note, reviewed_by, reviewed_at")
        .eq("merchant_id", str(merchant_id))
        .maybe_single()
    )


def update_review(
    client: Client,
    *,
    merchant_id: uuid.UUID,
    payload: WebhookEndpointReviewUpdate,
    actor_id: uuid.UUID,
    ip_address: str | None,
    user_agent: str | None,
) -> dict:
    """Set the review state and/or note; audit each kind of change.

    Returns the stored review row. Writes nothing - and audits nothing -
    when the request would not change anything.
    """
    fields = payload.model_fields_set
    if "review_state" not in fields and "note" not in fields:
        raise ValidationAPIError("Send a review state, a note, or both.")
    if "review_state" in fields and payload.review_state is None:
        raise ValidationAPIError("Review state cannot be empty.")

    _require_merchant(client, merchant_id)
    existing = _current_review(client, merchant_id)

    before_state = (existing or {}).get("review_state") or "unreviewed"
    before_note = (existing or {}).get("note") or None

    after_state = payload.review_state if "review_state" in fields else before_state
    after_note = payload.note if "note" in fields else before_note

    state_changed = after_state != before_state
    note_changed = after_note != before_note
    if not state_changed and not note_changed:
        return existing or {"merchant_id": str(merchant_id), "review_state": before_state, "note": None}

    now = datetime.now(timezone.utc).isoformat()
    values = {
        "review_state": after_state,
        "note": after_note,
        "reviewed_by": str(actor_id),
        "reviewed_at": now,
    }
    if existing:
        result = client.table(REVIEW_TABLE).update(values).eq("merchant_id", str(merchant_id)).execute()
    else:
        result = client.table(REVIEW_TABLE).insert({"merchant_id": str(merchant_id), **values}).execute()
    stored = (result.data or [{}])[0] or {"merchant_id": str(merchant_id), **values}

    # One audit row per kind of change, so "who escalated this" and "who
    # edited the note" are separate, filterable facts. Raising variant on
    # purpose: a review change with no record of who made it is the thing
    # this feature exists to prevent.
    #
    # Never in metadata: the URL (not even read here) and the note text.
    # The note is private, and audit_logs is read more widely than this
    # screen.
    common = {
        "resource_type": AUDIT_RESOURCE_TYPE,
        "resource_id": merchant_id,
        "actor_id": actor_id,
        "actor_type": "user",
        "merchant_id": merchant_id,
        "ip_address": ip_address,
        "user_agent": user_agent,
    }
    if state_changed:
        write_audit_log(
            client,
            action=AUDIT_STATE_CHANGED,
            metadata={"change_type": "review_state", "from_state": before_state, "to_state": after_state},
            **common,
        )
    if note_changed:
        if before_note is None:
            change = "added"
        elif after_note is None:
            change = "removed"
        else:
            change = "edited"
        write_audit_log(
            client,
            action=AUDIT_NOTE_CHANGED,
            metadata={"change_type": "note", "note_change": change},
            **common,
        )
    return stored
