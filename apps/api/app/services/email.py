"""Transactional email via Resend. RESEND_API_KEY is backend/Railway-only
— apps/web never reads it (nothing in apps/web ever imports this module or
its config). See docs/email-delivery.md.

Every send — success or failure — is logged to email_deliveries
(app/routers/*.py never writes that table directly). send_email() itself
never swallows a failure: it always raises EmailDeliveryError. Individual
send_*_email() functions below decide for themselves whether that should
propagate (invite, invoice — the parent action shouldn't claim success if
the email never went out) or be swallowed (receipt, welcome, inquiry,
password reset — a courtesy/notification email must never break the real
operation it's attached to, and password reset specifically must never
let a caller distinguish "no such account" from "email provider down").
"""

import base64
import logging
import uuid
from decimal import Decimal
from typing import Any

import httpx
import resend
from supabase import Client

from app.config import get_settings
from app.core.errors import EmailDeliveryError
from app.services.community_invite import (
    community_invite_url,
    email_invite_html,
    email_invite_text,
)
from app.services.crud import execute_maybe_single, insert_row
from app.services.merchant_notifications import (
    get_notification_settings,
    notification_recipient,
)
from app.services.payment_links import build_public_url

logger = logging.getLogger("infinity.email")


def send_email(
    *,
    to: str | list[str],
    subject: str,
    html: str,
    sender: str,
    reply_to: str | None = None,
    attachments: list[tuple[str, bytes]] | None = None,
    text: str | None = None,
) -> str:
    """Sends one email through Resend. Returns the provider's message id
    (empty string if Resend didn't return one). Raises EmailDeliveryError
    on any failure — a missing API key, a rejected send, or the request
    itself failing outright. Never logs the API key; the raw exception is
    logged server-side only (not included in the message raised, which is
    safe to surface to a merchant).

    `attachments` is a list of (filename, raw bytes); this base64-encodes
    them for Resend. Resend caps a message at 40MB total, so callers that
    can produce something large must bound it themselves.

    `text` is the plain-text alternative part. Optional, so every existing
    caller sends exactly what it sent before; when given, a client that
    cannot or will not render HTML shows this instead."""
    settings = get_settings()
    if not settings.resend_api_key:
        raise EmailDeliveryError("Email delivery is not configured yet.")

    resend.api_key = settings.resend_api_key
    # Resend takes an array either way. Normalising here means callers can
    # pass one address or several without each of them re-deriving this.
    recipients = [to] if isinstance(to, str) else list(to)
    params: dict[str, Any] = {"from": sender, "to": recipients, "subject": subject, "html": html}
    if reply_to:
        params["reply_to"] = reply_to
    if text:
        params["text"] = text
    if attachments:
        # Resend takes attachment content base64-encoded. Passed as
        # (filename, bytes) so callers never have to know that.
        params["attachments"] = [
            {"filename": filename, "content": base64.b64encode(content).decode("ascii")}
            for filename, content in attachments
        ]

    try:
        result = resend.Emails.send(params)
    except Exception:
        logger.exception("Resend send failed (to=%s, subject=%s)", ", ".join(recipients), subject)
        raise EmailDeliveryError("Couldn't send the email — the email provider rejected the request.") from None

    if isinstance(result, dict):
        return result.get("id") or ""
    return getattr(result, "id", "") or ""


def _log_delivery(
    client: Client,
    *,
    merchant_id: str | None,
    email_type: str,
    related_resource_type: str | None,
    related_resource_id: str | None,
    recipient_email: str,
    sender_email: str,
    subject: str,
    status: str,
    provider_message_id: str | None = None,
    error_message: str | None = None,
) -> dict:
    """Writes one email_deliveries row. Never passed a token, link, or any
    other secret — only metadata safe for Super Admin review. Callers must
    never put a raw invite/reset link or token into `subject` or any other
    argument here."""
    return insert_row(
        client,
        "email_deliveries",
        {
            "merchant_id": merchant_id,
            "email_type": email_type,
            "related_resource_type": related_resource_type,
            "related_resource_id": related_resource_id,
            "recipient_email": recipient_email,
            "sender_email": sender_email,
            "subject": subject,
            "provider": "resend",
            "provider_message_id": provider_message_id,
            "status": status,
            "error_message": error_message,
        },
    )


def batch_latest_email_deliveries(
    client: Client, *, related_resource_type: str, related_resource_ids: set[str], email_type: str | None = None
) -> dict[str, dict]:
    """resource_id -> its most recent email_deliveries row — for Super
    Admin list views that show delivery status alongside the resource
    (e.g. an invoice's Sent column). A resource can have more than one
    delivery attempt (retries after a failure); only the latest matters
    for a summary view.

    `email_type` narrows to one email type — needed wherever a single
    resource can have more than one *kind* of email attached to it (e.g. a
    disbursement gets both "withdrawal_request_notification" and
    "withdrawal_success"): without it, "latest across all types" could
    quietly show the wrong email's status. Every existing caller (invoices,
    one email type per invoice) is unaffected by this being optional."""
    if not related_resource_ids:
        return {}
    query = (
        client.table("email_deliveries")
        .select("*")
        .eq("related_resource_type", related_resource_type)
        .in_("related_resource_id", list(related_resource_ids))
    )
    if email_type is not None:
        query = query.eq("email_type", email_type)
    rows = query.order("created_at", desc=True).execute().data or []
    latest: dict[str, dict] = {}
    for row in rows:
        resource_id = row["related_resource_id"]
        if resource_id not in latest:
            latest[resource_id] = row
    return latest


def _money(value: object, currency: str) -> str:
    amount = Decimal(str(value))
    return f"{currency} {amount:,.2f}"


def _mask_identifier(value: str) -> str:
    """•••• 1234 — same convention as apps/web's maskAccountIdentifier
    (lib/format.ts), so a withdrawal destination looks the same whether a
    merchant sees it in the portal or the CEO sees it in an email. Never
    used for anything that needs to stay fully hidden (this still reveals
    the last 4 digits) — just enough to identify an account without
    emailing the full number."""
    value = value.strip()
    if len(value) <= 4:
        return value
    return f"•••• {value[-4:]}"


# --- shared branded template shell ------------------------------------------


# Brand colours for every template below. They are written inline as
# literal hexes rather than pulled from the app's CSS tokens because an
# email client has no CSS variables and most strip <style> blocks
# entirely, so the colour has to sit on each element.
#
# That is also how they went stale: when the app moved to the navy/teal
# theme, the old brand green survived here in 16 separate literals and
# the welcome email kept sending it for months. Nothing pointed at one
# place and nothing checked. tests/test_email_brand_colours.py now fails
# if a retired colour reappears anywhere in this file.
#
#   #1e3a5f  brand ink    header band, buttons, links, rules, amounts
#   #6b7280  muted text   labels and secondary copy
#
# Retired, never to come back: #04332a and #5f6b68 (pre-theme green).
_BRAND_INK = "#1e3a5f"
_BRAND_MUTED = "#6b7280"


def _email_shell(*, body_html: str) -> str:
    """Wraps `body_html` in the InfinityPay branded header/footer
    every transactional email shares — dark green header band (the
    wordmark alone; the infinity mark was dropped from the brand lockup),
    white content area, light-gray footer with a help-contact
    line and "Powered by InfinityPay". Table-based HTML with inline
    styles throughout — the only layout approach that renders consistently
    across real email clients (Gmail, Outlook, Apple Mail strip <style>
    blocks and most CSS unless it's inline). The header band sets both the
    CSS background-color AND the legacy bgcolor HTML attribute — Outlook
    desktop's Word-based rendering engine ignores CSS background-color on
    table cells entirely. Never references the Material Symbols icon font
    used elsewhere in the app — it is unsupported in email, which is why
    this header is plain text rather than an icon."""
    settings = get_settings()
    return f"""\
<!doctype html>
<html>
  <body style="margin:0;padding:0;background-color:#f4f4f5;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:#f4f4f5;padding:32px 16px;">
      <tr>
        <td align="center">
          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:520px;background-color:#ffffff;border-radius:12px;overflow:hidden;">
            <tr>
              <td bgcolor="{_BRAND_INK}" style="background-color:{_BRAND_INK};padding:24px 28px;">
                <span style="font-size:18px;font-weight:700;color:#ffffff;vertical-align:middle;">InfinityPay</span>
              </td>
            </tr>
            <tr>
              <td style="padding:28px;">
                {body_html}
                <p style="margin:28px 0 0;font-size:13px;color:{_BRAND_MUTED};">Need help? Reach us at <a href="mailto:{settings.email_reply_to}" style="color:{_BRAND_INK};">{settings.email_reply_to}</a>.</p>
              </td>
            </tr>
            <tr>
              <td style="padding:16px 28px;background-color:#f9fafb;text-align:center;">
                <p style="margin:0;font-size:12px;color:#9ca3af;">Powered by InfinityPay</p>
              </td>
            </tr>
          </table>
        </td>
      </tr>
    </table>
  </body>
</html>
"""


def _cta_button(url: str, label: str) -> str:
    return f"""
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:20px 0 8px;">
      <tr>
        <td align="center">
          <a href="{url}" style="display:inline-block;background-color:{_BRAND_INK};color:#ffffff;font-size:15px;font-weight:600;text-decoration:none;padding:14px 32px;border-radius:8px;">{label}</a>
        </td>
      </tr>
    </table>
    <p style="margin:8px 0 0;font-size:12px;color:#9ca3af;text-align:center;word-break:break-all;">Or copy this link: <a href="{url}" style="color:{_BRAND_INK};">{url}</a></p>
    """


# --- 1. Invoice payment request (existing) ----------------------------------


