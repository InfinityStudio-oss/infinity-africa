"""Mixx by Yas manual-USSD fallback for payments below the push minimum.

Mixx by Yas refuses a mobile money push below TZS 1,000
(app/core/payment_minimums.py). For an opted-in caller, an eligible payment
between the baseline minimum and TZS 1,000 takes this path instead:

1. A Selcom Checkout order is created (or an open one for the same payment
   link reused) through create_checkout_order_minimal - the same durable
   `preparing` -> Selcom -> outcome lifecycle every checkout order uses.
2. The order's own `payment_token`, exactly as Selcom returned it, is
   handed back as `next_action`, with the shortcode to dial.
3. **No push is ever sent.** Nothing in this module calls
   process_wallet_payment, selcompesa_payment or any other provider push.
4. The collection stays `processing` and is resolved only by the existing
   verified paths: the Selcom Checkout callback (which re-queries Selcom
   over our own authenticated connection and cross-checks the amount) or
   the reconciliation sweep. Neither needs a push transid: both find the
   collection through the order_id (checkout_reconciliation.
   find_collection_by_order_id).

Like dynamic_qr.py, which this mirrors, it never credits a merchant, posts a
ledger entry, marks a payment link paid or emits a webhook. It writes the
`processing` transaction resolve_collection() will later settle against,
and nothing else.

## Classification

collections.method is DYNAMIC_QR. That value already means "a
create-order-minimal order, paid by the customer from their own phone
against the order's QR or payment_token, with no push", which is exactly
this. STK_PUSH would claim a prompt was sent. The route is recorded
separately in collections.metadata.payment_route = "manual_ussd" and
checkout_orders.payment_route, which is what tells the two apart.

## What is not known

The shortcode is configuration supplied by the platform owner. That a
Mixx by Yas customer can pay *this* token at *that* shortcode for *every*
amount, and that Selcom then sends its usual callback, has to be validated
with Selcom before the flag is turned on for anyone. Successful small
payments seen elsewhere are evidence, not proof for every token or amount.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Iterable
from decimal import Decimal

from supabase import Client

from app.config import get_settings
from app.core.errors import ConflictError
from app.core.payment_minimums import (
    DEFAULT_MINIMUM,
    MIXX_BY_YAS_MINIMUM,
    detect_network,
)
from app.core.references import generate_reference
from app.core.time import utc_now_iso
from app.schemas.enums import DestinationCode
from app.services.checkout_orders import create_checkout_order_minimal
from app.services.collection_source import (
    resolve_invoice_id_for_payment_link,
    resolve_payment_link_collection_source,
)
from app.services.collections import create_processing_transaction
from app.services.crud import execute_maybe_single, get_by_id, insert_row, update_row
from app.services.failure_reasons import failure_columns
from app.services.provider_references import (
    insert_collection_tolerating_repeated_reference,
)

logger = logging.getLogger("infinity.manual_ussd")

MANUAL_USSD = "manual_ussd"
REASON = "MIXX_BELOW_PUSH_MINIMUM"
NETWORK = DestinationCode.MIXXBYYAS.value

# See "Classification" in the module docstring.
_METHOD_LABEL = "DYNAMIC_QR"

_PLACEHOLDER_BUYER_EMAIL_DOMAIN = "customers.infinitypay.me"

# What a usable token looks like. Selcom's documented sample is "80008000".
# Checked, never repaired: a value that does not match is treated as no
# token at all, rather than trimmed, padded or reformatted into one.
_TOKEN_PATTERN = re.compile(r"[0-9A-Za-z]{4,64}")

MESSAGE = (
    "Complete payment using the displayed token. "
    "No prompt was sent to the customer's phone."
)
PUBLIC_PENDING_MESSAGE = "Waiting for your Mixx by Yas payment. This page will update once it is confirmed."


def instructions_en(shortcode: str) -> list[str]:
    return [
        f"Dial {shortcode} from your Mixx by Yas phone.",
        "Follow the prompts and enter the displayed payment token.",
        "Check the payment details and confirm using your PIN on your phone.",
    ]


def instructions_sw(shortcode: str) -> list[str]:
    return [
        f"Piga {shortcode} kwenye simu yako yenye Mixx by Yas.",
        "Fuata maelekezo na ingiza token iliyoonyeshwa.",
        "Hakikisha taarifa za malipo, kisha thibitisha kwa PIN yako kwenye simu.",
    ]


# --- eligibility ------------------------------------------------------------


def caller_accepts_manual_ussd(accepts_next_actions: Iterable[str] | None) -> bool:
    return MANUAL_USSD in (accepts_next_actions or ())


def amount_in_fallback_band(amount: Decimal, currency: str | None) -> bool:
    """TZS, at or above the baseline checkout minimum, strictly below the
    Mixx by Yas push minimum. Below the baseline stays rejected: that floor
    is Selcom's own per-order minimum, not a push rule."""
    if (currency or "").upper() != "TZS":
        return False
    return DEFAULT_MINIMUM <= amount < MIXX_BY_YAS_MINIMUM


