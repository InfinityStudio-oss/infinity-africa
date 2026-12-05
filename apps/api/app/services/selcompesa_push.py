"""Orchestrates the two-step Selcom Checkout Selcom Pesa flow
(create_order_minimal -> selcompesa_payment) for a customer paying a
public payment link via their Selcom Pesa wallet —
execute_selcompesa_push_for_payment_link(). Mirrors
app/services/wallet_push.py's execute_wallet_push_for_payment_link()
exactly, method-for-method — see that module's docstring for the full
reasoning; this one only differs in which Selcom endpoint actually
pushes (selcompesa_payment vs process_wallet_payment) and the
collections.method label stored (SELCOM_PESA_PUSH, already a valid
value in the collections.method CHECK constraint — no migration
needed).

**This module never credits a merchant, posts a ledger entry, or marks a
payment_link PAID.** Same rule as wallet_push.py: Selcom Pesa's push
response is normally PENDING — the real outcome is only known later, via
the webhook or a manual status refresh
(app/services/checkout_reconciliation.py, app/routers/webhooks.py).
"""

import logging
import uuid
from decimal import Decimal

from supabase import Client

from app.core.payment_minimums import assert_amount_allowed
from app.services.payment_rejections import assert_amount_allowed_recording
from app.core.push_throttle import assert_customer_push_allowed
from app.core.references import generate_reference
from app.core.time import utc_now_iso
from app.services.checkout_orders import (
    create_checkout_order_minimal,
    get_or_create_checkout_order_for_payment_link,
)
from app.services.collection_source import (
    resolve_invoice_id_for_payment_link,
    resolve_payment_link_collection_source,
)
from app.services.collections import create_processing_transaction
from app.services.crud import execute_maybe_single
from app.services.crud import insert_row as _insert_row
from app.services.failure_reasons import failure_columns
from app.services.provider_references import (
    insert_collection_tolerating_repeated_reference,
)
from app.services.selcom_checkout.client import (
    SelcomCheckoutError,
    SelcomCheckoutHTTPClient,
    get_selcom_checkout_credentials,
)
from app.services.selcom_checkout.schemas import SelcomPesaPaymentResult

logger = logging.getLogger("infinity.collections")

_METHOD_LABEL = "SELCOM_PESA_PUSH"
_PLACEHOLDER_BUYER_EMAIL_DOMAIN = "customers.infinitypay.me"


def _unanswered_push(transid: str, exc: Exception) -> SelcomPesaPaymentResult:
    """What to record when Selcom never answered the push.

    Same gap, same fix, as wallet_push._unanswered_push - see that
    docstring for the 2026-10-19 production incident behind it. The order
    exists on Selcom's side by the time this call is made, so letting the
    exception escape loses the only row that would have made it findable
    again: reconciliation sweeps collections, not orders.

    "ambiguous" keeps the collection `processing` and linked to the
    order, so reconciliation asks Selcom until there is a real answer.
    """
    logger.warning("selcompesa_push_unanswered transid=%s error=%s", transid, type(exc).__name__)
    return SelcomPesaPaymentResult(
        reference="",
        resultcode="",
        result="",
        message="No response from Selcom; awaiting reconciliation.",
        status="ambiguous",
        raw_response={"error": type(exc).__name__},
    )


