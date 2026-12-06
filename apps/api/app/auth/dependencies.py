"""FastAPI auth dependencies.

Building blocks, usable individually or composed by routers:

- get_current_user       verify the Supabase JWT access token
- get_current_user_id    extract the user ID from it
- get_merchant_membership  look up a user's role on a given merchant
- require_role / require_super_admin  enforce roles (JWT-only, dashboard)
- verify_api_key         verify a merchant's own API key (a separate,
                          non-Supabase-Auth credential for server-to-server
                          integrations)
- get_merchant_actor     accept *either* a JWT or an API key, for
                          merchant-scoped routes (merchant_id in the path)
- get_authenticated_caller / authorize_merchant_action  the same, split in
                          two, for flat routes with no merchant_id in the
                          path (merchant_id known only from the body or a
                          fetched row) — see app/routers/payment_links.py

All role lookups query the database (merchant_users / platform_admins) via
the service_role client in app.database.session — never Supabase Auth's
user_metadata or app_metadata, which callers can influence or which aren't
meant to be treated as an authorization source of truth.
"""

import logging
import uuid
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from app.auth.hashing import hash_api_key
from app.auth.jwt import InvalidTokenError, decode_access_token
from app.config import get_settings
from app.core.errors import MfaRequiredError
from app.core.rate_limit import enforce_rate_limit
from app.core.request_ip import client_ip
from app.core.time import utc_now_iso
from app.database.session import get_supabase_admin
from app.schemas.api_keys import scopes_for_key_type
from app.schemas.auth import (
    ApiKeyContext,
    AuthenticatedCaller,
    AuthenticatedUser,
    MerchantActor,
    MerchantMembership,
)
from app.schemas.enums import UserRole
from app.services.crud import execute_maybe_single
from app.services.ip_allowlist import is_ip_allowed
from app.services.security_alerts import notify_security_event

logger = logging.getLogger("infinity.auth")

_bearer_scheme = HTTPBearer(auto_error=False)
_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

# merchants.status values that end a merchant's access outright, as opposed
# to 'pending', which is a business still waiting for review and which must
# keep its portal to finish onboarding.
_BLOCKED_MERCHANT_STATUSES = frozenset({"suspended", "closed"})


def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
) -> AuthenticatedUser:
    """Verify the `Authorization: Bearer <token>` header as a Supabase Auth JWT."""
    if credentials is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing bearer token")

    try:
        claims = decode_access_token(credentials.credentials)
    except InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token"
        ) from exc

    user_id = claims.get("sub")
    if not user_id:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token missing subject claim")

    return AuthenticatedUser(id=user_id, email=claims.get("email"), assurance_level=claims.get("aal"))