def route_enabled_for(merchant_id: object) -> bool:
    settings = get_settings()
    return bool(settings.mixx_manual_ussd_shortcode.strip()) and settings.mixx_manual_ussd_allowed_for(merchant_id)


def manual_ussd_eligible(
    *,
    merchant_id: object,
    amount: Decimal,
    currency: str | None,
    customer_phone: str | None,
    accepts_next_actions: Iterable[str] | None,
) -> bool:
    """Every condition, all at once. False means "use the existing path",
    which for a Mixx number in this band is the existing 400.

    The network comes from the number's prefix - the same table, and the
    same policy, the push minimum itself uses. That is not proof of the
    network for a ported number; a customer on another network who is
    shown these instructions can choose another method.
    """
    if not caller_accepts_manual_ussd(accepts_next_actions):
        return False
    if not route_enabled_for(merchant_id):
        return False
    if not amount_in_fallback_band(Decimal(str(amount)), currency):
        return False
    return detect_network(customer_phone) == DestinationCode.MIXXBYYAS


def available_for_payment_link(payment_link: dict) -> bool:
    """Whether the public payment page may offer this route at all, before
    the customer has typed a number. Lets the page render the alternative
    on first paint instead of flashing the old blocking error."""
    return route_enabled_for(payment_link.get("merchant_id")) and amount_in_fallback_band(
        Decimal(str(payment_link.get("amount") or "0")), payment_link.get("currency")
    )


# --- the token and the action ----------------------------------------------


def usable_payment_token(value: object) -> str | None:
    """Selcom's payment_token if it is a usable string, else None.

    Only a str is accepted. A number has already lost any leading zeros
    by the time it reaches us, so "800" could have been "0800": it is
    refused rather than shown."""
    if not isinstance(value, str) or not _TOKEN_PATTERN.fullmatch(value):
        return None
    return value


def build_next_action(*, payment_token: str) -> dict:
    shortcode = get_settings().mixx_manual_ussd_shortcode.strip()
    return {
        "type": MANUAL_USSD,
        "reason": REASON,
        "network": NETWORK,
        "shortcode": shortcode,
        "payment_token": payment_token,
        # create-order-minimal is called without `expiry` and Selcom's
        # reply carries none, so no expiry is known. Never invented.
        "expires_at": None,
        "instructions_sw": instructions_sw(shortcode),
        "instructions_en": instructions_en(shortcode),
    }


def is_manual_ussd_collection(collection: dict) -> bool:
    return (collection.get("metadata") or {}).get("payment_route") == MANUAL_USSD


def next_action_for_collection(client: Client, collection: dict) -> dict | None:
    """The action while the collection can still be paid, else None.

    Read from our own stored order - never from Selcom - so a status poll
    costs no provider call. Once the collection is terminal (successful,
    failed, expired, reversed) or its order is no longer open, the token is
    not presented as payable any more."""
    if collection.get("status") != "processing" or not is_manual_ussd_collection(collection):
        return None
    order_id = collection.get("checkout_order_id")
    if not order_id:
        return None
    order = get_by_id(client, "checkout_orders", uuid.UUID(str(order_id)))
    if not order or order.get("status") != "created":
        return None
    token = usable_payment_token(order.get("payment_token"))
    return build_next_action(payment_token=token) if token else None


