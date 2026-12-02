import uuid
from typing import Annotated

from fastapi import APIRouter, Depends

from app.auth import (
    authorize_merchant_action,
    get_authenticated_caller,
    require_api_key_scope,
    require_role,
)
from app.core.errors import NotFoundError
from app.core.pagination import PaginationParams, build_page_meta, pagination_params
from app.database.session import get_supabase_admin
from app.schemas.auth import AuthenticatedCaller, AuthenticatedUser
from app.schemas.common import APIResponse
from app.schemas.enums import UserRole
from app.schemas.transactions import TransactionResponse
from app.services.crud import execute_maybe_single, get_for_merchant, list_for_merchant
from app.services.failure_reasons import refine_stored_reason

router = APIRouter(prefix="/merchants/{merchant_id}/transactions", tags=["transactions"])
by_reference_router = APIRouter(prefix="/transactions", tags=["transactions"])

_DASHBOARD_ROLES = (UserRole.MERCHANT_ADMIN, UserRole.MERCHANT_STAFF)


def _transaction_from_collection(collection: dict, *, reference: str) -> dict:
    """A transaction-shaped answer for a payment that never got a
    `transactions` row, built only from what the collection records.

    `id` is the collection's id, and `derived_from_collection` is True so
    nothing has to guess that. Using the collection's id is deliberate:
    it is the one stable identifier this payment has, it is the same
    value the create response and every `collection.*` webhook already
    carry as `collection_id`, and it is repeated in `collection_id` here
    so the two agree. It is NOT a transactions row id and will not
    resolve against /v1/merchants/{id}/transactions/{id}.

    **fee and net are 0, not a quote.** A payment that failed was charged
    nothing and credited nothing, so 0 is the true answer. Optimistically
    created rows - a push that reached `processing` and failed later -
    carry the fee that *would* have applied, because they were written
    before anyone knew. Two failed payments can therefore report
    different fees; 0 is the one that is correct about money, and no fee
    was ever taken in either case.

    `metadata` is empty rather than the collection's own: that column
    carries internal provider bookkeeping as well as a partner's values,
    and this is not the place to start forwarding it.
    """
    return {
        "id": collection["id"],
        "merchant_id": collection["merchant_id"],
        "reference": reference,
        "provider_reference": collection.get("provider_reference"),
        "type": "collection",
        "method": collection["method"],
        "collection_id": collection["id"],
        "disbursement_id": None,
        "gross_amount": collection["amount"],
        "fee_amount": "0",
        "net_amount": "0",
        "currency": collection["currency"],
        "status": collection["status"],
        # Nothing was posted to the wallet, which is exactly what a null
        # balance means elsewhere in this table - never a derived number.
        "balance_before": None,
        "balance_after": None,
        "direction": None,
        "customer_phone": collection.get("customer_phone"),
        "derived_from_collection": True,
        "metadata": {},
        "created_at": collection["created_at"],
        "updated_at": collection["updated_at"],
    }


def _with_failure_reason(client, row: dict, collection: dict | None) -> dict:
    """Fills in why a failed payment failed, from its collection.

    Costs one extra read, and only for a payment that actually failed -
    `status` is the gate. The success path, which is almost all of the
    196,020 calls this endpoint served in a week, does no additional
    work.

    A withdrawal has no collection and gets nothing added. So does a
    transaction whose collection has been deleted, rather than a
    fabricated reason.
    """
    if row.get("status") != "failed":
        return row
    if collection is None:
        collection_id = row.get("collection_id")
        if not collection_id:
            return row
        collection = execute_maybe_single(
            client.table("collections")
            .select("failure_reason_code, provider_resultcode")
            .eq("id", str(collection_id))
            .maybe_single()
        )
        if not collection:
            return row

    code, message = refine_stored_reason(
        failure_reason_code=collection.get("failure_reason_code"),
        provider_resultcode=collection.get("provider_resultcode"),
    )
    return {**row, "failure_reason_code": code, "failure_reason": message}


@router.get("", response_model=APIResponse[list[TransactionResponse]])
def list_transactions(
    merchant_id: uuid.UUID,
    _actor: Annotated[AuthenticatedUser, Depends(require_role(*_DASHBOARD_ROLES))],
    pagination: Annotated[PaginationParams, Depends(pagination_params)],
):
    """Read-only unified ledger — every write comes from apps/api's own
    services (collections/disbursements), never directly from a client."""
    client = get_supabase_admin()
    rows, total = list_for_merchant(client, "transactions", merchant_id=merchant_id, pagination=pagination)
    data = [TransactionResponse(**row) for row in rows]
    return APIResponse(data=data, meta=build_page_meta(pagination, total))


