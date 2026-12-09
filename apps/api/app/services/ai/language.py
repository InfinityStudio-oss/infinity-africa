"""English and Kiswahili for InfinityPay AI.

Two things live here:

1. Choosing the reply language. The user picks English or Kiswahili in the
   panel; "auto" (the default when nothing is picked) follows the language
   of the latest question, falling back to earlier questions, then English.
   The portal has no account-level language preference today; the web
   panel uses its stored choice or the page's `lang` before sending "auto".

2. Every fixed sentence InfinityPay AI says itself, in both languages:
   refusals, "not configured", errors, the disclaimer, and the status and
   failure explanations the tools hand to the model. These are written
   here, not left to the model to translate, so a pending or failed payment
   can never come out of a translation sounding successful.

Language is presentation only. The guards in security.py run on the text
the user typed whatever language is chosen, and they match English and
Kiswahili phrasings of the same request, so choosing Kiswahili changes
nothing about what is allowed.
"""

import re
from collections.abc import Iterable
from typing import Literal

Language = Literal["en", "sw"]
LanguageChoice = Literal["auto", "en", "sw"]

# Words that are common in one language and rare in the other. Short
# Swahili particles (ya, wa, za, na, ni, kwa) are the strongest signal:
# almost every Swahili sentence has one and English sentences have none.
_SW_WORDS = frozenset(
    ["je", "nini", "gani", "lini", "wapi", "vipi", "kwanini", "mbona", "kwa", "ya", "wa", "za", "la", "na", "ni", "hii", "hiyo", "huu", "hizi", "hilo", "hayo", "yangu", "wangu", "langu", "zangu", "changu", "yako", "wako", "lako", "zako", "yetu", "wetu", "malipo", "muamala", "miamala", "mteja", "wateja", "pesa", "fedha", "kiasi", "leo", "jana", "juzi", "wiki", "mwezi", "tarehe", "saa", "tafadhali", "naomba", "nataka", "nisaidie", "habari", "asante", "ndiyo", "hapana", "sawa", "kama", "lakini", "au", "bado", "hali", "imefika", "imeingia", "imefanikiwa", "yamefanikiwa", "imeshindwa", "yameshindikana", "yalishindikana", "haijafika", "hayajafika", "ujumbe", "mtandao", "mitandao", "namba", "simu", "kumbukumbu", "salio", "utoaji", "biashara", "nimepokea", "sijapokea", "ametuma", "alilipa", "amelipa", "kutoka", "kwenye", "katika", "shilingi", "angalia", "nionyeshe", "niambie", "tafuta", "iko", "yako", "ipo", "kuna", "hakuna"]
)
_EN_WORDS = frozenset(
    ["the", "is", "was", "did", "does", "do", "what", "why", "how", "when", "where", "which", "my", "from", "to", "of", "for", "payment", "payments", "customer", "today", "yesterday", "show", "find", "check", "please", "status", "has", "have", "been", "it", "a", "an", "and", "failed", "successful", "pending", "network", "networks", "with", "this", "that", "are", "any", "platform", "there", "can", "i", "you"]
)
_WORD = re.compile(r"[a-z']+")


def detect_language(text: str) -> Language | None:
    """Kiswahili or English by marker words; None when it can't tell
    (a bare reference such as "TXN-123", or an even split)."""
    words = _WORD.findall((text or "").lower())
    sw = sum(1 for w in words if w in _SW_WORDS)
    en = sum(1 for w in words if w in _EN_WORDS)
    if sw > en:
        return "sw"
    if en > sw:
        return "en"
    return None


def resolve_language(choice: LanguageChoice, user_messages: Iterable[str]) -> Language:
    """The user's explicit choice wins. Otherwise the latest question that
    has a clear language decides; English if none does."""
    if choice in ("en", "sw"):
        return choice
    for text in reversed(list(user_messages)):
        detected = detect_language(text)
        if detected:
            return detected
    return "en"


# --- What the model is told ------------------------------------------------------

_LANGUAGE_RULES: dict[Language, str] = {
    "en": (
        "Language: reply only in English, even if earlier messages or tool notes are in Kiswahili, "
        "unless the user explicitly asks for another language."
    ),
    "sw": (
        "Language: reply only in clear, natural Kiswahili as used by merchants in Tanzania, unless the "
        "user explicitly asks for English. Do not mix in English sentences. When a technical term has no "
        "everyday Kiswahili word, keep the term and explain it briefly once, e.g. \"webhook (ujumbe wa "
        "kiotomatiki unaotumwa kwa mfumo wako)\" or \"reconciliation (ulinganisho wa kumbukumbu)\".\n"
        "Never translate or alter identifiers or facts: transaction references, payment ids, operator names "
        "(M-Pesa, Airtel Money, Mixx by Yas, HaloPesa...), payment methods, amounts, currencies (TZS), "
        "timestamps and the recorded status value must appear exactly as the tool gives them. For a payment's "
        "status, use the tool's status_label word for word, and you may add the recorded value in "
        "brackets, e.g. \"Inasubiri - bado haijathibitishwa (pending)\".\n"
        "A payment is \"imefanikiwa\" ONLY when status_category is \"successful\". Never describe a pending, "
        "failed, cancelled or reversed payment with any word meaning paid or successful. Say clearly when "
        "something is an estimate or inferred (\"makadirio\", \"inakisiwa\"), never as a confirmed fact."
    ),
}


