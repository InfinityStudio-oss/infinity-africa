"""Payment Links: shareable checkout links a merchant creates for a
specific amount, which a customer pays without any account of their own.

Flat resource routes — there's no merchant_id path segment. The caller's
merchant is resolved from their API key, or checked against merchant_id in
the request body/fetched row for a dashboard JWT caller — see
app.auth.get_authenticated_caller / authorize_merchant_action.
"""

import uuid
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Header, status

from app.auth import (
    authorize_merchant_action,
    get_authenticated_caller,
    require_api_key_scope,
)
from app.config import get_settings
from app.core.errors import ConflictError, NotFoundError, ValidationAPIError
from app.core.feature_flags import require_collections_enabled
from app.core.rate_limit import rate_limit
from app.database.session import get_supabase_admin
from app.schemas.auth import AuthenticatedCaller
from app.schemas.common import APIResponse
from app.schemas.enums import CollectionMethod, UserRole
from app.schemas.payment_links import (
    PaymentLinkCheckoutRequest,
    PaymentLinkCheckoutResponse,
    PaymentLinkCollectRequest,
    PaymentLinkCreate,
    PaymentLinkPayRequest,
    PaymentLinkPayResponse,
    PaymentLinkResponse,
    PaymentLinkWalletPushRequest,
    PaymentLinkWalletPushResponse,
    PublicCollectionReceiptResponse,
    PublicCollectionStatusResponse,
    PublicPaymentLinkResponse,
)
from app.services.audit import write_audit_log
from app.services.collection_payment import initiate_collection_payment
from app.services.collection_source import (
    resolve_invoice_id_for_payment_link,
    resolve_payment_link_collection_source,
)
from app.services.collections import execute_collection
from app.services.crud import execute_maybe_single, get_by_id, insert_row, update_row
from app.services.dynamic_qr import execute_dynamic_qr_for_payment_link
from app.services.failure_reasons import public_failure_fields
from app.services.hosted_checkout import execute_hosted_checkout_for_payment_link
from app.services.idempotency import run_idempotent
from app.services.manual_ussd import (
    PUBLIC_PENDING_MESSAGE as MANUAL_USSD_PENDING_MESSAGE,
)
from app.services.manual_ussd import (
    available_for_payment_link as manual_ussd_available_for_link,
)
from app.services.manual_ussd import is_manual_ussd_collection
from app.services.merchant_gate import require_approved_merchant
from app.services.payment_links import (
    batch_collection_counts,
    build_public_url,
    generate_public_slug,
    with_effective_status,
)
from app.services.wallet_push import execute_wallet_push_for_payment_link

router = APIRouter(prefix="/payment-links", tags=["payment-links"])
public_router = APIRouter(prefix="/public/payment-links", tags=["payment-links (public)"])

_DASHBOARD_ROLES = (UserRole.MERCHANT_ADMIN, UserRole.MERCHANT_STAFF)


def _to_response(row: dict, *, attempt_count: int = 0) -> PaymentLinkResponse:
    return PaymentLinkResponse(
        **row, public_url=build_public_url(row["public_slug"]), attempt_count=attempt_count
    )


@router.post("", response_model=APIResponse[PaymentLinkResponse], status_code=status.HTTP_201_CREATED)
async def create_payment_link(
    payload: PaymentLinkCreate,
    caller: Annotated[AuthenticatedCaller, Depends(get_authenticated_caller)],
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
):
    """Callable from the dashboard (JWT) or a merchant's own backend (API key)."""
    authorize_merchant_action(caller, payload.merchant_id, *_DASHBOARD_ROLES)
    require_api_key_scope(caller, "payment_links:write")
    client = get_supabase_admin()
    # An unapproved merchant can't put a payable link into the world.
    require_approved_merchant(client, payload.merchant_id)

    async def _handler() -> tuple[int, dict]:
        data = payload.model_dump(mode="json", exclude={"allowed_payment_methods"})
        data["allowed_payment_methods"] = [m.value for m in payload.allowed_payment_methods]
        data["public_slug"] = generate_public_slug()
        data["status"] = "ACTIVE"

        row = insert_row(client, "payment_links", data)

        write_audit_log(
            client,
            actor_id=caller.actor_id,
            actor_type=caller.actor_type,
            merchant_id=payload.merchant_id,
            action="payment_link.created",
            resource_type="payment_link",
            resource_id=uuid.UUID(row["id"]),
        )

        return status.HTTP_201_CREATED, row

    _status_code, body = await run_idempotent(
        client,
        merchant_id=payload.merchant_id,
        endpoint="POST /v1/payment-links",
        idempotency_key=idempotency_key,
        request_payload=payload.model_dump(mode="json"),
        handler=_handler,
    )

    return APIResponse(data=_to_response(body), meta=None)