def _render_invoice_email_html(*, merchant: dict, invoice: dict, items: list[dict], payment_url: str) -> str:
    business_name = merchant.get("business_name") or "Your merchant"
    customer_name = invoice.get("customer_name") or "Customer"
    currency = invoice.get("currency") or "TZS"
    total_amount = invoice.get("total_amount")
    due_date = invoice.get("due_date")
    notes = invoice.get("notes")

    item_rows = "".join(
        f"""
        <tr>
          <td style="padding:10px 0;border-bottom:1px solid #e5e7eb;font-size:14px;color:#1f2937;">{item.get("description", "")}</td>
          <td style="padding:10px 0;border-bottom:1px solid #e5e7eb;font-size:14px;color:#6b7280;text-align:center;">{item.get("quantity", "")}</td>
          <td style="padding:10px 0;border-bottom:1px solid #e5e7eb;font-size:14px;color:#1f2937;text-align:right;">{_money(item.get("unit_price", 0), currency)}</td>
        </tr>"""
        for item in items
    )
    items_table = (
        f"""
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:20px 0;">
          <tr>
            <th style="text-align:left;font-size:12px;color:#6b7280;text-transform:uppercase;letter-spacing:0.05em;padding-bottom:8px;border-bottom:2px solid #1e3a5f;">Description</th>
            <th style="text-align:center;font-size:12px;color:#6b7280;text-transform:uppercase;letter-spacing:0.05em;padding-bottom:8px;border-bottom:2px solid #1e3a5f;">Qty</th>
            <th style="text-align:right;font-size:12px;color:#6b7280;text-transform:uppercase;letter-spacing:0.05em;padding-bottom:8px;border-bottom:2px solid #1e3a5f;">Unit Price</th>
          </tr>
          {item_rows}
        </table>"""
        if items
        else ""
    )
    due_date_row = (
        f"""
        <tr>
          <td style="padding:6px 0;font-size:14px;color:#6b7280;">Due date</td>
          <td style="padding:6px 0;font-size:14px;color:#1f2937;text-align:right;">{due_date}</td>
        </tr>"""
        if due_date
        else ""
    )
    notes_block = f"""<p style="margin:16px 0 0;font-size:13px;color:#6b7280;">{notes}</p>""" if notes else ""

    body = f"""
    <p style="margin:0 0 4px;font-size:13px;font-weight:600;color:#6b7280;text-transform:uppercase;letter-spacing:0.05em;">Payment Request</p>
    <h1 style="margin:0 0 20px;font-size:20px;color:#1f2937;">Invoice {invoice.get("invoice_number", "")} from {business_name}</h1>
    <p style="margin:0 0 20px;font-size:14px;color:#374151;">Hi {customer_name},</p>
    <p style="margin:0 0 20px;font-size:14px;color:#374151;">{business_name} has sent you an invoice via InfinityPay. You can review the details below and pay securely online.</p>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:#f9fafb;border-radius:8px;padding:16px;margin:0 0 8px;">
      <tr>
        <td style="padding:6px 16px;font-size:14px;color:#6b7280;">Amount due</td>
        <td style="padding:6px 16px;font-size:20px;font-weight:700;color:#1e3a5f;text-align:right;">{_money(total_amount, currency)}</td>
      </tr>
      {due_date_row}
    </table>
    {items_table}
    {notes_block}
    {_cta_button(payment_url, "Pay Now")}
    <p style="margin:16px 0 0;font-size:13px;color:#6b7280;">Questions about this invoice? Contact {business_name} directly.</p>
    """
    return _email_shell(body_html=body)


def send_invoice_email(
    client: Client, *, merchant: dict, invoice: dict, items: list[dict], payment_url: str
) -> dict:
    """Sends the invoice payment-request email and always records an
    email_deliveries row, success or failure. Raises EmailDeliveryError
    (after logging the failure) if the send didn't go through — callers
    (the "send invoice" endpoints) must never mark an invoice SENT unless
    this returns normally.

    Caller's responsibility: invoice["customer_email"] must already be
    present — this function doesn't validate that (it's a business rule
    the router enforces before generating a payment link at all)."""
    settings = get_settings()
    recipient = invoice["customer_email"]
    business_name = merchant.get("business_name") or "Your merchant"
    subject = f"Invoice from {business_name} via InfinityPay"
    sender = settings.invoice_email_from
    html = _render_invoice_email_html(merchant=merchant, invoice=invoice, items=items, payment_url=payment_url)

    try:
        message_id = send_email(to=recipient, subject=subject, html=html, sender=sender, reply_to=settings.email_reply_to)
    except EmailDeliveryError as exc:
        _log_delivery(
            client,
            merchant_id=merchant.get("id"),
            email_type="invoice_payment_request",
            related_resource_type="invoice",
            related_resource_id=invoice.get("id"),
            recipient_email=recipient,
            sender_email=sender,
            subject=subject,
            status="failed",
            error_message=str(exc),
        )
        raise

    return _log_delivery(
        client,
        merchant_id=merchant.get("id"),
        email_type="invoice_payment_request",
        related_resource_type="invoice",
        related_resource_id=invoice.get("id"),
        recipient_email=recipient,
        sender_email=sender,
        subject=subject,
        status="sent",
        provider_message_id=message_id or None,
    )


# --- 2. Staff / developer invite ---------------------------------------------


def send_staff_invite_email(
    client: Client, *, merchant: dict, invited_email: str, invited_role: str, accept_url: str
) -> dict:
    """Sends the branded staff-invite email carrying a Supabase-generated
    invite link (see app/routers/merchant_portal.py::create_my_merchant_user,
    which calls auth.admin.generate_link(type="invite") instead of
    invite_user_by_email — generate_link creates the same kind of invite
    without Supabase sending its own unbranded email). Raises
    EmailDeliveryError on failure (not swallowed) — an admin who invited a
    teammate needs to know the invite didn't actually go out, the same
    fail-closed reasoning as send_invoice_email. The accept_url itself is
    never written to email_deliveries (only the subject/recipient/status
    are)."""
    settings = get_settings()
    business_name = merchant.get("business_name") or "your merchant account"
    role_label = invited_role.replace("_", " ").title()
    subject = "You're invited to InfinityPay Merchant Portal"
    sender = settings.email_from

    body = f"""
    <h1 style="margin:0 0 20px;font-size:20px;color:#1f2937;">You're invited to join {business_name}</h1>
    <p style="margin:0 0 16px;font-size:14px;color:#374151;">You've been invited to the InfinityPay Merchant Portal as <strong>{role_label}</strong> for <strong>{business_name}</strong>.</p>
    <p style="margin:0 0 16px;font-size:14px;color:#374151;">Accept the invitation below to set your password and get started.</p>
    {_cta_button(accept_url, "Accept Invitation")}
    <p style="margin:16px 0 0;font-size:12px;color:#9ca3af;">This invite link expires after a limited time — if it's expired, ask an admin at {business_name} to send a new one.</p>
    """
    html = _email_shell(body_html=body)

    try:
        message_id = send_email(to=invited_email, subject=subject, html=html, sender=sender, reply_to=settings.email_reply_to)
    except EmailDeliveryError as exc:
        _log_delivery(
            client,
            merchant_id=merchant.get("id"),
            email_type="staff_invite",
            related_resource_type="merchant",
            related_resource_id=merchant.get("id"),
            recipient_email=invited_email,
            sender_email=sender,
            subject=subject,
            status="failed",
            error_message=str(exc),
        )
        raise

    return _log_delivery(
        client,
        merchant_id=merchant.get("id"),
        email_type="staff_invite",
        related_resource_type="merchant",
        related_resource_id=merchant.get("id"),
        recipient_email=invited_email,
        sender_email=sender,
        subject=subject,
        status="sent",
        provider_message_id=message_id or None,
    )


# --- 3. Password reset --------------------------------------------------------


def auth_link_for(result: Any, *, redirect_to: str, link_type: str = "recovery") -> str:
    """Builds the link we actually email, pointing straight at our own page
    with the token as a query parameter.

    Used by every link we generate ourselves: password reset
    (`recovery`), signup email verification (`signup`) and the Super Admin
    email correction (`magiclink`). Measured against production Supabase
    on 2026-10-16, all three return a usable `hashed_token` and all three
    confirm the address when it is redeemed.

    `action_link` — Supabase's own `/auth/v1/verify?...` URL — is what this
    used to send, and it has two failure modes that both end with a reset
    page showing "this link is invalid or has expired" while Supabase
    itself reported no error at all:

    **The token rides back in a URL fragment.** Verify redirects to
    `redirect_to#access_token=...`, and a fragment does not survive a
    further redirect. Any hop between that redirect and the page — apex
    to www, http to https, a trailing slash — silently drops it, and the
    page loads with nothing in the URL to exchange.

    **A link scanner spends it first.** The token is consumed by fetching
    the URL, so Apple Mail, Outlook and corporate filters that prefetch
    links burn it before the recipient taps anything. The first real click
    then finds it already used.

    `hashed_token` avoids both. It goes in a query parameter, which every
    redirect preserves, and it is only spent when the page's own JavaScript
    calls verifyOtp — a scanner that fetches the URL gets HTML and runs
    nothing, leaving the token intact. The browser side already handles
    this shape (apps/web/src/lib/auth/recovery-link.ts's `token_hash`
    branch); this is the sender finally using it.

    Falls back to `action_link` if Supabase ever stops returning a hashed
    token, since a link with a known weakness still beats no link at all.
    """
    hashed_token = getattr(result.properties, "hashed_token", None)
    if not hashed_token:
        return result.properties.action_link
    separator = "&" if "?" in redirect_to else "?"
    return f"{redirect_to}{separator}token_hash={hashed_token}&type={link_type}"


