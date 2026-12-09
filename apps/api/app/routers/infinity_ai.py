"""InfinityPay AI and platform health endpoints. All read-only.

Merchant (portal session, MERCHANT_ADMIN / MERCHANT_STAFF, the roles that
can already see transactions):

    GET  /v1/merchant/ai/status
    POST /v1/merchant/ai/chat
    GET  /v1/merchant/platform-status     (one word per network, no figures)

Super Admin (require_super_admin: platform role AND, where enforced, MFA):

    GET  /v1/admin/ai/status
    POST /v1/admin/ai/chat                (aggregate health only)
    GET  /v1/admin/platform-health

The merchant a merchant-scope question is about is the caller's own
membership (require_own_merchant_role, which has no super-admin bypass).
The request body has no field that could name another one.

Each chat is audited WITHOUT its text: the scope, the outcome and which
tools ran. Nothing here logs a question, an answer, a phone number or a
tool result.

There is no provider routing control, retry or release here, or anywhere
in InfinityPay AI. See docs/INFINITY_AI.md.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.auth import require_own_merchant_role, require_super_admin
from app.config import get_settings
from app.core.rate_limit import enforce_rate_limit, rate_limit
from app.core.request_ip import client_ip
from app.database.session import get_supabase_admin
from app.schemas.auth import AuthenticatedUser, MerchantMembership
from app.schemas.common import APIResponse
from app.schemas.enums import UserRole
from app.schemas.infinity_ai import (
    AiStatusResponse,
    ChatRequest,
    ChatResponse,
    MerchantPlatformStatusResponse,
    PlatformHealthResponse,
)
from app.services.ai import openai_provider
from app.services.ai.assistant import ChatMessage, ChatOutcome, run_chat
from app.services.ai.language import DISCLAIMERS, SOURCE_LABELS
from app.services.ai.readonly import ReadOnlyClient
from app.services.ai.tools import ToolContext
from app.services.audit import write_audit_log_best_effort
from app.services.platform_health import build_platform_health, merchant_safe_status

logger = logging.getLogger("infinity.ai.router")

merchant_router = APIRouter(prefix="/merchant", tags=["infinity-ai"])
admin_router = APIRouter(prefix="/admin", tags=["infinity-ai"])

_LOOKUP_ROLES = (UserRole.MERCHANT_ADMIN, UserRole.MERCHANT_STAFF)

def _sources(outcome: ChatOutcome) -> list[str]:
    seen: list[str] = []
    labels = SOURCE_LABELS[outcome.language]
    for name in outcome.tools_used:
        label = labels.get(name)
        if label and label not in seen:
            seen.append(label)
    return seen


def _audit(*, scope: str, actor_id, merchant_id, outcome: ChatOutcome, request: Request) -> None:
    write_audit_log_best_effort(
        get_supabase_admin(),
        action=f"ai.{scope}.query",
        resource_type="infinity_ai",
        actor_id=actor_id,
        actor_type="user",
        merchant_id=merchant_id,
        # Never the question or the answer: they can hold a phone number, a
        # customer's name or a reference. Only what happened.
        metadata={
            "status": outcome.status,
            "tools": outcome.tools_used[:10],
            "tool_errors": outcome.tool_errors[:10],
            "blocked_reason": outcome.blocked_reason,
            "provider_error": outcome.provider_error,
            "language": outcome.language,
        },
        ip_address=client_ip(request),
    )


def _limit_per_user(user_id) -> None:
    enforce_rate_limit(
        scope="infinity_ai_chat",
        key=str(user_id),
        limit=get_settings().ai_chat_max_per_minute_per_user,
        window_seconds=60,
        message="Too many questions in a short time. Please wait a minute and try again.",
    )


def _status() -> AiStatusResponse:
    return AiStatusResponse(
        enabled=get_settings().ai_configured, disclaimer=DISCLAIMERS["en"], disclaimer_sw=DISCLAIMERS["sw"]
    )


def _response(outcome: ChatOutcome) -> ChatResponse:
    return ChatResponse(
        reply=outcome.reply,
        status=outcome.status,
        language=outcome.language,
        sources=_sources(outcome),
        disclaimer=DISCLAIMERS[outcome.language],
    )


def _messages(body: ChatRequest) -> list[ChatMessage]:
    return [ChatMessage(role=m.role, content=m.content) for m in body.messages]


# --- merchant -------------------------------------------------------------------


@merchant_router.get("/ai/status", response_model=APIResponse[AiStatusResponse])
def merchant_ai_status(
    _membership: Annotated[MerchantMembership, Depends(require_own_merchant_role(*_LOOKUP_ROLES))],
):
    return APIResponse(data=_status())


@merchant_router.post("/ai/chat", response_model=APIResponse[ChatResponse])
def merchant_ai_chat(
    body: ChatRequest,
    request: Request,
    membership: Annotated[MerchantMembership, Depends(require_own_merchant_role(*_LOOKUP_ROLES))],
    _ip_limit: Annotated[None, Depends(rate_limit(scope="infinity_ai_chat_ip", limit=30, window_seconds=60))],
):
    """Answer one question about the caller's own payments. Read-only."""
    _limit_per_user(membership.user_id)
    ctx = ToolContext(
        db=ReadOnlyClient(get_supabase_admin()),
        scope="merchant",
        merchant_id=membership.merchant_id,
    )
    outcome = run_chat(
        provider=openai_provider.get_ai_provider(),
        ctx=ctx,
        messages=_messages(body),
        max_rounds=get_settings().ai_max_tool_rounds,
        language=body.language,
    )
    _audit(scope="merchant_assistant", actor_id=membership.user_id, merchant_id=membership.merchant_id, outcome=outcome, request=request)
    logger.info("ai_chat scope=merchant status=%s tools=%d", outcome.status, len(outcome.tools_used))
    return APIResponse(
        data=_response(outcome)
    )