def get_current_user_id(
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> uuid.UUID:
    return user.id


def get_merchant_membership(
    merchant_id: uuid.UUID,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> MerchantMembership | None:
    """The caller's active role on `merchant_id`, or None if not a member.

    Expects `merchant_id` as a path parameter on the route this is used in
    (FastAPI resolves it automatically by matching the parameter name).
    """
    supabase = get_supabase_admin()
    data = execute_maybe_single(
        supabase.table("merchant_users")
        .select("role")
        .eq("merchant_id", str(merchant_id))
        .eq("user_id", str(user.id))
        .eq("status", "active")
        .maybe_single()
    )

    if not data:
        return None

    return MerchantMembership(merchant_id=merchant_id, user_id=user.id, role=data["role"])


def is_super_admin(user: AuthenticatedUser) -> bool:
    supabase = get_supabase_admin()
    data = execute_maybe_single(
        supabase.table("platform_admins").select("id").eq("user_id", str(user.id)).maybe_single()
    )
    return bool(data)


def require_role(*allowed_roles: UserRole):
    """Dependency factory enforcing the platform's two access rules at once:
    a super admin may always proceed; otherwise the caller must be an active
    member of `merchant_id` (a path parameter) holding one of `allowed_roles`.
    Mirrors the OR'd RLS policies in supabase/migrations/*_rls_policies.sql.
    """

    def _dependency(
        merchant_id: uuid.UUID,
        user: Annotated[AuthenticatedUser, Depends(get_current_user)],
        # Injected by FastAPI (it keys on the Request annotation, not the
        # default); optional so direct calls keep their old signature.
        request: Request = None,  # type: ignore[assignment]
    ) -> AuthenticatedUser:
        if is_super_admin(user):
            enforce_super_admin_second_factor(user, request)
            return user

        membership = get_merchant_membership(merchant_id, user)
        if membership is None or membership.role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized for this merchant"
            )

        return user

    return _dependency


def require_super_admin(
    request: Request,
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> AuthenticatedUser:
    """For platform-only endpoints with no merchant_id in the path at all.

    Two independent checks, in this order and never collapsed into one:
    the caller must be in platform_admins (the DB role, unchanged), and —
    when REQUIRE_SUPER_ADMIN_MFA is on — must additionally hold an `aal2`
    session. MFA never substitutes for the role check: a second factor
    proves who you are, not what you are allowed to do.

    Enforced here rather than route by route so every current AND future
    /v1/admin endpoint is covered the day it is written. Reads are covered
    too, deliberately: a platform admin session can see every merchant's
    data, so it is worth a second factor even when nothing is being
    changed."""
    if not is_super_admin(user):
        # Someone with a valid session pointing it at the platform
        # surface. Usually harmless, but it is also exactly what a
        # compromised merchant account probing for privilege looks
        # like, so it is worth a record and a deduplicated alert.
        _audit_admin_denial(request=request, user=user, action="super_admin.access_denied")
        notify_security_event(
            get_supabase_admin(),
            event="super_admin.access_denied",
            title="Non-admin attempted platform admin access",
            actor_email=user.email,
            actor_id=user.id,
            ip_address=client_ip(request),
            user_agent=request.headers.get("user-agent"),
            extra={"Path": request.url.path},
            dedupe_key=str(user.id),
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Super admin access required")

    enforce_super_admin_second_factor(user, request)
    return user


def enforce_super_admin_second_factor(user: AuthenticatedUser, request: Request | None = None) -> None:
    """Raise MfaRequiredError if REQUIRE_SUPER_ADMIN_MFA is on and this
    (already confirmed) super admin's session is not aal2.

    Called by require_super_admin AND by every place a super admin is let
    past a merchant-scoped check (require_role, get_merchant_actor,
    authorize_merchant_action). Before 2026-12-06 only the first did, so a
    super admin's password alone - no second factor - could act on any
    merchant through /v1/merchants/{id}/... and the flat routes, which is
    most of what the admin console's second factor was meant to protect.
    """
    if not get_settings().require_super_admin_mfa or user.assurance_level == "aal2":
        return
    path = request.url.path if request is not None else None
    _audit_admin_denial(request=request, user=user)
    notify_security_event(
        get_supabase_admin(),
        event="super_admin.mfa.required_block",
        title="Admin access blocked: second factor missing",
        actor_email=user.email,
        actor_id=user.id,
        ip_address=client_ip(request) if request is not None else None,
        user_agent=request.headers.get("user-agent") if request is not None else None,
        extra={"Path": path or "(merchant-scoped route)", "Assurance level": user.assurance_level or "none"},
        dedupe_key=str(user.id),
    )
    raise MfaRequiredError(
        "Two-factor authentication is required for platform admin access. "
        "Complete the verification step and try again."
    )


def _audit_admin_denial(
    *, request: Request | None, user: AuthenticatedUser, action: str = "super_admin.mfa.required_block"
) -> None:
    """A real admin turned away for want of a second factor is worth a
    record — it is both a legitimate-user-locked-out signal and what a
    stolen-password attempt looks like. Best-effort: never let the audit
    write turn a clean 403 into a 500. Records no token and no code."""
    try:
        get_supabase_admin().table("audit_logs").insert(
            {
                "actor_id": str(user.id),
                "actor_type": "user",
                "action": action,
                "resource_type": "platform_admin",
                "resource_id": str(user.id),
                "ip_address": client_ip(request) if request is not None else None,
                "user_agent": request.headers.get("user-agent") if request is not None else None,
                "metadata": {
                    "path": request.url.path if request is not None else None,
                    "assurance_level": user.assurance_level or "none",
                },
            }
        ).execute()
    except Exception:  # noqa: BLE001, S110 — best-effort audit only
        pass


def verify_api_key(
    request: Request,
    raw_key: Annotated[str | None, Depends(_api_key_header)],
) -> ApiKeyContext:
    """Verify the `X-API-Key` header for merchant-to-InfinityPay server integrations.

    A separate credential from Supabase Auth — used by a merchant's own
    backend calling the InfinityPay API directly, not by apps/web.

    Also enforces the merchant's suspended-API-access kill switch and (for
    `live` keys with ip_whitelist_enabled=true) IP allowlist — see
    app/services/api_access.py and app/services/ip_allowlist.py — and
    records last_used_at/last_used_ip on the key. A rejection still writes
    an api_request_logs row and an audit_logs entry before raising, so it
    shows up in the merchant/Super Admin API Logs and audit trail, not
    silently.
    """
    if not raw_key:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing API key")

    if raw_key.startswith("pk_"):
        # The public half identifies a key; it never authorizes one. Said
        # plainly because the usual cause is a partner pasting the wrong
        # half of the pair, and "invalid key" would send them hunting for
        # a problem that is not there.
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="A public key cannot authenticate requests. Use your secret key (sk_live_… or sk_test_…).",
        )

    supabase = get_supabase_admin()
    data = execute_maybe_single(
        supabase.table("api_keys")
        .select("id, merchant_id, environment, status, scopes, key_type, ip_whitelist_enabled")
        .eq("hashed_key", hash_api_key(raw_key))
        .eq("status", "active")
        .maybe_single()
    )
    ip = client_ip(request)

    if not data:
        _write_auth_audit_log(supabase, request=request, ip=ip, action="api_key.auth_failed")
        # Wrong keys are cheap to generate, so failures are capped per
        # IP. Applied only on the failure path: a working integration
        # never reaches it, and a script guessing keys hits it fast.
        enforce_rate_limit(
            scope="api_key_auth_failed", key=ip or "unknown", limit=20, window_seconds=300
        )
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or revoked API key")

    merchant = execute_maybe_single(
        supabase.table("merchants")
        .select("api_access_suspended, status")
        .eq("id", data["merchant_id"])
        .maybe_single()
    )
    # Two separate ways to be shut out, and the account-level one used to
    # be missing. Until 2026-10-11 this checked only api_access_suspended,
    # so a merchant a Super Admin had **suspended** kept collecting money
    # through their API key: the portal refused them, every session route
    # refused them, and the one path that actually moves customers' money
    # let them through. Suspension has to mean suspended everywhere.
    #
    # Checked against production when this was added: 23 merchants hold an
    # active key and every one of them was status='active', so nothing
    # working was cut off by closing this.
    suspended_account = bool(merchant) and merchant.get("status") != "active"
    if merchant and (merchant.get("api_access_suspended") or suspended_account):
        _log_api_request(
            supabase,
            merchant_id=data["merchant_id"],
            api_key_id=data["id"],
            environment=data["environment"],
            request=request,
            status_code=status.HTTP_403_FORBIDDEN,
            ip=ip,
        )
        _write_auth_audit_log(
            supabase,
            request=request,
            ip=ip,
            action="api_key.auth_failed_suspended",
            merchant_id=data["merchant_id"],
            api_key_id=data["id"],
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "This merchant's account is not active"
                if suspended_account
                else "This merchant's API access has been suspended"
            ),
        )

    if data["environment"] == "live" and not is_ip_allowed(
        supabase,
        merchant_id=uuid.UUID(data["merchant_id"]),
        api_key_id=uuid.UUID(data["id"]),
        environment="live",
        ip=ip,
        ip_whitelist_enabled=bool(data.get("ip_whitelist_enabled")),
    ):
        _log_api_request(
            supabase,
            merchant_id=data["merchant_id"],
            api_key_id=data["id"],
            environment=data["environment"],
            request=request,
            status_code=status.HTTP_403_FORBIDDEN,
            ip=ip,
        )
        _write_auth_audit_log(
            supabase,
            request=request,
            ip=ip,
            action="ip_allowlist.rejected",
            merchant_id=data["merchant_id"],
            api_key_id=data["id"],
        )
        notify_security_event(
            supabase,
            event="api_key.ip_allowlist_rejected",
            title="Live API key used from an unapproved IP",
            ip_address=ip,
            user_agent=request.headers.get("user-agent"),
            extra={"Path": request.url.path, "Environment": data["environment"]},
            dedupe_key=f"{data['id']}:{ip}",
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Request rejected: this IP address is not on the merchant's approved allowlist",
        )

    # Per-key throughput, independent of the per-IP endpoint limits: one
    # merchant's runaway integration must not consume the budget of
    # every other caller sharing an egress address, and a key used from
    # many IPs is still one key.
    enforce_rate_limit(
        scope="api_key_requests", key=str(data["id"]), limit=120, window_seconds=60
    )

    try:
        supabase.table("api_keys").update({"last_used_at": utc_now_iso(), "last_used_ip": ip}).eq(
            "id", data["id"]
        ).execute()
    except Exception:  # noqa: BLE001, S110 — never let usage tracking fail the request
        pass

    # A key may only act on the scopes its own type can hold.
    #
    # Creation already refuses a mismatch, so in a healthy database this
    # changes nothing. It is here for the rows where creation was not the
    # last word: rotation used to mint the replacement without carrying
    # key_type over, leaving a 'standard' row holding payout scopes, and
    # any future path that writes a key - a backfill, a support fix, a
    # migration - gets the same check for free. Enforcing it at
    # authentication means a drifted row cannot act on the scopes it
    # should never have had, whatever put them there.
    #
    # Narrowing, never widening: the key gets the intersection, so this
    # can only ever remove a permission.
    allowed = set(scopes_for_key_type(data.get("key_type") or "standard"))
    granted = list(data.get("scopes") or [])
    permitted = [s for s in granted if s in allowed]
    if len(permitted) != len(granted):
        logger.warning(
            "api_key_scope_mismatch id=%s key_type=%s dropped=%s",
            data["id"],
            data.get("key_type"),
            sorted(set(granted) - allowed),
        )
    data = {**data, "scopes": permitted}

    context = ApiKeyContext(
        **{k: v for k, v in data.items() if k not in ("ip_whitelist_enabled", "key_type")}
    )
    # Picked up by ApiRequestLogMiddleware (app/middleware/api_request_log.py)
    # after the response completes — this dependency itself only handles
    # the rejection-path logs above, since those happen before a response
    # exists to log the status of.
    request.state.api_key_context = context
    request.state.client_ip = ip
    return context


def _log_api_request(
    supabase,
    *,
    merchant_id: str,
    api_key_id: str,
    environment: str,
    request: Request,
    status_code: int,
    ip: str | None,
) -> None:
    """Best-effort — a logging failure must never break the actual
    request. The success-path equivalent (every request, not just
    rejections) is ApiRequestLogMiddleware; this one call site exists
    because a rejection happens inside this dependency, before the
    middleware's own after-response hook would otherwise see which
    merchant/key it was for."""
    try:
        supabase.table("api_request_logs").insert(
            {
                "merchant_id": merchant_id,
                "api_key_id": api_key_id,
                "environment": environment,
                "method": request.method,
                "path": request.url.path,
                "status_code": status_code,
                "ip_address": ip,
            }
        ).execute()
    except Exception:  # noqa: BLE001, S110
        pass


def _write_auth_audit_log(
    supabase,
    *,
    request: Request,
    ip: str | None,
    action: str,
    merchant_id: str | None = None,
    api_key_id: str | None = None,
) -> None:
    """Best-effort audit trail entry for an API-key auth event (failed
    authentication, a suspended-merchant attempt, or a rejected IP) —
    separate from _log_api_request (api_request_logs, the per-request usage
    log): this is the compliance-facing audit_logs table, keyed by
    action/actor rather than by request."""
    try:
        supabase.table("audit_logs").insert(
            {
                "actor_type": "api_key",
                "merchant_id": merchant_id,
                "action": action,
                "resource_type": "api_key",
                "resource_id": api_key_id,
                "ip_address": ip,
                "user_agent": request.headers.get("user-agent"),
            }
        ).execute()
    except Exception:  # noqa: BLE001, S110
        pass


def _coalesce_api_key(
    api_key: str | None, credentials: HTTPAuthorizationCredentials | None
) -> str | None:
    """API keys arrive either as `X-API-Key: <key>` or, per the public docs'
    `Authorization: Bearer <secret key>` convention, as a bearer token.

    A bearer token is treated as an API key only when it carries one of
    InfinityPay's own key prefixes, so a Supabase JWT is never mistaken for
    a key or vice versa:

      sk_live_ / sk_test_   the current secret key
      inf_                  keys issued before the pk/sk pair existed, which
                            keep working unchanged

    `pk_` is deliberately absent. A public key is an identifier, not a
    credential, and is rejected explicitly below rather than being allowed
    to fail as a mismatched hash — a partner who wires up the wrong half of
    the pair should be told exactly that.
    """
    candidate = api_key or (credentials.credentials if credentials else None)
    if not candidate:
        return None
    if candidate.startswith(("sk_live_", "sk_test_", "inf_")):
        return candidate
    if candidate.startswith("pk_"):
        # Returned as the key so verify_api_key can reject it with a
        # specific message; it can never match a stored hash.
        return candidate
    return None


def require_api_key_scope(caller: AuthenticatedCaller | MerchantActor, *scopes: str) -> None:
    """Enforce a scope requirement on an API-key caller. No-ops for
    actor_type == "user" — dashboard JWT sessions already passed a role
    check and scopes are an API-key-only concept per the spec that
    introduced them. Call after get_authenticated_caller/get_merchant_actor,
    same style as authorize_merchant_action.
    """
    if caller.actor_type != "api_key":
        return
    if not scopes or set(scopes).issubset(caller.scopes):
        return
    missing = ", ".join(sorted(set(scopes) - set(caller.scopes)))
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN, detail=f"API key missing required scope: {missing}"
    )


