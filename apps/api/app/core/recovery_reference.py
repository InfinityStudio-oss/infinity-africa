"""The 10-character payment recovery reference.

A customer whose payment succeeded but whose internet never switched on
types this into their billing provider's captive portal ("Nimeshalipa /
Already paid"). The billing provider's backend looks it up with its own
merchant API key and recovers the service the customer originally bought.

What it is: a lookup key for one payment attempt, scoped to one merchant
and one environment. What it is NOT: a voucher, proof of payment on its
own, or permission to move money. The lookup endpoint returns payment
evidence; the billing system decides whether that payment entitles anyone
to anything.

Shape: exactly 10 characters from a 31-character alphabet with the
look-alikes removed (0/O, 1/I/L), so it survives being read off an SMS
and typed on a phone. 31**10 is about 8.2e14 values. Generated with
`secrets`, never derived from a phone number, a time or a sequence, so it
cannot be guessed from anything about the customer or the order.

Uniqueness is enforced by Postgres (payment_recovery_references primary
key), not by this module. This module only generates and validates.
"""

from __future__ import annotations

import re
import secrets

RECOVERY_REFERENCE_LENGTH = 10

# 23456789 + A-Z without I, L, O. Kept as one literal so the migration's
# CHECK constraint and this can be compared by eye.
RECOVERY_REFERENCE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"

_PATTERN = re.compile(rf"^[{RECOVERY_REFERENCE_ALPHABET}]{{{RECOVERY_REFERENCE_LENGTH}}}$")


def generate_recovery_reference() -> str:
    """A fresh candidate. Not yet reserved: see
    app/services/recovery_references.py::reserve_recovery_reference,
    which is the only thing that should call this in application code."""
    return "".join(secrets.choice(RECOVERY_REFERENCE_ALPHABET) for _ in range(RECOVERY_REFERENCE_LENGTH))


def normalize_recovery_reference(raw: str | None) -> str | None:
    """What a person typed, made comparable: outer whitespace removed and
    upper-cased. Returns None unless the result is exactly a valid
    reference.

    Deliberately does NOT map look-alikes (O->0, I->1): those characters
    are not in the alphabet, so a reference containing one is simply not
    a reference, and guessing which one was meant would widen what a
    single lookup can match.
    """
    if raw is None:
        return None
    candidate = str(raw).strip().upper()
    return candidate if _PATTERN.fullmatch(candidate) else None


def is_valid_recovery_reference(value: str | None) -> bool:
    return value is not None and _PATTERN.fullmatch(value) is not None
