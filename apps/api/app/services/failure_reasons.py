"""Normalized failure reasons for collections.

`collections.failure_reason` has always been free text, and some paths put
the provider's own `message` straight into it — which then reaches the
merchant ledger, the public payment page and the outbound webhook. That is
two problems in one: a partner cannot branch on prose that changes
whenever the provider reweords it, and provider text is not ours to
forward verbatim.

This maps what the provider actually tells us onto a small, stable set of
codes a partner can switch on, plus a sentence safe to show a merchant.

**Only mappings the codebase can evidence are asserted.** Selcom's
confirmed terminal `payment_status` vocabulary is CANCELLED,
USERCANCELLED, REJECTED and REVERSED (see
app/services/checkout_reconciliation.py, where those values already drive
the internal status decision). Everything else resolves to
`provider_declined` or `unknown_provider_error`.

`insufficient_balance` is now claimed, on Selcom resultcode 9009 — see
_BY_RESULTCODE below for the evidence.

Still deliberately NOT claimed: `wrong_pin` and `timeout` are defined in
the vocabulary because a partner should be able to handle them the day
Selcom starts distinguishing them, but nothing currently maps to them —
no confirmed provider code for those cases exists in this codebase, and
inventing a mapping would mean telling a merchant "wrong PIN" for a
payment that actually failed for another reason. When a real response
proves the code, add it here and the rest of the stack picks it up with
no other change.
"""

from typing import Final

# The stable vocabulary a partner may switch on. Adding to this is safe;
# renaming one is a breaking API change.
INSUFFICIENT_BALANCE: Final = "insufficient_balance"
WRONG_PIN: Final = "wrong_pin"
USER_CANCELLED: Final = "user_cancelled"
TIMEOUT: Final = "timeout"
PROVIDER_UNAVAILABLE: Final = "provider_unavailable"
PROVIDER_DECLINED: Final = "provider_declined"
EXPIRED: Final = "expired"
REVERSED: Final = "reversed"
UNKNOWN: Final = "unknown_provider_error"

# Merchant-facing sentence per code. Plain language, no provider naming,
# nothing actionable-sounding that the merchant cannot actually act on.
_MESSAGES: Final[dict[str, str]] = {
    INSUFFICIENT_BALANCE: "The customer does not have enough balance.",
    WRONG_PIN: "Wrong PIN or authorization failed.",
    USER_CANCELLED: "The customer cancelled the payment.",
    TIMEOUT: "The payment authorization timed out.",
    PROVIDER_UNAVAILABLE: "The payment provider was unavailable. Ask the customer to try again.",
    PROVIDER_DECLINED: "The payment was declined.",
    EXPIRED: "The payment request expired before it was approved.",
    REVERSED: "The payment was reversed after it completed.",
    UNKNOWN: "The payment could not be completed.",
}

# Sentences for the CUSTOMER, in English and Swahili, for a billing
# system's captive portal or our own payment page. A separate table from
# _MESSAGES on purpose: those are written about the customer for a
# merchant to read ("The customer does not have enough balance."), and are
# already shown on dashboards and sent in webhooks, so they stay as they are.
#
# Only codes where a customer can act on the answer get one. Every other
# code returns null, and the caller shows its own generic wording; that is
# better than telling a customer something we cannot stand behind.
_CUSTOMER_MESSAGES: Final[dict[str, tuple[str, str]]] = {
    INSUFFICIENT_BALANCE: (
        "You do not have enough balance to complete this payment. "
        "Please top up your mobile-money wallet and try again.",
        "Huna salio la kutosha kukamilisha malipo. Tafadhali ongeza salio, kisha jaribu tena.",
    ),
}

# Confirmed terminal payment_status values — the same set
# checkout_reconciliation.py already treats as terminal failures.
_BY_PAYMENT_STATUS: Final[dict[str, str]] = {
    "USERCANCELLED": USER_CANCELLED,
    "CANCELLED": USER_CANCELLED,
    "REJECTED": PROVIDER_DECLINED,
    "REVERSED": REVERSED,
    "EXPIRED": EXPIRED,
}

