"""Request/response schemas for the external developer Collections API
(app/routers/collections_api.py, POST/GET /v1/collections...) — the
"create a collection, get a payment_url or a push/QR result, poll or
refresh its status" surface documented in
docs/developer-collections-api.md and apps/web/src/app/developers/collections/.

Deliberately separate from app/schemas/collections.py (the older
USSD/STK/Selcom-Pesa-push/Dynamic-QR schemas backing
app/routers/collections.py, still functional but backed by the
unconfirmed placeholder app/services/selcom/ client rather than the
real, proven Selcom Checkout integration) — different field names
(`phone`/`reference` here vs `customer_phone`/`merchant_reference`
there) mean these can't just extend those without an awkward alias
layer. New integrations should use this module's endpoints; the older
ones are kept only for backward compatibility with any existing caller.

`method`/`status` values on responses use the external vocabulary this
API commits to (wallet_push/selcom_pesa/qr, created/processing/
pending_clearance/successful/failed/cancelled/reversed) — translated
from this codebase's real internal collections.method/status values by
app/services/collections_api.py, never returned raw. See that module's
docstring for the exact translation table and why "pending_clearance"
maps from "pending_review" specifically.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.core.phone import validate_and_normalize_phone

ExternalCollectionMethod = Literal["wallet_push", "selcom_pesa", "qr"]
ExternalCollectionStatus = Literal[
    "created", "processing", "pending_clearance", "successful", "failed", "cancelled", "reversed"
]


class CollectionCreateRequest(BaseModel):
    """POST /v1/collections — the recommended "Infinity Payment Page"
    flow: creates a shareable payment page (internally a payment_links
    row — the same resource Payment Links and Merchant Portal's "Request
    Collection" already use) and returns its URL for you to redirect
    your customer to. No payment method is chosen here — the customer
    picks Mobile Money Push / Selcom Pesa / Scan QR on that page
    themselves."""

    # Optional for API-key callers: the key already identifies the
    # merchant, so requiring the UUID here meant an integrator had to
    # discover their own merchant id before they could make a first call —
    # and the portal does not display it anywhere. Still honoured when
    # sent (and still checked against the key's own merchant), and still
    # required for dashboard-session callers, who can belong to more than
    # one merchant.
    merchant_id: uuid.UUID | None = None
    amount: Decimal = Field(gt=0)
    currency: str = "TZS"
    customer_name: str | None = None
    customer_phone: str | None = None
    customer_email: str | None = None
    reference: str | None = Field(default=None, max_length=100)
    description: str | None = None
    redirect_url: str | None = None
    cancel_url: str | None = None
    # Accepted for forward compatibility, not yet used — webhook delivery
    # is configured once per merchant account (PATCH
    # /v1/merchant/webhook-config or the Merchant Portal), not per
    # request. See docs/developer-collections-api.md.
    webhook_url: str | None = None

    @field_validator("customer_phone")
    @classmethod
    def _check_phone(cls, value: str | None) -> str | None:
        return validate_and_normalize_phone(value) if value is not None else None


class CollectionCreateResponse(BaseModel):
    collection_id: uuid.UUID
    reference: str | None = None
    status: ExternalCollectionStatus
    payment_url: str


SimulatedCollectionStatus = Literal["successful", "failed", "pending_clearance", "reversed"]


class CollectionPushCreateRequest(BaseModel):
    """Shared shape for POST /v1/collections/wallet-push and
    POST /v1/collections/selcom-pesa — a phone number is required, a
    push has nowhere to go without one."""

    # Optional for API-key callers: the key already identifies the
    # merchant, so requiring the UUID here meant an integrator had to
    # discover their own merchant id before they could make a first call —
    # and the portal does not display it anywhere. Still honoured when
    # sent (and still checked against the key's own merchant), and still
    # required for dashboard-session callers, who can belong to more than
    # one merchant.
    merchant_id: uuid.UUID | None = None
    amount: Decimal = Field(gt=0)
    currency: str = "TZS"
    phone: str
    customer_name: str | None = None
    reference: str | None = Field(default=None, max_length=100)
    description: str | None = None
    # Sandbox-only — picks the outcome to simulate instead of a real
    # Selcom call. Rejected (not silently ignored) for a live key; see
    # app/services/sandbox_collections.py.
    simulate_status: SimulatedCollectionStatus | None = None

    @field_validator("phone")
    @classmethod
    def _check_phone(cls, value: str) -> str:
        return validate_and_normalize_phone(value)


# Customer actions a caller can declare it knows how to display. Today the
# only one is the Mixx by Yas manual-USSD fallback (app/services/manual_ussd.py).
NextActionType = Literal["manual_ussd"]


class CollectionWalletPushCreateRequest(CollectionPushCreateRequest):
    """POST /v1/collections/wallet-push. Same as the shared push shape,
    plus the opt-in.

    `accepts_next_actions: ["manual_ussd"]` declares that this caller can
    show a payment token and USSD instructions. Only then may a Mixx by Yas
    payment below TZS 1,000 come back as `processing` with a `next_action`
    instead of the AMOUNT_BELOW_OPERATOR_MINIMUM 400 - and only where the
    route is enabled for the merchant. Leaving it out keeps today's
    behaviour exactly."""

    accepts_next_actions: list[NextActionType] = Field(default_factory=list, max_length=1)


class ManualUssdNextAction(BaseModel):
    """What the customer has to do: dial `shortcode` and enter
    `payment_token`. The token is Selcom's own value, as a string, leading
    zeros included. `expires_at` is null unless a real expiry is known."""

    type: Literal["manual_ussd"]
    reason: Literal["MIXX_BELOW_PUSH_MINIMUM"]
    network: Literal["MIXXBYYAS"]
    shortcode: str
    payment_token: str
    expires_at: str | None = None
    instructions_sw: list[str]
    instructions_en: list[str]


class CollectionPushCreateResponse(BaseModel):
    collection_id: uuid.UUID
    reference: str | None = None
    # Payment recovery reference for this attempt (10 characters). Null
    # for payments created before it existed. Not the same thing as
    # `reference`, which is yours and keeps its meaning.
    recovery_reference: str | None = None
    status: ExternalCollectionStatus
    message: str
    # Set only when status is already "failed" in this response, i.e. the
    # provider refused the push outright. A "processing" response means
    # the outcome is not known yet; it arrives by webhook or status lookup.
    # Same meaning as the fields of the same name on the status lookup.
    failure_reason_code: str | None = None
    failure_reason_message: str | None = None
    failure_customer_message_en: str | None = None
    failure_customer_message_sw: str | None = None
    # Present only for an opted-in caller whose payment took the
    # manual-USSD route. Absent means a push was requested as before.
    amount: Decimal | None = None
    currency: str | None = None
    next_action: ManualUssdNextAction | None = None


class CollectionQrCreateRequest(BaseModel):
    """POST /v1/collections/qr — phone is optional (unlike the push
    methods): a QR/token has nowhere to push to, the customer scans it
    themselves."""

    # Optional for API-key callers: the key already identifies the
    # merchant, so requiring the UUID here meant an integrator had to
    # discover their own merchant id before they could make a first call —
    # and the portal does not display it anywhere. Still honoured when
    # sent (and still checked against the key's own merchant), and still
    # required for dashboard-session callers, who can belong to more than
    # one merchant.
    merchant_id: uuid.UUID | None = None
    amount: Decimal = Field(gt=0)
    currency: str = "TZS"
    customer_name: str | None = None
    customer_phone: str | None = None
    reference: str | None = Field(default=None, max_length=100)
    description: str | None = None
    simulate_status: SimulatedCollectionStatus | None = None

    @field_validator("customer_phone")
    @classmethod
    def _check_phone(cls, value: str | None) -> str | None:
        return validate_and_normalize_phone(value) if value is not None else None


class CollectionQrCreateResponse(BaseModel):
    """payment_token/qr_payload are exactly what Selcom's own
    create-order-minimal response returned — never generated by this
    codebase (see app/services/checkout_orders.py). expires_at is
    `null`: Selcom's real create-order-minimal response does not include
    a QR/token expiry field, so this is never fabricated — do not assume
    the QR is time-limited unless/until Selcom's API actually returns
    one."""

    collection_id: uuid.UUID
    reference: str | None = None
    # Payment recovery reference for this attempt (10 characters). Null
    # for payments created before it existed. Not the same thing as
    # `reference`, which is yours and keeps its meaning.
    recovery_reference: str | None = None
    status: ExternalCollectionStatus
    payment_token: str | None = None
    qr_payload: str | None = None
    expires_at: str | None = None


class CollectionStatusResponse(BaseModel):
    collection_id: uuid.UUID
    reference: str | None = None
    # Payment recovery reference for this attempt (10 characters). Null
    # for payments created before it existed. Not the same thing as
    # `reference`, which is yours and keeps its meaning.
    recovery_reference: str | None = None
    status: ExternalCollectionStatus
    amount: Decimal
    currency: str
    method: ExternalCollectionMethod | None = None
    provider_payment_status: str | None = None
    # Free text, historically sometimes the provider's own message. Kept
    # for existing integrations; new ones should branch on
    # failure_reason_code, which is a closed, documented set.
    failure_reason: str | None = None
    failure_reason_code: str | None = None
    failure_reason_message: str | None = None
    # For the CUSTOMER, e.g. on a captive portal. Set only for codes with
    # customer wording (today: insufficient_balance); null otherwise, in
    # which case show your own generic message.
    failure_customer_message_en: str | None = None
    failure_customer_message_sw: str | None = None
    failed_at: datetime | None = None
    cancelled_at: datetime | None = None
    created_at: str
    updated_at: str
    # While a manual-USSD payment can still be paid. Null once it is
    # resolved, failed or expired: a token is never shown as payable then.
    next_action: ManualUssdNextAction | None = None


class CollectionRecoveryLookupResponse(BaseModel):
    """GET /v1/collections/recovery/{recovery_reference}.

    Payment evidence for one attempt, for a billing system's backend to
    reconcile against the purchase it already has on record. Deliberately
    small: no phone number, no customer name, no provider identifiers or
    raw responses. A billing system that needs to know who bought what
    must already know it - this endpoint will not tell it.

    `payment_confirmed` is true only for a collection that is
    `successful` right now. pending, processing, pending_clearance (held
    for review), failed, cancelled and reversed are all false. It says
    the money arrived; it does not say that anyone is entitled to a new
    service because of it.

    `paid_at` is only ever set alongside `payment_confirmed: true`, and
    only from the time the payment was actually confirmed - never
    invented.
    """

    collection_id: uuid.UUID
    recovery_reference: str
    # The merchant's own reference from the original request, unchanged.
    reference: str | None = None
    status: ExternalCollectionStatus
    payment_confirmed: bool
    amount: Decimal
    currency: str
    paid_at: datetime | None = None
    # Existing purchase context, when the payment came through one.
    payment_link_id: uuid.UUID | None = None
    invoice_id: uuid.UUID | None = None
    created_at: str
    sandbox: bool
