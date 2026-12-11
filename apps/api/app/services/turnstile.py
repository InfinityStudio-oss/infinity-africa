"""Cloudflare Turnstile verification for the public merchant signup.

The browser widget hands the form a single-use token; only Cloudflare can
say whether it is real, so the API asks (siteverify) before creating any
account. The check lives here, in the API, not in the web app's server
action: the signup endpoint is public, and a bot calling it directly never
goes through the web form.
"""

import logging

import httpx

from app.config import get_settings

logger = logging.getLogger("infinity.turnstile")

SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
_TIMEOUT_SECONDS = 10.0


def turnstile_enabled() -> bool:
    return bool(get_settings().turnstile_secret_key.strip())


async def verify_turnstile_token(token: str | None, *, remote_ip: str | None = None) -> bool:
    """True only when Cloudflare confirms the token.

    Fails closed: no token, an unreachable Cloudflare or an unreadable
    answer all count as a failed check. A real person can simply press
    the button again; letting signups through unchecked whenever the check
    misbehaves is exactly what a bot would wait for.
    """
    token = (token or "").strip()
    if not token:
        return False
    data = {"secret": get_settings().turnstile_secret_key.strip(), "response": token}
    if remote_ip:
        data["remoteip"] = remote_ip
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS) as client:
            response = await client.post(SITEVERIFY_URL, data=data)
        outcome = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("turnstile_verify_unavailable error=%s", type(exc).__name__)
        return False
    if outcome.get("success") is True:
        return True
    logger.info("turnstile_verify_rejected codes=%s", outcome.get("error-codes"))
    return False