@router.get("/{link_id}", response_model=APIResponse[PaymentLinkResponse])
def get_payment_link(
    link_id: uuid.UUID,
    caller: Annotated[AuthenticatedCaller, Depends(get_authenticated_caller)],
):
    client = get_supabase_admin()
    row = get_by_id(client, "payment_links", link_id)
    if not row:
        raise NotFoundError("Payment link not found")

    authorize_merchant_action(caller, uuid.UUID(row["merchant_id"]), *_DASHBOARD_ROLES)
    require_api_key_scope(caller, "payment_links:read")
    row = with_effective_status(client, row)
    counts = batch_collection_counts(client, {row["id"]})

    return APIResponse(data=_to_response(row, attempt_count=counts.get(row["id"], 0)))


@router.patch("/{link_id}/cancel", response_model=APIResponse[PaymentLinkResponse])
def cancel_payment_link(
    link_id: uuid.UUID,
    caller: Annotated[AuthenticatedCaller, Depends(get_authenticated_caller)],
):
    client = get_supabase_admin()
    row = get_by_id(client, "payment_links", link_id)
    if not row:
        raise NotFoundError("Payment link not found")

    merchant_id = uuid.UUID(row["merchant_id"])
    authorize_merchant_action(caller, merchant_id, *_DASHBOARD_ROLES)
    require_api_key_scope(caller, "payment_links:write")

    row = with_effective_status(client, row)

    if row["status"] == "PAID":
        raise ConflictError("A paid payment link cannot be cancelled")

    if row["status"] != "CANCELLED":
        row = update_row(client, "payment_links", link_id, {"status": "CANCELLED"}) or row

        write_audit_log(
            client,
            actor_id=caller.actor_id,
            actor_type=caller.actor_type,
            merchant_id=merchant_id,
            action="payment_link.cancelled",
            resource_type="payment_link",
            resource_id=link_id,
        )

    return APIResponse(data=_to_response(row))


# --- Public (unauthenticated) — "public customers can access only valid
# payment links" is enforced right here, not left to the caller. ----------


@public_router.get("/{public_slug}", response_model=APIResponse[PublicPaymentLinkResponse])
def get_public_payment_link(public_slug: str):
    client = get_supabase_admin()
    link = execute_maybe_single(
        client.table("payment_links").select("*").eq("public_slug", public_slug).maybe_single()
    )

    if not link:
        raise NotFoundError("Payment link not found")

    link = with_effective_status(client, link)
    merchant = get_by_id(client, "merchants", uuid.UUID(link["merchant_id"]))
    merchant_name = merchant["business_name"] if merchant else "Unknown merchant"

    return APIResponse(
        data=PublicPaymentLinkResponse(
            **link,
            merchant_name=merchant_name,
            manual_ussd_available=manual_ussd_available_for_link(link),
        )
    )


_PAYMENT_STATUS_COPY: dict[str, tuple[str, str]] = {
    "PENDING": ("pending", "Payment request sent to your phone. Please approve using your PIN."),
    "INPROGRESS": ("pending", "Payment request sent to your phone. Please approve using your PIN."),
    "CANCELLED": ("cancelled", "This payment was cancelled."),
    "USERCANCELLED": ("user_cancelled", "You cancelled this payment."),
    "REJECTED": ("rejected", "This payment was rejected."),
}