# Selcom's own `resultcode`, where it identifies a cause that
# payment_status does not. A wallet push carries payment_status "FAIL",
# which is not in the table above, so without this every one of these
# resolves to the bare "The payment was declined."
#
# **9009 is asserted on evidence, not on Selcom's documentation.** Of
# 13,019 collections carrying resultcode 9009, the number whose
# provider_message is not about balance is **zero** - every one reads
# "The balance of customer is not enough for the payment". It is also the
# single largest failure cause on the platform: 13,005 of the 16,413
# collections stored as `provider_declined` are this, so 79% of every
# "The payment was declined." we have ever shown a merchant actually
# meant the customer had no money. Measured 2026-12-02, which is also
# when a merchant asked why his payments were failing and nothing in the
# API could tell him.
#
# Nothing else is claimed from a resultcode yet. The remainder, all low
# volume, are recorded here so the next person does not have to re-derive
# them, and NOT mapped because one sample is not a vocabulary:
#   9003 "Wrong credential"       - ours, not the customer's. Worth an
#                                   alert rather than a reason code.
#   080  "<operator> not supported for this service" (TTCL, NOK)
#   103  "user having another on going USSD session"
#   400  "account is locked from sending" / "PIN parameter is mandatory"
#   500  "Payment token generation failed"  -> provider_unavailable
_BY_RESULTCODE: Final[dict[str, str]] = {
    "9009": INSUFFICIENT_BALANCE,
}


def normalize_failure_reason(
    *,
    payment_status: str | None = None,
    resultcode: str | None = None,
    internal_reason: str | None = None,
) -> tuple[str, str]:
    """Returns (reason_code, merchant_safe_message).

    `internal_reason` is for failures this platform decided itself — a
    provider call that never got off the ground, for instance — where
    there is no provider status to read.

    Always returns a usable pair. An unrecognised provider response is
    `unknown_provider_error`, never the provider's own text: that text can
    change without notice and is not ours to forward.
    """
    status_key = (payment_status or "").strip().upper()
    result_key = (resultcode or "").strip()
    if status_key in _BY_PAYMENT_STATUS:
        code = _BY_PAYMENT_STATUS[status_key]
        # REJECTED names no cause. A resultcode that does name one is the
        # more specific answer, the same rule refine_stored_reason applies
        # at read time; without this, the order the fields happen to arrive
        # in would decide what a partner is told. A status that names its
        # own cause (cancelled, expired, reversed) still wins.
        if code == PROVIDER_DECLINED and result_key in _BY_RESULTCODE:
            code = _BY_RESULTCODE[result_key]
        return code, _MESSAGES[code]

    # Checked before the generic resultcode fallback at the bottom, and
    # before internal_reason, because a provider code that names the
    # cause beats a reason this platform inferred without one.
    if result_key in _BY_RESULTCODE:
        code = _BY_RESULTCODE[result_key]
        return code, _MESSAGES[code]

    if internal_reason:
        key = internal_reason.strip().lower()
        if key in _MESSAGES:
            return key, _MESSAGES[key]
        # An internal free-text reason predates this mapping. Treated as
        # unknown rather than passed through, so the code field stays a
        # closed set a partner can switch on.
        return UNKNOWN, _MESSAGES[UNKNOWN]

    # A resultcode with no recognised payment_status means the provider
    # answered but not in a shape that identifies the cause.
    if resultcode:
        return PROVIDER_DECLINED, _MESSAGES[PROVIDER_DECLINED]

    return UNKNOWN, _MESSAGES[UNKNOWN]


def message_for(reason_code: str | None) -> str:
    """The merchant-facing sentence for a stored code."""
    return _MESSAGES.get((reason_code or "").strip().lower(), _MESSAGES[UNKNOWN])


def refine_stored_reason(
    *, failure_reason_code: str | None, provider_resultcode: str | None
) -> tuple[str | None, str | None]:
    """The reason to SHOW for a stored failure, which is not always the
    reason that was stored.

    These columns are written once, when the collection fails, so every
    row already in the table carries whatever this module knew that day.
    When a mapping is added, history keeps the vaguer answer - and on
    2026-12-02 that was 13,005 payments stored as "The payment was
    declined." whose resultcode had said all along that the customer's
    balance was too low. Re-deriving at read time is what lets a merchant
    see the real reason for a payment that failed last week, with no
    backfill and no migration.

    **It only ever makes a vague answer more specific.** A stored code
    that already names a cause is returned untouched, so this can never
    contradict what a webhook has already told a partner - it can only
    fill in a blank. `provider_declined` and `unknown_provider_error` are
    the two codes that name no cause, and they are the only ones eligible
    to be replaced.

    Returns (code, merchant_safe_message), both None when the row records
    no failure at all.
    """
    stored = (failure_reason_code or "").strip().lower()

    if stored and stored not in (PROVIDER_DECLINED, UNKNOWN):
        return stored, message_for(stored)

    refined = _BY_RESULTCODE.get((provider_resultcode or "").strip())
    if refined:
        return refined, _MESSAGES[refined]

    if stored:
        return stored, message_for(stored)
    return None, None


