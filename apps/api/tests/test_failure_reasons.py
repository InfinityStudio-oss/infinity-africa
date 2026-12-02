"""Normalized collection failure reasons.

`collections.failure_reason` is free text and several paths wrote the
provider's own `message` into it — text that reaches the merchant ledger,
the public payment page and the outbound webhook. A partner cannot branch
on prose that changes when the provider rewords it, and that prose is not
ours to forward.

The important property here is restraint: only mappings this codebase can
evidence are asserted. `insufficient_balance` earned its mapping on
2026-12-02 — of 13,019 collections carrying Selcom resultcode 9009, the
number whose message is not about balance is zero. `wrong_pin` and
`timeout` still map to nothing, because inventing a mapping would mean
telling a merchant "wrong PIN" about a payment that failed for some other
reason.
"""

import pytest

from app.services.failure_reasons import (
    EXPIRED,
    INSUFFICIENT_BALANCE,
    PROVIDER_DECLINED,
    REVERSED,
    TIMEOUT,
    UNKNOWN,
    USER_CANCELLED,
    WRONG_PIN,
    all_reason_codes,
    message_for,
    normalize_failure_reason,
    refine_stored_reason,
)

# --- the mappings that are actually evidenced -------------------------------


@pytest.mark.parametrize(
    "payment_status,expected",
    [
        ("USERCANCELLED", USER_CANCELLED),
        ("CANCELLED", USER_CANCELLED),
        ("REJECTED", PROVIDER_DECLINED),
        ("REVERSED", REVERSED),
        ("EXPIRED", EXPIRED),
    ],
)
def test_a_confirmed_provider_status_maps_to_its_code(payment_status, expected):
    """These are the terminal payment_status values
    checkout_reconciliation.py already treats as failures — the only ones
    the provider is known to send."""
    code, _message = normalize_failure_reason(payment_status=payment_status)

    assert code == expected


@pytest.mark.parametrize("payment_status", ["usercancelled", "UserCancelled", " REJECTED "])
def test_provider_status_matching_ignores_case_and_padding(payment_status):
    code, _message = normalize_failure_reason(payment_status=payment_status)

    assert code in {USER_CANCELLED, PROVIDER_DECLINED}


def test_every_code_has_a_merchant_facing_sentence():
    for code in all_reason_codes():
        assert message_for(code)
        assert not message_for(code).endswith("None")


# --- restraint: nothing is claimed that cannot be evidenced -----------------


@pytest.mark.parametrize("unmapped", [INSUFFICIENT_BALANCE, WRONG_PIN, TIMEOUT])
def test_the_unevidenced_codes_are_defined_but_nothing_maps_to_them(unmapped):
    """They exist so a partner can write a handler today, and so adding the
    mapping later is a one-line change. Nothing should reach them until a
    real provider response proves the code."""
    assert message_for(unmapped)

    reached = any(
        normalize_failure_reason(payment_status=status)[0] == unmapped
        for status in ["USERCANCELLED", "CANCELLED", "REJECTED", "REVERSED", "EXPIRED", "FAILED", ""]
    )
    assert not reached, f"{unmapped} was inferred from a provider status that does not prove it"


def test_an_unrecognised_provider_status_is_unknown_not_a_guess():
    code, message = normalize_failure_reason(payment_status="SOMETHING_NEW")

    assert code == UNKNOWN
    assert message == "The payment could not be completed."


def test_the_providers_own_text_is_never_returned_as_the_message():
    """The whole point: provider prose must not reach a merchant."""
    code, message = normalize_failure_reason(
        internal_reason="Selcom payment_status=WEIRD_INTERNAL_DETAIL"
    )

    assert code == UNKNOWN
    assert "Selcom" not in message
    assert "WEIRD_INTERNAL_DETAIL" not in message


def test_a_resultcode_with_no_status_is_a_decline_not_unknown():
    """The provider answered, just not in a shape that names the cause."""
    code, _message = normalize_failure_reason(resultcode="123")

    assert code == PROVIDER_DECLINED


def test_no_signal_at_all_is_unknown():
    assert normalize_failure_reason()[0] == UNKNOWN


