"""Super Admin webhook endpoint review — /v1/admin/webhook-endpoints.

No field here can carry a full webhook URL, a query string, a signing
secret or a delivery payload. The endpoint is described by
`endpoint_display` (scheme + host + redacted path, see
app/core/webhook_url_display.py) and a few booleans saying what was
removed.
"""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.schemas.webhook_config import LastWebhookDelivery

ReviewState = Literal["unreviewed", "legitimate_confirmed", "needs_more_information", "escalated"]

REVIEW_STATES: tuple[str, ...] = (
    "unreviewed",
    "legitimate_confirmed",
    "needs_more_information",
    "escalated",
)

NOTE_MAX_LENGTH = 2000


class WebhookEndpointView(BaseModel):
    configured: bool
    endpoint_display: str | None = None
    scheme: str | None = None
    host: str | None = None
    path: str | None = None
    had_credentials: bool = False
    had_query: bool = False
    had_fragment: bool = False
    redacted_segments: int = 0
    unparseable: bool = False
    has_signing_secret: bool = False
    updated_at: datetime | None = None


class WebhookDeliveryHealth(BaseModel):
    """Latest delivery attempt's outcome only — never its payload or URL."""

    status: str | None = None
    response_code: int | None = None
    at: datetime | None = None


class WebhookEndpointReviewRow(BaseModel):
    merchant_id: uuid.UUID
    merchant_code: str | None = None
    business_name: str
    account_status: str | None = None
    kyc_status: str | None = None
    endpoint: WebhookEndpointView
    last_delivery: WebhookDeliveryHealth | None = None
    review_state: ReviewState = "unreviewed"
    review_note: str | None = None
    reviewed_by: uuid.UUID | None = None
    reviewed_by_name: str | None = None
    reviewed_at: datetime | None = None


class WebhookEndpointReviewUpdate(BaseModel):
    """Either field may be sent alone. An omitted field is left as it is;
    `note: ""` or `note: null` clears the note."""

    review_state: ReviewState | None = None
    note: str | None = Field(default=None, max_length=NOTE_MAX_LENGTH)

    @field_validator("note")
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None


class WebhookEndpointReviewState(BaseModel):
    merchant_id: uuid.UUID
    review_state: ReviewState = "unreviewed"
    review_note: str | None = None
    reviewed_by: uuid.UUID | None = None
    reviewed_at: datetime | None = None


class AdminWebhookConfigResponse(BaseModel):
    """GET /v1/admin/merchants/{id}/webhook-config. The merchant's own
    WebhookConfigResponse minus the full URL: a Super Admin gets the same
    redacted endpoint as the review screen."""

    endpoint: WebhookEndpointView
    subscribed_events: list[str] | None
    has_secret: bool
    last_delivery: LastWebhookDelivery | None = None
