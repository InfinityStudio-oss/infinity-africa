"""The external developer Collections API — POST/GET /v1/collections...
See app/schemas/collections_api.py's module docstring for how this
relates to the older app/routers/collections.py endpoints, and
app/services/collections_api.py for the status/method vocabulary this
API commits to externally vs. this codebase's real internal one.

Every creation endpoint here is backed by the real, proven Selcom
Checkout integration (app/services/wallet_push.py,
app/services/selcom_checkout/client.py, etc.) — never the older,
unconfirmed app/services/selcom/ placeholder app/routers/collections.py
still uses for its own /ussd-push, /stk-push, /selcom-pesa-push,
/dynamic-qr endpoints.

Auth follows the exact same pattern as app/routers/collections.py and
app/routers/payment_links.py: get_authenticated_caller (API key or
dashboard JWT) + authorize_merchant_action (the request's own
merchant_id must match the caller) + require_api_key_scope. Every
creation endpoint requires an Idempotency-Key header, same convention
as every other money-moving endpoint in this codebase.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status

from app.auth import (
    authorize_merchant_action,
    get_authenticated_caller,
    require_api_key_scope,
)
from app.config.settings import get_settings
from app.core.errors import APIError, ConflictError, NotFoundError, ValidationAPIError
from app.core.feature_flags import require_collections_enabled
from app.core.rate_limit import enforce_rate_limit, rate_limit
from app.core.recovery_reference import normalize_recovery_reference
from app.database.session import get_supabase_admin
from app.schemas.auth import AuthenticatedCaller
from app.schemas.collections_api import (
    CollectionCreateRequest,
    CollectionCreateResponse,
    CollectionPushCreateRequest,
    CollectionPushCreateResponse,
    CollectionQrCreateRequest,
    CollectionQrCreateResponse,
    CollectionRecoveryLookupResponse,
    CollectionStatusResponse,
    CollectionWalletPushCreateRequest,
)
from app.schemas.common import APIResponse
from app.schemas.enums import UserRole
from app.services.audit import write_audit_log
from app.services.checkout_reconciliation import refresh_checkout_collection_status
from app.services.collections_api import (
    find_collection_by_external_id,
    to_external_method,
    to_external_status,
)
from app.services.crud import insert_row
from app.services.dynamic_qr import execute_qr_collection
from app.services.failure_reasons import failure_fields_for_row
from app.services.idempotency import run_idempotent
from app.services.manual_ussd import (
    MESSAGE as MANUAL_USSD_MESSAGE,
)
from app.services.manual_ussd import (
    execute_manual_ussd_collection,
    manual_ussd_eligible,
    next_action_for_collection,
)
from app.services.payment_links import build_public_url, generate_public_slug
from app.services.sandbox_collections import execute_sandbox_collection
from app.services.selcompesa_push import execute_selcompesa_push_collection
from app.services.wallet_push import execute_wallet_push_collection

router = APIRouter(prefix="/collections", tags=["collections-api"])

_DASHBOARD_ROLES = (UserRole.MERCHANT_ADMIN, UserRole.MERCHANT_STAFF)


def _is_sandbox_key(caller: AuthenticatedCaller) -> bool:
    return caller.actor_type == "api_key" and caller.environment == "sandbox"


def _reject_simulate_status_outside_sandbox(caller: AuthenticatedCaller, simulate_status: str | None) -> None:
    if simulate_status is not None and not _is_sandbox_key(caller):
        raise ValidationAPIError("simulate_status is only accepted from a sandbox API key")


def _resolve_merchant_id(caller: AuthenticatedCaller, requested: uuid.UUID | None) -> uuid.UUID:
    """The merchant this request is for.

    An API key already belongs to exactly one merchant, so `merchant_id`
    in the body is redundant for the server-to-server callers these
    endpoints exist for — and requiring it meant an integrator had to go
    find their own UUID first, which the portal does not display. When
    omitted it comes from the key.

    Sending it is still supported and still checked: authorize_merchant_action
    below rejects a value that is not the key's own merchant, so this
    cannot be used to act for someone else. A dashboard-session caller
    must still send it, because a user can belong to several merchants and
    there is nothing to infer from.
    """
    if requested is not None:
        return requested
    if caller.merchant_id is not None:
        return caller.merchant_id
    raise ValidationAPIError(
        "merchant_id is required when authenticating with a dashboard session. "
        "API keys do not need it — the key identifies the merchant."
    )


def _push_message(collection: dict, *, pending_message: str) -> str:
    """A real (non-sandbox) push always acks "processing" here — never
    synchronously "successful"/"reversed"/"pending_review" — so those
    three branches only ever apply to a sandbox collection's simulated
    final status."""
    status_value = collection["status"]
    if status_value == "failed":
        # The normalized sentence first — `failure_reason` is free text and
        # sometimes carries the provider's own wording.
        return (
            collection.get("failure_reason_message")
            or collection.get("failure_reason")
            or "This payment attempt failed."
        )
    if status_value == "successful":
        return "Payment completed (sandbox simulation)."
    if status_value == "reversed":
        return "Payment reversed (sandbox simulation)."
    if status_value == "pending_review":
        return "Payment pending clearance (sandbox simulation)."
    return pending_message


def _collection_create_ip_limit() -> int:
    return get_settings().collection_create_max_per_minute_per_ip


def _enforce_caller_create_limit(caller: AuthenticatedCaller, merchant_id: uuid.UUID) -> None:
    """The second half of the creation limit — see the
    collection_create_max_per_minute_* settings for why one dimension is
    not enough.

    The `rate_limit` dependency on each endpoint can only key on the
    source address, because it runs before the caller is resolved. That
    is the wrong dimension for a billing platform: it calls for many
    merchants from one host, so without this they share a single bucket
    and whichever merchant runs its billing cycle first locks the others
    out. Keying on the caller as well gives each merchant its own
    allowance inside the host's.

    Keyed on the actor rather than the merchant so that a merchant who
    splits traffic across several API keys (staging vs production
    workers, one key per region) gets an allowance per key. The IP limit
    is what stops that being a way to multiply the total.
    """
    enforce_rate_limit(
        scope="collection_create_caller",
        key=f"{caller.actor_type}:{caller.actor_id}",
        limit=get_settings().collection_create_max_per_minute_per_key,
        window_seconds=60,
    )
    # A merchant held below the general allowance (see
    # Settings.collection_create_merchant_limits_raw). Its own bucket,
    # shared by every key and dashboard user of that merchant, so a
    # second key is not a way round it.
    merchant_limit = get_settings().collection_create_merchant_limits.get(str(merchant_id))
    if merchant_limit is not None:
        enforce_rate_limit(
            scope="collection_create_merchant",
            key=str(merchant_id),
            limit=merchant_limit,
            window_seconds=60,
        )


def _wallet_push_idempotency_payload(payload: CollectionWalletPushCreateRequest) -> dict:
    """The request as hashed for Idempotency-Key matching.

    The opt-in is part of the request - the same key sent once with it and
    once without gets the existing conflict. But an empty opt-in is left
    out, so every request that does not use it hashes exactly as it did
    before this field existed, and a key reused across the deploy still
    replays instead of conflicting."""
    dumped = payload.model_dump(mode="json")
    if not dumped.get("accepts_next_actions"):
        dumped.pop("accepts_next_actions", None)
    return dumped


def _failure_body(collection: dict) -> dict:
    """The failure fields for a create response: only when the attempt has
    already failed in this response. A push that is still processing has
    no outcome yet, and saying anything here would be a guess."""
    if collection.get("status") != "failed":
        return {}
    return failure_fields_for_row(collection)


def _status_response(row: dict, client=None) -> CollectionStatusResponse:
    # Read from our own stored order, never from Selcom: a status poll
    # must not cost a provider call. None for every non-manual collection.
    next_action = next_action_for_collection(client, row) if client is not None else None
    return CollectionStatusResponse(
        **failure_fields_for_row(row),
        next_action=next_action,
        collection_id=uuid.UUID(row["id"]),
        reference=row.get("merchant_reference"),
        recovery_reference=row.get("recovery_reference"),
        status=to_external_status(row["status"]),
        amount=row["amount"],
        currency=row["currency"],
        method=to_external_method(row.get("method")),
        provider_payment_status=row.get("provider_payment_status"),
        failure_reason=row.get("failure_reason"),
        failed_at=row.get("failed_at"),
        cancelled_at=row.get("cancelled_at"),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


@router.post("", response_model=APIResponse[CollectionCreateResponse], status_code=status.HTTP_202_ACCEPTED)
async def create_collection(
    payload: CollectionCreateRequest,
    caller: Annotated[AuthenticatedCaller, Depends(get_authenticated_caller)],
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    _rate_limit: Annotated[
        None,
        Depends(rate_limit(scope="collection_create", limit=_collection_create_ip_limit, window_seconds=60)),
    ],
):
    """The recommended flow for ecommerce/mobile apps: creates an
    Infinity Payment Page (internally the same payment_links resource
    Payment Links and Merchant Portal's "Request Collection" already
    use) and returns its URL. Redirect your customer to `payment_url` —
    they choose Mobile Money Push / Selcom Pesa / Scan QR themselves;
    you never pick a channel here."""
    require_collections_enabled()
    merchant_id = _resolve_merchant_id(caller, payload.merchant_id)
    authorize_merchant_action(caller, merchant_id, *_DASHBOARD_ROLES)
    require_api_key_scope(caller, "collections:write")
    _enforce_caller_create_limit(caller, merchant_id)
    client = get_supabase_admin()

    async def _handler() -> tuple[int, dict]:
        row = insert_row(
            client,
            "payment_links",
            {
                "merchant_id": str(merchant_id),
                "amount": str(payload.amount),
                "currency": payload.currency,
                "customer_name": payload.customer_name,
                "customer_phone": payload.customer_phone,
                "customer_email": payload.customer_email,
                "description": payload.description,
                "merchant_reference": payload.reference,
                "allowed_payment_methods": [],
                "success_redirect_url": payload.redirect_url,
                "failure_redirect_url": payload.cancel_url,
                "public_slug": generate_public_slug(),
                "status": "ACTIVE",
                "created_via": "api",
                "api_key_id": str(caller.actor_id) if caller.actor_type == "api_key" else None,
            },
        )
        write_audit_log(
            client,
            actor_id=caller.actor_id,
            actor_type=caller.actor_type,
            merchant_id=merchant_id,
            action="collection.created",
            resource_type="payment_link",
            resource_id=uuid.UUID(row["id"]),
        )
        body = {
            "collection_id": row["id"],
            "reference": row.get("merchant_reference"),
            "status": "created",
            "payment_url": build_public_url(row["public_slug"]),
        }
        return status.HTTP_202_ACCEPTED, body

    _status_code, body = await run_idempotent(
        client,
        merchant_id=merchant_id,
        endpoint="POST /v1/collections",
        idempotency_key=idempotency_key,
        request_payload=payload.model_dump(mode="json"),
        handler=_handler,
    )
    return APIResponse(data=CollectionCreateResponse(**body))


@router.post(
    "/wallet-push", response_model=APIResponse[CollectionPushCreateResponse], status_code=status.HTTP_202_ACCEPTED
)
async def create_wallet_push_collection(
    payload: CollectionWalletPushCreateRequest,
    caller: Annotated[AuthenticatedCaller, Depends(get_authenticated_caller)],
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    _rate_limit: Annotated[
        None,
        Depends(rate_limit(scope="collection_create", limit=_collection_create_ip_limit, window_seconds=60)),
    ],
):
    """Sends a real Mobile Money Push prompt immediately — best for a
    checkout where you already have the customer's phone number. A
    `202`/`"processing"` response means the prompt was sent, **not**
    that payment succeeded — never mark an order paid from this
    response; poll GET /v1/collections/{collection_id} or wait for the
    `collection.success` webhook.

    Opt-in: `accepts_next_actions: ["manual_ussd"]`. For a Mixx by Yas
    number paying from TZS 200 to below TZS 1,000, where the route is
    enabled for this merchant, no push is sent: the response is
    `processing` with a `next_action` carrying Selcom's payment token and
    the USSD shortcode (app/services/manual_ussd.py). Without the opt-in,
    or for any other payment, behaviour is exactly as before."""
    require_collections_enabled()
    merchant_id = _resolve_merchant_id(caller, payload.merchant_id)
    authorize_merchant_action(caller, merchant_id, *_DASHBOARD_ROLES)
    require_api_key_scope(caller, "collections:write")
    _enforce_caller_create_limit(caller, merchant_id)
    _reject_simulate_status_outside_sandbox(caller, payload.simulate_status)
    client = get_supabase_admin()

    async def _handler() -> tuple[int, dict]:
        # Branches before the push path, so the push path's own minimum
        # check is untouched. Live keys only: the sandbox simulates
        # outcomes and has no Selcom order to take a real token from.
        if not _is_sandbox_key(caller) and manual_ussd_eligible(
            merchant_id=merchant_id,
            amount=payload.amount,
            currency=payload.currency,
            customer_phone=payload.phone,
            accepts_next_actions=payload.accepts_next_actions,
        ):
            collection = await execute_manual_ussd_collection(
                client,
                merchant_id=merchant_id,
                amount=payload.amount,
                currency=payload.currency,
                customer_phone=payload.phone,
                customer_name=payload.customer_name,
                merchant_reference=payload.reference,
                source="API_WALLET_PUSH",
                api_key_id=caller.actor_id if caller.actor_type == "api_key" else None,
            )
            body = {
                "collection_id": collection["id"],
                "reference": collection.get("merchant_reference"),
                "recovery_reference": collection.get("recovery_reference"),
                "status": to_external_status(collection["status"]),
                "message": (
                    MANUAL_USSD_MESSAGE
                    if collection.get("next_action")
                    else _push_message(collection, pending_message=MANUAL_USSD_MESSAGE)
                ),
                "amount": str(collection["amount"]),
                "currency": collection["currency"],
                "next_action": collection.get("next_action"),
                **_failure_body(collection),
            }
            return status.HTTP_202_ACCEPTED, body

        if _is_sandbox_key(caller):
            collection = execute_sandbox_collection(
                client,
                merchant_id=merchant_id,
                external_method="wallet_push",
                amount=payload.amount,
                currency=payload.currency,
                customer_phone=payload.phone,
                customer_name=payload.customer_name,
                merchant_reference=payload.reference,
                description=payload.description,
                source="API_WALLET_PUSH",
                api_key_id=caller.actor_id,
                simulate_status=payload.simulate_status,
            )
        else:
            collection = await execute_wallet_push_collection(
                client,
                merchant_id=merchant_id,
                amount=payload.amount,
                currency=payload.currency,
                customer_phone=payload.phone,
                customer_name=payload.customer_name,
                merchant_reference=payload.reference,
                description=payload.description,
                source="API_WALLET_PUSH",
                api_key_id=caller.actor_id if caller.actor_type == "api_key" else None,
            )
        message = _push_message(collection, pending_message="Payment prompt sent. Please approve on your phone.")
        body = {
            "collection_id": collection["id"],
            "reference": collection.get("merchant_reference"),
            "recovery_reference": collection.get("recovery_reference"),
            "status": to_external_status(collection["status"]),
            "message": message,
            **_failure_body(collection),
        }
        return status.HTTP_202_ACCEPTED, body

    _status_code, body = await run_idempotent(
        client,
        merchant_id=merchant_id,
        endpoint="POST /v1/collections/wallet-push",
        idempotency_key=idempotency_key,
        request_payload=_wallet_push_idempotency_payload(payload),
        handler=_handler,
    )
    return APIResponse(data=CollectionPushCreateResponse(**body))


@router.post(
    "/selcom-pesa", response_model=APIResponse[CollectionPushCreateResponse], status_code=status.HTTP_202_ACCEPTED
)
async def create_selcom_pesa_collection(
    payload: CollectionPushCreateRequest,
    caller: Annotated[AuthenticatedCaller, Depends(get_authenticated_caller)],
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    _rate_limit: Annotated[
        None,
        Depends(rate_limit(scope="collection_create", limit=_collection_create_ip_limit, window_seconds=60)),
    ],
):
    """Sends a real Selcom Pesa prompt immediately. Same rule as
    wallet-push: `"processing"` means the prompt was sent, not that
    payment succeeded."""
    require_collections_enabled()
    merchant_id = _resolve_merchant_id(caller, payload.merchant_id)
    authorize_merchant_action(caller, merchant_id, *_DASHBOARD_ROLES)
    require_api_key_scope(caller, "collections:write")
    _enforce_caller_create_limit(caller, merchant_id)
    _reject_simulate_status_outside_sandbox(caller, payload.simulate_status)
    client = get_supabase_admin()

    async def _handler() -> tuple[int, dict]:
        if _is_sandbox_key(caller):
            collection = execute_sandbox_collection(
                client,
                merchant_id=merchant_id,
                external_method="selcom_pesa",
                amount=payload.amount,
                currency=payload.currency,
                customer_phone=payload.phone,
                customer_name=payload.customer_name,
                merchant_reference=payload.reference,
                description=payload.description,
                source="API_SELCOM_PESA",
                api_key_id=caller.actor_id,
                simulate_status=payload.simulate_status,
            )
        else:
            collection = await execute_selcompesa_push_collection(
                client,
                merchant_id=merchant_id,
                amount=payload.amount,
                currency=payload.currency,
                customer_phone=payload.phone,
                customer_name=payload.customer_name,
                merchant_reference=payload.reference,
                description=payload.description,
                source="API_SELCOM_PESA",
                api_key_id=caller.actor_id if caller.actor_type == "api_key" else None,
            )
        message = _push_message(
            collection, pending_message="Selcom Pesa prompt sent. Please approve in your Selcom Pesa app."
        )
        body = {
            "collection_id": collection["id"],
            "reference": collection.get("merchant_reference"),
            "recovery_reference": collection.get("recovery_reference"),
            "status": to_external_status(collection["status"]),
            "message": message,
            **_failure_body(collection),
        }
        return status.HTTP_202_ACCEPTED, body

    _status_code, body = await run_idempotent(
        client,
        merchant_id=merchant_id,
        endpoint="POST /v1/collections/selcom-pesa",
        idempotency_key=idempotency_key,
        request_payload=payload.model_dump(mode="json"),
        handler=_handler,
    )
    return APIResponse(data=CollectionPushCreateResponse(**body))


@router.post("/qr", response_model=APIResponse[CollectionQrCreateResponse], status_code=status.HTTP_202_ACCEPTED)
async def create_qr_collection(
    payload: CollectionQrCreateRequest,
    caller: Annotated[AuthenticatedCaller, Depends(get_authenticated_caller)],
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key")],
    _rate_limit: Annotated[
        None,
        Depends(rate_limit(scope="collection_create", limit=_collection_create_ip_limit, window_seconds=60)),
    ],
):
    """POS/counter/delivery scan-to-pay. `qr_payload`/`payment_token` are
    exactly what Selcom's own create-order-minimal response returned —
    this endpoint never generates a QR itself. Order creation succeeding
    means a QR/token now exists, **not** that anyone has paid — never
    mark an order paid from this response."""
    require_collections_enabled()
    merchant_id = _resolve_merchant_id(caller, payload.merchant_id)
    authorize_merchant_action(caller, merchant_id, *_DASHBOARD_ROLES)
    require_api_key_scope(caller, "collections:write")
    _enforce_caller_create_limit(caller, merchant_id)
    _reject_simulate_status_outside_sandbox(caller, payload.simulate_status)
    client = get_supabase_admin()

    async def _handler() -> tuple[int, dict]:
        if _is_sandbox_key(caller):
            collection = execute_sandbox_collection(
                client,
                merchant_id=merchant_id,
                external_method="qr",
                amount=payload.amount,
                currency=payload.currency,
                customer_phone=payload.customer_phone,
                customer_name=payload.customer_name,
                merchant_reference=payload.reference,
                description=payload.description,
                source="API_TANQR",
                api_key_id=caller.actor_id,
                simulate_status=payload.simulate_status,
            )
        else:
            collection = await execute_qr_collection(
                client,
                merchant_id=merchant_id,
                amount=payload.amount,
                currency=payload.currency,
                customer_phone=payload.customer_phone,
                customer_name=payload.customer_name,
                merchant_reference=payload.reference,
                description=payload.description,
                source="API_TANQR",
                api_key_id=caller.actor_id if caller.actor_type == "api_key" else None,
            )
        body = {
            "collection_id": collection["id"],
            "reference": collection.get("merchant_reference"),
            "recovery_reference": collection.get("recovery_reference"),
            "status": to_external_status(collection["status"]),
            "payment_token": collection.get("payment_token"),
            "qr_payload": collection.get("qr"),
            "expires_at": None,
        }
        return status.HTTP_202_ACCEPTED, body

    _status_code, body = await run_idempotent(
        client,
        merchant_id=merchant_id,
        endpoint="POST /v1/collections/qr",
        idempotency_key=idempotency_key,
        request_payload=payload.model_dump(mode="json"),
        handler=_handler,
    )
    return APIResponse(data=CollectionQrCreateResponse(**body))


# --- payment recovery lookup -------------------------------------------------


class InvalidRecoveryReferenceError(APIError):
    status_code = status.HTTP_400_BAD_REQUEST
    code = "invalid_recovery_reference"


# One answer for "no such reference", "another merchant's reference" and
# "this reference, but in the other environment". Telling them apart
# would let a caller learn which references exist elsewhere.
_RECOVERY_NOT_FOUND = "No payment was found for this reference."


def _recovery_lookup_ip_limit() -> int:
    return get_settings().collection_recovery_lookup_max_per_minute_per_ip


def _pick_recovery_row(rows: list[dict]) -> dict:
    """One checkout order can sit behind several collections - a failed
    push, then a retry on the same payment-link order - and they share
    the attempt's reference. A confirmed payment, if there is one, is the
    answer; otherwise the most recent attempt."""
    successful = [r for r in rows if r.get("status") == "successful"]
    pool = successful or rows
    return max(pool, key=lambda r: str(r.get("created_at") or ""))


@router.get(
    "/recovery/{recovery_reference}",
    response_model=APIResponse[CollectionRecoveryLookupResponse],
)
def lookup_collection_by_recovery_reference(
    recovery_reference: str,
    response: Response,
    caller: Annotated[AuthenticatedCaller, Depends(get_authenticated_caller)],
    _rate_limit: Annotated[
        None,
        Depends(rate_limit(scope="collection_recovery_lookup", limit=_recovery_lookup_ip_limit, window_seconds=60)),
    ],
):
    """Payment evidence for a payment recovery reference.

    For a billing system's BACKEND, using that merchant's own API key
    with `collections:read`. Never call it from a captive portal or any
    browser: the key would be exposed.

    Scope of the answer: only this key's merchant, only this key's
    environment. Anything else - unknown, another merchant's, the other
    environment's - is the same 404.

    Read-only by construction. It never calls a provider, never refreshes
    a status, never touches a ledger, and never marks a reference as
    used: looking a payment up twice gives the same answer twice.
    `payment_confirmed: true` says the money arrived. Whether that entitles
    anyone to service is the billing system's decision, made against the
    purchase it already holds.
    """
    response.headers["Cache-Control"] = "no-store"

    # An API key only. A key belongs to exactly one merchant, so the
    # merchant is never taken from the request.
    if caller.actor_type != "api_key" or caller.merchant_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This lookup requires a merchant API key with collections:read.",
        )
    # The merchant is the key's own; this is the same ownership check
    # every other flat route makes once its merchant is known.
    authorize_merchant_action(caller, caller.merchant_id, *_DASHBOARD_ROLES)
    require_api_key_scope(caller, "collections:read")
    enforce_rate_limit(
        scope="collection_recovery_lookup_caller",
        key=f"{caller.actor_type}:{caller.actor_id}",
        limit=get_settings().collection_recovery_lookup_max_per_minute_per_key,
        window_seconds=60,
    )

    normalized = normalize_recovery_reference(recovery_reference)
    if normalized is None:
        raise InvalidRecoveryReferenceError(
            "A payment reference is exactly 10 letters and numbers, for example as shown on the payment receipt."
        )

    client = get_supabase_admin()
    rows = (
        client.table("collections")
        .select(
            "id,merchant_reference,recovery_reference,status,amount,currency,"
            "completed_at,payment_link_id,invoice_id,created_at,environment"
        )
        .eq("merchant_id", str(caller.merchant_id))
        .eq("environment", caller.environment or "live")
        .eq("recovery_reference", normalized)
        .execute()
        .data
    ) or []
    if not rows:
        raise NotFoundError(_RECOVERY_NOT_FOUND)

    row = _pick_recovery_row(rows)
    confirmed = row["status"] == "successful"
    return APIResponse(
        data=CollectionRecoveryLookupResponse(
            collection_id=uuid.UUID(row["id"]),
            recovery_reference=normalized,
            reference=row.get("merchant_reference"),
            status=to_external_status(row["status"]),
            payment_confirmed=confirmed,
            amount=row["amount"],
            currency=row["currency"],
            paid_at=row.get("completed_at") if confirmed else None,
            payment_link_id=row.get("payment_link_id"),
            invoice_id=row.get("invoice_id"),
            created_at=str(row["created_at"]),
            sandbox=row.get("environment") == "sandbox",
        )
    )


@router.get("/{collection_id}", response_model=APIResponse[CollectionStatusResponse])
def get_collection_status(
    collection_id: uuid.UUID,
    caller: Annotated[AuthenticatedCaller, Depends(get_authenticated_caller)],
    merchant_id: uuid.UUID | None = None,
):
    """`collection_id` may be the id returned by any of the four create
    endpoints above — including a payment_links id from POST
    /v1/collections, resolved to its real linked collection once the
    customer has picked a method (see
    app/services/collections_api.py::find_collection_by_external_id).

    `merchant_id` is optional for an API key and taken from the key, the
    same as the four create endpoints above. It was required here until
    2026-10-16, and the four create endpoints beside it were not - so a
    partner could start a payment and then not be allowed to ask what
    happened to it. Nyati Wifi hit that for 61 consecutive lookups
    across five payments, while following the published integration
    guide, which shows this call with no query string at all.

    Dropping it tightens scoping rather than loosening it: the merchant
    now comes from the credential instead of the URL, and a key that
    names someone else's merchant_id is still refused by
    authorize_merchant_action below.
    """
    merchant_id = _resolve_merchant_id(caller, merchant_id)
    authorize_merchant_action(caller, merchant_id, *_DASHBOARD_ROLES)
    require_api_key_scope(caller, "collections:read")
    client = get_supabase_admin()

    row = find_collection_by_external_id(client, merchant_id=merchant_id, external_id=collection_id)
    if not row:
        raise NotFoundError("Collection not found")
    if caller.actor_type == "api_key" and row.get("environment", "live") != caller.environment:
        # Sandbox and live are isolated data-wise, not just at creation
        # time — a live key can't be used to snoop on sandbox test data
        # or vice versa. Treated as not-found, same as a cross-merchant
        # lookup, rather than 403 (never confirm the id exists at all).
        raise NotFoundError("Collection not found")
    return APIResponse(data=_status_response(row, client))


@router.post("/{collection_id}/refresh-status", response_model=APIResponse[CollectionStatusResponse])
async def refresh_collection_status(
    collection_id: uuid.UUID,
    caller: Annotated[AuthenticatedCaller, Depends(get_authenticated_caller)],
    merchant_id: uuid.UUID | None = None,
):
    """Queries Selcom directly and applies the same reversal-safe
    completion logic the webhook uses
    (app/services/checkout_reconciliation.py) — safe to call repeatedly,
    never double-credits or double-reverses. A no-op (returns the
    current state unchanged) if `collection_id` names a payment page
    with no method chosen yet — there's nothing to refresh.

    `merchant_id` optional and taken from the key, same as the lookup
    above. Fixing only the lookup would leave a partner able to read a
    status but not ask us to go and re-check it with the provider -
    which is the one thing that helps when a callback was missed."""
    merchant_id = _resolve_merchant_id(caller, merchant_id)
    authorize_merchant_action(caller, merchant_id, *_DASHBOARD_ROLES)
    require_api_key_scope(caller, "collections:write")
    client = get_supabase_admin()

    row = find_collection_by_external_id(client, merchant_id=merchant_id, external_id=collection_id)
    if not row:
        raise NotFoundError("Collection not found")

    if not row.get("checkout_order_id"):
        return APIResponse(data=_status_response(row, client))

    try:
        resolved = await refresh_checkout_collection_status(client, collection_id=uuid.UUID(row["id"]))
    except ConflictError:
        return APIResponse(data=_status_response(row, client))

    write_audit_log(
        client,
        actor_id=caller.actor_id,
        actor_type=caller.actor_type,
        merchant_id=merchant_id,
        action="collection.status_refreshed",
        resource_type="collection",
        resource_id=uuid.UUID(row["id"]),
        metadata={"status": resolved["status"]},
    )
    return APIResponse(data=_status_response(resolved, client))
