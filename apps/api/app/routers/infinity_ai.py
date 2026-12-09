"""InfinityPay AI and platform health endpoints. Read-only, except the
Infinity AI Knowledge editor described below.

Merchant (portal session, MERCHANT_ADMIN / MERCHANT_STAFF, the roles that
can already see transactions):

    GET  /v1/merchant/ai/status
    GET  /v1/merchant/ai/briefing         (today's figures; no AI call)
    POST /v1/merchant/ai/chat
    GET  /v1/merchant/platform-status     (one word per network, no figures)

Infinity AI Knowledge (facts the business gives the assistant). Listing is
open to the same two roles; adding and deleting to MERCHANT_ADMIN only.
These are the only writes in this module, and they never run through the
assistant: the AI reads entries with a read-only tool and cannot change them.

    GET    /v1/merchant/ai/knowledge
    POST   /v1/merchant/ai/knowledge
    DELETE /v1/merchant/ai/knowledge/{entry_id}

Super Admin (require_super_admin: platform role AND, where enforced, MFA):

    GET  /v1/admin/ai/status
    GET  /v1/admin/ai/briefing            (platform aggregates; no AI call)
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
import uuid
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.auth import require_own_merchant_role, require_super_admin
from app.config import get_settings
from app.core.rate_limit import enforce_rate_limit, rate_limit
from app.core.request_ip import client_ip
from app.database.session import get_supabase_admin
from app.schemas.auth import AuthenticatedUser, MerchantMembership
from app.schemas.common import APIResponse
from app.schemas.enums import UserRole
from app.schemas.infinity_ai import (
    AiBriefingResponse,
    AiStatusResponse,
    AiUsage,
    ChatRequest,
    ChatResponse,
    KnowledgeEntry,
    KnowledgeEntryCreate,
    KnowledgeListResponse,
    MerchantPlatformStatusResponse,
    PlatformHealthResponse,
)
from app.services.admin_directory import best_effort_user_profile
from app.services.ai import knowledge, openai_provider
from app.services.ai.assistant import ChatMessage, ChatOutcome, run_chat
from app.services.ai.briefing import admin_briefing, first_name, merchant_briefing
from app.services.ai.language import DISCLAIMERS, SOURCE_LABELS
from app.services.ai.readonly import ReadOnlyClient
from app.services.ai.tools import ToolContext
from app.services.ai.usage import counts_toward_allowance, used_today
from app.services.audit import write_audit_log, write_audit_log_best_effort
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


def _usage(user_id) -> AiUsage:
    return AiUsage(
        used=used_today(get_supabase_admin(), user_id=user_id, now=datetime.now(timezone.utc)),
        limit=get_settings().ai_daily_messages_per_user,
    )


def _check_daily_allowance(user_id) -> AiUsage:
    usage = _usage(user_id)
    if usage.used >= usage.limit:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"You've used today's {usage.limit} InfinityPay AI questions. The allowance resets at "
                "midnight, Dar es Salaam time."
            ),
        )
    return usage


def _status(user_id) -> AiStatusResponse:
    return AiStatusResponse(
        enabled=get_settings().ai_configured,
        disclaimer=DISCLAIMERS["en"],
        disclaimer_sw=DISCLAIMERS["sw"],
        usage=_usage(user_id),
    )


def _response(outcome: ChatOutcome, usage_before: AiUsage) -> ChatResponse:
    counted = counts_toward_allowance({"status": outcome.status, "provider_error": outcome.provider_error})
    return ChatResponse(
        reply=outcome.reply,
        status=outcome.status,
        language=outcome.language,
        sources=_sources(outcome),
        disclaimer=DISCLAIMERS[outcome.language],
        usage=AiUsage(used=usage_before.used + (1 if counted else 0), limit=usage_before.limit),
    )


def _first_name(user_id) -> str | None:
    # The signed-in user's own display name, from their auth profile.
    return first_name(best_effort_user_profile(get_supabase_admin(), user_id).get("full_name"))


def _messages(body: ChatRequest) -> list[ChatMessage]:
    return [ChatMessage(role=m.role, content=m.content) for m in body.messages]


# --- merchant -------------------------------------------------------------------


@merchant_router.get("/ai/status", response_model=APIResponse[AiStatusResponse])
def merchant_ai_status(
    membership: Annotated[MerchantMembership, Depends(require_own_merchant_role(*_LOOKUP_ROLES))],
):
    return APIResponse(data=_status(membership.user_id))


@merchant_router.get("/ai/briefing", response_model=APIResponse[AiBriefingResponse])
def merchant_ai_briefing(
    membership: Annotated[MerchantMembership, Depends(require_own_merchant_role(*_LOOKUP_ROLES))],
    _ip_limit: Annotated[None, Depends(rate_limit(scope="infinity_ai_briefing_ip", limit=30, window_seconds=60))],
):
    """Today's figures for the caller's own business. Read-only, and no
    AI provider call: it works even when the assistant is off."""
    data = merchant_briefing(
        ReadOnlyClient(get_supabase_admin()), merchant_id=str(membership.merchant_id), now=datetime.now(timezone.utc)
    )
    return APIResponse(
        data=AiBriefingResponse(
            **data,
            first_name=_first_name(membership.user_id),
            usage=_usage(membership.user_id),
            ai_enabled=get_settings().ai_configured,
        )
    )


@merchant_router.post("/ai/chat", response_model=APIResponse[ChatResponse])
def merchant_ai_chat(
    body: ChatRequest,
    request: Request,
    membership: Annotated[MerchantMembership, Depends(require_own_merchant_role(*_LOOKUP_ROLES))],
    _ip_limit: Annotated[None, Depends(rate_limit(scope="infinity_ai_chat_ip", limit=30, window_seconds=60))],
):
    """Answer one question about the caller's own payments. Read-only."""
    _limit_per_user(membership.user_id)
    usage = _check_daily_allowance(membership.user_id)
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
        data=_response(outcome, usage)
    )


