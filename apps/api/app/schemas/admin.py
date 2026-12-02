"""Response models for the platform-wide super-admin dashboard —
/v1/admin/* (app/routers/admin.py). Every model here adds a merchant_name
(or owner/actor name) join on top of an existing per-resource response
shape (see app/schemas/{merchants,payment_links,invoices,collections,
disbursements,transactions}.py) — these are read-only dashboard views, not
a replacement for those resource-oriented schemas.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field


class AdminOverviewResponse(BaseModel):
    total_merchants: int
    collections_today: Decimal
    # Month to date on the Tanzanian calendar, same boundary as
    # platform_revenue so the two cards describe one period.
    collections_this_month: Decimal
    withdrawals_today: Decimal
    active_payment_links: int
    paid_invoices_today: int
    outstanding_invoice_value: Decimal
    failed_transactions: int
    # Since midnight in Dar es Salaam, and since the 1st of the Tanzanian
    # month. Both from the platform_revenue ledger account.
    platform_revenue_today: Decimal
    platform_revenue: Decimal
    # All time, same two definitions with no lower bound. Null when
    # public.admin_overview_money (migration 20261031030000) is not
    # available — the dashboard then says so, because a lifetime total
    # shown as 0.00 reads as "the platform has earned nothing", which is
    # a far worse answer than "could not load".
    collections_total: Decimal | None = None
    revenue_total: Decimal | None = None
    pending_onboarding_requests: int
    pending_withdrawals: int


class AdminCustomerResponse(BaseModel):
    """Derived, not read from a table — see
    app/services/admin_customers.py's own docstring for why."""

    id: str
    merchant_id: uuid.UUID
    merchant_name: str
    merchant_code: str | None = None
    full_name: str | None = None
    phone: str
    currency: str
    total_spent: Decimal
    transaction_count: int
    first_seen_at: datetime | None = None
    last_transaction_at: datetime | None = None


class AdminCustomerSummaryResponse(BaseModel):
    """Counted across every customer, not the page the browser received."""

    total_customers: int
    new_this_month: int
    repeat_customers: int


class AdminApiKeyResponse(BaseModel):
    id: uuid.UUID
    merchant_id: uuid.UUID
    merchant_name: str
    merchant_code: str | None = None
    name: str
    environment: str
    key_prefix: str
    key_last4: str | None = None
    scopes: list[str]
    status: str
    ip_whitelist_enabled: bool = False
    last_used_at: datetime | None = None
    last_used_ip: str | None = None
    revoked_at: datetime | None = None
    created_at: datetime


class AdminMerchantOptionResponse(BaseModel):
    """A merchant as a dropdown entry and nothing more.

    Deliberately separate from AdminMerchantResponse: that one carries the
    owner's name, which costs a Supabase Auth call per merchant to
    resolve. A filter list needs none of it.
    """

    # Named merchant_id, not id, to match AdminMerchantResponse — the
    # dropdowns already read merchant_id, and a second spelling for the
    # same thing is a trap for whoever swaps one list for the other.
    merchant_id: uuid.UUID
    business_name: str
    merchant_code: str | None = None


