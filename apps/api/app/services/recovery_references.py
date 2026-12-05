"""Reserving a payment recovery reference.

The reference is generated in app/core/recovery_reference.py. Its
uniqueness belongs to Postgres: the primary key of
payment_recovery_references. Reserving one is an insert there, so two
concurrent attempts can never hold the same value, however unlucky the
generator.

Always called BEFORE any provider call. A collision (or any other failure
to persist) therefore costs nothing but another insert: no Selcom order
exists yet, so there is no second order to create and nothing to
untangle. That is the property this module exists to keep.
"""

from __future__ import annotations

import logging
import uuid

from supabase import Client

from app.core.errors import APIError
from app.core.recovery_reference import generate_recovery_reference
from app.services.crud import insert_row

logger = logging.getLogger("infinity.recovery_references")

TABLE = "payment_recovery_references"

# A collision needs two of ~8.2e14 values to meet. Five attempts is far
# beyond what chance requires; reaching the limit means something is
# wrong with the generator or the table, and the payment should stop
# here - before the provider - rather than loop.
MAX_RESERVATION_ATTEMPTS = 5

_UNIQUE_VIOLATION = "23505"
_PRIMARY_KEY = "payment_recovery_references_pkey"


class RecoveryReferenceUnavailableError(APIError):
    """No reference could be reserved. Raised before any provider call, so
    nothing was started and the request is safe to retry - which is what
    a 503 tells the caller."""

    status_code = 503
    code = "payment_reference_unavailable"


def _is_reference_collision(exc: Exception) -> bool:
    """True only for "this exact value is already taken". Narrow on
    purpose: a foreign-key failure, a permission error or a lost
    connection is not a collision, and retrying it with a new value would
    hide the real fault."""
    code = getattr(exc, "code", None)
    message = str(getattr(exc, "message", "") or exc)
    return code == _UNIQUE_VIOLATION and _PRIMARY_KEY in message


def reserve_recovery_reference(
    client: Client,
    *,
    merchant_id: uuid.UUID | str,
    environment: str,
) -> str:
    """Generate and durably reserve a fresh reference for one payment
    attempt. Returns the reserved value.

    Bounded: at most MAX_RESERVATION_ATTEMPTS inserts, then
    RecoveryReferenceUnavailableError. Any error that is not a collision
    is re-raised at once.
    """
    if environment not in ("live", "sandbox"):
        raise ValueError(f"unknown environment {environment!r}")

    for attempt in range(1, MAX_RESERVATION_ATTEMPTS + 1):
        candidate = generate_recovery_reference()
        try:
            insert_row(
                client,
                TABLE,
                {
                    "recovery_reference": candidate,
                    "merchant_id": str(merchant_id),
                    "environment": environment,
                },
            )
        except Exception as exc:
            if not _is_reference_collision(exc):
                raise
            # Neither the value nor anything about the payer is logged.
            logger.warning("recovery_reference_collision attempt=%d", attempt)
            continue
        return candidate

    logger.error("recovery_reference_unavailable attempts=%d", MAX_RESERVATION_ATTEMPTS)
    raise RecoveryReferenceUnavailableError(
        "This payment could not be started. Nothing was charged; please try again."
    )