@merchant_router.get("/platform-status", response_model=APIResponse[MerchantPlatformStatusResponse])
def merchant_platform_status(
    _membership: Annotated[MerchantMembership, Depends(require_own_merchant_role(*_LOOKUP_ROLES))],
    _ip_limit: Annotated[None, Depends(rate_limit(scope="merchant_platform_status", limit=30, window_seconds=60))],
):
    """One word per payment network, inferred from platform-wide outcomes.
    No figures, infrastructure or configuration."""
    return APIResponse(data=MerchantPlatformStatusResponse(**merchant_safe_status(ReadOnlyClient(get_supabase_admin()))))


# --- Infinity AI Knowledge ------------------------------------------------------------


def _entry(row: dict) -> KnowledgeEntry:
    return KnowledgeEntry(
        id=str(row["id"]),
        entry_type=row["entry_type"],
        title=row["title"],
        content=row["content"],
        customer_visible=bool(row.get("customer_visible")),
        created_at=str(row.get("created_at") or ""),
        updated_at=str(row.get("updated_at") or row.get("created_at") or ""),
    )


def _knowledge_audit(*, action: str, membership: MerchantMembership, entry: dict, request: Request) -> None:
    # Id and type only: the title and content are the business's own text
    # and can hold a phone number or a name.
    write_audit_log(
        get_supabase_admin(),
        action=action,
        resource_type="ai_knowledge_entry",
        resource_id=uuid.UUID(str(entry["id"])),
        actor_id=membership.user_id,
        actor_type="user",
        merchant_id=membership.merchant_id,
        metadata={"entry_type": entry.get("entry_type")},
        ip_address=client_ip(request),
    )