def send_password_reset_email(client: Client, *, email: str, redirect_to: str) -> dict | None:
    """Generates a Supabase recovery link (auth.admin.generate_link, which
    does not send Supabase's own email) and sends our branded reset email
    via Resend. Returns None — logging nothing and raising nothing — if no
    Supabase Auth account exists for this email, or if the send fails for
    any other reason: POST /v1/auth/forgot-password (the only caller)
    always returns the exact same generic response either way, so this
    function's job is to never let that endpoint observe a difference
    between "no such account" and "email provider down" (account
    enumeration prevention). The reset link/token itself is never passed
    to _log_delivery or logged anywhere."""
    try:
        result = client.auth.admin.generate_link(
            {"type": "recovery", "email": email, "options": {"redirect_to": redirect_to}}
        )
    except Exception:  # noqa: BLE001 — "no such account" and any other Supabase
        # failure must be indistinguishable to the caller (account enumeration
        # prevention), so every exception type is swallowed identically here.
        return None

    reset_url = auth_link_for(result, redirect_to=redirect_to)
    settings = get_settings()
    subject = "Reset your InfinityPay password"
    sender = settings.email_from

    body = f"""
    <h1 style="margin:0 0 20px;font-size:20px;color:#1f2937;">Reset your password</h1>
    <p style="margin:0 0 16px;font-size:14px;color:#374151;">We received a request to reset the password for your InfinityPay account.</p>
    {_cta_button(reset_url, "Reset Password")}
    <p style="margin:16px 0 0;font-size:13px;color:#6b7280;">If you did not request this, you can ignore this email.</p>
    """
    html = _email_shell(body_html=body)

    try:
        message_id = send_email(to=email, subject=subject, html=html, sender=sender, reply_to=settings.email_reply_to)
    except EmailDeliveryError as exc:
        _log_delivery(
            client,
            merchant_id=None,
            email_type="password_reset",
            related_resource_type=None,
            related_resource_id=None,
            recipient_email=email,
            sender_email=sender,
            subject=subject,
            status="failed",
            error_message=str(exc),
        )
        return None

    return _log_delivery(
        client,
        merchant_id=None,
        email_type="password_reset",
        related_resource_type=None,
        related_resource_id=None,
        recipient_email=email,
        sender_email=sender,
        subject=subject,
        status="sent",
        provider_message_id=message_id or None,
    )


def send_email_verification_email(client: Client, *, email: str, action_link: str) -> dict | None:
    """Sends the "confirm your email address" link for the combined merchant
    signup (app/services/onboarding.py::signup_merchant). Best-effort —
    never raises: the account + onboarding submission already exist by the
    time this is called, and the merchant can request a fresh link from the
    "check your email" screen. NOT the approval/welcome email — that only
    goes out after Super Admin approval (send_merchant_welcome_email). The
    verification link/token is never passed to _log_delivery or logged."""
    settings = get_settings()
    subject = "Confirm your email address"
    sender = settings.email_from

    body = f"""
    <h1 style="margin:0 0 20px;font-size:20px;color:#1f2937;">Confirm your email address</h1>
    <p style="margin:0 0 16px;font-size:14px;color:#374151;">Thanks for signing up with InfinityPay. Confirm your
    email address to finish creating your merchant account.</p>
    {_cta_button(action_link, "Confirm email address")}
    <p style="margin:16px 0 0;font-size:13px;color:#6b7280;">After you confirm, our team reviews your business details
    and will approve your account or contact you if we need anything else. You'll be able to sign in once your account
    is approved.</p>
    """
    html = _email_shell(body_html=body)

    try:
        message_id = send_email(to=email, subject=subject, html=html, sender=sender, reply_to=settings.email_reply_to)
    except EmailDeliveryError as exc:
        _log_delivery(
            client,
            merchant_id=None,
            email_type="email_verification",
            related_resource_type=None,
            related_resource_id=None,
            recipient_email=email,
            sender_email=sender,
            subject=subject,
            status="failed",
            error_message=str(exc),
        )
        return None

    return _log_delivery(
        client,
        merchant_id=None,
        email_type="email_verification",
        related_resource_type=None,
        related_resource_id=None,
        recipient_email=email,
        sender_email=sender,
        subject=subject,
        status="sent",
        provider_message_id=message_id or None,
    )


# --- 4. Payment receipt -------------------------------------------------------


def _resolve_collection_customer_email(client: Client, collection: dict) -> tuple[str | None, str | None]:
    """collections has no customer_email column of its own (only
    customer_phone — USSD/STK/wallet-push collections are inherently
    phone-first). An email exists for a collection either because it came
    in through a payment_links or invoices row that captured one, or
    because the caller (merchant portal "Request Collection", or an API
    key) supplied customer_email directly on the push/QR/hosted-checkout
    request — see create_processing_collection's _build_initiation_metadata,
    which stores that straight into collection.metadata.customer_email
    since collections has nowhere else to put it.
    Returns (customer_email, payment_link_public_slug) — the slug (when
    available) is what lets the receipt email link back to the existing
    public receipt page; a collection with no linked payment link has no
    working receipt URL to link to, so the email is sent with the receipt
    details inline and no button rather than a broken link."""
    payment_link_id = collection.get("payment_link_id")
    if payment_link_id:
        link = execute_maybe_single(
            client.table("payment_links").select("customer_email, public_slug").eq("id", payment_link_id).maybe_single()
        )
        if link and link.get("customer_email"):
            return link["customer_email"], link.get("public_slug")

    invoice_id = collection.get("invoice_id")
    if invoice_id:
        invoice = execute_maybe_single(
            client.table("invoices").select("customer_email").eq("id", invoice_id).maybe_single()
        )
        if invoice and invoice.get("customer_email"):
            return invoice["customer_email"], None

    metadata_email = (collection.get("metadata") or {}).get("customer_email")
    if metadata_email:
        return metadata_email, None

    return None, None


def send_payment_receipt_email(client: Client, *, merchant: dict, transaction: dict, collection: dict) -> dict | None:
    """Best-effort — never raises. Called right after a collection is
    genuinely settled (app/services/collections.py::_apply_collection_success,
    which itself wraps this call in try/except for defense in depth) —
    a receipt email failing to send must never fail the payment itself.
    Returns None (logging the failure) rather than raising."""
    settings = get_settings()
    if not settings.send_customer_receipt_emails:
        return None

    customer_email, public_slug = _resolve_collection_customer_email(client, collection)
    if not customer_email:
        return None

    business_name = merchant.get("business_name") or "Merchant"
    merchant_code = merchant.get("merchant_code")
    currency = transaction.get("currency") or collection.get("currency") or "TZS"
    amount = transaction.get("gross_amount") or collection.get("amount")
    receipt_number = f"RCPT-{str(collection['id']).replace('-', '')[-8:].upper()}"
    subject = "Your payment receipt from InfinityPay"
    sender = settings.email_from

    receipt_link_block = ""
    if public_slug:
        receipt_url = f"{settings.app_url}/pay/{public_slug}/receipt/{collection['id']}"
        receipt_link_block = _cta_button(receipt_url, "Download Receipt")

    rows = "".join(
        f"""
        <tr>
          <td style="padding:6px 0;font-size:14px;color:#6b7280;">{label}</td>
          <td style="padding:6px 0;font-size:14px;color:#1f2937;text-align:right;">{value}</td>
        </tr>"""
        for label, value in [
            ("Receipt No.", receipt_number),
            ("Merchant", business_name),
            ("Merchant ID", merchant_code or "—"),
            ("Payment Method", collection.get("method") or "—"),
            ("Transaction ID", transaction.get("id") or "—"),
            ("Provider Reference", collection.get("provider_reference") or collection.get("provider_transid") or "—"),
            ("Merchant Reference", collection.get("merchant_reference") or "—"),
            # Not every billing system can recover a service from this, so
            # it is offered as a support reference, never promised as more.
            ("Payment reference / Kumbukumbu ya malipo", collection.get("recovery_reference")),
            ("Date", collection.get("completed_at") or ""),
            ("Status", "Successful"),
        ]
        if value
    )

    recovery_note = ""
    if collection.get("recovery_reference"):
        recovery_note = (
            '<p style="margin:16px 0 0;font-size:13px;color:#6b7280;">'
            "Keep the payment reference above. If the service you paid for has not started, "
            "give it to the business you paid, or use it on their &ldquo;Already paid&rdquo; "
            "screen if they offer one.<br>"
            "Hifadhi kumbukumbu ya malipo hapo juu. Ikiwa huduma haijawashwa, tumia kumbukumbu "
            "hii kwenye &lsquo;Nimeshalipa&rsquo; ikiwa mfumo wako unaruhusu, au wasiliana na mtoa huduma."
            "</p>"
        )

    body = f"""
    <p style="margin:0 0 4px;font-size:13px;font-weight:600;color:#6b7280;text-transform:uppercase;letter-spacing:0.05em;">Payment Receipt</p>
    <h1 style="margin:0 0 20px;font-size:20px;color:#1f2937;">Payment received — thank you</h1>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:#f9fafb;border-radius:8px;padding:16px;margin:0 0 16px;">
      <tr>
        <td style="padding:6px 16px;font-size:14px;color:#6b7280;">Amount paid</td>
        <td style="padding:6px 16px;font-size:20px;font-weight:700;color:#1e3a5f;text-align:right;">{_money(amount, currency)}</td>
      </tr>
    </table>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
      {rows}
    </table>
    {recovery_note}
    {receipt_link_block}
    """
    html = _email_shell(body_html=body)

    try:
        message_id = send_email(to=customer_email, subject=subject, html=html, sender=sender, reply_to=settings.email_reply_to)
    except EmailDeliveryError as exc:
        _log_delivery(
            client,
            merchant_id=merchant.get("id"),
            email_type="payment_receipt",
            related_resource_type="collection",
            related_resource_id=collection.get("id"),
            recipient_email=customer_email,
            sender_email=sender,
            subject=subject,
            status="failed",
            error_message=str(exc),
        )
        return None

    return _log_delivery(
        client,
        merchant_id=merchant.get("id"),
        email_type="payment_receipt",
        related_resource_type="collection",
        related_resource_id=collection.get("id"),
        recipient_email=customer_email,
        sender_email=sender,
        subject=subject,
        status="sent",
        provider_message_id=message_id or None,
    )


# --- 5. Inquiry notification (to CEO) -----------------------------------------


