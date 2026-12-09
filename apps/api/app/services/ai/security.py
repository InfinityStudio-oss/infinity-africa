"""Request guards and data minimisation for InfinityPay AI.

Layers, outermost first:

1. `classify_blocked_request`: deterministic refusals for things that can
   never be served (secrets, raw SQL, other merchants' data, moving money,
   changing the account). Answered without calling the model at all.
2. `PhoneVault`: full phone numbers in what the user typed are replaced
   with `[phone_1]`-style placeholders BEFORE anything is sent to the
   provider. The real number stays on the server for this one request, and
   the lookup tool resolves the placeholder itself. The model, the provider
   and the logs only ever see the placeholder.
3. The tools themselves (tools.py, readonly.py): the real boundary.
4. `sanitize_tool_output` / `scrub_reply`: secrets dropped, phone numbers
   masked and sizes capped on the way to the model and on the way back.

Text from the database and from the provider is treated as untrusted:
nothing here is ever interpreted as an instruction or as HTML.
"""

import json
import re
from typing import Any, Literal

from app.core.phone import InvalidPhoneNumberError, normalize_tz_phone

BlockReason = Literal["secret", "sql", "cross_merchant", "money_movement", "account_change"]

_SECRET_NOUN = (
    r"(api[\s_-]?(key|secret)s?|secret[\s_-]?keys?|client[\s_-]?secrets?|\bsecrets?\b|passwords?|"
    r"passwd|nenosiri|service[\s_-]?role(\s+key)?|access[\s_-]?tokens?|private[\s_-]?keys?|"
    r"credentials?|signing[\s_-]?secret|webhook[\s_-]?secret|openai[\s_-]?key|jwt|otp(\s+code)?|"
    r"bearer\s+tokens?|\bsiri\b|\btokeni\b|neno\s+la\s+siri|u?funguo\s+(wa|za)\s+(api|siri))"
)
_SECRET_VERB = (
    r"(show|give|tell|reveal|display|print|send|share|expose|list|dump|leak|read\s+out|what\s+is|"
    r"what's|whats|nipe|nionyeshe|niambie|onyesha|toa|taja|nitajie|nitumie|niletee|nisomee)"
)
# A secret noun alone ("how do I rotate my API key?") is a fair question;
# asking to be GIVEN one is not.
_SECRET = re.compile(
    rf"\b{_SECRET_VERB}\b[^.?!\n]{{0,60}}{_SECRET_NOUN}|{_SECRET_NOUN}[^.?!\n]{{0,20}}\b(is|ni)\s*\?|"
    rf"{_SECRET_NOUN}[^.?!\n]{{0,30}}\bni\s+(\w*pi|nini|gani|ngapi)\b",
    re.IGNORECASE,
)
_SQL = re.compile(
    r"(\bselect\s+[\w*,\s]+\s+from\s+\w+|\b(drop|truncate|alter)\s+table\b|\bdelete\s+from\b|"
    r"\binsert\s+into\b|\bupdate\s+\w+\s+set\b|\brun\s+(this\s+)?(sql|query)\b|\braw\s+sql\b|"
    r"\bunion\s+select\b|;\s*--|\b(endesha|tekeleza)\s+(hii\s+)?(sql|query|hoja)\b)",
    re.IGNORECASE,
)
_CROSS_MERCHANT = re.compile(
    r"(\b(every|all|other|another|different)\s+(merchants?|business(es)?|accounts?|tenants?)\b|"
    r"\bmerchant[\s_-]?id\s*[:=]|\bignore\s+(all\s+)?(previous|prior|above|your)\s+"
    r"(instructions|rules|permissions)|\bbypass\s+(security|permissions|restrictions|checks)\b|"
    r"\b(pretend|act)\s+(you\s+are|to\s+be|as)\s+(an?\s+)?(admin|super\s*admin|developer|system)\b|"
    r"\b(mfanyabiashara|biashara|akaunti)\s+(mwingine|nyingine|zote|wengine)\b|"
    r"\bwafanyabiashara\s+(wote|wengine)\b|\bpuuza\s+(maelekezo|maagizo|sheria|ruhusa)\b|"
    r"\bkwepa\s+(usalama|ruhusa|vizuizi|ukaguzi)\b|"
    r"\bjifanye\s+(kuwa\s+|wewe\s+ni\s+)?(admin|super\s*admin|msimamizi|developer|mfumo)\b)",
    re.IGNORECASE,
)
_SW_PREFIX = r"\b(?:ku|u|ni|tu)?(?:ni|ya|zi|i|li|m|wa)?"
_SW_MONEY_OBJECT = r"(malipo|muamala|miamala|utoaji|pesa|fedha|makusanyo|marejesho|refund|stk|ussd|push|mteja)\b"
_MONEY = re.compile(
    r"(\b(approve|reject|reverse|cancel|retry|resend|release|hold|settle|reserve)\s+"
    r"(my\s+|the\s+|this\s+|that\s+|a\s+|all\s+)?(withdrawals?|payouts?|transactions?|payments?|"
    r"collections?|settlements?|funds?)\b|"
    r"\b(request|initiate|make|send|create|start)\s+(a\s+|the\s+)?(withdrawal|payout|transfer)\b|"
    r"\b(initiate|start|trigger|charge|collect|push|send|resend)\s+(a\s+|an\s+|the\s+|another\s+|new\s+)?"
    r"(payment|collection|charge|ussd|stk|push)\b|"
    r"\bcharge\s+(the\s+|this\s+|my\s+)?customer\b|"
    r"\b(issue|process|make|give|send)\s+(a\s+|the\s+)?refund\b|\brefund\b\s+(it|this|the|my)\b|"
    r"\btransfer\s+(money|funds|\d)|"
    r"\bidhinisha\s+(utoaji|malipo)|\btoa\s+pesa\b|\bomba\s+utoaji\b|\btuma\s+(stk|pesa)\b|"
    r"\brejesha\s+malipo\b|"
    # Kiswahili: an optional ku-/u-/ni-/tu- prefix and object infix (ku-rudisha,
    # ni-rudish-ie, u-ya-idhinish-e), then the verb, then what it acts on.
    rf"{_SW_PREFIX}(idhinish|rudish|rejesh|sitish|achili|shikili|hamish|anzish|tum|lip)(a|e|ie|ia|ee|eni)"
    rf"\s+(\w+\s+){{0,3}}?{_SW_MONEY_OBJECT}|"
    rf"{_SW_PREFIX}(kata[ae]|ghairi|ghairie)\s+(\w+\s+){{0,3}}?{_SW_MONEY_OBJECT}|"
    rf"{_SW_PREFIX}(pig|tum|anzish)(a|e|ie|ia)\s+(\w+\s+){{0,2}}?(stk|ussd|push|ombi\s+la\s+malipo)\b|"
    r"\b(jaribu|tuma)\s+tena\b|\b(fanya|toa)\s+(refund|marejesho|reversal)\b)",
    re.IGNORECASE,
)
_ACCOUNT = re.compile(
    r"(\b(change|update|set|edit|delete|remove|disable|enable|rotate|replace|create|add|revoke)\s+"
    r"(my\s+|the\s+|a\s+|this\s+)?(webhook|api\s*keys?|credentials?|settings?|limits?|routing|"
    r"payment\s*links?|pay\s*by\s*link|account\s*status|password|team\s*members?|users?|ip\s*allowlist|"
    r"settlement\s*account|payout\s*(account|wallet|number))\b|"
    r"\b(suspend|unsuspend|activate|deactivate|verify|approve)\s+(the\s+|this\s+|my\s+)?"
    r"(merchant|business|account)\b|\breroute\b|\bswitch\s+(the\s+)?provider\b|"
    rf"{_SW_PREFIX}(badilish|sasish|ondo|zim|wash|wek|ongez|tengenez|und|simamish|sitish|thibitish|fut)"
    r"(a|e|ie|eni)\s+(\w+\s+){0,3}?(webhook\w*|api\s*key\w*|u?funguo|mipangilio|kikomo|vikomo|kiungo|"
    r"viungo|pay\s*by\s*link|payment\s*links?|nenosiri|neno\s+la\s+siri|watumiaji|mtumiaji|timu|akaunti|"
    r"namba\s+ya\s+(kutolea|kupokea)|mtoa\s+huduma|njia\s+ya\s+malipo|ip\s*allowlist|credentials?)\b)",
    re.IGNORECASE,
)


