# Supabase Auth email templates

Branded versions of the five emails Supabase Auth can send, matching
`_email_shell()` in `apps/api/app/services/email.py` so a Supabase-sent
email looks the same as every other InfinityPay email.

## Read this first: Supabase sends none of these today

Every auth email a merchant actually receives is sent by **our backend
through Resend**, already branded, already from `infinitypay.me`:

| Flow | Who sends it | How |
| --- | --- | --- |
| Signup / email verification | Backend | `auth.admin.create_user(email_confirm=False)` then `generate_link` + `send_email_verification_email` |
| Password reset | Backend | `generate_link(type="recovery")` + Resend |
| Staff invite | Backend | `generate_link(type="invite")` + Resend |
| Magic link | — | not used; InfinityPay signs in with a password |
| Change email address | — | nothing calls `updateUser({ email })` |

`auth.admin.*` and `generate_link` **create a link without sending
anything**, which is why the backend can wrap it in our own template.

So these files are a **safety net**, not a fix. They matter when:

- someone later adds a client-side `signUp` or `resetPasswordForEmail`,
  which would make Supabase send the email instead of us;
- an email-change flow is ever added;
- Supabase sends something on a path nobody anticipated.

Without the SMTP step below, any of those would arrive from
**"Supabase Auth"** on Supabase's shared sender, which is rate-limited to
a handful of messages per hour and not intended for production — so it
would not just look wrong, it could silently fail to arrive.

## Step 1 — Send Supabase email through Resend

Supabase → **Project Settings → Authentication → SMTP Settings** (older
versions: Authentication → Emails → SMTP Settings). Turn on **Enable
custom SMTP**:

| Field | Value |
| --- | --- |
| Sender email | `notification@infinitypay.me` |
| Sender name | `InfinityPay` |
| Host | `smtp.resend.com` |
| Port | `465` |
| Username | `resend` |
| Password | your Resend API key |

The sender address matches `EMAIL_FROM`
(`InfinityPay <notification@infinitypay.me>`) so Supabase-sent and
backend-sent mail come from one identity and share the domain's existing
SPF/DKIM. `info@infinitypay.me` stays the reply-to in the body.

Paste the API key straight into the dashboard field. Never put it in a
commit, a ticket or a chat message — **this repository is public.**

## Step 2 — Paste the templates

Supabase → **Authentication → Emails → Templates**. For each tab, set the
subject and replace the body with everything from `<!doctype html>` down
(skip the HTML comment at the top of each file):

| Tab | File | Subject |
| --- | --- | --- |
| Reset Password | `reset-password.html` | Reset your InfinityPay password |
| Confirm signup | `confirm-signup.html` | Confirm your InfinityPay email address |
| Invite user | `invite-user.html` | You have been invited to InfinityPay |
| Magic Link | `magic-link.html` | Your InfinityPay sign-in link |
| Change Email Address | `change-email.html` | Confirm your new InfinityPay email address |

Keep `{{ .ConfirmationURL }}` exactly as written — Supabase replaces it
with the real link. It appears three times per template: the button, the
copyable fallback link, and that link's visible text.

## Step 3 — Where the links go

No extra setting. Supabase validates `redirect_to` against the allow-list
in `docs/supabase-auth-settings.md` **before** redirecting, so a missing
entry silently lands people on the homepage instead of the form. That
list is already documented and must stay in step with the app's routes.

## Testing

Nothing in the app triggers these today, so there is no button to press.
To prove the SMTP leg works, use Supabase's **Send test email** on the
SMTP settings page: it should arrive from *InfinityPay*, not
*Supabase Auth*.

To prove a template renders, temporarily trigger it from the Supabase
dashboard rather than changing app code.

## Keeping them in step

Brand ink `#1e3a5f` and muted `#6b7280` are pinned by
`apps/api/tests/test_email_brand_colours.py`. If that test is ever
updated, update these five files too — nothing links them automatically,
because the dashboard holds the live copy.