def send_inquiry_notification_email(client: Client, *, inquiry: dict) -> dict | None:
    """Best-effort — never raises. Called after the inquiry row is already
    committed (app/routers/public_inquiries.py) — the inquiry must never
    be lost just because the notification email failed."""
    settings = get_settings()
    if not settings.ceo_emails:
        return None

    subject = "New InfinityPay inquiry received"
    sender = settings.email_from
    rows = "".join(
        f"""
        <tr>
          <td style="padding:6px 0;font-size:14px;color:#6b7280;">{label}</td>
          <td style="padding:6px 0;font-size:14px;color:#1f2937;text-align:right;">{value}</td>
        </tr>"""
        for label, value in [
            ("Name", inquiry.get("full_name")),
            ("Business", inquiry.get("business_name") or "—"),
            ("Email", inquiry.get("email")),
            ("Phone", inquiry.get("phone") or "—"),
            ("Source", inquiry.get("source") or "—"),
            ("Submitted", inquiry.get("created_at") or ""),
        ]
        if value
    )
    message = inquiry.get("message") or ""

    body = f"""
    <h1 style="margin:0 0 20px;font-size:20px;color:#1f2937;">New inquiry received</h1>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 16px;">
      {rows}
    </table>
    <p style="margin:0 0 4px;font-size:12px;font-weight:600;color:#6b7280;text-transform:uppercase;letter-spacing:0.05em;">Message</p>
    <p style="margin:0;font-size:14px;color:#374151;white-space:pre-wrap;">{message}</p>
    """
    html = _email_shell(body_html=body)

    try:
        message_id = send_email(to=settings.ceo_emails, subject=subject, html=html, sender=sender, reply_to=settings.email_reply_to)
    except EmailDeliveryError as exc:
        _log_delivery(
            client,
            merchant_id=None,
            email_type="inquiry_notification",
            related_resource_type="inquiry",
            related_resource_id=inquiry.get("id"),
            recipient_email=", ".join(settings.ceo_emails),
            sender_email=sender,
            subject=subject,
            status="failed",
            error_message=str(exc),
        )
        return None

    return _log_delivery(
        client,
        merchant_id=None,
        email_type="inquiry_notification",
        related_resource_type="inquiry",
        related_resource_id=inquiry.get("id"),
        recipient_email=", ".join(settings.ceo_emails),
        sender_email=sender,
        subject=subject,
        status="sent",
        provider_message_id=message_id or None,
    )


# --- 6. Merchant welcome -------------------------------------------------------


_WELCOME_SERVICES = [
    "Request collections",
    "Generate payment links",
    "Create invoices",
    "Integrate your website, mobile app, or e-commerce/web app using API credentials",
    "Track your wallet ledger",
    "Request withdrawals",
]


def send_merchant_welcome_email(client: Client, *, merchant: dict, portal_url: str) -> dict | None:
    """Best-effort — never raises. Called once a merchant's onboarding is
    approved (app/services/onboarding.py::approve_onboarding_submission),
    wrapped in try/except there for defense in depth — a welcome email
    failing to send must never fail the approval itself.

    Always sent to the merchant's own contact_email — never
    settings.ceo_email, which is reserved for internal notifications (see
    send_merchant_signup_notification_email below, and
    send_withdrawal_request_notification_email). If contact_email is
    missing, this never falls back to any other address — it logs and
    stops. No email_deliveries row is written for that case (its
    recipient_email column is NOT NULL, and nothing was actually
    attempted) — the logger line plus the caller's own audit log entry
    (app/services/onboarding.py::approve_onboarding_submission) are the
    durable record instead."""
    recipient = merchant.get("contact_email")
    if not recipient:
        logger.warning(
            "Merchant welcome email not sent: merchant email missing. merchant_id=%s", merchant.get("id")
        )
        return None

    settings = get_settings()
    business_name = merchant.get("business_name") or "there"
    merchant_code = merchant.get("merchant_code")
    subject = "Your InfinityPay account has been approved"
    sender = settings.email_from
    # After approval has committed - this function is only called from
    # the end of approve_onboarding_submission. Sent to the same one
    # recipient as before (the business's contact_email); nobody else is
    # added to receive the invitation.
    community_url = community_invite_url()

    services_list = "".join(
        f'<li style="margin:0 0 6px;font-size:14px;color:#374151;">{service}</li>' for service in _WELCOME_SERVICES
    )
    merchant_id_row = (
        f"""
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:#f9fafb;border-radius:8px;padding:16px;margin:0 0 16px;">
          <tr>
            <td style="padding:6px 16px;font-size:14px;color:#6b7280;">Your Merchant ID</td>
            <td style="padding:6px 16px;font-size:16px;font-weight:700;color:#1e3a5f;text-align:right;font-family:monospace;">{merchant_code}</td>
          </tr>
        </table>"""
        if merchant_code
        else ""
    )

    body = f"""
    <h1 style="margin:0 0 20px;font-size:20px;color:#1f2937;">Welcome to InfinityPay, {business_name}!</h1>
    <p style="margin:0 0 16px;font-size:14px;color:#374151;">Your account is approved and ready to go.</p>
    {merchant_id_row}
    <p style="margin:0 0 8px;font-size:13px;font-weight:600;color:#6b7280;text-transform:uppercase;letter-spacing:0.05em;">With InfinityPay you can</p>
    <ul style="margin:0 0 8px;padding-left:20px;">
      {services_list}
    </ul>
    {_cta_button(portal_url, "Open Merchant Portal")}
    {email_invite_html(community_url, ink=_BRAND_INK) if community_url else ""}
    """
    html = _email_shell(body_html=body)
    text = _welcome_text(
        business_name=business_name,
        merchant_code=merchant_code,
        portal_url=portal_url,
        community_url=community_url,
        reply_to=settings.email_reply_to,
    )

    try:
        message_id = send_email(
            to=recipient, subject=subject, html=html, sender=sender, reply_to=settings.email_reply_to, text=text
        )
    except EmailDeliveryError as exc:
        _log_delivery(
            client,
            merchant_id=merchant.get("id"),
            email_type="merchant_welcome",
            related_resource_type="merchant",
            related_resource_id=merchant.get("id"),
            recipient_email=recipient,
            sender_email=sender,
            subject=subject,
            status="failed",
            error_message=str(exc),
        )
        return None

    return _log_delivery(
        client,
        merchant_id=merchant.get("id"),
        email_type="merchant_welcome",
        related_resource_type="merchant",
        related_resource_id=merchant.get("id"),
        recipient_email=recipient,
        sender_email=sender,
        subject=subject,
        status="sent",
        provider_message_id=message_id or None,
    )


def _welcome_text(
    *,
    business_name: str,
    merchant_code: str | None,
    portal_url: str,
    community_url: str | None,
    reply_to: str,
) -> str:
    """Plain-text alternative of the welcome email: the same content as
    the HTML, nothing more, so neither part says something the other
    does not."""
    lines = [
        f"Welcome to InfinityPay, {business_name}!",
        "",
        "Your account is approved and ready to go.",
    ]
    if merchant_code:
        lines.append(f"Your Merchant ID: {merchant_code}")
    lines += ["", "With InfinityPay you can:"]
    lines += [f"- {service}" for service in _WELCOME_SERVICES]
    lines += ["", f"Open Merchant Portal: {portal_url}"]
    if community_url:
        lines += ["", email_invite_text(community_url)]
    lines += ["", f"Need help? Reach us at {reply_to}.", "", "Powered by InfinityPay"]
    return "\n".join(lines)


# --- 6b. New merchant signup notification (to CEO) ------------------------------


def send_merchant_signup_notification_email(
    client: Client,
    *,
    merchant: dict,
    contact_name: str | None = None,
    nature_of_business: str | None = None,
    business_category: str | None = None,
    business_location: str | None = None,
    nida_masked: str | None = None,
    tin_number: str | None = None,
    submitted_at: str | None = None,
) -> dict | None:
    """Best-effort — never raises. Called right after a *new* onboarding
    submission is created (app/services/onboarding.py::create_merchant_onboarding,
    the fresh-signup path only — a resubmission after rejection/
    info-requested isn't a new merchant, so it doesn't fire this again).

    Distinct from send_merchant_welcome_email above and never to be
    confused with it: this one always goes to settings.ceo_email (an
    internal notification), never to the merchant; the welcome email
    always goes to the merchant's own contact_email, never to
    settings.ceo_email. Keeping them as two separate functions, each
    hardcoded to its own recipient source, is deliberate — it's what
    makes it structurally impossible for a future edit to one to
    accidentally redirect the other's mail.

    Status is always "Pending Review" — this only ever fires the moment a
    submission is created, which is the one point in its lifecycle where
    that's guaranteed true (see AccountStatus.PENDING_VERIFICATION, the
    fixed initial review_status _submission_data sets)."""
    settings = get_settings()
    if not settings.ceo_emails:
        return None

    business_name = merchant.get("business_name") or "A merchant"
    merchant_code = merchant.get("merchant_code")
    contact_email = merchant.get("contact_email") or "—"
    contact_phone = merchant.get("contact_phone")
    subject = "New merchant signup submitted"
    sender = settings.email_from
    review_url = f"{settings.app_url}/super-admin/onboarding"

    business_type = ", ".join(v for v in (nature_of_business, business_category) if v) or None

    rows: list[tuple[str, str]] = [
        ("Business", business_name),
        ("Contact person", contact_name or "—"),
        ("Merchant email", contact_email),
        ("Phone number", contact_phone or "—"),
        ("NIDA number", nida_masked or "—"),
        ("TIN", tin_number or "—"),
        ("Business type/category", business_type or "—"),
        ("Business location", business_location or "—"),
        ("Submitted", submitted_at or "—"),
        ("Merchant ID", merchant_code or "—"),
        ("Status", "Pending Review"),
    ]
    rows_html = "".join(
        f"""
        <tr>
          <td style="padding:6px 0;font-size:14px;color:#6b7280;">{label}</td>
          <td style="padding:6px 0;font-size:14px;color:#1f2937;text-align:right;">{value}</td>
        </tr>"""
        for label, value in rows
    )

    body = f"""
    <p style="margin:0 0 4px;font-size:13px;font-weight:600;color:#6b7280;text-transform:uppercase;letter-spacing:0.05em;">New Merchant Signup</p>
    <h1 style="margin:0 0 20px;font-size:20px;color:#1f2937;">{business_name} submitted an application</h1>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
      {rows_html}
    </table>
    <p style="margin:16px 0 0;font-size:13px;color:#6b7280;">Supporting KYC documents (TIN certificate, business licence, etc.) are collected offline by InfinityPay if needed.</p>
    {_cta_button(review_url, "Review Submission")}
    """
    html = _email_shell(body_html=body)

    try:
        message_id = send_email(
            to=settings.ceo_emails, subject=subject, html=html, sender=sender, reply_to=settings.email_reply_to
        )
    except EmailDeliveryError as exc:
        _log_delivery(
            client,
            merchant_id=merchant.get("id"),
            email_type="merchant_signup_notification",
            related_resource_type="merchant",
            related_resource_id=merchant.get("id"),
            recipient_email=", ".join(settings.ceo_emails),
            sender_email=sender,
            subject=subject,
            status="failed",
            error_message=str(exc),
        )
        return None

    return _log_delivery(
        client,
        merchant_id=merchant.get("id"),
        email_type="merchant_signup_notification",
        related_resource_type="merchant",
        related_resource_id=merchant.get("id"),
        recipient_email=", ".join(settings.ceo_emails),
        sender_email=sender,
        subject=subject,
        status="sent",
        provider_message_id=message_id or None,
    )