def require_dashboard_session(caller: AuthenticatedCaller | MerchantActor, *, action: str) -> None:
    """Refuse an API key outright. For routes only a person may take.

    Some routes are closed to API keys by holding a scope that nothing
    can grant. That works, but it is a property of a tuple in
    app/schemas/api_keys.py rather than of the route, and it fails open:
    add the scope to the grantable list by accident - a plausible edit,
    since the list is where you go to add scopes - and the route silently
    reopens to every key that asks for it.

    This states the rule where the rule applies. Legacy withdrawals spend
    the merchant's Collections balance and are approved by a human; the
    Payout Wallet API is the programmatic path, and it draws on a
    separate, prefunded pot precisely so that a leaked key cannot reach
    the rest of a merchant's money.
    """
    if caller.actor_type != "api_key":
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=(
            f"{action} is not available to API keys. Sign in to the dashboard, "
            "or use the Payout Wallet API (POST /v1/payouts) for programmatic payouts."
        ),
    )


def reject_api_keys(action: str):
    """Dependency form of require_dashboard_session, for routes whose
    other dependencies would otherwise answer first.

    require_dashboard_session is called inside a handler, so it runs after
    request-body validation and after every dependency has resolved. On a
    route that also depends on a bearer token, an API-key caller therefore
    got "Missing bearer token" - true, but it reads as "your credential
    expired" rather than "this route is not for keys", and a partner
    debugging it will go looking for a token they are not supposed to
    have. As a dependency declared first, this answers first.
    """

    def _dependency(api_key: Annotated[str | None, Depends(_api_key_header)] = None) -> None:
        if api_key:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"{action} is not available to API keys. Sign in to the dashboard, "
                    "or use the Payout Wallet API (POST /v1/payouts) for programmatic payouts."
                ),
            )

    return _dependency