def test_an_internal_reason_matching_a_known_code_is_honoured():
    code, message = normalize_failure_reason(internal_reason="provider_unavailable")

    assert code == "provider_unavailable"
    assert "try again" in message.lower()


def test_a_confirmed_status_wins_over_an_internal_reason():
    """What the provider said beats what we guessed locally."""
    code, _message = normalize_failure_reason(
        payment_status="USERCANCELLED", internal_reason="provider_unavailable"
    )

    assert code == USER_CANCELLED


def test_message_for_an_unknown_code_falls_back_rather_than_raising():
    assert message_for("not_a_real_code") == message_for(UNKNOWN)
    assert message_for(None) == message_for(UNKNOWN)


def test_no_message_names_the_provider():
    """A merchant should never read "Selcom" in a failure reason — who we
    route through is not their integration detail."""
    for code in all_reason_codes():
        assert "selcom" not in message_for(code).lower()


# --- resultcode 9009: the one mapping evidence earned -------------------


def test_selcom_9009_means_the_customer_had_no_balance():
    """A wallet push carries payment_status "FAIL", which names no cause,
    so without the resultcode this resolved to the bare "declined".

    79% of every collection this platform has ever stored as
    `provider_declined` is this code.
    """
    code, message = normalize_failure_reason(payment_status="FAIL", resultcode="9009")

    assert code == INSUFFICIENT_BALANCE
    assert "balance" in message.lower()


def test_an_unmapped_resultcode_is_still_only_declined():
    """Restraint, still. 9003 is "Wrong credential" - ours, not the
    customer's - and 400 covers several unrelated causes. One sample is
    not a vocabulary."""
    for resultcode in ("9003", "400", "080", "103"):
        code, _message = normalize_failure_reason(payment_status="FAIL", resultcode=resultcode)
        assert code == PROVIDER_DECLINED, resultcode


def test_wrong_pin_and_timeout_are_still_claimed_by_nothing():
    """The property the module exists to hold. If some future resultcode
    starts resolving to these, it must be because a real response proved
    it - not because a mapping was guessed."""
    for resultcode in ("9009", "9003", "400", "080", "103", "500", "000"):
        code, _ = normalize_failure_reason(payment_status="FAIL", resultcode=resultcode)
        assert code not in (WRONG_PIN, TIMEOUT), resultcode


# --- reading history back ----------------------------------------------


def test_a_stored_vague_reason_is_refined_by_the_resultcode():
    """These columns are written once, when the collection fails, so
    13,005 payments already in the table say "The payment was declined."
    while their resultcode said all along that the wallet was empty.
    Re-deriving at read time is what lets a merchant see the real reason
    for a payment that failed last week, with no backfill."""
    code, message = refine_stored_reason(
        failure_reason_code=PROVIDER_DECLINED, provider_resultcode="9009"
    )

    assert code == INSUFFICIENT_BALANCE
    assert "balance" in message.lower()


def test_an_unknown_stored_reason_is_also_eligible():
    code, _ = refine_stored_reason(failure_reason_code=UNKNOWN, provider_resultcode="9009")

    assert code == INSUFFICIENT_BALANCE


def test_a_reason_that_already_names_a_cause_is_never_overwritten():
    """The safety property. This may only fill in a blank, never
    contradict what a webhook has already told a partner - so a stored
    code that names a cause wins even against a resultcode that maps."""
    for stored in (USER_CANCELLED, EXPIRED, REVERSED):
        code, _ = refine_stored_reason(failure_reason_code=stored, provider_resultcode="9009")
        assert code == stored, stored


def test_an_unrefinable_reason_is_returned_unchanged():
    code, message = refine_stored_reason(
        failure_reason_code=PROVIDER_DECLINED, provider_resultcode="400"
    )

    assert code == PROVIDER_DECLINED
    assert message == message_for(PROVIDER_DECLINED)


def test_a_row_that_records_no_failure_gets_no_reason():
    """A successful payment must not acquire a reason it does not have -
    message_for() answers "could not be completed" for an unknown code,
    which would be a lie here."""
    assert refine_stored_reason(failure_reason_code=None, provider_resultcode=None) == (None, None)
    assert refine_stored_reason(failure_reason_code="", provider_resultcode="") == (None, None)