@public_router.get(
    "/{public_slug}/collections/{collection_id}/status", response_model=APIResponse[PublicCollectionStatusResponse]
)
def get_public_collection_status(public_slug: str, collection_id: uuid.UUID):
    """Polled by the customer payment page after a Mobile Money Push
    submission (POST .../pay/wallet-push) — the payment link's own
    status only ever reflects PAID once, so a customer waiting to see
    "cancelled"/"rejected" specifically needs the collection's own
    status, not the link's. Scoped to collections that actually belong
    to this public_slug's payment link, so a collection_id can't be used
    to probe an unrelated one."""
    client = get_supabase_admin()
    link = execute_maybe_single(
        client.table("payment_links").select("id").eq("public_slug", public_slug).maybe_single()
    )
    if not link:
        raise NotFoundError("Payment link not found")

    collection = execute_maybe_single(
        client.table("collections")
        .select("status,provider_payment_status,failure_reason_code,failure_reason_message,provider_resultcode,metadata")
        .eq("id", str(collection_id))
        .eq("payment_link_id", link["id"])
        .maybe_single()
    )
    if not collection:
        raise NotFoundError("Collection not found")

    if collection["status"] == "successful":
        status, message = "completed", "Payment completed successfully."
    elif collection["status"] == "processing" and is_manual_ussd_collection(collection):
        # No prompt was sent for a manual-USSD payment, so "sent to your
        # phone" would be untrue. Read from our own row: no provider call.
        status, message = "pending", MANUAL_USSD_PENDING_MESSAGE
    elif collection["status"] == "processing":
        status, message = _PAYMENT_STATUS_COPY.get(
            collection.get("provider_payment_status") or "PENDING",
            ("pending", "Payment request sent to your phone. Please approve using your PIN."),
        )
    else:
        # The status label is decided exactly as before. The message and
        # failure fields come from the normalized code, never from the
        # free-text failure_reason, which on older rows can hold the
        # provider's own words or internal detail.
        failure = public_failure_fields(collection)
        status, message = _PAYMENT_STATUS_COPY.get(
            collection.get("provider_payment_status") or "",
            ("failed", failure["message"]),
        )
        if failure["failure_customer_message_en"]:
            # A cause the customer can act on beats a generic "rejected".
            message = failure["failure_customer_message_en"]
        return APIResponse(
            data=PublicCollectionStatusResponse(
                status=status,
                message=message,
                failure_reason_code=failure["failure_reason_code"],
                failure_customer_message_en=failure["failure_customer_message_en"],
                failure_customer_message_sw=failure["failure_customer_message_sw"],
            )
        )

    return APIResponse(data=PublicCollectionStatusResponse(status=status, message=message))


# Internal collections.method DB value -> the customer-facing method name
# shown on the receipt (same three active methods as the payment page
# itself — app/services/collection_payment.py). Not exhaustive over
# every legacy method value on purpose: a receipt only exists for a
# collection that actually reached "successful", and only these three
# methods can do that going forward.
_RECEIPT_METHOD_LABELS: dict[str, str] = {
    "STK_PUSH": "Mobile Money Push",
    "SELCOM_PESA_PUSH": "Selcom Pesa",
    "DYNAMIC_QR": "Scan QR / TanQR",
}