@merchant_router.get("/ai/knowledge", response_model=APIResponse[KnowledgeListResponse])
def merchant_ai_knowledge(
    membership: Annotated[MerchantMembership, Depends(require_own_merchant_role(*_LOOKUP_ROLES))],
):
    rows = knowledge.list_entries(get_supabase_admin(), membership.merchant_id)
    return APIResponse(
        data=KnowledgeListResponse(
            entries=[_entry(r) for r in rows],
            limit=knowledge.MAX_ENTRIES,
            can_edit=membership.role == UserRole.MERCHANT_ADMIN,
        )
    )


@merchant_router.post("/ai/knowledge", response_model=APIResponse[KnowledgeEntry], status_code=status.HTTP_201_CREATED)
def merchant_ai_knowledge_create(
    body: KnowledgeEntryCreate,
    request: Request,
    membership: Annotated[MerchantMembership, Depends(require_own_merchant_role(UserRole.MERCHANT_ADMIN))],
    _ip_limit: Annotated[None, Depends(rate_limit(scope="infinity_ai_knowledge_write", limit=30, window_seconds=60))],
):
    try:
        row = knowledge.create_entry(
            get_supabase_admin(), merchant_id=membership.merchant_id, user_id=membership.user_id, body=body
        )
    except knowledge.KnowledgeLimitReached:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"You can keep up to {knowledge.MAX_ENTRIES} entries. Delete one to add another.",
        ) from None
    _knowledge_audit(action="ai.knowledge.created", membership=membership, entry=row, request=request)
    return APIResponse(data=_entry(row))


@merchant_router.delete("/ai/knowledge/{entry_id}", response_model=APIResponse[dict])
def merchant_ai_knowledge_delete(
    entry_id: uuid.UUID,
    request: Request,
    membership: Annotated[MerchantMembership, Depends(require_own_merchant_role(UserRole.MERCHANT_ADMIN))],
    _ip_limit: Annotated[None, Depends(rate_limit(scope="infinity_ai_knowledge_write", limit=30, window_seconds=60))],
):
    deleted = knowledge.delete_entry(get_supabase_admin(), merchant_id=membership.merchant_id, entry_id=entry_id)
    if deleted is None:
        # The same answer for "no such entry" and "another business's entry".
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Entry not found")
    _knowledge_audit(action="ai.knowledge.deleted", membership=membership, entry=deleted, request=request)
    return APIResponse(data={"deleted": True})


# --- super admin --------------------------------------------------------------


@admin_router.get("/ai/status", response_model=APIResponse[AiStatusResponse])
def admin_ai_status(admin: Annotated[AuthenticatedUser, Depends(require_super_admin)]):
    return APIResponse(data=_status(admin.id))


@admin_router.get("/ai/briefing", response_model=APIResponse[AiBriefingResponse])
def admin_ai_briefing(
    admin: Annotated[AuthenticatedUser, Depends(require_super_admin)],
    _ip_limit: Annotated[None, Depends(rate_limit(scope="infinity_ai_admin_briefing_ip", limit=30, window_seconds=60))],
):
    """Platform-wide figures and health for the Super Admin panel.
    Aggregates only, and no AI provider call."""
    data = admin_briefing(ReadOnlyClient(get_supabase_admin()), settings=get_settings(), now=datetime.now(timezone.utc))
    return APIResponse(
        data=AiBriefingResponse(
            **data,
            first_name=_first_name(admin.id),
            usage=_usage(admin.id),
            ai_enabled=get_settings().ai_configured,
        )
    )


@admin_router.post("/ai/chat", response_model=APIResponse[ChatResponse])
def admin_ai_chat(
    body: ChatRequest,
    request: Request,
    admin: Annotated[AuthenticatedUser, Depends(require_super_admin)],
    _ip_limit: Annotated[None, Depends(rate_limit(scope="infinity_ai_admin_chat_ip", limit=30, window_seconds=60))],
):
    """Advisory, aggregate-only health questions. Changes nothing."""
    _limit_per_user(admin.id)
    usage = _check_daily_allowance(admin.id)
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
        data=_response(outcome, usage)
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
