"""Checkout order lifecycle — currently just Step 1: create the order
shell via Selcom Checkout's Create Order - Minimal
(https://developers.selcommobile.com/#create-order-minimal). Never pulls
money — see app/services/selcom_checkout/client.py's module docstring.

order_id sent to Selcom is server-generated (generate_reference("ORD")),
never client-supplied — guarantees uniqueness rather than trusting it,
and is enforced again at the database level
(checkout_orders_merchant_order_id_key) as defense-in-depth. Callers use
merchant_reference for their own tracking value instead (same role as
collections.merchant_reference).

HTTP-level idempotency (retried requests replaying the same result
without re-calling Selcom) is handled by the router via
app.services.idempotency.run_idempotent, same as
POST /v1/merchant/withdrawals — not duplicated here.
"""

import logging
import uuid
from decimal import Decimal

from supabase import Client

from app.config import get_settings
from app.core.errors import ConflictError
from app.core.payment_minimums import assert_amount_allowed
from app.core.references import generate_reference
from app.core.time import utc_now_iso
from app.services.crud import execute_maybe_single, insert_row, update_row
from app.services.recovery_references import reserve_recovery_reference
from app.services.selcom_checkout.client import (
    SelcomCheckoutHTTPClient,
    get_selcom_checkout_credentials,
)

# Selcom requires buyer_email on every create-order-minimal call, but a
# public payment-link customer is only ever asked for a phone number
# (this task's own frontend spec) — payment_links.customer_email is
# nullable and often unset. This placeholder is a known, deliberate gap:
# it's a well-formed but non-deliverable address, never claimed to be a
# real one, used only because Selcom's API rejects a blank/missing value
# outright. Revisit if Selcom's own account settings ever make this
# field genuinely optional, or if the checkout page starts collecting a
# real email.
_PLACEHOLDER_BUYER_EMAIL_DOMAIN = "customers.infinitypay.me"

logger = logging.getLogger("infinity.checkout_orders")

# Postgres' unique-violation SQLSTATE, and the index that guards
# checkout_orders.provider_reference.
_UNIQUE_VIOLATION = "23505"
_PROVIDER_REFERENCE_INDEX = "checkout_orders_provider_reference_key"
# 20261206090000_checkout_orders_manual_ussd_route.sql: at most one open
# manual-USSD order per payment link.
_OPEN_MANUAL_USSD_INDEX = "checkout_orders_one_open_manual_ussd_per_link"


class ManualUssdOrderInProgressError(ConflictError):
    """Another request for this payment link is already preparing, or
    holds, its manual-USSD order. Raised from the `preparing` insert, so
    Selcom was never called for this request."""

    code = "payment_already_in_progress"

    def __init__(self) -> None:
        super().__init__(
            "A payment for this link is already being prepared. "
            "Please wait a moment, then check its status or try again."
        )