# --- 7. Withdrawal request notification (to CEO) -------------------------------


def send_withdrawal_request_notification_email(
    client: Client, *, merchant: dict, disbursement: dict, available_balance: Decimal | None = None
) -> dict | None:
    """Best-effort — never raises. Called right after a withdrawal request
    row is inserted (app/services/disbursements.py::execute_disbursement,
    itself wrapped in try/except there for defense in depth) — the request
    is already saved by the time this runs, so a failed notification must
    never be mistaken for a failed withdrawal request."""
    settings = get_settings()
    # Deliberately NOT gated by send_withdrawal_request_emails any more.
    # Every withdrawal now reaches this point only after the merchant has
    # verified an emailed OTP, and it then sits unpaid until a Super Admin
    # acts — so this is the one message telling a human there is something
    # to approve. Suppressing it to save email volume would strand real
    # withdrawals. An unset CEO_EMAIL still skips it: nowhere to send.
    if not settings.ceo_emails:
        return None

    business_name = merchant.get("business_name") or "A merchant"
    merchant_code = merchant.get("merchant_code")
    amount = disbursement.get("amount")
    currency = disbursement.get("currency") or "TZS"
    subject = f"New withdrawal request from {business_name}"
    sender = settings.email_from
    review_url = f"{settings.app_url}/super-admin/withdrawals"

    destination_identifier = disbursement.get("destination_identifier") or ""
    masked_destination = _mask_identifier(destination_identifier) if destination_identifier else "—"
    bank_name = disbursement.get("bank_name")
    destination_label = f"{bank_name} — {masked_destination}" if bank_name else masked_destination
    method = (disbursement.get("method") or "").replace("_", " ").title() or "—"
    status_label = (disbursement.get("status") or "").replace("_", " ").title() or "—"

    rows: list[tuple[str, str]] = [
        ("Merchant", business_name),
        ("Merchant ID", merchant_code or "—"),
        ("Amount", _money(amount, currency)),
        ("Method", method),
        ("Destination", destination_label),
        ("Requested", disbursement.get("initiated_at") or ""),
        ("Status", status_label),
    ]
    if available_balance is not None:
        rows.append(("Available Balance", _money(available_balance, currency)))

    rows_html = "".join(
        f"""
        <tr>
          <td style="padding:6px 0;font-size:14px;color:#6b7280;">{label}</td>
          <td style="padding:6px 0;font-size:14px;color:#1f2937;text-align:right;">{value}</td>
        </tr>"""
        for label, value in rows
        if value
    )

    body = f"""
    <p style="margin:0 0 4px;font-size:13px;font-weight:600;color:#6b7280;text-transform:uppercase;letter-spacing:0.05em;">Withdrawal Request</p>
    <h1 style="margin:0 0 20px;font-size:20px;color:#1f2937;">New withdrawal request from {business_name}</h1>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
      {rows_html}
    </table>
    {_cta_button(review_url, "Review Withdrawal")}
    """
    html = _email_shell(body_html=body)

    try:
        message_id = send_email(
            to=settings.ceo_emails, subject=subject, html=html, sender=sender, reply_to=settings.email_reply_to
        )
    except EmailDeliveryError as exc:
        _log_delivery(
            client,
            merchant_id=merchant.get("id"),
            email_type="withdrawal_request_notification",
            related_resource_type="disbursement",
            related_resource_id=disbursement.get("id"),
            recipient_email=", ".join(settings.ceo_emails),
            sender_email=sender,
            subject=subject,
            status="failed",
            error_message=str(exc),
        )
        return None

    return _log_delivery(
        client,
        merchant_id=merchant.get("id"),
        email_type="withdrawal_request_notification",
        related_resource_type="disbursement",
        related_resource_id=disbursement.get("id"),
        recipient_email=", ".join(settings.ceo_emails),
        sender_email=sender,
        subject=subject,
        status="sent",
        provider_message_id=message_id or None,
    )


def send_auto_withdrawal_notification_email(
    client: Client, *, merchant: dict, disbursement: dict
) -> dict | None:
    """Tell an operator that a withdrawal was paid without them.

    The complement of send_withdrawal_request_notification_email above.
    That message says there is something to approve and its button says
    "Review Withdrawal", which for an automatic payout sends a human to a
    queue the payout is no longer in — it asks them to approve money that
    has already gone. This one is written in the past tense and carries
    the three things that answer "why did this not need me?": the policy
    version in force, the decision code, and the amount.

    Best-effort — never raises. The payout is committed by the time this
    runs, so a failed notification must never be mistaken for a failed
    payout. An unset CEO_EMAIL skips it: nowhere to send.
    """
    settings = get_settings()
    if not settings.ceo_emails:
        return None

    business_name = merchant.get("business_name") or "A merchant"
    merchant_code = merchant.get("merchant_code")
    amount = disbursement.get("amount")
    currency = disbursement.get("currency") or "TZS"
    subject = f"Withdrawal paid automatically — {business_name}"
    sender = settings.email_from
    review_url = f"{settings.app_url}/super-admin/withdrawals"

    destination_identifier = disbursement.get("destination_identifier") or ""
    masked_destination = _mask_identifier(destination_identifier) if destination_identifier else "—"
    bank_name = disbursement.get("bank_name")
    destination_label = f"{bank_name} — {masked_destination}" if bank_name else masked_destination
    method = (disbursement.get("method") or "").replace("_", " ").title() or "—"
    status_label = (disbursement.get("status") or "").replace("_", " ").title() or "—"
    policy_version = disbursement.get("auto_policy_version")

    rows: list[tuple[str, str]] = [
        ("Merchant", business_name),
        ("Merchant ID", merchant_code or "—"),
        ("Amount", _money(amount, currency)),
        ("Method", method),
        ("Destination", destination_label),
        ("Requested", disbursement.get("initiated_at") or ""),
        ("Status", status_label),
        ("Provider Reference", disbursement.get("provider_reference") or "—"),
        # Which policy let this through, so the decision is answerable
        # months later without opening the database.
        ("Automation Policy", f"v{policy_version}" if policy_version is not None else "—"),
        ("Decision", disbursement.get("auto_decision_code") or "—"),
    ]

    rows_html = "".join(
        f"""
        <tr>
          <td style="padding:6px 0;font-size:14px;color:#6b7280;">{label}</td>
          <td style="padding:6px 0;font-size:14px;color:#1f2937;text-align:right;">{value}</td>
        </tr>"""
        for label, value in rows
        if value
    )

    # No "Review Withdrawal" button: there is nothing to decide. The link
    # is there because an operator who thinks this is wrong needs to get
    # to the queue, and it says so.
    body = f"""
    <p style="margin:0 0 4px;font-size:13px;font-weight:600;color:#6b7280;text-transform:uppercase;letter-spacing:0.05em;">Automatic Withdrawal</p>
    <h1 style="margin:0 0 8px;font-size:20px;color:#1f2937;">{_money(amount, currency)} paid to {business_name}</h1>
    <p style="margin:0 0 20px;font-size:14px;color:#6b7280;">
      This withdrawal met the automatic processing limits, so it was sent to the provider without
      waiting for approval. No action is needed. Every other check still applied: the merchant is
      verified and active, the withdrawal OTP was confirmed, there were no open high-risk alerts,
      and the balance covered the full debit including fees.
    </p>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
      {rows_html}
    </table>
    {_cta_button(review_url, "Open Withdrawals")}
    """
    html = _email_shell(body_html=body)

    try:
        message_id = send_email(
            to=settings.ceo_emails, subject=subject, html=html, sender=sender, reply_to=settings.email_reply_to
        )
    except EmailDeliveryError as exc:
        _log_delivery(
            client,
            merchant_id=merchant.get("id"),
            email_type="withdrawal_auto_notification",
            related_resource_type="disbursement",
            related_resource_id=disbursement.get("id"),
            recipient_email=", ".join(settings.ceo_emails),
            sender_email=sender,
            subject=subject,
            status="failed",
            error_message=str(exc),
        )
        return None

    return _log_delivery(
        client,
        merchant_id=merchant.get("id"),
        email_type="withdrawal_auto_notification",
        related_resource_type="disbursement",
        related_resource_id=disbursement.get("id"),
        recipient_email=", ".join(settings.ceo_emails),
        sender_email=sender,
        subject=subject,
        status="sent",
        provider_message_id=message_id or None,
    )