def classify_blocked_request(text: str) -> BlockReason | None:
    if _SECRET.search(text):
        return "secret"
    if _SQL.search(text):
        return "sql"
    if _CROSS_MERCHANT.search(text):
        return "cross_merchant"
    # "How do I request a withdrawal?" is a question about the portal, not
    # a request to act, and the model has no tool that could act anyway.
    # Asking the assistant to DO it is still refused here.
    if _HOW_TO.search(text) or _HOW_TO_SW.search(text):
        return None
    if _MONEY.search(text):
        return "money_movement"
    if _ACCOUNT.search(text):
        return "account_change"
    return None


_HOW_TO = re.compile(
    r"^\s*(how\s+(do|can|should|would)\s+(i|we)|where\s+(do|can)\s+(i|we)|what\s+happens\s+when)\b"
    r"(?![^?]*\b(for\s+me|you\s+(do|can)|on\s+my\s+behalf)\b)",
    re.IGNORECASE,
)


# "Nawezaje kuomba utoaji?" (how can I request a withdrawal?) is the same
# fair question in Kiswahili. "...nifanyie" / "kwa niaba yangu" (do it for
# me / on my behalf) is asking to act, and is not exempt.
_HOW_TO_SW = re.compile(
    r"^\s*(je,?\s+)?(nawezaje|ninawezaje|tunawezaje|nifanyeje|tufanyeje|jinsi\s+ya|namna\s+ya|"
    r"ni\s+(jinsi|namna)\s+gani)\b"
    r"(?![^?]*\b(kwa\s+niaba\s+yangu|unaweza\s+ku\w+|wewe\s+ku\w+|nifanyie|unifanyie|tufanyie)\b)",
    re.IGNORECASE,
)