def _is_open_manual_ussd_clash(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    message = str(getattr(exc, "message", "") or exc)
    return code == _UNIQUE_VIOLATION and _OPEN_MANUAL_USSD_INDEX in message


def _is_duplicate_provider_reference(exc: Exception) -> bool:
    """True only for "Selcom gave us a reference we already hold".

    Deliberately narrow on both the SQLSTATE and the index name: any
    other unique violation — a repeated order_id of our own making, say —
    is a real bug and must keep raising rather than be quietly retried
    into a second row.
    """
    code = getattr(exc, "code", None)
    message = str(getattr(exc, "message", "") or exc)
    return code == _UNIQUE_VIOLATION and _PROVIDER_REFERENCE_INDEX in message




def remarks_with_recovery_reference(
    *,
    buyer_remarks: str | None,
    merchant_remarks: str | None,
    recovery_reference: str,
    field: str,
    max_length: int,
) -> tuple[str | None, str | None]:
    """The (buyer_remarks, merchant_remarks) actually sent to Selcom.

    `field` is settings.selcom_checkout_recovery_remarks_field: "" leaves
    both untouched. Otherwise exactly that one field carries the
    reference - never both, because which one reaches the SMS has not been
    confirmed and writing both would be a guess.

    Existing remarks are a merchant's own words and are never cut: the
    reference is appended after them, and if a confirmed max_length would
    be exceeded the reference is left out instead.
    """
    if field not in ("buyer_remarks", "merchant_remarks"):
        return buyer_remarks, merchant_remarks

    existing = buyer_remarks if field == "buyer_remarks" else merchant_remarks
    existing = (existing or "").strip()
    combined = f"{existing} {recovery_reference}" if existing else recovery_reference
    if max_length and len(combined) > max_length:
        logger.warning(
            "recovery_reference_not_in_remarks field=%s reason=length existing_length=%d max_length=%d",
            field,
            len(existing),
            max_length,
        )
        return buyer_remarks, merchant_remarks

    if field == "buyer_remarks":
        return combined, merchant_remarks
    return buyer_remarks, combined


async def create_checkout_order_minimal(
    client: Client,
    *,
    merchant_id: uuid.UUID,
    buyer_email: str,
    buyer_name: str,
    buyer_phone: str,
    amount: Decimal,
    currency: str,
    no_of_items: int,
    buyer_remarks: str | None = None,
    merchant_remarks: str | None = None,
    payment_link_id: uuid.UUID | None = None,
    merchant_reference: str | None = None,
    payment_route: str | None = None,
) -> dict:
    """Creates one Selcom Checkout order, in three durable steps:

    1. Reserve a payment recovery reference and write the order as
       `preparing`, with its order_id, its reference and the exact remarks
       about to be sent. Nothing has reached Selcom yet, so any failure
       here - a reference collision, a database error - stops the payment
       with nothing to clean up.
    2. Call Selcom once, with that order_id.
    3. Record Selcom's answer on the same row (`created` or `failed`).

    So a crash between 2 and 3 leaves a `preparing` row that still names
    the order_id Selcom may know about and the reference the customer may
    have been shown - never a provider order nothing here can trace. And
    nothing in this function ever creates a second Selcom order: not on a
    timeout, not on a failed write.

    The full provider response is kept whatever the outcome, as before.

    buyer_phone must already be normalized to "255XXXXXXXXX" by the
    caller's request schema (see CreateOrderMinimalRequest) — this
    function trusts it's already in that shape."""
    # Baseline floor, applied where every Selcom Checkout path
    # converges. The push services apply the network-specific rule
    # before this; this catches hosted checkout and QR, where no
    # network has been chosen yet. See app/core/payment_minimums.py.
    assert_amount_allowed(Decimal(str(amount)))

    settings = get_settings()
    # Built first: a misconfigured client should fail before anything is
    # reserved or written.
    checkout_client = SelcomCheckoutHTTPClient(credentials=get_selcom_checkout_credentials())

    # Step 1. Checkout orders only exist for live payments; sandbox keys
    # are routed to app/services/sandbox_collections.py instead.
    recovery_reference = reserve_recovery_reference(client, merchant_id=merchant_id, environment="live")
    order_id = generate_reference("ORD")
    sent_buyer_remarks, sent_merchant_remarks = remarks_with_recovery_reference(
        buyer_remarks=buyer_remarks,
        merchant_remarks=merchant_remarks,
        recovery_reference=recovery_reference,
        field=settings.selcom_checkout_recovery_remarks_field,
        max_length=settings.selcom_checkout_remarks_max_length,
    )

    row = {
        "merchant_id": str(merchant_id),
        "payment_link_id": str(payment_link_id) if payment_link_id else None,
        "order_id": order_id,
        "recovery_reference": recovery_reference,
        "merchant_reference": merchant_reference,
        "buyer_email": buyer_email,
        "buyer_name": buyer_name,
        "buyer_phone": buyer_phone,
        "amount": str(amount),
        "currency": currency,
        # What is actually transmitted, so the row is a true record of
        # the signed request.
        "buyer_remarks": sent_buyer_remarks,
        "merchant_remarks": sent_merchant_remarks,
        "no_of_items": no_of_items,
        "status": "preparing",
        "provider": "selcom",
        "initiated_at": utc_now_iso(),
    }
    # Only written when set, so every other route's insert is unchanged.
    if payment_route is not None:
        row["payment_route"] = payment_route
    try:
        prepared = insert_row(client, "checkout_orders", row)
    except Exception as exc:
        # Lost the race for this payment link's one open manual-USSD
        # order. Nothing has reached Selcom; the winner's order is the one
        # the customer gets.
        if _is_open_manual_ussd_clash(exc):
            raise ManualUssdOrderInProgressError() from exc
        raise

    # Step 2.
    try:
        result = await checkout_client.create_order_minimal(
            order_id=order_id,
            buyer_email=buyer_email,
            buyer_name=buyer_name,
            buyer_phone=buyer_phone,
            amount=str(amount),
            currency=currency,
            no_of_items=no_of_items,
            buyer_remarks=sent_buyer_remarks,
            merchant_remarks=sent_merchant_remarks,
            webhook=settings.selcom_checkout_webhook_url or None,
        )
    except Exception as exc:
        # No answer. The order may or may not exist on Selcom's side; an
        # order shell moves no money, and nothing will push against this
        # one. Recorded as failed - same reference, same order_id - and
        # the error still reaches the caller exactly as before. Never
        # retried with a new order.
        _record_outcome(
            client,
            prepared,
            {
                "status": "failed",
                "provider_message": f"No response from Selcom ({type(exc).__name__})",
            },
        )
        raise

    # Step 3.
    return _record_outcome(
        client,
        prepared,
        {
            "status": "created" if result.is_success else "failed",
            "provider_reference": result.reference or None,
            "gateway_buyer_uuid": result.gateway_buyer_uuid,
            "payment_token": result.payment_token,
            "qr": result.qr,
            "payment_gateway_url": result.payment_gateway_url,
            "provider_result_code": result.resultcode,
            "provider_result": result.result,
            "provider_message": result.message,
            "raw_response": result.raw_response,
        },
    )


def _record_outcome(client: Client, prepared: dict, outcome: dict) -> dict:
    """Writes Selcom's answer onto the prepared row. Never calls Selcom.

    If this write fails the row stays `preparing`, still holding the
    order_id and reference, and the error reaches the caller. That is the
    recoverable state; creating another order would not be."""
    try:
        row = update_row(client, "checkout_orders", uuid.UUID(prepared["id"]), outcome)
    except Exception as exc:
        if not _is_duplicate_provider_reference(exc):
            logger.error(
                "checkout_order_outcome_not_recorded order_id=%s merchant_id=%s",
                prepared.get("order_id"),
                prepared.get("merchant_id"),
            )
            raise
        # Selcom handed back a reference we have already stored. It is
        # their value, under our unique index, so their repeating it
        # turned into a 500 on a live payment — the merchant saw the
        # request fail even though the order had been placed.
        #
        # Our own order_id is what identifies this order everywhere that
        # matters, and Selcom's reply is kept whole in raw_response, so
        # dropping just the duplicated column loses nothing and lets the
        # payment carry on. Logged rather than alerted: it is the
        # provider's identifier, not a fault of ours to fix.
        logger.warning(
            "checkout_order_duplicate_provider_reference order_id=%s merchant_id=%s",
            prepared.get("order_id"),
            prepared.get("merchant_id"),
        )
        row = update_row(
            client, "checkout_orders", uuid.UUID(prepared["id"]), {**outcome, "provider_reference": None}
        )
    return row if row is not None else {**prepared, **outcome}


async def get_or_create_checkout_order_for_payment_link(client: Client, *, payment_link: dict, buyer_phone: str) -> dict:
    """"Create Selcom minimal order if one does not already exist for
    this attempt" (task instruction) — reuses the most recent still-
    `created` order for this payment link instead of creating a new
    Selcom order on every retry/page-refresh. Doesn't call Selcom at all
    when reusing.

    buyer_phone must already be normalized to "255XXXXXXXXX" by the
    caller."""
    # Baseline floor, applied where every Selcom Checkout path
    # converges. The push services apply the network-specific rule
    # before this; this catches hosted checkout and QR, where no
    # network has been chosen yet. See app/core/payment_minimums.py.
    assert_amount_allowed(Decimal(str(payment_link["amount"])))

    existing = execute_maybe_single(
        client.table("checkout_orders")
        .select("*")
        .eq("payment_link_id", payment_link["id"])
        .eq("status", "created")
        .order("created_at", desc=True)
        .range(0, 0)
        .maybe_single()
    )
    if existing:
        return existing

    buyer_email = payment_link.get("customer_email") or f"payment-link-{payment_link['id']}@{_PLACEHOLDER_BUYER_EMAIL_DOMAIN}"
    buyer_name = payment_link.get("customer_name") or "InfinityPay Customer"

    return await create_checkout_order_minimal(
        client,
        merchant_id=uuid.UUID(payment_link["merchant_id"]),
        buyer_email=buyer_email,
        buyer_name=buyer_name,
        buyer_phone=buyer_phone,
        amount=Decimal(str(payment_link["amount"])),
        currency=payment_link["currency"],
        no_of_items=1,
        payment_link_id=uuid.UUID(payment_link["id"]),
        merchant_reference=payment_link.get("merchant_reference"),
    )