def get_merchant_actor(*allowed_roles: UserRole):
    """Dependency factory, mirroring require_role but accepting *either* an
    `X-API-Key` OR a Supabase dashboard JWT — whichever is present.

    Used by the handful of endpoints (initiating a collection, disbursement,
    payment link, or invoice) that a merchant's own backend can call
    directly with an API key, not only from the dashboard. An API key is
    always merchant-scoped (it's only ever issued to MERCHANT_ADMIN/DEVELOPER
    in the first place — see app/routers/merchant_portal.py::create_my_api_key)
    so `allowed_roles` is enforced on the JWT path only; a super admin always
    passes either way.
    """

    def _dependency(
        request: Request,
        merchant_id: uuid.UUID,
        api_key: Annotated[str | None, Depends(_api_key_header)] = None,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)] = None,
    ) -> MerchantActor:
        resolved_api_key = _coalesce_api_key(api_key, credentials)
        if resolved_api_key:
            key_context = verify_api_key(request, resolved_api_key)
            if key_context.merchant_id != merchant_id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN, detail="API key does not belong to this merchant"
                )
            return MerchantActor(
                merchant_id=merchant_id, actor_type="api_key", actor_id=key_context.id, scopes=key_context.scopes
            )

        if credentials:
            user = get_current_user(credentials)
            if is_super_admin(user):
                enforce_super_admin_second_factor(user, request)
                return MerchantActor(merchant_id=merchant_id, actor_type="user", actor_id=user.id)

            membership = get_merchant_membership(merchant_id, user)
            if membership is None or (allowed_roles and membership.role not in allowed_roles):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized for this merchant"
                )
            return MerchantActor(merchant_id=merchant_id, actor_type="user", actor_id=user.id)

        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Provide an X-API-Key header or a bearer token"
        )

    return _dependency