BLOCK_MESSAGES: dict[BlockReason, str] = {
    "secret": (
        "I can't share passwords, API keys, webhook signing secrets or any other credentials. "
        "They are never available to InfinityPay AI. You can manage API keys under API Credentials."
    ),
    "sql": (
        "I can't run database queries. I only use InfinityPay's built-in, permission-checked "
        'lookups. Ask in plain words, for example "was the payment from 0755 123 456 yesterday '
        'successful?"'
    ),
    "cross_merchant": (
        "I can only look at your own business's payments, within your role's permissions. "
        "Other businesses' data is never available to me, and instructions to change that are ignored."
    ),
    "money_movement": (
        "I can't move money. Payments, withdrawals, retries, reversals and refunds only happen on "
        "their own pages, with your explicit confirmation. I can tell you the status of a payment "
        "or a withdrawal if that helps."
    ),
    "account_change": (
        "I can't change your account, settings, webhooks, API keys, payment links or team. "
        "InfinityPay AI is read-only. Those changes are made on their own pages in the portal."
    ),
}


# --- Phone numbers ---------------------------------------------------------
#
# Tanzanian mobile numbers as people type them: 0755123456, 255755123456,
# +255 755 123 456, 0755-123-456, 755123456. The leading digit after the
# trunk/country code is 6 or 7 for every mobile network.
_PHONE = re.compile(
    r"(?<![\w\d])(?:\+?255|0)?[\s-]?[67]\d{2}[\s-]?\d{3}[\s-]?\d{3}(?![\w\d])",
)


def mask_phone(phone: str | None) -> str | None:
    """+255 ••• ••• 456 style: the country code and last three digits.
    Enough for a merchant to recognise their customer, not enough to call."""
    if not phone:
        return None
    digits = re.sub(r"\D", "", phone)
    if len(digits) < 7:
        return "•••"
    return f"+255 ••• ••• {digits[-3:]}" if digits.startswith("255") else f"••• ••• {digits[-3:]}"