@public_router.get(
    "/{public_slug}/collections/{collection_id}/receipt", response_model=APIResponse[PublicCollectionReceiptResponse]
)
def get_public_collection_receipt(public_slug: str, collection_id: uuid.UUID):
    """Only ever returns data for a collection that is genuinely
    `"successful"` — a `pending_review`/`reversed`/`processing`/`failed`
    collection gets a 409, never a receipt a customer could mistake for
    proof of a completed payment (same "don't claim success early" rule
    as everywhere else in this codebase). Every field is Selcom's own
    already-captured data (app/services/checkout_reconciliation.py) —
    nothing here is generated."""
    client = get_supabase_admin()
    link = execute_maybe_single(
        client.table("payment_links").select("*").eq("public_slug", public_slug).maybe_single()
    )
    if not link:
        raise NotFoundError("Payment link not found")

    collection = execute_maybe_single(
        client.table("collections").select("*").eq("id", str(collection_id)).eq("payment_link_id", link["id"]).maybe_single()
    )
    if not collection:
        raise NotFoundError("Collection not found")
    if collection["status"] != "successful":
        raise ConflictError("A receipt is only available for a completed payment")

    merchant = get_by_id(client, "merchants", uuid.UUID(link["merchant_id"]))
    merchant_name = merchant["business_name"] if merchant else "Unknown merchant"
    merchant_code = merchant.get("merchant_code") if merchant else None

    transaction = execute_maybe_single(
        client.table("transactions").select("id").eq("collection_id", str(collection_id)).maybe_single()
    )

    return APIResponse(
        data=PublicCollectionReceiptResponse(
            collection_id=collection_id,
            transaction_id=transaction["id"] if transaction else None,
            merchant_name=merchant_name,
            merchant_code=merchant_code,
            amount=collection["amount"],
            currency=collection["currency"],
            description=link.get("description"),
            customer_name=link.get("customer_name"),
            customer_phone=collection.get("customer_phone") or link.get("customer_phone"),
            method=_RECEIPT_METHOD_LABELS.get(collection["method"], collection["method"]),
            merchant_reference=collection.get("merchant_reference"),
            recovery_reference=collection.get("recovery_reference"),
            provider_reference=collection.get("provider_reference"),
            provider_transid=collection.get("provider_transid"),
            channel=collection.get("channel"),
            completed_at=collection.get("completed_at"),
        )
    )


@public_router.post(
    "/{public_slug}/collect", response_model=APIResponse[dict], status_code=status.HTTP_202_ACCEPTED
)
async def collect_payment_link(
    public_slug: str,
    payload: PaymentLinkCollectRequest,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    # The only public payment route that had no limit. It sends a real
    # mobile-money push (or creates a Selcom Checkout order for QR) to a
    # number the caller chooses, and the per-customer push throttle only
    # stops repeats to the SAME number - rotating numbers was unlimited,
    # and the QR path has no number to throttle at all. Same bucket and
    # numbers as /pay, /pay/checkout and /pay/wallet-push beside it.
    _rate_limit: Annotated[None, Depends(rate_limit(scope="payment_link_pay", limit=20, window_seconds=60))],
):
    client = get_supabase_admin()
    link = execute_maybe_single(
        client.table("payment_links").select("*").eq("public_slug", public_slug).maybe_single()
    )

    if not link:
        raise NotFoundError("Payment link not found")

    merchant_id = uuid.UUID(link["merchant_id"])

    async def _handler() -> tuple[int, dict]:
        # Checked here, not before run_idempotent, so a retry of an
        # already-succeeded request replays the stored response instead of
        # failing because the link is now PAID as a *result* of that first
        # request.
        current = with_effective_status(client, link)
        if current["status"] != "ACTIVE":
            raise ConflictError(f"This payment link cannot be paid (status: {current['status']})")
        if payload.method.value not in current["allowed_payment_methods"]:
            raise ValidationAPIError("This payment method isn't accepted on this payment link")

        if payload.method == CollectionMethod.DYNAMIC_QR:
            # No phone push to synchronously check the status of — the
            # QR/hosted payment page has to exist before anyone can
            # scan/open it. Stays "processing" until a webhook or manual
            # refresh (app/services/checkout_reconciliation.py) confirms
            # payment_status=COMPLETED — see
            # app/services/dynamic_qr.py's module docstring.
            collection = await execute_dynamic_qr_for_payment_link(
                client,
                payment_link=current,
                customer_phone=payload.customer_phone,
            )
            return status.HTTP_202_ACCEPTED, collection

        invoice_id = resolve_invoice_id_for_payment_link(client, payment_link_id=current["id"])
        collection = await execute_collection(
            client,
            merchant_id=merchant_id,
            method=payload.method,
            amount=Decimal(str(current["amount"])),
            currency=current["currency"],
            customer_id=uuid.UUID(current["customer_id"]) if current.get("customer_id") else None,
            customer_phone=payload.customer_phone or current.get("customer_phone"),
            payment_link_id=uuid.UUID(current["id"]),
            invoice_id=uuid.UUID(invoice_id) if invoice_id else None,
            source=resolve_payment_link_collection_source(client, payment_link=current).value,
            api_key_id=uuid.UUID(current["api_key_id"]) if current.get("api_key_id") else None,
        )
        return status.HTTP_202_ACCEPTED, collection

    _status_code, body = await run_idempotent(
        client,
        merchant_id=merchant_id,
        endpoint="POST /public/payment-links/{slug}/collect",
        idempotency_key=idempotency_key,
        request_payload={"public_slug": public_slug, **payload.model_dump(mode="json")},
        handler=_handler,
    )

    return APIResponse(data=body)