@merchant_router.get("/platform-status", response_model=APIResponse[MerchantPlatformStatusResponse])
def merchant_platform_status(
    _membership: Annotated[MerchantMembership, Depends(require_own_merchant_role(*_LOOKUP_ROLES))],
    _ip_limit: Annotated[None, Depends(rate_limit(scope="merchant_platform_status", limit=30, window_seconds=60))],
):
    """One word per payment network, inferred from platform-wide outcomes.
    No figures, infrastructure or configuration."""
    return APIResponse(data=MerchantPlatformStatusResponse(**merchant_safe_status(ReadOnlyClient(get_supabase_admin()))))


# --- super admin --------------------------------------------------------------


@admin_router.get("/ai/status", response_model=APIResponse[AiStatusResponse])
def admin_ai_status(_admin: Annotated[AuthenticatedUser, Depends(require_super_admin)]):
    return APIResponse(data=_status())


@admin_router.post("/ai/chat", response_model=APIResponse[ChatResponse])
def admin_ai_chat(
    body: ChatRequest,
    request: Request,
    admin: Annotated[AuthenticatedUser, Depends(require_super_admin)],
    _ip_limit: Annotated[None, Depends(rate_limit(scope="infinity_ai_admin_chat_ip", limit=30, window_seconds=60))],
):
    """Advisory, aggregate-only health questions. Changes nothing."""
    _limit_per_user(admin.id)
    ctx = ToolContext(db=ReadOnlyClient(get_supabase_admin()), scope="super_admin", merchant_id=None)
    outcome = run_chat(
        provider=openai_provider.get_ai_provider(),
        ctx=ctx,
        messages=_messages(body),
        max_rounds=get_settings().ai_max_tool_rounds,
        language=body.language,
    )
    _audit(scope="admin_assistant", actor_id=admin.id, merchant_id=None, outcome=outcome, request=request)
    logger.info("ai_chat scope=super_admin status=%s tools=%d", outcome.status, len(outcome.tools_used))
    return APIResponse(
        data=_response(outcome)
    )


@admin_router.get("/platform-health", response_model=APIResponse[PlatformHealthResponse])
def admin_platform_health(
    _admin: Annotated[AuthenticatedUser, Depends(require_super_admin)],
    _ip_limit: Annotated[None, Depends(rate_limit(scope="admin_platform_health", limit=60, window_seconds=60))],
):
    """Aggregate platform and provider health with evidence and freshness.
    Status only: there are no routing controls to go with it."""
    return APIResponse(
        data=PlatformHealthResponse(
            **build_platform_health(ReadOnlyClient(get_supabase_admin()), settings=get_settings())
        )
    )