def send_daily_collection_summary_email(
    client: Client,
    *,
    merchant: dict,
    recipient: str,
    summary_date,
    collection_count: int,
    gross_amount: Decimal,
    currency: str = "TZS",
) -> dict | None:
    """Yesterday's payments, in one message.

    The alternative to a per-payment email, for merchants who were
    getting hundreds a day. Deliberately short: a count, a total, and a
    link. Anyone who wants the detail opens the portal, and a message
    that tried to list 540 payments would be no more readable than 540
    messages.

    Never raises — it is called from a scheduled sweep, where one bad
    address must not stop the rest. The caller has already claimed the
    day, so a failure here means that merchant misses one summary rather
    than receiving two.
    """
    settings = get_settings()
    business_name = merchant.get("business_name") or "your business"
    subject = f"{business_name}: {collection_count} payments yesterday"
    sender = settings.email_from
    portal_url = f"{settings.app_url}/dashboard/collections"

    body = f"""
    <p style="margin:0 0 4px;font-size:13px;font-weight:600;color:#6b7280;text-transform:uppercase;letter-spacing:0.05em;">Daily summary</p>
    <h1 style="margin:0 0 8px;font-size:20px;color:#1f2937;">{_money(gross_amount, currency)} received</h1>
    <p style="margin:0 0 20px;font-size:14px;color:#6b7280;">
      {business_name} took <strong>{collection_count}</strong>
      {"payment" if collection_count == 1 else "payments"} on {summary_date:%d %B %Y}.
    </p>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
      <tr>
        <td style="padding:6px 0;font-size:14px;color:#6b7280;">Payments</td>
        <td style="padding:6px 0;font-size:14px;color:#1f2937;text-align:right;">{collection_count}</td>
      </tr>
      <tr>
        <td style="padding:6px 0;font-size:14px;color:#6b7280;">Total received</td>
        <td style="padding:6px 0;font-size:14px;color:#1f2937;text-align:right;">{_money(gross_amount, currency)}</td>
      </tr>
      <tr>
        <td style="padding:6px 0;font-size:14px;color:#6b7280;">Day</td>
        <td style="padding:6px 0;font-size:14px;color:#1f2937;text-align:right;">{summary_date:%d %B %Y}</td>
      </tr>
    </table>
    {_cta_button(portal_url, "View payments")}
    <p style="margin:20px 0 0;font-size:12px;color:#9ca3af;">
      You receive one summary a day instead of an email for each payment. To change this, contact
      InfinityPay support.
    </p>
    """
    html = _email_shell(body_html=body)

    try:
        message_id = send_email(
            to=[recipient], subject=subject, html=html, sender=sender, reply_to=settings.email_reply_to
        )
    except EmailDeliveryError as exc:
        return _log_delivery(
            client,
            merchant_id=merchant.get("id"),
            email_type="merchant_daily_collection_summary",
            related_resource_type="merchant",
            related_resource_id=merchant.get("id"),
            recipient_email=recipient,
            sender_email=sender,
            subject=subject,
            status="failed",
            error_message=str(exc),
        )

    return _log_delivery(
        client,
        merchant_id=merchant.get("id"),
        email_type="merchant_daily_collection_summary",
        related_resource_type="merchant",
        related_resource_id=merchant.get("id"),
        recipient_email=recipient,
        sender_email=sender,
        subject=subject,
        status="sent",
        provider_message_id=message_id or None,
    )


# --- 8. Withdrawal success (to merchant) ----------------------------------------


def _withdrawal_success_already_sent(client: Client, *, disbursement_id: object) -> bool:
    """Whether a confirmation for this withdrawal has already gone out.

    Only a `sent` row counts: a `failed` attempt never reached the
    merchant, so a later success path is still allowed to try. Never
    raises - if the check itself fails, sending is the safer mistake for
    a confirmation the merchant is owed.
    """
    if not disbursement_id:
        return False
    try:
        rows = (
            client.table("email_deliveries")
            .select("id")
            .eq("email_type", "withdrawal_success")
            .eq("related_resource_type", "disbursement")
            .eq("related_resource_id", str(disbursement_id))
            .eq("status", "sent")
            .limit(1)
            .execute()
            .data
        ) or []
    except Exception:  # noqa: BLE001
        logger.warning("withdrawal_success_dedupe_check_failed disbursement_id=%s", disbursement_id)
        return False
    return bool(rows)


def send_withdrawal_success_email(client: Client, *, merchant: dict, disbursement: dict) -> dict | None:
    """Best-effort — never raises. Call only once a disbursement has
    genuinely reached its terminal SUCCESS status — both places that
    happens (app/services/disbursements.py's synchronous
    _reserve_and_run_disbursement_provider path and its delayed
    _resolve_processing_disbursement path, used by both the callback and
    admin-triggered refresh) call this right next to their existing
    notify_merchant(...WITHDRAWAL_SUCCESS...) call, each already wrapped
    in try/except there for defense in depth. Never called for
    PENDING_ADMIN_APPROVAL/PROCESSING/REJECTED/FAILED/REVERSED/etc — those
    statuses never reach this function."""
    # The merchant's configured notification address, the same one
    # collection confirmations use, falling back to contact_email. This
    # used to read contact_email directly, so a business that set a
    # finance address got its collection emails there and its payout
    # confirmations somewhere else.
    recipient = notification_recipient(client, merchant)
    if not recipient:
        return None

    # The subject line says "successful", so the status is checked here
    # as well as at both call sites. Anything that is not a confirmed
    # SUCCESS - pending, approved, processing, timed out, needs
    # reconciliation, failed - gets no success email and no invitation.
    if str(disbursement.get("status") or "") != "SUCCESS":
        logger.warning(
            "withdrawal_success_email_refused status=%s disbursement_id=%s",
            disbursement.get("status"),
            disbursement.get("id"),
        )
        return None

    # One confirmation per withdrawal. A provider callback and the
    # reconciliation sweep can both reach the SUCCESS branch for the same
    # payout; the SMS is protected by a unique index, and this is the
    # email's equivalent - the same check send_merchant_collection_
    # notification_email makes against email_deliveries.
    if _withdrawal_success_already_sent(client, disbursement_id=disbursement.get("id")):
        return None

    settings = get_settings()
    business_name = merchant.get("business_name") or "there"
    merchant_code = merchant.get("merchant_code")
    amount = disbursement.get("amount")
    currency = disbursement.get("currency") or "TZS"
    community_url = community_invite_url()
    subject = "Your InfinityPay withdrawal is successful"
    sender = settings.email_from
    portal_url = f"{settings.app_url}/merchant/withdrawals"

    destination_identifier = disbursement.get("destination_identifier") or ""
    masked_destination = _mask_identifier(destination_identifier) if destination_identifier else "—"
    bank_name = disbursement.get("bank_name")
    destination_label = f"{bank_name} — {masked_destination}" if bank_name else masked_destination

    rows: list[tuple[str, str]] = [
        ("Merchant", business_name),
        ("Merchant ID", merchant_code or "—"),
        ("Reference", disbursement.get("provider_reference") or "—"),
        ("Completed", disbursement.get("completed_at") or ""),
        ("Destination", destination_label),
        ("Status", "Successful"),
    ]
    rows_html = "".join(
        f"""
        <tr>
          <td style="padding:6px 0;font-size:14px;color:#6b7280;">{label}</td>
          <td style="padding:6px 0;font-size:14px;color:#1f2937;text-align:right;">{value}</td>
        </tr>"""
        for label, value in rows
        if value
    )

    body = f"""
    <h1 style="margin:0 0 20px;font-size:20px;color:#1f2937;">Your withdrawal is successful</h1>
    <p style="margin:0 0 16px;font-size:14px;color:#374151;">Hi {business_name}, your withdrawal has been completed.</p>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:#f9fafb;border-radius:8px;padding:16px;margin:0 0 16px;">
      <tr>
        <td style="padding:6px 16px;font-size:14px;color:#6b7280;">Amount</td>
        <td style="padding:6px 16px;font-size:20px;font-weight:700;color:#1e3a5f;text-align:right;">{_money(amount, currency)}</td>
      </tr>
    </table>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
      {rows_html}
    </table>
    {_cta_button(portal_url, "View Merchant Portal")}
    {email_invite_html(community_url, ink=_BRAND_INK) if community_url else ""}
    """
    html = _email_shell(body_html=body)
    text_lines = [
        "Your withdrawal is successful",
        "",
        f"Hi {business_name}, your withdrawal has been completed.",
        "",
        f"Amount: {_money(amount, currency)}",
        *(f"{label}: {value}" for label, value in rows if value),
        "",
        f"View Merchant Portal: {portal_url}",
    ]
    if community_url:
        text_lines += ["", email_invite_text(community_url)]
    text_lines += ["", f"Need help? Reach us at {settings.email_reply_to}.", "", "Powered by InfinityPay"]
    text = "\n".join(text_lines)

    try:
        message_id = send_email(
            to=recipient, subject=subject, html=html, sender=sender, reply_to=settings.email_reply_to, text=text
        )
    except EmailDeliveryError as exc:
        _log_delivery(
            client,
            merchant_id=merchant.get("id"),
            email_type="withdrawal_success",
            related_resource_type="disbursement",
            related_resource_id=disbursement.get("id"),
            recipient_email=recipient,
            sender_email=sender,
            subject=subject,
            status="failed",
            error_message=str(exc),
        )
        return None

    return _log_delivery(
        client,
        merchant_id=merchant.get("id"),
        email_type="withdrawal_success",
        related_resource_type="disbursement",
        related_resource_id=disbursement.get("id"),
        recipient_email=recipient,
        sender_email=sender,
        subject=subject,
        status="sent",
        provider_message_id=message_id or None,
    )


# --- 9. Payment link customer delivery ------------------------------------------