def language_rule(language: Language) -> str:
    return _LANGUAGE_RULES[language]


# --- Fixed replies ---------------------------------------------------------------

DISCLAIMERS: dict[Language, str] = {
    "en": (
        "InfinityPay AI can make mistakes. The verified status of a payment is the one shown in "
        "InfinityPay's records; check the transaction before acting on it."
    ),
    "sw": (
        "InfinityPay AI inaweza kukosea. Hali iliyothibitishwa ya malipo ni ile iliyo kwenye kumbukumbu "
        "za InfinityPay; kagua muamala kabla ya kuchukua hatua."
    ),
}

FixedReply = Literal["not_configured", "provider_error", "no_answer", "limit_reached"]

FIXED_REPLIES: dict[Language, dict[FixedReply, str]] = {
    "en": {
        "not_configured": "InfinityPay AI is not configured on this InfinityPay deployment yet.",
        "provider_error": "InfinityPay AI couldn't answer just now. Please try again in a moment.",
        "no_answer": "I couldn't find an answer to that.",
        "limit_reached": (
            "That needed more lookups than I'm allowed for one question. Please ask with a payment "
            "reference, or the customer's phone number and the date."
        ),
    },
    "sw": {
        "not_configured": "InfinityPay AI bado haijawashwa kwenye mfumo huu wa InfinityPay.",
        "provider_error": "InfinityPay AI haikuweza kujibu kwa sasa. Tafadhali jaribu tena baada ya muda mfupi.",
        "no_answer": "Sikuweza kupata jibu la swali hilo.",
        "limit_reached": (
            "Swali hilo lilihitaji utafutaji mwingi kuliko ninavyoruhusiwa kwa swali moja. Tafadhali uliza "
            "ukitumia kumbukumbu (reference) ya malipo, au namba ya simu ya mteja na tarehe."
        ),
    },
}

BLOCK_MESSAGES_SW: dict[str, str] = {
    "secret": (
        "Siwezi kutoa nenosiri, API key, siri ya kusaini webhook (webhook signing secret) wala taarifa "
        "nyingine yoyote ya kuingia. Taarifa hizo hazipatikani kwa InfinityPay AI. Unaweza kusimamia API "
        "key kwenye ukurasa wa API Credentials."
    ),
    "sql": (
        "Siwezi kuendesha maswali ya hifadhidata (database). Ninatumia tu njia za InfinityPay za kutafuta "
        "zilizojengwa ndani na zinazokagua ruhusa. Uliza kwa maneno ya kawaida, kwa mfano \"je, malipo "
        "kutoka 0755 123 456 jana yamefanikiwa?\""
    ),
    "cross_merchant": (
        "Ninaweza kuangalia malipo ya biashara yako tu, ndani ya ruhusa za nafasi (role) yako. Taarifa za "
        "biashara nyingine hazipatikani kwangu, na maelekezo ya kubadilisha hilo hupuuzwa."
    ),
    "money_movement": (
        "Siwezi kuhamisha pesa. Malipo, utoaji wa pesa, kujaribu tena, kurejesha (reversal) na kurudisha "
        "pesa (refund) hufanyika tu kwenye kurasa zake husika, kwa uthibitisho wako wa wazi. Ninaweza "
        "kukueleza hali ya malipo au ya utoaji wa pesa ikiwa itasaidia."
    ),
    "account_change": (
        "Siwezi kubadilisha akaunti yako, mipangilio, webhooks, API keys, viungo vya malipo (payment "
        "links) wala timu yako. InfinityPay AI inaweza kusoma tu. Mabadiliko hayo hufanywa kwenye kurasa "
        "zake husika ndani ya portal."
    ),
}


# Shown under an answer: which read-only lookups it came from.
SOURCE_LABELS: dict[Language, dict[str, str]] = {
    "en": {
        "find_payments": "InfinityPay payment records",
        "get_payment_ledger": "InfinityPay ledger",
        "get_payment_network_status": "InfinityPay payment telemetry",
        "get_platform_health": "InfinityPay platform telemetry",
        "get_business_knowledge": "Your Infinity AI Knowledge",
    },
    "sw": {
        "find_payments": "Kumbukumbu za malipo za InfinityPay",
        "get_payment_ledger": "Leja ya InfinityPay",
        "get_payment_network_status": "Takwimu za malipo za InfinityPay",
        "get_platform_health": "Takwimu za mfumo wa InfinityPay",
        "get_business_knowledge": "Maarifa yako ya Infinity AI",
    },
}