async def execute_selcompesa_push_for_payment_link(client: Client, *, payment_link: dict, buyer_phone: str) -> dict:
    """The one call site allowed to reach
    SelcomCheckoutHTTPClient.selcompesa_payment() — see that method's own
    docstring for why it must never be called speculatively or
    automatically.

    Idempotent beyond the router's Idempotency-Key header: if a push is
    already in flight or resolved for this payment link (via *either*
    Selcom Pesa or wallet-push — both are pushes to the same customer,
    so a second one while the first is still live would be a duplicate
    attempt, not a genuine retry), returns that existing collection
    instead of triggering a second real push. buyer_phone must already
    be normalized to "255XXXXXXXXX" by the caller.
    """
    # Before the Selcom order and before any collection row: a push
    # below the network's own floor can only come back as a failed
    # payment, so it is refused here rather than spending a provider
    # attempt on it. See app/core/payment_minimums.py.
    assert_amount_allowed_recording(
        client,
        Decimal(str(payment_link["amount"])),
        merchant_id=payment_link["merchant_id"],
        customer_phone=buyer_phone,
        currency=payment_link.get("currency") or "TZS",
    )
    assert_customer_push_allowed(
        merchant_id=payment_link["merchant_id"], customer_phone=buyer_phone
    )

    payment_link_id = payment_link["id"]

    existing_collection = execute_maybe_single(
        client.table("collections")
        .select("*")
        .eq("payment_link_id", payment_link_id)
        .in_("status", ["processing", "successful"])
        .order("created_at", desc=True)
        .range(0, 0)
        .maybe_single()
    )
    if existing_collection:
        return existing_collection

    order = await get_or_create_checkout_order_for_payment_link(
        client, payment_link=payment_link, buyer_phone=buyer_phone
    )

    merchant_id = uuid.UUID(payment_link["merchant_id"])
    base_row = {
        "merchant_id": str(merchant_id),
        "payment_link_id": payment_link_id,
        "checkout_order_id": order["id"],
        # The attempt's reference, copied from the order it belongs to.
        # The collections_recovery_reference_sync trigger enforces the same.
        "recovery_reference": order.get("recovery_reference"),
        "method": _METHOD_LABEL,
        "amount": str(payment_link["amount"]),
        "currency": payment_link["currency"],
        "customer_phone": buyer_phone,
        "provider": "selcom",
        "initiated_at": utc_now_iso(),
        "source": resolve_payment_link_collection_source(client, payment_link=payment_link).value,
        "api_key_id": payment_link.get("api_key_id"),
        "invoice_id": resolve_invoice_id_for_payment_link(client, payment_link_id=payment_link_id),
        "merchant_reference": payment_link.get("merchant_reference"),
    }

    if order["status"] != "created":
        return _insert_row(
            client,
            "collections",
            {
                **base_row,
                "status": "failed",
                **failure_columns(internal_reason="provider_unavailable"),
                "checkout_order_id": order["id"],
                # The attempt's reference, copied from the order it belongs to.
                # The collections_recovery_reference_sync trigger enforces the same.
                "recovery_reference": order.get("recovery_reference"),
                "provider_resultcode": order.get("provider_result_code"),
                "provider_result": order.get("provider_result"),
                "provider_message": order.get("provider_message"),
                "raw_response": order.get("raw_response") or {},
            },
        )

    transid = generate_reference("TXN")
    checkout_client = SelcomCheckoutHTTPClient(credentials=get_selcom_checkout_credentials())
    try:
        result = await checkout_client.selcompesa_payment(
            transid=transid, order_id=order["order_id"], msisdn=buyer_phone
        )
    except SelcomCheckoutError as exc:
        # Never let this escape - see _unanswered_push.
        result = _unanswered_push(transid, exc)

    # Same convention as wallet_push.py: "successful"/"ambiguous" both
    # stay "processing" deliberately — only Selcom's own clearly-failed
    # codes move this to "failed".
    collection_status = "failed" if result.status == "failed" else "processing"

    collection = insert_collection_tolerating_repeated_reference(
        client,
        {
            **base_row,
            "status": collection_status,
            **(
                failure_columns(payment_status=result.result, resultcode=result.resultcode)
                if collection_status == "failed"
                else {}
            ),
            # See wallet_push.py: Selcom's value under our unique index,
            # falling back to our own transid when they repeat one.
            "provider_reference": result.reference or transid,
            "provider_transid": transid,
            "provider_resultcode": result.resultcode,
            "provider_result": result.result,
            "provider_message": result.message,
            "raw_response": result.raw_response,
        },
        fallback_reference=transid,
        context="selcompesa_push",
    )

    if collection_status == "processing":
        create_processing_transaction(
            client,
            merchant_id=merchant_id,
            method=_METHOD_LABEL,
            collection_id=collection["id"],
            provider_reference=result.reference or transid,
            amount=Decimal(str(payment_link["amount"])),
            currency=payment_link["currency"],
        )

    return collection