class AdminMerchantEmailCorrection(BaseModel):
    """Body for POST /v1/admin/merchants/{id}/correct-contact-email.

    The address a merchant meant to type at signup. Validated here only
    for shape - whether it is really theirs is settled by the
    verification link, which is why the correction leaves the account
    unverified (app/services/merchant_email_correction.py)."""

    email: str = Field(min_length=3, max_length=320, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


class AdminMerchantResponse(BaseModel):
    merchant_id: uuid.UUID
    merchant_code: str | None = None
    business_name: str
    owner_name: str | None = None
    # The business CONTACT address. Free text on the merchant record,
    # and allowed to differ from the address the owner signs in with -
    # a business may legitimately publish info@ while the owner logs in
    # as themselves.
    email: str
    # The address the owner actually types into the login form, read
    # from Supabase Auth.
    #
    # Shown because the two silently diverging cost a real support
    # call: a business stored as "Ikondajohn@example.com" signs in as
    # "ikondajohn@example.com", and in the portal's font a capital I
    # and a lowercase l are the same glyph. Whoever read the contact
    # address off the screen to help gave out an address that does not
    # exist, and the login answered "Incorrect email or password",
    # which is true and useless.
    #
    # None when the owner's auth record cannot be read - a deleted
    # account degrades to no name and no email rather than failing the
    # whole list.
    login_email: str | None = None
    contact_phone: str | None = None
    nature_of_business: str | None = None
    physical_address: str | None = None
    account_status: str
    kyc_status: str
    api_access_suspended: bool
    production_api_eligible: bool
    # True when this merchant holds an active LIVE API key but has no
    # webhook URL configured. They can take real money and their system
    # is never told a payment arrived.
    #
    # This failure is silent by nature, which is why it needs a flag: a
    # wrong URL fails loudly and alerts, while no URL queues nothing,
    # attempts nothing and raises nothing. Two partners were found in
    # this state on 2026-10-16 with ten real customers between them.
    live_api_without_webhook: bool = False
    available_balance: Decimal
    created_at: datetime


class AdminMerchantUserResponse(BaseModel):
    user_id: uuid.UUID
    merchant_id: uuid.UUID
    merchant_name: str
    merchant_code: str | None = None
    full_name: str | None = None
    email: str | None = None
    role: str
    status: str
    created_at: datetime


class AdminPaymentLinkResponse(BaseModel):
    link_id: uuid.UUID
    merchant_id: uuid.UUID
    merchant_name: str
    merchant_code: str | None = None
    customer_name: str | None = None
    customer_phone: str | None = None
    amount: Decimal
    currency: str
    status: str
    expires_at: datetime | None = None
    created_at: datetime
    # 'payment_link' | 'request_collection' | 'api' | 'pay_by_link' — which
    # Merchant Portal surface (or external API) created this row. See
    # supabase/migrations/20260824020000_collection_source_tracking.sql's
    # column comment and app/services/collection_source.py, which derives
    # an eventual collection's own `source` from this same field.
    created_via: str


class AdminPayByLinkResponse(BaseModel):
    """Platform-wide row for GET /v1/admin/pay-by-link — a merchant's
    permanent public checkout page, distinct from AdminPaymentLinkResponse
    above (a one-off generated link, or a payment created *through* a Pay
    by Link page — see created_via="pay_by_link" there). This response is
    about the page itself: does it exist, is it active, when was it last
    used."""

    pay_by_link_id: uuid.UUID
    merchant_id: uuid.UUID
    merchant_name: str
    merchant_code: str | None = None
    slug: str
    display_name: str
    is_active: bool
    created_at: datetime
    last_used_at: datetime | None = None


class AdminInvoiceResponse(BaseModel):
    invoice_id: uuid.UUID
    invoice_number: str
    merchant_id: uuid.UUID
    merchant_name: str
    merchant_code: str | None = None
    customer_name: str | None = None
    customer_phone: str | None = None
    customer_email: str | None = None
    total_amount: Decimal
    status: str
    due_date: date
    created_at: datetime
    # Set only once the payment-request email actually goes out.
    sent_at: datetime | None = None
    # Most recent email_deliveries row for this invoice, if any — null
    # fields mean no send has ever been attempted, not "unknown".
    email_status: str | None = None
    email_provider_message_id: str | None = None
    email_failed_reason: str | None = None


class AdminCollectionResponse(BaseModel):
    collection_id: uuid.UUID
    merchant_id: uuid.UUID
    merchant_name: str
    merchant_code: str | None = None
    source: str | None = None
    method: str
    amount: Decimal
    currency: str
    fee_amount: Decimal | None = None
    net_amount: Decimal | None = None
    phone: str | None = None
    merchant_reference: str | None = None
    provider_reference: str | None = None
    api_key_id: uuid.UUID | None = None
    payment_link_id: uuid.UUID | None = None
    invoice_id: uuid.UUID | None = None
    status: str
    created_at: datetime
    # Selcom Checkout wallet-push fields — null for collections made via
    # the older selcom/ placeholder client.
    order_id: str | None = None
    provider_transid: str | None = None
    channel: str | None = None
    provider_payment_status: str | None = None
    failure_reason: str | None = None
    # Whether the merchant's own endpoint received the notification for
    # this payment — see app/services/webhook_status.py. The merchant sees
    # this on their own Collections page; Super Admin could not see it at
    # all, which made "the customer paid and was never connected" invisible
    # from the side that fields the complaint. None means nothing to say:
    # no webhook configured, or no event raised yet.
    webhook_delivery_status: str | None = None
    webhook_response_code: int | None = None


class AdminWithdrawalResponse(BaseModel):
    withdrawal_id: uuid.UUID
    merchant_id: uuid.UUID
    merchant_name: str
    merchant_code: str | None = None
    method: str
    amount: Decimal
    currency: str
    destination: str
    destination_code: str | None = None
    # Raw account/phone number — the frontend masks this for display
    # (see apps/web/src/lib/format.ts::maskAccountIdentifier); never masked
    # here, since masking is a presentation concern, not a data-access one.
    destination_identifier: str
    status: str
    requires_approval: bool
    # True if this withdrawal skipped Super Admin approval via the
    # automated eligibility check — see
    # app/services/disbursements.py::_evaluate_auto_withdrawal_eligibility.
    # auto_decision_reason explains why, whichever way the check went
    # (still populated for a withdrawal that fell back to manual review).
    auto_approved: bool = False
    auto_decision_reason: str | None = None
    # The same decision, in the three forms an auditor actually needs:
    # a stable code to filter on, the policy version that decided it, and
    # when the decision was taken (which is not initiated_at and not
    # approved_at). Null on rows decided before migration 20261031010000.
    auto_decision_code: str | None = None
    auto_policy_version: int | None = None
    auto_decided_at: datetime | None = None
    provider_reference: str | None = None
    # Fee snapshot, so the approval queue can show total charges/reserved/
    # recipient-receives without a second lookup — see
    # app/schemas/withdrawals.py::FeeBreakdown for the full breakdown shape.
    total_charges: Decimal = Decimal(0)
    total_reserved_amount: Decimal | None = None
    recipient_net_amount: Decimal | None = None
    # The merchant's *current* wallet balance (not a snapshot from request
    # time) — lets a Super Admin see at a glance whether this request can
    # actually be covered before approving. See
    # app/services/admin_directory.py::batch_wallet_balances. A merchant
    # with no ledger_accounts row yet (never received a payment) shows 0,
    # not null.
    available_balance: Decimal = Decimal(0)
    pricing_rule_id: uuid.UUID | None = None
    rejection_reason: str | None = None
    admin_status_reason: str | None = None
    created_at: datetime
    # Delivery status of the two emails this withdrawal can trigger — see
    # app/services/email.py::send_withdrawal_request_notification_email /
    # send_withdrawal_success_email. None means that email hasn't been
    # attempted yet (e.g. success_email_status is always None until the
    # withdrawal actually reaches SUCCESS).
    request_email_status: str | None = None
    success_email_status: str | None = None


class AdminEmailVerificationState(BaseModel):
    """Whether a merchant's owner can actually sign in.

    `can_sign_in` is the one the screen reads. An unverified email is
    not a cosmetic flag - it is a locked front door, and nine live
    businesses sat behind one for up to 48 days because nothing
    surfaced it.
    """

    email: str | None = None
    email_confirmed_at: datetime | None = None
    last_sign_in_at: datetime | None = None
    can_sign_in: bool
    # Whether THIS call changed anything, which `can_sign_in` cannot
    # say: it reads True both for an account just confirmed and for one
    # confirmed weeks ago. Only the confirm-email route sets it; the
    # read-only routes leave it None because they decided nothing.
    #
    # It exists because the screen reported a fix that never happened.
    # A Super Admin pressed Confirm on an account verified a week
    # earlier, was told "Email marked verified. They can sign in now.",
    # and went looking at verification for a merchant whose real
    # problem was a forgotten password.
    already_confirmed: bool | None = None


class AdminTransactionResponse(BaseModel):
    transaction_id: uuid.UUID
    merchant_id: uuid.UUID
    merchant_name: str
    merchant_code: str | None = None
    reference: str
    provider_reference: str | None = None
    type: str
    method: str
    gross_amount: Decimal
    fee_amount: Decimal
    net_amount: Decimal
    currency: str
    status: str
    balance_before: Decimal | None = None
    balance_after: Decimal | None = None
    direction: str | None = None
    # Read from the collection this transaction belongs to - transactions
    # carry no phone of their own. Present so an operator who searched by
    # phone can SEE the number on each row and confirm it is the one they
    # were given. A search whose results cannot be checked against what
    # was typed is how the wrong payment gets reported as the right one.
    customer_phone: str | None = None
    # InfinityPay's payment id (collections.id) - the `collection_id` a
    # billing integration already holds. Shown so an operator can match
    # the reference a merchant quotes to the exact row.
    collection_id: uuid.UUID | None = None
    created_at: datetime


class AdminWebhookEventResponse(BaseModel):
    """Inbound provider callback log (public.selcom_webhook_events) — not
    the outbound merchant webhook deliveries table (webhook_events), which
    already has its own merchant-scoped list at
    GET /v1/merchants/{merchant_id}/webhooks."""

    webhook_event_id: uuid.UUID
    provider: str
    event_type: str
    reference: str
    processed_at: datetime | None = None
    created_at: datetime
    status: str
    processing_error: str | None = None


class AdminAuditLogResponse(BaseModel):
    audit_id: uuid.UUID
    actor: str | None = None
    action: str
    entity_type: str
    entity_id: uuid.UUID | None = None
    metadata: dict[str, Any]
    ip_address: str | None = None
    created_at: datetime


class AdminInquiryResponse(BaseModel):
    """A "contact us" submission (POST /v1/public/inquiries) — read-only,
    no super-admin action exists on these beyond viewing/replying by
    email directly; see app/routers/public_inquiries.py."""

    id: uuid.UUID
    full_name: str
    business_name: str | None = None
    email: str
    phone: str | None = None
    message: str
    source: str
    created_at: datetime


class AdminTeamMemberResponse(BaseModel):
    """One row of the platform_admins roster.

    `role` is always SUPER_ADMIN — the table's own CHECK constraint
    allows nothing else. There are no Operations or Support admin tiers
    on this platform, whatever an older mock once displayed.

    `last_sign_in_at` is the field worth reading. An admin who has never
    signed in satisfies "a second admin exists" on paper while being
    unproven in practice, which is exactly the state
    docs/SUPER_ADMIN_MFA_RUNBOOK.md warns about before MFA enforcement is
    switched on.
    """

    id: uuid.UUID
    user_id: uuid.UUID
    email: str | None = None
    full_name: str | None = None
    role: str
    last_sign_in_at: str | None = None
    created_at: datetime