@public_router.post(
    "/{public_slug}/pay",
    response_model=APIResponse[PaymentLinkPayResponse],
    status_code=status.HTTP_202_ACCEPTED,
)
async def pay_payment_link(
    public_slug: str,
    payload: PaymentLinkPayRequest,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    _rate_limit: Annotated[None, Depends(rate_limit(scope="payment_link_pay", limit=20, window_seconds=60))],
):
    """The "Choose how you want to pay" screen's single submit endpoint —
    dispatches to whichever of the three active methods the customer
    picked (app/services/collection_payment.py::initiate_collection_payment).
    Replaces per-method endpoints for new frontend code; the older
    /pay/wallet-push and /pay/checkout endpoints below are unchanged and
    still work (checkout gated off by settings.hosted_checkout_enabled),
    kept for any existing caller rather than removed."""
    require_collections_enabled()
    if payload.method in ("WALLET_PUSH", "SELCOM_PESA") and not payload.customer_phone:
        raise ValidationAPIError("customer_phone is required for this payment method")

    client = get_supabase_admin()
    link = execute_maybe_single(
        client.table("payment_links").select("*").eq("public_slug", public_slug).maybe_single()
    )
    if not link:
        raise NotFoundError("Payment link not found")

    merchant_id = uuid.UUID(link["merchant_id"])

    async def _handler() -> tuple[int, dict]:
        current = with_effective_status(client, link)
        if current["status"] != "ACTIVE":
            raise ConflictError(f"This payment link cannot be paid (status: {current['status']})")

        body = await initiate_collection_payment(
            client,
            payment_link=current,
            method=payload.method,
            customer_phone=payload.customer_phone,
            accepts_next_actions=payload.accepts_next_actions,
        )
        return status.HTTP_202_ACCEPTED, body

    _status_code, body = await run_idempotent(
        client,
        merchant_id=merchant_id,
        endpoint="POST /public/payment-links/{slug}/pay",
        idempotency_key=idempotency_key,
        # An empty opt-in is left out so requests that do not use it hash
        # exactly as they did before the field existed.
        request_payload={
            "public_slug": public_slug,
            **payload.model_dump(mode="json", exclude={"accepts_next_actions"}),
            **({"accepts_next_actions": payload.accepts_next_actions} if payload.accepts_next_actions else {}),
        },
        handler=_handler,
    )

    return APIResponse(data=PaymentLinkPayResponse(**body))