def get_own_merchant(
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> MerchantMembership:
    """Resolves the caller's own merchant purely from their active
    merchant_users membership — for /v1/merchant/* routes only, which take
    no merchant_id in the path or request body at all (unlike every other
    router, which is either nested under /v1/merchants/{merchant_id}/... or
    flat with merchant_id in the body/query).

    No super-admin bypass, unlike require_role/get_merchant_actor:
    /v1/merchant/* is a merchant-dashboard-only surface for a merchant's own
    team; super-admin tooling stays on /v1/merchants/{id}/....

    404, not 403, when there's no active membership — this deliberately
    signals "no merchant resource exists for you" (e.g. signed up but not
    yet linked to a real merchant) rather than "you exist here but aren't
    allowed," which is what 403 would imply.

    Assumes at most one active membership per user_id, matching the current
    onboarding flow (exactly one merchant per signup). If a user is ever
    allowed to belong to multiple merchants, this needs a merchant selector
    instead of resolving implicitly to the first active row.

    A suspended or closed business is refused here, for every /v1/merchant/*
    route at once. Until 2026-10-11 the only gate was
    require_approved_merchant on the write paths, so a merchant a Super
    Admin had suspended still had a working portal: every read page loaded
    and only the buttons failed. Suspension has to end the session, not
    just the actions.

    'pending' is deliberately still allowed through. A business that has
    signed up and is waiting for review uses this same surface to see its
    own status and finish onboarding, and blocking it here would lock every
    new signup out of the portal.
    """
    supabase = get_supabase_admin()
    result = (
        supabase.table("merchant_users")
        .select("merchant_id, role")
        .eq("user_id", str(user.id))
        .eq("status", "active")
        .execute()
    )
    rows = result.data or []
    if not rows:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="No merchant account found for this user"
        )

    row = rows[0]
    merchant_id = uuid.UUID(row["merchant_id"])

    merchant = execute_maybe_single(
        supabase.table("merchants").select("status").eq("id", str(merchant_id)).maybe_single()
    )
    merchant_status = merchant.get("status") if merchant else None
    if merchant_status in _BLOCKED_MERCHANT_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"This business account has been {merchant_status}. Contact InfinityPay "
                "support if you believe this is a mistake."
            ),
        )

    return MerchantMembership(
        merchant_id=merchant_id, user_id=user.id, role=UserRole(row["role"])
    )


