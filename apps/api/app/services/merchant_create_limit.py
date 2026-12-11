"""The per-merchant payment-creation cap (COLLECTION_CREATE_MERCHANT_LIMITS).

One place, called by every API-key creation endpoint - the /v1/collections
endpoints in app/routers/collections_api.py and the older
/v1/collections/*-push and /dynamic-qr ones in app/routers/collections.py -
so a merchant held to a low cap cannot get round it by switching endpoint.
"""

import uuid

from app.config import get_settings
from app.core.rate_limit import enforce_rate_limit


def enforce_merchant_create_limit(merchant_id: uuid.UUID | str) -> None:
    """Raise a 429 if this merchant is over its configured cap. A no-op for
    merchants without one, which is almost all of them."""
    limit = get_settings().collection_create_merchant_limits.get(str(merchant_id))
    if limit is None:
        return
    enforce_rate_limit(
        scope="collection_create_merchant",
        key=str(merchant_id),
        limit=limit,
        window_seconds=60,
    )