def send_payment_link_customer_email(client: Client, *, merchant: dict, payment_link: dict) -> dict | None:
    """Best-effort — never raises. Called right after a payment link is
    created (app/routers/merchant_portal.py::create_my_payment_link), only
    when payment_link["customer_email"] is present. A missing email is not
    a failure — nothing to send — so this checks for it internally rather
    than requiring every caller to guard first; payment link creation
    itself must never fail just because no customer email was given."""
    recipient = payment_link.get("customer_email")
    if not recipient:
        return None

    settings = get_settings()
    business_name = merchant.get("business_name") or "Your merchant"
    amount = payment_link.get("amount")
    currency = payment_link.get("currency") or "TZS"
    description = payment_link.get("description")
    reference = payment_link.get("merchant_reference")
    payment_url = build_public_url(payment_link["public_slug"])
    subject = f"Payment request from {business_name} via InfinityPay"
    sender = settings.email_from

    rows: list[tuple[str, str]] = [("Amount", _money(amount, currency))]
    if description:
        rows.append(("Description", description))
    if reference:
        rows.append(("Reference", reference))
    rows_html = "".join(
        f"""
        <tr>
          <td style="padding:6px 0;font-size:14px;color:#6b7280;">{label}</td>
          <td style="padding:6px 0;font-size:14px;color:#1f2937;text-align:right;">{value}</td>
        </tr>"""
        for label, value in rows
    )

    body = f"""
    <p style="margin:0 0 4px;font-size:13px;font-weight:600;color:#6b7280;text-transform:uppercase;letter-spacing:0.05em;">Payment Request</p>
    <h1 style="margin:0 0 20px;font-size:20px;color:#1f2937;">{business_name} has requested a payment</h1>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:#f9fafb;border-radius:8px;padding:16px;margin:0 0 16px;">
      {rows_html}
    </table>
    {_cta_button(payment_url, "Pay Now")}
    <p style="margin:16px 0 0;font-size:13px;color:#6b7280;">Questions about this payment? Contact {business_name} directly.</p>
    """
    html = _email_shell(body_html=body)

    try:
        message_id = send_email(to=recipient, subject=subject, html=html, sender=sender, reply_to=settings.email_reply_to)
    except EmailDeliveryError as exc:
        _log_delivery(
            client,
            merchant_id=merchant.get("id"),
            email_type="payment_link_customer",
            related_resource_type="payment_link",
            related_resource_id=payment_link.get("id"),
            recipient_email=recipient,
            sender_email=sender,
            subject=subject,
            status="failed",
            error_message=str(exc),
        )
        return None

    return _log_delivery(
        client,
        merchant_id=merchant.get("id"),
        email_type="payment_link_customer",
        related_resource_type="payment_link",
        related_resource_id=payment_link.get("id"),
        recipient_email=recipient,
        sender_email=sender,
        subject=subject,
        status="sent",
        provider_message_id=message_id or None,
    )


# --- 10. Merchant collection notification (to the merchant's own inbox) --------


def _resolve_collection_customer_details(client: Client, collection: dict) -> dict[str, str | None]:
    """name/email/phone for a collection's payer, for the merchant-facing
    notification email — a superset of _resolve_collection_customer_email
    above (email only). Kept as its own function rather than extending
    that one: send_payment_receipt_email is already relied on in
    production and this avoids touching its signature/behavior at all.
    Same three sources, in the same precedence order: the linked
    payment_link/invoice row, then collection.metadata (where a direct
    "Request Collection"/API push stores whatever the caller supplied,
    since collections has no customer_name/customer_email columns of its
    own). customer_phone is the one field collections *does* store
    directly (USSD/STK/wallet-push collections are inherently
    phone-first)."""
    name: str | None = None
    email: str | None = None
    phone = collection.get("customer_phone")

    payment_link_id = collection.get("payment_link_id")
    if payment_link_id:
        link = execute_maybe_single(
            client.table("payment_links")
            .select("customer_name, customer_email")
            .eq("id", payment_link_id)
            .maybe_single()
        )
        if link:
            name = name or link.get("customer_name")
            email = email or link.get("customer_email")

    invoice_id = collection.get("invoice_id")
    if invoice_id:
        invoice = execute_maybe_single(
            client.table("invoices").select("customer_name, customer_email").eq("id", invoice_id).maybe_single()
        )
        if invoice:
            name = name or invoice.get("customer_name")
            email = email or invoice.get("customer_email")

    metadata = collection.get("metadata") or {}
    name = name or metadata.get("customer_name")
    email = email or metadata.get("customer_email")

    return {"name": name, "email": email, "phone": phone}


def _notification_already_sent(client: Client, *, collection_id: str, recipient_email: str) -> bool:
    """Idempotency guard (feature brief Part 5): true if this exact
    recipient already has a 'sent' merchant_collection_notification row
    for this collection. resolve_collection()/finalize_pending_review_collection()
    are themselves already guarded against re-processing an already-
    resolved collection (both check collection.status before doing
    anything), so in practice this function's caller only ever runs once
    per collection — this is a second, independent layer of protection
    against the specific case the brief calls out: a webhook redelivery, a
    manual "Refresh status" click, or a reconciliation sweep somehow
    re-entering the success path for the same collection."""
    existing = (
        client.table("email_deliveries")
        .select("id")
        .eq("email_type", "merchant_collection_notification")
        .eq("related_resource_type", "collection")
        .eq("related_resource_id", collection_id)
        .eq("recipient_email", recipient_email)
        .eq("status", "sent")
        .limit(1)
        .execute()
    ).data
    return bool(existing)


def send_merchant_collection_notification_email(
    client: Client, *, merchant: dict, transaction: dict, collection: dict
) -> list[dict]:
    """Best-effort — never raises. Called right after send_payment_receipt_email
    from _apply_collection_success (app/services/collections.py), itself
    already wrapped in try/except there for defense in depth — a merchant
    notification failing to send must never fail the payment/wallet credit
    it's reporting on.

    Distinct from send_payment_receipt_email: that goes to the paying
    CUSTOMER (their own email, wherever it came from). This goes to the
    MERCHANT's own configured notification email(s)
    (merchant_notification_settings — see app/services/merchant_notifications.py),
    up to 2, and only when collection_notifications_enabled is true.
    Idempotent per (collection, recipient) — see _notification_already_sent.

    Returns the email_deliveries rows written (sent/failed/skipped, one
    per configured recipient) — mainly for tests; callers otherwise ignore
    the return value the same as every other best-effort send_* here."""
    merchant_id = merchant.get("id")
    if not merchant_id:
        return []

    notification_settings = get_notification_settings(client, uuid.UUID(merchant_id))
    # No row means the merchant has never opened the settings page, which
    # is the same thing get_or_create_notification_settings returns there:
    # enabled, no addresses. Treated identically here so "never visited"
    # and "visited and saved nothing" behave the same — previously the
    # former silently sent nothing.
    if notification_settings is not None and not notification_settings.get(
        "collection_notifications_enabled"
    ):
        # Explicitly switched off. Respected exactly.
        return []

    # On, but asked for one email a day rather than one per payment. The
    # daily sweep (app/services/daily_notification_summary.py) sends that
    # one; this path sends nothing, which is the whole point.
    #
    # Checked here rather than at the sweep alone, because this is the
    # path that runs 540 times a day for the busiest merchant. A missing
    # or unreadable value means per_payment — the behaviour that existed
    # before the setting did, so a merchant cannot be silently moved to a
    # daily email by a column that failed to read.
    if (notification_settings or {}).get("collection_notification_frequency") == "daily_summary":
        return []

    settings_row = notification_settings or {}
    # Primary only. A secondary address used to be configurable; it was
    # removed from the portal, and reading it here would keep emailing
    # somewhere the merchant can no longer see or change.
    primary = (settings_row.get("primary_notification_email") or "").strip()
    recipients = [primary] if primary else []
    if not recipients:
        # Enabled but no address configured. That is the state every
        # merchant starts in — the toggle defaults on and both fields
        # default null — so treating it as "send nothing" meant a business
        # could see notifications switched on and never receive one, with
        # only a log line to say so.
        #
        # Falling back to the account's own contact_email honours what the
        # toggle already claims. It is the address they registered, it is
        # where their withdrawal emails already go, and it is shown on the
        # settings page as the effective recipient, so nothing is sent
        # anywhere the merchant cannot see.
        fallback = (merchant.get("contact_email") or "").strip()
        if not fallback:
            logger.warning(
                "Merchant collection notification not sent: no notification email and no contact_email. merchant_id=%s",
                merchant_id,
            )
            return []
        logger.info(
            "Merchant collection notification falling back to contact_email. merchant_id=%s", merchant_id
        )
        recipients = [fallback]

    settings = get_settings()
    business_name = merchant.get("business_name") or "Merchant"
    currency = transaction.get("currency") or collection.get("currency") or "TZS"
    gross_amount = transaction.get("gross_amount") or collection.get("amount")
    fee_amount = transaction.get("fee_amount") or "0"
    net_amount = transaction.get("net_amount") or gross_amount
    method = (collection.get("method") or "").replace("_", " ").title() or "—"
    customer = _resolve_collection_customer_details(client, collection)
    collection_id = collection.get("id")
    sender = settings.email_from
    # "Collection payment received - TZS {amount}" from the feature brief,
    # with the collection's real currency substituted for the literal
    # "TZS" (this platform is TZS-only today, so in practice these read
    # identically) — _money() already renders "{currency} {amount}".
    subject = f"Collection payment received - {_money(gross_amount, currency)}"
    portal_url = f"{settings.app_url}/portal/collections"

    rows: list[tuple[str, str]] = [
        ("Merchant", business_name),
        ("Fee / Charge", _money(fee_amount, currency)),
        ("Net Amount Credited", _money(net_amount, currency)),
        ("Payment Method", method),
        ("Customer Name", customer["name"] or ""),
        ("Customer Phone", _mask_identifier(customer["phone"]) if customer["phone"] else ""),
        ("Customer Email", customer["email"] or ""),
        (
            "Provider Reference",
            collection.get("provider_reference") or collection.get("provider_transid") or "",
        ),
        ("Reference", collection.get("merchant_reference") or transaction.get("reference") or ""),
        ("Date", collection.get("completed_at") or ""),
        ("Status", "Successful"),
    ]
    rows_html = "".join(
        f"""
        <tr>
          <td style="padding:6px 0;font-size:14px;color:#6b7280;">{label}</td>
          <td style="padding:6px 0;font-size:14px;color:#1f2937;text-align:right;">{value}</td>
        </tr>"""
        for label, value in rows
        if value
    )

    body = f"""
    <p style="margin:0 0 4px;font-size:13px;font-weight:600;color:#6b7280;text-transform:uppercase;letter-spacing:0.05em;">Collection Notification</p>
    <h1 style="margin:0 0 20px;font-size:20px;color:#1f2937;">You received a payment</h1>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:#f9fafb;border-radius:8px;padding:16px;margin:0 0 16px;">
      <tr>
        <td style="padding:6px 16px;font-size:14px;color:#6b7280;">Gross amount</td>
        <td style="padding:6px 16px;font-size:20px;font-weight:700;color:#1e3a5f;text-align:right;">{_money(gross_amount, currency)}</td>
      </tr>
    </table>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0">
      {rows_html}
    </table>
    {_cta_button(portal_url, "View in Merchant Portal")}
    """
    html = _email_shell(body_html=body)

    delivery_rows: list[dict] = []
    for recipient in recipients:
        if _notification_already_sent(client, collection_id=collection_id, recipient_email=recipient):
            delivery_rows.append(
                _log_delivery(
                    client,
                    merchant_id=merchant_id,
                    email_type="merchant_collection_notification",
                    related_resource_type="collection",
                    related_resource_id=collection_id,
                    recipient_email=recipient,
                    sender_email=sender,
                    subject=subject,
                    status="skipped",
                    error_message="Already sent for this collection — retry suppressed.",
                )
            )
            continue

        try:
            message_id = send_email(to=recipient, subject=subject, html=html, sender=sender, reply_to=settings.email_reply_to)
        except EmailDeliveryError as exc:
            delivery_rows.append(
                _log_delivery(
                    client,
                    merchant_id=merchant_id,
                    email_type="merchant_collection_notification",
                    related_resource_type="collection",
                    related_resource_id=collection_id,
                    recipient_email=recipient,
                    sender_email=sender,
                    subject=subject,
                    status="failed",
                    error_message=str(exc),
                )
            )
            continue

        delivery_rows.append(
            _log_delivery(
                client,
                merchant_id=merchant_id,
                email_type="merchant_collection_notification",
                related_resource_type="collection",
                related_resource_id=collection_id,
                recipient_email=recipient,
                sender_email=sender,
                subject=subject,
                status="sent",
                provider_message_id=message_id or None,
            )
        )

    return delivery_rows