@public_router.post(
    "/{public_slug}/pay/wallet-push",
    response_model=APIResponse[PaymentLinkWalletPushResponse],
    status_code=status.HTTP_202_ACCEPTED,
)
async def pay_payment_link_wallet_push(
    public_slug: str,
    payload: PaymentLinkWalletPushRequest,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    _rate_limit: Annotated[None, Depends(rate_limit(scope="payment_link_pay", limit=20, window_seconds=60))],
):
    """Selcom Checkout's two-step create-order-minimal -> wallet-payment
    flow (Push STK/USSD/mobile money push), distinct from
    collect_payment_link() above, which still goes through the older,
    unconfirmed app/services/selcom/ placeholder. Never credits the
    merchant, posts a ledger entry, or marks this link PAID — see
    app/services/wallet_push.py's module docstring for why, and what's
    still missing before that can happen."""
    require_collections_enabled()
    client = get_supabase_admin()
    link = execute_maybe_single(
        client.table("payment_links").select("*").eq("public_slug", public_slug).maybe_single()
    )

    if not link:
        raise NotFoundError("Payment link not found")

    merchant_id = uuid.UUID(link["merchant_id"])

    async def _handler() -> tuple[int, dict]:
        # Checked here, not before run_idempotent, so a retry of an
        # already-in-flight request replays the stored response rather
        # than failing — same convention as collect_payment_link above.
        current = with_effective_status(client, link)
        if current["status"] != "ACTIVE":
            raise ConflictError(f"This payment link cannot be paid (status: {current['status']})")

        collection = await execute_wallet_push_for_payment_link(
            client, payment_link=current, buyer_phone=payload.customer_phone
        )

        if collection["status"] == "failed":
            # Never the provider's own text: see public_failure_fields.
            payment_status = "failed"
            failure = public_failure_fields(collection, default_message="This payment attempt failed.")
        else:
            payment_status = "pending"
            failure = {"message": "Payment request sent to your phone. Please approve using your PIN."}
        body = {
            "collection_id": collection["id"],
            "payment_status": payment_status,
            **failure,
        }
        return status.HTTP_202_ACCEPTED, body

    _status_code, body = await run_idempotent(
        client,
        merchant_id=merchant_id,
        endpoint="POST /public/payment-links/{slug}/pay/wallet-push",
        idempotency_key=idempotency_key,
        request_payload={"public_slug": public_slug, **payload.model_dump(mode="json")},
        handler=_handler,
    )

    return APIResponse(data=PaymentLinkWalletPushResponse(**body))


@public_router.post(
    "/{public_slug}/pay/checkout",
    response_model=APIResponse[PaymentLinkCheckoutResponse],
    status_code=status.HTTP_202_ACCEPTED,
)
async def pay_payment_link_checkout(
    public_slug: str,
    payload: PaymentLinkCheckoutRequest,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    _rate_limit: Annotated[None, Depends(rate_limit(scope="payment_link_pay", limit=20, window_seconds=60))],
):
    """The single "Pay securely" flow (2026-08-23) — no channel to
    choose. Creates the Selcom order via create-order-minimal
    (app/services/hosted_checkout.py) and returns its decoded
    payment_gateway_url; the frontend does a full-page redirect to it.
    Never credits the merchant, posts a ledger entry, or marks this link
    PAID — same rule as pay_payment_link_wallet_push above.

    Inactive by default (2026-08-23): Selcom's hosted checkout
    (payment_gateway_url) is confirmed broken account-side — see
    docs/selcom-checkout-collections.md, "Known issue" section. Gated on
    settings.hosted_checkout_enabled rather than deleted, so this code
    path is ready the moment Selcom confirms a fix; no frontend calls
    this endpoint while the flag is off."""
    require_collections_enabled()
    if not get_settings().hosted_checkout_enabled:
        raise ConflictError("Hosted checkout is currently disabled")

    client = get_supabase_admin()
    link = execute_maybe_single(
        client.table("payment_links").select("*").eq("public_slug", public_slug).maybe_single()
    )

    if not link:
        raise NotFoundError("Payment link not found")

    merchant_id = uuid.UUID(link["merchant_id"])

    async def _handler() -> tuple[int, dict]:
        current = with_effective_status(client, link)
        if current["status"] != "ACTIVE":
            raise ConflictError(f"This payment link cannot be paid (status: {current['status']})")

        collection = await execute_hosted_checkout_for_payment_link(
            client, payment_link=current, customer_phone=payload.customer_phone
        )
        body = {
            "collection_id": collection["id"],
            "payment_gateway_url": collection.get("payment_gateway_url"),
        }
        return status.HTTP_202_ACCEPTED, body

    _status_code, body = await run_idempotent(
        client,
        merchant_id=merchant_id,
        endpoint="POST /public/payment-links/{slug}/pay/checkout",
        idempotency_key=idempotency_key,
        request_payload={"public_slug": public_slug, **payload.model_dump(mode="json")},
        handler=_handler,
    )

    return APIResponse(data=PaymentLinkCheckoutResponse(**body))