async def execute_selcompesa_push_collection(
    client: Client,
    *,
    merchant_id: uuid.UUID,
    amount: Decimal,
    currency: str,
    customer_phone: str,
    customer_name: str | None = None,
    customer_email: str | None = None,
    customer_id: uuid.UUID | None = None,
    merchant_reference: str | None = None,
    description: str | None = None,
    invoice_id: uuid.UUID | None = None,
    source: str = "API_SELCOM_PESA",
    api_key_id: uuid.UUID | None = None,
) -> dict:
    """Standalone Selcom Pesa push, not tied to any payment link — the
    Selcom Pesa counterpart to
    app/services/wallet_push.py::execute_wallet_push_collection(), for
    the same reason: a developer/merchant creating a collection directly
    (POST /v1/collections/selcom-pesa) rather than through a payment
    link's public page. Always creates a fresh Selcom order — no
    existing-attempt reuse, since there's no persistent resource to
    reuse against here, only the router's own Idempotency-Key replay.

    customer_phone is required — a push has nowhere to go without one."""
    # Before the Selcom order and before any collection row: a push
    # below the network's own floor can only come back as a failed
    # payment, so it is refused here rather than spending a provider
    # attempt on it. See app/core/payment_minimums.py.
    assert_amount_allowed_recording(
        client,
        amount,
        merchant_id=merchant_id,
        customer_phone=customer_phone,
        currency=currency,
    )
    assert_customer_push_allowed(merchant_id=merchant_id, customer_phone=customer_phone)

    buyer_name = customer_name or "InfinityPay Customer"
    buyer_email = customer_email or f"collection-{uuid.uuid4()}@{_PLACEHOLDER_BUYER_EMAIL_DOMAIN}"

    order = await create_checkout_order_minimal(
        client,
        merchant_id=merchant_id,
        buyer_email=buyer_email,
        buyer_name=buyer_name,
        buyer_phone=customer_phone,
        amount=amount,
        currency=currency,
        no_of_items=1,
        merchant_reference=merchant_reference,
    )

    base_row = {
        "merchant_id": str(merchant_id),
        "customer_id": str(customer_id) if customer_id else None,
        "invoice_id": str(invoice_id) if invoice_id else None,
        "merchant_reference": merchant_reference,
        "checkout_order_id": order["id"],
        # The attempt's reference, copied from the order it belongs to.
        # The collections_recovery_reference_sync trigger enforces the same.
        "recovery_reference": order.get("recovery_reference"),
        "method": _METHOD_LABEL,
        "amount": str(amount),
        "currency": currency,
        "customer_phone": customer_phone,
        "provider": "selcom",
        "initiated_at": utc_now_iso(),
        "source": source,
        "api_key_id": str(api_key_id) if api_key_id else None,
    }

    if order["status"] != "created":
        return _insert_row(
            client,
            "collections",
            {
                **base_row,
                "status": "failed",
                **failure_columns(internal_reason="provider_unavailable"),
                "provider_resultcode": order.get("provider_result_code"),
                "provider_result": order.get("provider_result"),
                "provider_message": order.get("provider_message"),
                "raw_response": order.get("raw_response") or {},
            },
        )

    transid = generate_reference("TXN")
    checkout_client = SelcomCheckoutHTTPClient(credentials=get_selcom_checkout_credentials())
    try:
        result = await checkout_client.selcompesa_payment(
            transid=transid, order_id=order["order_id"], msisdn=customer_phone
        )
    except SelcomCheckoutError as exc:
        # Never let this escape - see _unanswered_push.
        result = _unanswered_push(transid, exc)

    collection_status = "failed" if result.status == "failed" else "processing"

    collection = insert_collection_tolerating_repeated_reference(
        client,
        {
            **base_row,
            "status": collection_status,
            **(
                failure_columns(payment_status=result.result, resultcode=result.resultcode)
                if collection_status == "failed"
                else {}
            ),
            # See wallet_push.py: Selcom's value under our unique index,
            # falling back to our own transid when they repeat one.
            "provider_reference": result.reference or transid,
            "provider_transid": transid,
            "provider_resultcode": result.resultcode,
            "provider_result": result.result,
            "provider_message": result.message,
            "raw_response": result.raw_response,
        },
        fallback_reference=transid,
        context="selcompesa_push",
    )

    if collection_status == "processing":
        create_processing_transaction(
            client,
            merchant_id=merchant_id,
            method=_METHOD_LABEL,
            collection_id=collection["id"],
            provider_reference=result.reference or transid,
            amount=amount,
            currency=currency,
        )

    return collection