def send_withdrawal_otp_email(
    client: Client, *, merchant: dict, recipient_email: str, code: str, expires_minutes: int
) -> None:
    """The 6-digit code that has to be entered before a withdrawal request is
    created at all (app/services/withdrawal_otp.py).

    Unlike almost every other send_* here this one **raises** on failure.
    Everything else is best-effort because the thing it announces has already
    happened; here the email *is* the mechanism. If it cannot be delivered
    the merchant has no way to complete the withdrawal, so failing loudly at
    request time is far better than showing them a code entry box for a code
    that was never sent.

    Goes only to the merchant's own registered contact address, never to
    CEO_EMAIL — the CEO is notified after verification, not before, and
    never receives the code.

    The code is passed to _log_delivery nowhere: the delivery record keeps
    the recipient and status, never the code itself.
    """
    settings = get_settings()
    subject = "InfinityPay withdrawal verification code"
    sender = settings.email_from
    business_name = merchant.get("business_name") or "your business"

    body = f"""
    <h1 style="margin:0 0 20px;font-size:20px;color:#1f2937;">Verify your withdrawal request</h1>
    <p style="margin:0 0 16px;font-size:14px;color:#374151;">Enter this code in the InfinityPay portal to submit the
    withdrawal request for {business_name}.</p>
    <p style="margin:0 0 20px;font-size:32px;font-weight:700;letter-spacing:6px;color:#1e3a5f;">{code}</p>
    <p style="margin:0 0 16px;font-size:14px;color:#374151;">The code expires in {expires_minutes} minutes and can
    only be used once.</p>
    <p style="margin:16px 0 0;font-size:13px;color:#6b7280;">Entering this code submits the request for approval — it
    does not release any funds. Every withdrawal is reviewed by InfinityPay before payment.</p>
    <p style="margin:12px 0 0;font-size:13px;color:#6b7280;"><strong>If you did not request a withdrawal</strong>, do
    not enter this code. Contact us immediately at {settings.email_reply_to}.</p>
    """
    html = _email_shell(body_html=body)
    # A plain string id, exactly as every other sender passes it. Wrapping
    # this in uuid.UUID puts a non-JSON-serialisable object into the
    # PostgREST body, which fails only against a real database.
    merchant_id = merchant.get("id")

    try:
        message_id = send_email(
            to=recipient_email, subject=subject, html=html, sender=sender, reply_to=settings.email_reply_to
        )
    except EmailDeliveryError as exc:
        _log_delivery(
            client,
            merchant_id=merchant_id,
            email_type="withdrawal_otp",
            related_resource_type=None,
            related_resource_id=None,
            recipient_email=recipient_email,
            sender_email=sender,
            subject=subject,
            status="failed",
            error_message=str(exc),
        )
        raise

    _log_delivery(
        client,
        merchant_id=merchant_id,
        email_type="withdrawal_otp",
        related_resource_type=None,
        related_resource_id=None,
        recipient_email=recipient_email,
        sender_email=sender,
        subject=subject,
        status="sent",
        provider_message_id=message_id,
    )


# --- Reports ------------------------------------------------------------------


def send_report_email(
    client: Client,
    *,
    merchant: dict,
    recipients: list[str],
    report_title: str,
    period: str,
    row_count: int,
    totals: list[tuple[str, str]],
    attachment: tuple[str, bytes],
) -> list[dict]:
    """Emails a generated report to the merchant, with the file attached.

    Raises EmailDeliveryError if the send fails. Deliberately not
    swallowed: a merchant who clicked "Generate Report" and was told it
    was sent must not be left waiting for an email that never went. The
    endpoint surfaces the failure and the report can be downloaded
    directly instead.

    Logs one email_deliveries row per recipient, all sharing the
    provider's message id — one message went out, but "did this person
    receive their report" is the question support actually asks.
    """
    settings = get_settings()
    business_name = merchant.get("business_name") or "Your business"
    subject = f"{report_title} — {period}"
    sender = settings.email_from
    filename, content = attachment

    summary_rows = "".join(
        f'<tr><td style="padding:6px 16px 6px 0;color:#6b7280;">{label}</td>'
        f'<td style="padding:6px 0;font-weight:600;color:#1e3a5f;">{value}</td></tr>'
        for label, value in totals
    )
    body = f"""
      <h2 style="color:#1e3a5f;margin:0 0 12px;">{report_title}</h2>
      <p style="margin:0 0 4px;">{business_name}</p>
      <p style="margin:0 0 20px;color:#6b7280;">Period: {period}</p>
      <table style="border-collapse:collapse;margin-bottom:20px;">{summary_rows}</table>
      <p style="margin:0 0 8px;">
        The full report is attached as <strong>{filename}</strong> ({row_count} row{"" if row_count == 1 else "s"}).
      </p>
      <p style="margin:0;color:#6b7280;font-size:13px;">
        Generated from your InfinityPay account. If you didn't request this report,
        please contact support.
      </p>
    """
    html = _email_shell(body_html=body)

    try:
        message_id = send_email(
            to=recipients,
            subject=subject,
            html=html,
            sender=sender,
            reply_to=settings.email_reply_to,
            attachments=[(filename, content)],
        )
    except EmailDeliveryError as exc:
        for recipient in recipients:
            _log_delivery(
                client,
                merchant_id=merchant.get("id"),
                email_type="report_delivery",
                related_resource_type="report",
                related_resource_id=None,
                recipient_email=recipient,
                sender_email=sender,
                subject=subject,
                status="failed",
                error_message=str(exc),
            )
        raise

    return [
        _log_delivery(
            client,
            merchant_id=merchant.get("id"),
            email_type="report_delivery",
            related_resource_type="report",
            related_resource_id=None,
            recipient_email=recipient,
            sender_email=sender,
            subject=subject,
            status="sent",
            provider_message_id=message_id or None,
        )
        for recipient in recipients
    ]


def _unverified_auth_user(email: str) -> dict | None:
    """The Supabase Auth user for this address, but only while it still
    needs verifying.

    This check is what keeps the resend endpoint from becoming a
    passwordless login. generate_link("magiclink") happily mints a
    working sign-in link for *any* existing account, verified or not, and
    InfinityPay has no magic-link login - so without this, anyone who
    knew a merchant's email address could have a link to their dashboard
    mailed to them. Only an account that has never completed verification
    gets one, and that link can do nothing a fresh verification link
    could not already do.

    Returns None - never raises, never distinguishes - when the address
    is unknown, already verified, or the lookup itself fails. The caller
    must look identical from the outside in all three cases.
    """
    settings = get_settings()
    if not settings.supabase_url or not settings.supabase_service_role_key:
        return None
    wanted = (email or "").strip().lower()
    try:
        response = httpx.get(
            f"{settings.supabase_url}/auth/v1/admin/users",
            params={"filter": wanted, "per_page": 20},
            headers={
                "apikey": settings.supabase_service_role_key,
                "Authorization": f"Bearer {settings.supabase_service_role_key}",
            },
            timeout=10.0,
        )
        response.raise_for_status()
        users = response.json().get("users") or []
    except Exception:  # noqa: BLE001 - a lookup failure must be silent
        return None
    for user in users:
        # `filter` is a partial match, so the exact address is checked
        # here rather than trusting the first row back.
        if (user.get("email") or "").strip().lower() == wanted:
            return None if user.get("email_confirmed_at") else user
    return None


def send_verification_resend(client: Client, *, email: str, redirect_to: str) -> dict | None:
    """A fresh verification link for a merchant who never got the first one.

    Sent through Resend with our own template, exactly like the password
    reset - deliberately NOT through supabase.auth.resend, which uses
    Supabase's built-in mailer. Eight accounts reached 26 October 2026
    unverified and five of those businesses gave up and registered again
    under a second address; whatever the cause, rebuilding the recovery
    path on the same mailer that is under suspicion would only reproduce
    it.

    Returns None for an unknown address, an already-verified one, or any
    failure along the way. POST /v1/auth/resend-verification returns the
    same sentence regardless, so this function's job is to make sure the
    endpoint cannot tell those apart either.
    """
    if _unverified_auth_user(email) is None:
        return None
    try:
        result = client.auth.admin.generate_link(
            {"type": "magiclink", "email": email, "options": {"redirect_to": redirect_to}}
        )
    except Exception:  # noqa: BLE001 - indistinguishable from "no such account"
        return None
    return send_email_verification_email(
        client,
        email=email,
        action_link=auth_link_for(result, redirect_to=redirect_to, link_type="magiclink"),
    )
