"""Super Admin webhook endpoint review — /v1/admin/webhook-endpoints.

Own file, matching the convention of splitting Super Admin review
workflows out of admin.py.

Read-only with respect to merchants: these routes never change a
webhook URL, secret, subscription, delivery, payment or merchant status,
and never contact a merchant endpoint. The one write is the review
record (merchant_webhook_reviews), and each change to it is audited.

Every route depends on require_super_admin, which enforces the
platform_admins role AND (when REQUIRE_SUPER_ADMIN_MFA is on) an aal2
session, server-side. tests/test_admin_route_guards.py enumerates these
routes automatically; tests/test_admin_webhook_endpoints.py tests them
directly.
"""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request

from app.auth import require_super_admin
from app.core.pagination import PaginationParams, build_page_meta, pagination_params
from app.core.request_ip import client_ip
from app.database.session import get_supabase_admin
from app.schemas.auth import AuthenticatedUser
from app.schemas.common import APIResponse
from app.schemas.webhook_endpoint_review import (
    ReviewState,
    WebhookEndpointReviewRow,
    WebhookEndpointReviewState,
    WebhookEndpointReviewUpdate,
)
from app.services import webhook_endpoint_review as review_service

router = APIRouter(prefix="/admin", tags=["admin-webhook-endpoints"])


@router.get("/webhook-endpoints", response_model=APIResponse[list[WebhookEndpointReviewRow]])
def list_webhook_endpoints(
    _admin: Annotated[AuthenticatedUser, Depends(require_super_admin)],
    pagination: Annotated[PaginationParams, Depends(pagination_params)],
    search: Annotated[str | None, Query(max_length=100)] = None,
    review_state: ReviewState | None = None,
    configured: Literal["configured", "unconfigured"] | None = None,
):
    """One page of merchants with their redacted webhook endpoint.

    Searched, filtered and paged in Postgres; the browser only ever
    receives one page. The endpoint is scheme + host + redacted path -
    never credentials, query, fragment or secret."""
    client = get_supabase_admin()
    rows, total = review_service.list_webhook_endpoints(
        client,
        pagination=pagination,
        search=search,
        review_state=review_state,
        configured=None if configured is None else configured == "configured",
    )
    return APIResponse(data=rows, meta=build_page_meta(pagination, total))


@router.put(
    "/webhook-endpoints/{merchant_id}/review",
    response_model=APIResponse[WebhookEndpointReviewState],
)
def update_webhook_endpoint_review(
    merchant_id: uuid.UUID,
    payload: WebhookEndpointReviewUpdate,
    request: Request,
    admin: Annotated[AuthenticatedUser, Depends(require_super_admin)],
):
    """Record a human review decision and/or private note.

    Changes nothing about the merchant or their webhook. The state is a
    note for other Super Admins; nothing reads it to suspend, block or
    reroute anything."""
    client = get_supabase_admin()
    stored = review_service.update_review(
        client,
        merchant_id=merchant_id,
        payload=payload,
        actor_id=admin.id,
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    return APIResponse(
        data=WebhookEndpointReviewState(
            merchant_id=merchant_id,
            review_state=stored.get("review_state") or "unreviewed",
            review_note=stored.get("note"),
            reviewed_by=stored.get("reviewed_by"),
            reviewed_at=stored.get("reviewed_at"),
        )
    )