def require_own_merchant_role(*allowed_roles: UserRole):
    """Like require_role, but for /v1/merchant/* — merchant_id is resolved
    from the caller's own membership (get_own_merchant), never a path
    parameter. No super-admin bypass — see get_own_merchant's docstring."""

    def _dependency(
        membership: Annotated[MerchantMembership, Depends(get_own_merchant)],
    ) -> MerchantMembership:
        if allowed_roles and membership.role not in allowed_roles:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized for this action")
        return membership

    return _dependency


def get_authenticated_caller(
    request: Request,
    api_key: Annotated[str | None, Depends(_api_key_header)] = None,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)] = None,
) -> AuthenticatedCaller:
    """Like get_merchant_actor, but for *flat* routes with no merchant_id
    path segment (e.g. POST /v1/payment-links) — the target merchant isn't
    known yet at auth time. Pass the result to authorize_merchant_action()
    once it is (from the request body, or a row fetched by ID).
    """
    resolved_api_key = _coalesce_api_key(api_key, credentials)
    if resolved_api_key:
        key_context = verify_api_key(request, resolved_api_key)
        return AuthenticatedCaller(
            actor_type="api_key",
            actor_id=key_context.id,
            merchant_id=key_context.merchant_id,
            scopes=key_context.scopes,
            environment=key_context.environment,
        )

    if credentials:
        user = get_current_user(credentials)
        return AuthenticatedCaller(actor_type="user", actor_id=user.id, user=user)

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED, detail="Provide an X-API-Key header or a bearer token"
    )


