"""Provider-neutral contract for InfinityPay AI.

Nothing outside openai_provider.py knows which vendor is in use. The
assistant speaks only in these types: tool specs in, text and tool calls
out. Provider history items are opaque dicts so a stateless multi-round
tool loop can replay them exactly as the provider requires.

Mirrors Infinity Billing's app/services/ai/provider.py, trimmed to what
InfinityPay uses (no streaming, embeddings or moderation) and synchronous,
like the rest of this API's routes.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]


@dataclass(frozen=True)
class ToolCall:
    call_id: str
    name: str
    arguments: str


@dataclass
class ProviderTurn:
    """One model round. `history_items` are the provider's own output
    items, appended verbatim before tool results on the next round."""

    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    history_items: list[dict[str, Any]] = field(default_factory=list)


ProviderErrorCode = Literal["not_configured", "auth", "rate_limited", "unavailable", "timeout", "bad_response"]


class AIProviderError(Exception):
    """Any provider failure. `code` is safe to log and return; the message
    never contains credentials or prompt content."""

    def __init__(self, code: ProviderErrorCode, message: str = "") -> None:
        super().__init__(message or code)
        self.code: ProviderErrorCode = code


class AIProvider(ABC):
    name: str
    model: str

    @abstractmethod
    def user_item(self, text: str) -> dict[str, Any]: ...

    @abstractmethod
    def assistant_item(self, text: str) -> dict[str, Any]: ...

    @abstractmethod
    def tool_result_item(self, call: ToolCall, output: str) -> dict[str, Any]: ...

    @abstractmethod
    def generate_response(
        self, *, instructions: str, items: list[dict[str, Any]], tools: list[ToolSpec]
    ) -> ProviderTurn: ...
