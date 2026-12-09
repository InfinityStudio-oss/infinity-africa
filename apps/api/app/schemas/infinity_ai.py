from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

MAX_MESSAGE_CHARS = 2000
MAX_MESSAGES = 12


class ChatMessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1, max_length=MAX_MESSAGE_CHARS)


class ChatRequest(BaseModel):
    """The conversation so far, oldest first, ending with the new question.

    `extra="forbid"`: there is no merchant_id, scope or tool field a caller
    could set. Who is asking, and for which business, comes only from the
    verified session."""

    model_config = ConfigDict(extra="forbid")

    messages: list[ChatMessageIn] = Field(..., min_length=1, max_length=MAX_MESSAGES)
    # "auto" follows the language of the latest question. Wording only:
    # the same guards and tools apply in every language.
    language: Literal["auto", "en", "sw"] = "auto"


class AiUsage(BaseModel):
    """Questions today that reached the AI provider, and the daily allowance."""

    used: int
    limit: int


class ChatResponse(BaseModel):
    reply: str
    status: Literal["answered", "refused", "unavailable", "limit_reached"]
    # The language the reply is in, after resolving "auto".
    language: Literal["en", "sw"]
    # Which read-only lookups ran, so the user can see where the answer came from.
    sources: list[str]
    disclaimer: str
    usage: AiUsage


class AiStatusResponse(BaseModel):
    enabled: bool
    disclaimer: str
    disclaimer_sw: str
    usage: AiUsage


class AiBriefingResponse(BaseModel):
    """Figures for the panel's opening view. Codes and numbers only; the
    web panel words them in the chosen language."""

    model_config = ConfigDict(extra="allow")

    scope: Literal["merchant", "super_admin"]
    time_of_day: Literal["morning", "afternoon", "evening"]
    first_name: str | None
    cards: dict[str, Any]
    attention: list[dict[str, Any]]
    truncated: bool
    official_network_status_connected: bool
    usage: AiUsage
    ai_enabled: bool


class NetworkStatus(BaseModel):
    name: str
    status: Literal["operating_normally", "some_failures", "unknown"]


class MerchantPlatformStatusResponse(BaseModel):
    overall: Literal["operating_normally", "some_failures", "partly_unknown", "unknown"]
    networks: list[NetworkStatus]
    checked_at: str
    window_minutes: int
    basis: str
    note: str


class PlatformHealthResponse(BaseModel):
    """Aggregate only; see app/services/platform_health.py for each section."""

    model_config = ConfigDict(extra="allow")

    generated_at: str
    window_minutes: int
    api: dict[str, Any]
    database: dict[str, Any]
    workers: list[dict[str, Any]]
    webhook_delivery: dict[str, Any]
    reconciliation: dict[str, Any]
    providers: dict[str, Any]
    route_controls: dict[str, Any]


# --- Infinity AI Knowledge -------------------------------------------------------

KnowledgeType = Literal["operating_hours", "support_contact", "payment_instructions", "faq", "policy", "other"]
MAX_KNOWLEDGE_TITLE_CHARS = 120
MAX_KNOWLEDGE_CONTENT_CHARS = 2000


class KnowledgeEntryCreate(BaseModel):
    """A fact the business gives InfinityPay AI. `extra="forbid"`: the
    merchant comes from the caller's own membership, never the body."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    entry_type: KnowledgeType
    title: str = Field(..., min_length=1, max_length=MAX_KNOWLEDGE_TITLE_CHARS)
    content: str = Field(..., min_length=1, max_length=MAX_KNOWLEDGE_CONTENT_CHARS)
    customer_visible: bool = True


class KnowledgeEntry(BaseModel):
    id: str
    entry_type: KnowledgeType
    title: str
    content: str
    customer_visible: bool
    created_at: str
    updated_at: str


class KnowledgeListResponse(BaseModel):
    entries: list[KnowledgeEntry]
    limit: int
    can_edit: bool