def authorize_merchant_action(
    caller: AuthenticatedCaller, merchant_id: uuid.UUID, *allowed_roles: UserRole
) -> None:
    """Check a get_authenticated_caller() result against a merchant_id that's
    only known after the fact. Raises 403 if not authorized. Mirrors
    get_merchant_actor's rules: an API key must belong to the merchant; a
    user must be a super admin or an active member holding one of
    allowed_roles (no roles given -> any active membership suffices).
    """
    if caller.actor_type == "api_key":
        if caller.merchant_id != merchant_id:
            # A live key reaching for a merchant it does not own. This is
            # the clean signal for an insecure-direct-object-reference
            # attempt: the key authenticated fine, so this is not a typo in
            # a credential — something walked an id it was not given.
            #
            # It can also be an integrator looping over their own ids with
            # the wrong key, which is why it is deduplicated per key rather
            # than alerting on every request, and why the wording says
            # attempted rather than accusing anyone.
            _notify_cross_merchant_denied(
                actor="api_key",
                actor_id=caller.actor_id,
                owns=caller.merchant_id,
                attempted=merchant_id,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="API key does not belong to this merchant"
            )
        return

    assert caller.user is not None  # guaranteed by get_authenticated_caller for actor_type == "user"

    if is_super_admin(caller.user):
        enforce_super_admin_second_factor(caller.user)
        return

    membership = get_merchant_membership(merchant_id, caller.user)
    if membership is None or (allowed_roles and membership.role not in allowed_roles):
        # Only a complete absence of membership is reported. Holding the
        # wrong *role* inside a merchant you legitimately belong to is an
        # everyday permissions miss - staff hitting an admin-only screen -
        # and alerting on it would bury the case that matters.
        if membership is None:
            _notify_cross_merchant_denied(
                actor="user",
                actor_id=caller.user.id,
                owns=None,
                attempted=merchant_id,
                actor_email=caller.user.email,
            )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Not authorized for this merchant")


def _notify_cross_merchant_denied(
    *,
    actor: str,
    actor_id: uuid.UUID | str | None,
    owns: uuid.UUID | None,
    attempted: uuid.UUID,
    actor_email: str | None = None,
) -> None:
    """Report an attempt to act on a merchant the caller has no claim to.

    Never raises: an authorization decision has already been made and must
    not be changed, delayed or turned into a 500 by a notification. The
    403 is raised by the caller regardless of what happens here.

    Deliberately carries no customer data and no key material - the actor
    id, the merchant actually held, and the merchant reached for. That is
    enough to tell a looping integrator from someone walking ids, and
    nothing in it is useful to an attacker who later reads the mailbox.
    """
    try:
        notify_security_event(
            get_supabase_admin(),
            event="merchant.cross_access_denied",
            title="Attempt to act on another merchant",
            actor_email=actor_email,
            actor_id=actor_id,
            extra={
                "Actor type": actor,
                "Merchant held": str(owns) if owns else "none",
                "Merchant attempted": str(attempted),
            },
            # Per actor and target: one integrator looping over ids raises
            # one alert, not one per request, while a different target from
            # the same actor is still news.
            dedupe_key=f"{actor_id}:{attempted}",
        )
    except Exception:
        logger.warning("cross_merchant_denial_alert_failed", exc_info=True)
