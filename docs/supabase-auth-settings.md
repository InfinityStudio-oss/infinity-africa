# Supabase Auth settings — merchant signup & email verification

> The platform's domain is `infinitypay.me`. `infinityafrica.net` has been
> fully removed from Vercel (any request to it now 404s), so any old
> `infinityafrica.net/...` entries still in the Redirect URLs allow-list
> below no longer serve any purpose — they'd only ever redirect to a dead
> domain — and can be deleted.

These are **dashboard settings**, not code. They must be set on the
production Supabase project (`vtwnhxwtnllgispjbkaz`) for the merchant
signup → email verification → onboarding flow to work end to end. Code
changes alone can't fix a wrong Site URL or a missing redirect allow-list
entry — Supabase silently refuses to redirect anywhere not on the list.

## Auth → Providers → Email

| Setting | Value | Why |
| --- | --- | --- |
| **Confirm email** | **On** (recommended) | Merchants must verify ownership of the address before onboarding. When on, `supabase.auth.signUp` returns a user with **no session**, and the frontend now shows *"Check your email to verify your account…"* instead of bouncing to login. If this is off, signup returns a session and the merchant is sent straight to `/onboarding` — also handled. |

## Auth → URL Configuration

| Setting | Value |
| --- | --- |
| **Site URL** | `https://infinitypay.me` |

**Redirect URLs** (allow-list — every one of these must be present
*exactly*, no trailing slash, or Supabase silently falls back to the
bare Site URL instead of redirecting to the real page — this is the
actual cause if "reset password"/"verify email" links land on the
homepage instead of the intended form):

```
https://infinitypay.me/auth/callback
https://infinitypay.me/onboarding
https://infinitypay.me/dashboard/login
https://infinitypay.me/dashboard/reset-password
https://infinitypay.me/admin-login/reset-password
https://infinitypay.me/dashboard/invite/accept
```

> **The merchant dashboard moved from `/merchant/*` to `/dashboard/*`.**
> The backend now sends the `/dashboard/...` URLs above as `redirect_to`,
> so they **must** be added to the allow-list or password-reset and staff
> invite links will silently land on the homepage instead of the form.
>
> Keep the old entries in place as well, at least until every previously
> sent reset/invite email has expired:
>
> ```
> https://infinitypay.me/merchant/login
> https://infinitypay.me/merchant/reset-password
> https://infinitypay.me/merchant/invite/accept
> ```
>
> Those paths still resolve — `next.config.ts` permanently redirects
> `/merchant/:path*` to `/dashboard/:path*` — but Supabase validates the
> `redirect_to` value *before* any redirect happens, so an allow-list miss
> fails regardless.

If the site is also served on `www.`, add the `www.` variant of each
(for both domains). For Vercel preview deployments, add
`https://*.vercel.app/auth/callback` (or the specific preview host) while
testing.

## App environment variables

These are already documented in `apps/web/.env.example` /
`apps/api/.env.example` — listed here so the whole flow is in one place.
**Never** put a service-role key in `apps/web`.

| Var | Where | Value (prod) |
| --- | --- | --- |
| `NEXT_PUBLIC_SITE_URL` | `apps/web` | `https://infinitypay.me` — used to build the `emailRedirectTo` sent to Supabase at signup (`lib/auth/actions.ts`). Falls back to the request host if unset. |
| `NEXT_PUBLIC_SUPABASE_URL` / `NEXT_PUBLIC_SUPABASE_ANON_KEY` | `apps/web` | public project URL + anon key only |
| `CEO_EMAIL` | `apps/api` | `ceo@infinitypay.me` — merchant signup/business-submission notification recipient. If unset, that notification is silently skipped (never sent anywhere else). |
| `APP_URL` | `apps/api` | `https://infinitypay.me` — base URL in the approval / welcome email to the merchant. |

## The flow, once the above is set

1. Merchant submits `/create-account`. `supabase.auth.signUp` is called with
   `emailRedirectTo = {NEXT_PUBLIC_SITE_URL}/auth/callback?next=/onboarding`.