# --- creating the attempt ---------------------------------------------------


def _metadata() -> dict:
    return {"payment_route": MANUAL_USSD, "reason": REASON, "network": NETWORK}


def _record_attempt(
    client: Client,
    *,
    order: dict,
    base_row: dict,
    merchant_id: uuid.UUID,
    amount: Decimal,
    currency: str,
) -> dict:
    """Turns an order into a tracked collection.

    Without a usable token there is nothing the customer can do, so the
    attempt is recorded as failed and no action is returned - never a
    `processing` collection waiting for a payment nobody can make. A
    manual order we created that came back without one is closed too, so
    it stops holding this payment link's one open slot."""
    token = usable_payment_token(order.get("payment_token")) if order.get("status") == "created" else None

    if token is None:
        if order.get("status") == "created" and order.get("payment_route") == MANUAL_USSD:
            update_row(
                client,
                "checkout_orders",
                uuid.UUID(order["id"]),
                {"status": "failed", "provider_message": "No usable payment_token in Selcom's reply"},
            )
        logger.warning(
            "manual_ussd_no_usable_token order_id=%s order_status=%s",
            order.get("order_id"),
            order.get("status"),
        )
        failed = insert_row(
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
        return {**failed, "next_action": None}

    collection = insert_collection_tolerating_repeated_reference(
        client,
        {
            **base_row,
            "status": "processing",
            "provider_reference": order.get("provider_reference"),
            "provider_result": order.get("provider_result"),
            "provider_resultcode": order.get("provider_result_code"),
            "provider_message": order.get("provider_message"),
            "raw_response": order.get("raw_response") or {},
        },
        # A reused order's Selcom reference already sits on the earlier
        # attempt's row. This attempt then carries an identifier of ours.
        fallback_reference=generate_reference("MUS"),
        context="manual_ussd",
    )

    # resolve_collection() needs exactly one linked transaction to post
    # ledger entries against once the payment is verified. `processing`:
    # nothing is credited here.
    create_processing_transaction(
        client,
        merchant_id=merchant_id,
        method=_METHOD_LABEL,
        collection_id=collection["id"],
        provider_reference=collection.get("provider_reference") or order["order_id"],
        amount=amount,
        currency=currency,
    )

    return {**collection, "next_action": build_next_action(payment_token=token)}


async def execute_manual_ussd_collection(
    client: Client,
    *,
    merchant_id: uuid.UUID,
    amount: Decimal,
    currency: str,
    customer_phone: str,
    customer_name: str | None = None,
    merchant_reference: str | None = None,
    source: str = "API_WALLET_PUSH",
    api_key_id: uuid.UUID | None = None,
) -> dict:
    """The external API's path (POST /v1/collections/wallet-push with the
    opt-in). One request, one order: retries of the same request are
    replayed by the router's Idempotency-Key, exactly as for a push.

    If Selcom does not answer, create_checkout_order_minimal records the
    order as failed under its own order_id and re-raises; no collection is
    written, nothing is retried, and the caller gets the error."""
    order = await create_checkout_order_minimal(
        client,
        merchant_id=merchant_id,
        buyer_email=f"collection-{uuid.uuid4()}@{_PLACEHOLDER_BUYER_EMAIL_DOMAIN}",
        buyer_name=customer_name or "InfinityPay Customer",
        buyer_phone=customer_phone,
        amount=amount,
        currency=currency,
        no_of_items=1,
        merchant_reference=merchant_reference,
        payment_route=MANUAL_USSD,
    )

    base_row = {
        "merchant_id": str(merchant_id),
        "merchant_reference": merchant_reference,
        "checkout_order_id": order["id"],
        "recovery_reference": order.get("recovery_reference"),
        "method": _METHOD_LABEL,
        "amount": str(amount),
        "currency": currency,
        "customer_phone": customer_phone,
        "provider": "selcom",
        "initiated_at": utc_now_iso(),
        "source": source,
        "api_key_id": str(api_key_id) if api_key_id else None,
        "metadata": _metadata(),
    }
    return _record_attempt(
        client, order=order, base_row=base_row, merchant_id=merchant_id, amount=amount, currency=currency
    )


class PaymentAttemptOpenError(ConflictError):
    code = "payment_already_in_progress"

    def __init__(self) -> None:
        super().__init__(
            "Another payment attempt for this link is still open. "
            "Complete it, or wait a few minutes and try again."
        )


def _reusable_order(client: Client, payment_link: dict) -> dict | None:
    """This payment link's open order, if it can be paid by token.

    Reusing it, rather than creating a second order, is the safe policy
    after a page refresh or an expired attempt: the customer may already
    have the earlier token, and Selcom may still accept it. One open order
    means one payable token, so the same purchase cannot be paid twice
    through two of them. Only an order for the same link, merchant, amount
    and currency, still `created`, with a usable token, qualifies."""
    order = execute_maybe_single(
        client.table("checkout_orders")
        .select("*")
        .eq("payment_link_id", payment_link["id"])
        .eq("status", "created")
        .order("created_at", desc=True)
        .range(0, 0)
        .maybe_single()
    )
    if not order:
        return None
    if str(order.get("merchant_id")) != str(payment_link["merchant_id"]):
        return None
    if Decimal(str(order.get("amount"))) != Decimal(str(payment_link["amount"])):
        return None
    if (order.get("currency") or "").upper() != (payment_link.get("currency") or "").upper():
        return None
    if usable_payment_token(order.get("payment_token")) is None:
        return None
    return order


async def execute_manual_ussd_for_payment_link(client: Client, *, payment_link: dict, buyer_phone: str) -> dict:
    """The public payment page's path. Idempotent beyond the request's
    Idempotency-Key, like the other payment-link flows:

    - an open manual-USSD attempt for this link is returned as it is, same
      collection and same token, however many times the page is reloaded;
    - an open attempt by another method is not run alongside: two open
      attempts on one link is how one purchase gets paid twice;
    - two requests racing to create the first order meet the database's
      one-open-order index; the loser stops before Selcom is called.
    """
    payment_link_id = payment_link["id"]

    existing = execute_maybe_single(
        client.table("collections")
        .select("*")
        .eq("payment_link_id", payment_link_id)
        .in_("status", ["processing", "successful"])
        .order("created_at", desc=True)
        .range(0, 0)
        .maybe_single()
    )
    if existing:
        if existing["status"] == "processing" and not is_manual_ussd_collection(existing):
            raise PaymentAttemptOpenError()
        return {**existing, "next_action": next_action_for_collection(client, existing)}

    merchant_id = uuid.UUID(payment_link["merchant_id"])
    amount = Decimal(str(payment_link["amount"]))
    currency = payment_link["currency"]

    order = _reusable_order(client, payment_link)
    if order is None:
        order = await create_checkout_order_minimal(
            client,
            merchant_id=merchant_id,
            buyer_email=payment_link.get("customer_email")
            or f"payment-link-{payment_link_id}@{_PLACEHOLDER_BUYER_EMAIL_DOMAIN}",
            buyer_name=payment_link.get("customer_name") or "InfinityPay Customer",
            buyer_phone=buyer_phone,
            amount=amount,
            currency=currency,
            no_of_items=1,
            payment_link_id=uuid.UUID(payment_link_id),
            merchant_reference=payment_link.get("merchant_reference"),
            payment_route=MANUAL_USSD,
        )

    base_row = {
        "merchant_id": str(merchant_id),
        "payment_link_id": payment_link_id,
        "checkout_order_id": order["id"],
        "recovery_reference": order.get("recovery_reference"),
        "method": _METHOD_LABEL,
        "amount": str(amount),
        "currency": currency,
        "customer_phone": buyer_phone,
        "provider": "selcom",
        "initiated_at": utc_now_iso(),
        "source": resolve_payment_link_collection_source(client, payment_link=payment_link).value,
        "api_key_id": payment_link.get("api_key_id"),
        "invoice_id": resolve_invoice_id_for_payment_link(client, payment_link_id=payment_link_id),
        "merchant_reference": payment_link.get("merchant_reference"),
        "metadata": _metadata(),
    }
    return _record_attempt(
        client, order=order, base_row=base_row, merchant_id=merchant_id, amount=amount, currency=currency
    )