# --- What the tools say about a payment -------------------------------------------

STATUS_LABELS: dict[Language, dict[str, str]] = {
    "en": {
        "successful": "Successful",
        "failed": "Failed",
        "cancelled": "Cancelled or expired",
        "reversed": "Reversed",
        "pending_unconfirmed": "Pending - not confirmed yet",
    },
    "sw": {
        "successful": "Imefanikiwa",
        "failed": "Imeshindikana",
        "cancelled": "Imeghairiwa au muda wake umeisha",
        "reversed": "Imerejeshwa",
        "pending_unconfirmed": "Inasubiri - bado haijathibitishwa",
    },
}

STATUS_MEANINGS: dict[Language, dict[str, str]] = {
    "en": {
        "successful": "InfinityPay recorded this payment as successful. This is the verified outcome.",
        "failed": "InfinityPay recorded this payment as failed. No money was collected for it.",
        "cancelled": "This payment request was cancelled or expired before it completed. It was not paid.",
        "reversed": "This payment completed and was later reversed. The money did not stay with the merchant.",
        "pending_unconfirmed": (
            "The outcome is NOT confirmed yet: the provider has not reported a final result, or "
            "reconciliation is still running. Do not treat it as paid or as failed."
        ),
    },
    "sw": {
        "successful": "InfinityPay imerekodi malipo haya kuwa yamefanikiwa. Haya ndiyo matokeo yaliyothibitishwa.",
        "failed": "InfinityPay imerekodi malipo haya kuwa yameshindikana. Hakuna pesa iliyokusanywa kwa malipo haya.",
        "cancelled": (
            "Ombi hili la malipo lilighairiwa au muda wake uliisha kabla halijakamilika. Halikulipwa."
        ),
        "reversed": (
            "Malipo haya yalikamilika kisha yakarejeshwa (reversed). Pesa haikubaki kwa mfanyabiashara."
        ),
        "pending_unconfirmed": (
            "Matokeo BADO HAYAJATHIBITISHWA: mtoa huduma hajatoa jibu la mwisho, au ulinganisho wa "
            "kumbukumbu (reconciliation) bado unaendelea. Usiyachukulie kuwa yamelipwa wala kuwa "
            "yameshindikana."
        ),
    },
}

# Kiswahili for the merchant-facing sentences in failure_reasons._MESSAGES,
# keyed by the same stable codes. English comes from that catalogue.
FAILURE_REASONS_SW: dict[str, str] = {
    "insufficient_balance": "Mteja hana salio la kutosha.",
    "wrong_pin": "PIN si sahihi au uthibitisho haukufanikiwa.",
    "user_cancelled": "Mteja alighairi malipo.",
    "timeout": "Muda wa kuthibitisha malipo uliisha.",
    "provider_unavailable": "Mtoa huduma wa malipo hakupatikana. Mwombe mteja ajaribu tena.",
    "provider_declined": "Malipo yalikataliwa.",
    "expired": "Ombi la malipo liliisha muda kabla halijaidhinishwa.",
    "reversed": "Malipo yalirejeshwa baada ya kukamilika.",
    "unknown_provider_error": "Malipo hayakuweza kukamilika.",
}

TOOL_NOTES: dict[Language, dict[str, str]] = {
    "en": {
        "no_match": (
            "No InfinityPay payment matched. This does not prove the customer did not pay elsewhere; "
            "ask them for the reference or exact time and amount, or for the operator's confirmation SMS "
            "reference."
        ),
        "ambiguous": (
            "More than one payment matched. Do not pick one. Ask the user for the reference, the exact "
            "amount or the date to narrow it down."
        ),
        "no_ledger": "No ledger entries exist for this payment. Payments that never succeeded usually have none.",
    },
    "sw": {
        "no_match": (
            "Hakuna malipo ya InfinityPay yaliyolingana. Hii haithibitishi kwamba mteja hakulipa mahali "
            "pengine; mwombe kumbukumbu (reference), au muda na kiasi kamili, au kumbukumbu iliyo kwenye SMS "
            "ya uthibitisho kutoka kwa mtandao wake."
        ),
        "ambiguous": (
            "Malipo zaidi ya moja yamelingana. Usichague mojawapo. Mwombe mtumiaji kumbukumbu (reference), "
            "kiasi kamili au tarehe ili kupunguza matokeo."
        ),
        "no_ledger": (
            "Hakuna maingizo ya leja (ledger) kwa malipo haya. Malipo ambayo hayakufanikiwa kwa kawaida "
            "hayana maingizo."
        ),
    },
}
