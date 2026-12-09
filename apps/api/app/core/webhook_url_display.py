"""A merchant webhook URL, reduced to something safe to show a person.

Webhook URLs are configuration, and they routinely carry secrets: basic-
auth credentials (`https://user:pass@host`), tokens in the query string
(`?token=...`), and capability URLs where the path IS the secret (chat-
style `/services/T0/B0/XXXXXXXX`, `/hooks/<uuid>`). A review screen needs
to know *who* the endpoint belongs to, not how to call it.

So the only things that survive are:

  - the scheme,
  - the hostname (no userinfo, no port),
  - the path, segment by segment, with anything that looks like a
    credential or a high-entropy token replaced by REDACTED.

The query string and fragment are dropped entirely, keys included; the
result only says that they existed.

Pure string handling. Nothing here resolves, connects to or fetches the
URL - this module does not import a network library, and
tests/test_admin_webhook_endpoints.py holds that in place.

Errors never echo the input: a URL that cannot be parsed comes back as
`parse_error=True` with nothing from it.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlsplit

REDACTED = "[redacted]"

# A path can be arbitrarily deep; a reviewer needs the first few segments
# to recognise the integration, not all of them.
_MAX_SEGMENTS = 8
_MAX_SEGMENT_LENGTH = 48

# A segment that follows one of these names is the value of that name:
# /token/abc123, /key/abc123, /secret/abc123.
_SECRET_LABELS = frozenset(
    {
        "token",
        "tokens",
        "access_token",
        "accesstoken",
        "auth",
        "authorization",
        "key",
        "apikey",
        "api_key",
        "api-key",
        "secret",
        "password",
        "passwd",
        "pwd",
        "signature",
        "sig",
        "credential",
        "credentials",
        "bearer",
        "session",
        "sid",
    }
)

_PLAIN_WORD = re.compile(r"^[A-Za-z]+(?:[-_.][A-Za-z]+)*$")
_HEX = re.compile(r"^[0-9a-fA-F]+$")
_UUID = re.compile(r"^[0-9a-fA-F]{8}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{12}$")
_JWT_LIKE = re.compile(r"^[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]*)?$")
_TOKEN_CHARS = re.compile(r"^[A-Za-z0-9_\-.~+=]+$")
_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9._~-]+$")
_HOSTNAME = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*\.?$")
_IPV6 = re.compile(r"^[0-9a-f:.]+$")


@dataclass(frozen=True)
class WebhookEndpointDisplay:
    """What the review screen may show about one endpoint."""

    display: str | None
    scheme: str | None
    host: str | None
    path: str | None
    had_credentials: bool = False
    had_query: bool = False
    had_fragment: bool = False
    redacted_segments: int = 0
    parse_error: bool = False


def _entropy_bits_per_char(value: str) -> float:
    counts = Counter(value)
    total = len(value)
    return -sum((n / total) * math.log2(n / total) for n in counts.values())


def looks_like_secret(segment: str) -> bool:
    """Whether a decoded path segment should be hidden.

    Deliberately errs towards redacting: hiding a harmless order id costs
    the reviewer nothing, showing a live token is a leak.
    """
    if not segment:
        return False
    # `key=value`, `user:pass`, `a@b`, matrix params: structured data in a
    # path is almost always a parameter that should have been a query.
    if any(ch in segment for ch in "=:@;,"):
        return True
    if len(segment) > _MAX_SEGMENT_LENGTH:
        return True
    if (
        _PLAIN_WORD.match(segment)
        and len(segment) <= 32
        and max(len(part) for part in re.split(r"[-_.]", segment)) < 20
    ):
        # "webhooks", "payment-callback", "api.v1" - words, not tokens. A
        # single 20+ letter run is not a word anyone types.
        return False
    if _UUID.match(segment):
        return True
    if _JWT_LIKE.match(segment):
        return True
    if _HEX.match(segment) and len(segment) >= 16:
        return True
    if not _TOKEN_CHARS.match(segment):
        return False
    has_digit = any(ch.isdigit() for ch in segment)
    has_alpha = any(ch.isalpha() for ch in segment)
    # Anything token-shaped and 20+ long that was not a plain word above.
    if len(segment) >= 20:
        return True
    # Letters and digits mixed, 8+ long: identifiers and short tokens
    # (Slack-style T0ABCD1234). Hides some harmless ids; that is the
    # intended trade.
    if len(segment) >= 8 and has_digit and has_alpha:
        return True
    if len(segment) >= 16 and _entropy_bits_per_char(segment) >= 3.5:
        return True
    # Long pure numbers (account numbers, phone numbers, ids) are not for
    # display either.
    return segment.isdigit() and len(segment) >= 9


def _display_segment(segment: str) -> str:
    """A non-secret segment, rendered as inert ASCII."""
    if _SAFE_SEGMENT.match(segment):
        return segment
    return quote(segment, safe="")


def _safe_host(netloc_host: str | None) -> str | None:
    if not netloc_host:
        return None
    host = netloc_host.strip().lower()
    if _HOSTNAME.match(host) and len(host) <= 253:
        return host
    if _IPV6.match(host) and ":" in host:
        return f"[{host}]"
    try:
        ascii_host = host.encode("idna").decode("ascii")
    except (UnicodeError, ValueError):
        return None
    return ascii_host if _HOSTNAME.match(ascii_host) else None


def sanitize_webhook_url(raw: str | None) -> WebhookEndpointDisplay | None:
    """Reduce a stored webhook URL to scheme + host + redacted path.

    None when nothing is configured. Never raises and never includes any
    part of the input it could not classify as safe.
    """
    if raw is None or not str(raw).strip():
        return None
    value = str(raw).strip()

    try:
        parts = urlsplit(value)
        hostname = parts.hostname
    except ValueError:
        return WebhookEndpointDisplay(None, None, None, None, parse_error=True)

    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        # Only http(s) can be saved (validate_outbound_url); anything else
        # is legacy data, and its "host" may be anything.
        return WebhookEndpointDisplay(None, scheme if scheme.isalpha() else None, None, None, parse_error=True)

    host = _safe_host(hostname)
    if host is None:
        return WebhookEndpointDisplay(None, scheme, None, None, parse_error=True)

    raw_segments = [s for s in parts.path.split("/") if s]
    shown: list[str] = []
    redacted = 0
    previous_label = False
    for raw_segment in raw_segments[:_MAX_SEGMENTS]:
        decoded = unquote(raw_segment)
        if previous_label or looks_like_secret(decoded):
            shown.append(REDACTED)
            redacted += 1
        else:
            shown.append(_display_segment(decoded))
        previous_label = decoded.lower() in _SECRET_LABELS
    if len(raw_segments) > _MAX_SEGMENTS:
        shown.append("…")

    path = "/" + "/".join(shown) if shown else "/"

    return WebhookEndpointDisplay(
        display=f"{scheme}://{host}{path}",
        scheme=scheme,
        host=host,
        path=path,
        had_credentials=bool(parts.username or parts.password or "@" in parts.netloc),
        had_query=bool(parts.query),
        had_fragment=bool(parts.fragment),
        redacted_segments=redacted,
    )