2. **No session** in the response → the form switches to a *"check your
   email"* panel with a **Resend verification email** button. It does
   **not** redirect to login, and login now shows *"Please verify your
   email…"* (not *"Incorrect email or password"*) if they try to sign in
   early.
3. Merchant clicks the link in the email → lands on
   `/auth/callback` with `?code=…` (or `?token_hash=…&type=signup`) →
   `app/auth/callback/route.ts` establishes the session and redirects to
   `/onboarding`.
   - If the link is opened on a **different device** (no PKCE verifier) or
     a second time, the callback redirects to `/dashboard/login` with
     *"Your email is verified. Sign in to continue…"* — the account is
     fine, they just sign in.
4. Merchant completes `/onboarding` (business details only — no KYC
   document upload; compliance docs are requested by the Super Admin
   during review if needed). Backend creates `merchants` + `merchant_users` +
   `onboarding_submissions` (`review_status = PENDING_VERIFICATION`) and
   emails **`CEO_EMAIL`** the signup notification.
5. Super Admin reviews at `/super-admin/onboarding`. On **approve**:
   `merchants.status = active`, `kyc_status = verified`, wallet created,
   **welcome email to the merchant** (never the CEO).
6. Only now can the merchant reach collections / payment links / Pay by
   Link / invoices / withdrawals — enforced both in the UI
   (`lib/onboarding/guard.ts`) and in the API (`merchant_gate.py` +
   `disbursements._check_merchant_is_verified`).

## Manual verification checklist

- [ ] Create a brand-new merchant account with a real inbox.
- [ ] Supabase → Authentication → Users shows the user as *Waiting for
      verification*.
- [ ] The app shows the *"check your email"* panel (no *"Incorrect email
      or password"*).
- [ ] Trying to log in before verifying shows the verify-email message.
- [ ] Click the email link → lands on `/onboarding` signed in.
- [ ] (Mobile) open the same link on a phone → lands on `/dashboard/login`
      with the *"email is verified, sign in"* notice; signing in works.
- [ ] Submit onboarding → `ceo@infinitypay.me` receives the signup
      notification; merchant status is *Pending Verification*.
- [ ] Before approval: `/dashboard/pay-by-link`,
      `/dashboard/withdrawals`, `/dashboard/invoices` all redirect to
      `/dashboard/overview` (pending banner). Direct API calls to create a
      payment link / invoice / collection return `403 merchant_not_approved`;
      a withdrawal returns `409 withdrawal_restricted`.
- [ ] Super Admin approves → merchant receives the welcome email (CEO does
      not).
- [ ] Merchant logs in → reaches the full portal; money-movement pages now
      load.

## Auth → Emails → SMTP Settings (custom SMTP)

Supabase sends auth email from its own shared sender unless custom SMTP
is on. That sender shows as **"Supabase Auth"** and is rate-limited to a
handful of messages an hour — fine for a demo, not for production.

| Field | Value |
| --- | --- |
| Enable custom SMTP | **On** |
| Sender email | `notification@infinitypay.me` |
| Sender name | `InfinityPay` |
| Host | `smtp.resend.com` |
| Port | `465` |
| Username | `resend` |
| Password | the Resend API key (dashboard only — this repo is public) |

The sender matches `EMAIL_FROM`, so Supabase-sent and backend-sent mail
share one identity and the domain's existing SPF/DKIM.

**This is a safety net, not a live path.** Today Supabase sends no auth
email at all for InfinityPay: merchants are created with
`auth.admin.create_user(email_confirm=False)`, and verification, password
reset and staff invites all use `generate_link` — which returns a link
*without* sending — so the backend wraps each one in its own Resend
template. Custom SMTP matters the moment someone adds a client-side
`signUp`/`resetPasswordForEmail`, or an email-change flow, because
Supabase would then send instead of us.

Branded templates for all five Supabase auth emails live in
`supabase/email-templates/`, with the paste procedure in its README.