@router.get("/{transaction_id}", response_model=APIResponse[TransactionResponse])
def get_transaction(
    merchant_id: uuid.UUID,
    transaction_id: uuid.UUID,
    _actor: Annotated[AuthenticatedUser, Depends(require_role(*_DASHBOARD_ROLES))],
):
    client = get_supabase_admin()
    row = get_for_merchant(client, "transactions", merchant_id=merchant_id, row_id=transaction_id)
    if not row:
        raise NotFoundError("Transaction not found")
    return APIResponse(data=TransactionResponse(**row))


@by_reference_router.get("/{reference}", response_model=APIResponse[TransactionResponse])
def get_transaction_by_reference(
    reference: str,
    caller: Annotated[AuthenticatedCaller, Depends(get_authenticated_caller)],
):
    """Flat, API-key-friendly lookup by the human-readable reference
    (TXN-...) — a merchant's own backend calling with an API key has no
    merchant_id to put in a path segment, unlike the dashboard-only
    /v1/merchants/{id}/transactions/{transaction_id} route above (which
    looks up by internal UUID id, not this reference string).

    Always carries `failure_reason_code` and `failure_reason` for a
    failed payment, so "it failed" and "why" are one request rather than
    two."""
    client = get_supabase_admin()
    row = execute_maybe_single(
        client.table("transactions").select("*").eq("reference", reference).maybe_single()
    )
    # Carried from the fallback below when it was the collection that
    # answered, so the failure reason does not have to be fetched twice.
    collection: dict | None = None

    if not row:
        # Fall back to the reference the *caller* gave us when they
        # started the payment (collections.merchant_reference).
        #
        # Both references are shaped "TXN-...": the one we generate for
        # the transactions row, and the one a partner sends as their own
        # order id. Worse, the create response hands theirs back in a
        # field named `reference`, so polling this endpoint with it is
        # the obvious thing to do - and it 404ed every time.
        #
        # Measured on 2026-10-22: 3,793 lookups, 18.9% of ALL API traffic,
        # single references retried 50-90 times. One partner was spending
        # 48.9% of their calls on it. They had not complained; they had
        # simply never seen a payment status work.
        #
        # Resolved via the collection so the answer is the same row the
        # other status endpoints would return, and scoped to the caller's
        # own merchant - a reference is only unique per merchant, so an
        # unscoped lookup here would be a cross-merchant read.
        # merchant_reference is unique per merchant, not globally - two
        # merchants can both call an order "ORDER-1". So the lookup is
        # scoped to the caller's merchant where we know it, and never
        # uses .maybe_single(), which raises outright on more than one
        # row rather than returning anything useful.
        query = client.table("collections").select("*").eq("merchant_reference", reference)
        if caller.merchant_id:
            query = query.eq("merchant_id", str(caller.merchant_id))
        candidates = (query.order("created_at", desc=True).limit(2).execute().data) or []

        if len(candidates) == 1:
            linked = candidates[0]
            found = (
                client.table("transactions")
                .select("*")
                .eq("collection_id", str(linked["id"]))
                .limit(2)
                .execute()
                .data
            ) or []
            if len(found) == 1:
                row = found[0]
            else:
                # The collection exists and there is no transaction row
                # for it, which is not a missing payment - it is a
                # payment that failed before one was created.
                #
                # A wallet push that Selcom declines outright never
                # reaches resolve_collection(), so wallet_push.py
                # deliberately skips create_processing_transaction: there
                # are no ledger entries to post against. Correct
                # internally, and invisible from out here, where it meant
                # a 404 for a payment the partner had just started and
                # whose reason we were holding all along. One merchant's
                # 17 declines were 17 "Transaction not found" replies.
                #
                # So answer from the collection, and mark the answer as
                # derived rather than dress it up as a transaction row.
                collection = linked
                row = _transaction_from_collection(linked, reference=reference)

    if not row:
        raise NotFoundError("Transaction not found")

    authorize_merchant_action(caller, uuid.UUID(row["merchant_id"]), *_DASHBOARD_ROLES)
    require_api_key_scope(caller, "transactions:read")

    return APIResponse(data=TransactionResponse(**_with_failure_reason(client, row, collection)))