# Internal collection statuses that can carry a failure reason.
_FAILURE_STATUSES: Final = frozenset({"failed", "cancelled", "reversed"})


def customer_messages_for(reason_code: str | None) -> tuple[str | None, str | None]:
    """(english, swahili) for the customer, or (None, None) when this code
    has no customer wording. Never falls back to another code's text."""
    pair = _CUSTOMER_MESSAGES.get((reason_code or "").strip().lower())
    return pair if pair else (None, None)


def failure_fields_for_row(row: dict) -> dict[str, str | None]:
    """The failure fields every outward surface shows for a collection row:
    the status lookup, the create response, the webhook and the payment
    page. One function so they cannot drift apart.

    The code is refined at read time (see refine_stored_reason), so a row
    stored as `provider_declined` before resultcode 9009 was mapped still
    reads `insufficient_balance` here. All values are None for a row that
    records no failure, and for a row whose status is not a failure: a
    collection we expired that then completed late can still carry the
    expiry's fields, and a customer who paid must never be shown "not
    enough balance". Nothing in this dict ever comes from the provider's
    own text.
    """
    status = row.get("status")
    if status is not None and status not in _FAILURE_STATUSES:
        return {
            "failure_reason_code": None,
            "failure_reason_message": None,
            "failure_customer_message_en": None,
            "failure_customer_message_sw": None,
        }
    code, message = refine_stored_reason(
        failure_reason_code=row.get("failure_reason_code"),
        provider_resultcode=row.get("provider_resultcode"),
    )
    customer_en, customer_sw = customer_messages_for(code)
    return {
        "failure_reason_code": code,
        "failure_reason_message": message,
        "failure_customer_message_en": customer_en,
        "failure_customer_message_sw": customer_sw,
    }


GENERIC_CUSTOMER_FAILURE: Final = "This payment could not be completed."


def public_failure_fields(row: dict, *, default_message: str = GENERIC_CUSTOMER_FAILURE) -> dict[str, str | None]:
    """The failure fields for the public payment page, which the CUSTOMER
    reads in a browser: the code, both customer sentences and `message`.

    `message` is the English customer sentence when there is one, else the
    normalized sentence, else `default_message`. It is never the provider's
    own text: older rows can hold that in failure_reason/provider_message,
    and neither is read here.
    """
    failure = failure_fields_for_row(row)
    message = (
        failure["failure_customer_message_en"] or failure["failure_reason_message"] or default_message
    )
    return {
        "message": message,
        "failure_reason_code": failure["failure_reason_code"],
        "failure_customer_message_en": failure["failure_customer_message_en"],
        "failure_customer_message_sw": failure["failure_customer_message_sw"],
    }


def all_reason_codes() -> list[str]:
    """Every code a partner may receive — the list the API docs publish."""
    return sorted(_MESSAGES)


def failure_columns(
    *,
    payment_status: str | None = None,
    resultcode: str | None = None,
    internal_reason: str | None = None,
) -> dict[str, str]:
    """The columns to write when a collection fails, as one dict.

    Every Selcom Checkout push path used to insert a bare free-text
    `failure_reason` and no code at all — so a third of real failures
    arrived with `failure_reason_code` null, which is the one field the
    public API tells a partner to switch on. Some of them put the
    provider's own `message` straight into the column this module exists
    to keep provider text out of.

    Spread this into the row instead (`**failure_columns(...)`) so all
    four paths record the same shape and the legacy `failure_reason`
    column carries the merchant-safe sentence rather than provider prose.
    """
    code, message = normalize_failure_reason(
        payment_status=payment_status, resultcode=resultcode, internal_reason=internal_reason
    )
    return {
        "failure_reason_code": code,
        "failure_reason_message": message,
        # Kept in step deliberately: this column is already read by the
        # merchant ledger and the public payment page, and it is what the
        # customer sees today.
        "failure_reason": message,
    }