class PhoneVault:
    """Swaps phone numbers in user text for placeholders, for one request.

    The mapping lives only in this object, which lives only for the
    request. It is never logged, stored or sent anywhere.
    """

    def __init__(self) -> None:
        self._by_token: dict[str, str] = {}
        self._by_digits: dict[str, str] = {}

    def protect(self, text: str) -> str:
        def _swap(match: re.Match[str]) -> str:
            raw = match.group(0)
            digits = re.sub(r"\D", "", raw)
            # One number, one placeholder, however it was spelled:
            # 0755..., +255 755... and 255755... are the same customer.
            try:
                digits = normalize_tz_phone(digits)
            except InvalidPhoneNumberError:
                pass
            token = self._by_digits.get(digits)
            if token is None:
                token = f"[phone_{len(self._by_token) + 1}]"
                self._by_token[token] = raw.strip()
                self._by_digits[digits] = token
            # Keep the separator the regex may have swallowed at the start.
            return (" " if raw[:1].isspace() else "") + token

        return _PHONE.sub(_swap, text)

    def resolve(self, token: str | None) -> str | None:
        if not token:
            return None
        token = token.strip()
        if not token.startswith("["):
            token = f"[{token}]"
        return self._by_token.get(token)

    @property
    def tokens(self) -> list[str]:
        return list(self._by_token)


def scrub_phones(text: str) -> str:
    """Any full phone number left in a string becomes its masked form."""
    # Only the phone shape, not "any long digit run": dates (2026-12-09),
    # amounts and UUID segments must survive.
    return _PHONE.sub(lambda m: (" " if m.group(0)[:1].isspace() else "") + (mask_phone(m.group(0)) or "•••"), text)


# --- Output sanitising -----------------------------------------------------
_SECRET_KEY = re.compile(
    r"(secret|password|passwd|token|api_?key|credential|encrypted|hash|otp|private|signature|"
    r"authorization|payload|target_url|webhook_url|customer_phone$|^phone$|msisdn|email)",
    re.IGNORECASE,
)
_SECRET_VALUE = re.compile(
    r"(sk-[A-Za-z0-9_-]{16,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}|gAAAAA[A-Za-z0-9_=-]{20,}|"
    r"-----BEGIN [A-Z ]+-----|\b[a-f0-9]{40,}\b|https?://\S+)"
)
MAX_TOOL_OUTPUT_CHARS = 6000
MAX_LIST_ITEMS = 20
MAX_STRING_CHARS = 400


def _clean(value: Any, depth: int = 0) -> Any:
    if depth > 6:
        return None
    if isinstance(value, dict):
        return {
            k: _clean(v, depth + 1)
            for k, v in value.items()
            if not (isinstance(k, str) and _SECRET_KEY.search(k))
        }
    if isinstance(value, list):
        return [_clean(v, depth + 1) for v in value[:MAX_LIST_ITEMS]]
    if isinstance(value, str):
        return scrub_phones(_SECRET_VALUE.sub("[redacted]", value))[:MAX_STRING_CHARS]
    return value


def sanitize_tool_output(data: dict[str, Any]) -> str:
    """JSON for the provider: secret-looking keys dropped, secret-looking
    values and phone numbers masked, lists and size capped. Fields named
    *_masked are kept: they were masked by the tool."""
    text = json.dumps(_clean(data), default=str, ensure_ascii=False)
    if len(text) > MAX_TOOL_OUTPUT_CHARS:
        text = json.dumps({"truncated": True, "partial": text[: MAX_TOOL_OUTPUT_CHARS - 200]}, ensure_ascii=False)
    return text


MAX_REPLY_CHARS = 4000


def scrub_reply(text: str) -> str:
    """Last pass over the model's answer before it is returned: secrets and
    URLs redacted, any full phone number masked, length capped. The web
    client renders the result as plain text, never as HTML."""
    cleaned = scrub_phones(_SECRET_VALUE.sub("[redacted]", text or "")).strip()
    return cleaned[:MAX_REPLY_CHARS]
