"""OpenAI implementation of AIProvider, over the Responses API.

Stateless: `store: false` and no previous_response_id, so OpenAI is asked
not to retain the conversation, and each round resends the full input.

The API key lives only in the Authorization header of outbound requests.
Errors map to a fixed code; provider response bodies are never logged or
returned, because they can echo the request back.

This module only ever calls api.openai.com (or OPENAI_BASE_URL). It has no
path to a payment provider.
"""

from typing import Any

import httpx

from app.services.ai.provider import (
    AIProvider,
    AIProviderError,
    ProviderTurn,
    ToolCall,
    ToolSpec,
)


def _error_for_status(status: int) -> AIProviderError:
    if status in (401, 403):
        return AIProviderError("auth", f"provider rejected credentials ({status})")
    if status == 429:
        return AIProviderError("rate_limited", "provider rate limit")
    if status >= 500:
        return AIProviderError("unavailable", f"provider error ({status})")
    return AIProviderError("bad_response", f"provider rejected request ({status})")


def _text_of(item: dict[str, Any]) -> str:
    if item.get("type") != "message":
        return ""
    parts = item.get("content") or []
    return "".join(
        str(p.get("text", "")) for p in parts if isinstance(p, dict) and p.get("type") == "output_text"
    )


def turn_from_items(items: list[dict[str, Any]]) -> ProviderTurn:
    turn = ProviderTurn(history_items=list(items))
    for item in items:
        if item.get("type") == "function_call":
            turn.tool_calls.append(
                ToolCall(
                    call_id=str(item.get("call_id", "")),
                    name=str(item.get("name", "")),
                    arguments=str(item.get("arguments") or "{}"),
                )
            )
        else:
            turn.text += _text_of(item)
    return turn


class OpenAIProvider(AIProvider):
    name = "openai"

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str = "https://api.openai.com/v1",
        timeout_seconds: float = 30.0,
        max_output_tokens: int = 900,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.model = model
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds
        self._max_output_tokens = max_output_tokens
        self._transport = transport

    def __repr__(self) -> str:  # never include the key
        return f"OpenAIProvider(model={self.model!r})"

    def user_item(self, text: str) -> dict[str, Any]:
        return {"role": "user", "content": text}

    def assistant_item(self, text: str) -> dict[str, Any]:
        return {"role": "assistant", "content": text}

    def tool_result_item(self, call: ToolCall, output: str) -> dict[str, Any]:
        return {"type": "function_call_output", "call_id": call.call_id, "output": output}

    def _body(self, *, instructions: str, items: list[dict[str, Any]], tools: list[ToolSpec]) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "instructions": instructions,
            "input": items,
            "max_output_tokens": self._max_output_tokens,
            "store": False,
        }
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.parameters,
                    "strict": False,
                }
                for t in tools
            ]
            body["tool_choice"] = "auto"
        return body

    def generate_response(
        self, *, instructions: str, items: list[dict[str, Any]], tools: list[ToolSpec]
    ) -> ProviderTurn:
        try:
            with httpx.Client(
                base_url=self._base_url,
                timeout=httpx.Timeout(self._timeout, connect=10.0),
                headers={"Authorization": f"Bearer {self._api_key}", "Content-Type": "application/json"},
                transport=self._transport,
            ) as client:
                response = client.post(
                    "/responses", json=self._body(instructions=instructions, items=items, tools=tools)
                )
        except httpx.TimeoutException as exc:
            raise AIProviderError("timeout") from exc
        except httpx.HTTPError as exc:
            raise AIProviderError("unavailable", type(exc).__name__) from exc
        if response.status_code >= 400:
            raise _error_for_status(response.status_code)
        try:
            data = response.json()
        except ValueError as exc:
            raise AIProviderError("bad_response", "non-JSON response") from exc
        if not isinstance(data, dict) or data.get("error"):
            raise AIProviderError("bad_response", "response error")
        output = [i for i in (data.get("output") or []) if isinstance(i, dict)]
        return turn_from_items(output)


def get_ai_provider() -> AIProvider | None:
    """The configured provider, or None when InfinityPay AI is off. Tests
    replace this with a fake; nothing here is cached, so a settings change
    takes effect on the next request."""
    from app.config import get_settings

    settings = get_settings()
    if not settings.ai_configured:
        return None
    return OpenAIProvider(
        api_key=settings.openai_api_key.strip(),
        model=settings.ai_model.strip(),
        base_url=settings.openai_base_url,
        timeout_seconds=settings.ai_timeout_seconds,
        max_output_tokens=settings.ai_max_output_tokens,
    )
