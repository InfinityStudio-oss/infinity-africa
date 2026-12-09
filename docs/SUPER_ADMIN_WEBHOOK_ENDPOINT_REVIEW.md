# Super Admin: webhook endpoint review

**Where:** Super Admin → Risk & Compliance → **Webhook Endpoint Review**
(`/super-admin/webhook-endpoints`).

**Who can use it:** Super Admins only. The API checks the Super Admin role
and, when `REQUIRE_SUPER_ADMIN_MFA` is on, a completed second factor on every
request, including each review change. Hiding the menu item is not what
protects it.

## What it is for

The page lists businesses and whether they have configured a webhook URL.
Use it when you are:

- reviewing whether a business is what it says it is, or
- looking into an abuse report about a business.

It records a **human review decision** and a private note. It is not a URL
scanner. It does not classify businesses, and it does not decide anything
for you.

## What a webhook address does and does not tell you

A webhook address on its own **does not show** that a business is legitimate
or illegitimate. Many genuine businesses use shared hosting, cloud functions,
tunnels or third-party integration platforms. A domain that looks
professional proves nothing either.

Use the address as one prompt among others, for example: does the host
belong to the business named in onboarding? Does it match the website or
nature of business they declared? Base a decision on evidence such as:

- onboarding and KYC documents, and the business registration;
- the business's own website and public presence;
- direct contact with the account owner;
- transaction patterns and any existing risk alerts;
- the content and source of the abuse report.

Write down in the note what evidence you checked. The next reviewer needs to
know why you decided what you decided.

## Review states

| State | Use when |
| --- | --- |
| **Unreviewed** | Nobody has reviewed this endpoint yet. This is the default. |
| **Legitimate business confirmed** | You checked evidence and are satisfied that the endpoint belongs to the business. |
| **Needs more information** | You cannot decide yet. Say in the note what is missing and who was asked. |
| **Escalated** | Someone else needs to look at this, for example compliance or risk. Say why in the note. |

**A review state changes nothing.** It does not suspend the business,
disable or change its webhook, or affect collections, payouts, withdrawals
or webhook delivery. If you think action is needed, take it through the
normal process for that action (for example suspension on the business
page, or a Risk Monitoring alert). That process has its own checks.

## What the page shows, and what it hides

For each business: name and Merchant ID, account status, KYC status, the
review state with who set it and when, and:

- **Endpoint**: the scheme, the host, and the path, with anything that looks
  like a credential or token replaced by `[redacted]`.
  - Removed every time: user names and passwords in the URL, the whole query
    string (names and values), the fragment, and the port.
  - Path segments are hidden when they look like a secret: long or
    high-entropy tokens, UUIDs, long hex or digit strings, letters and digits
    mixed (8 characters or more), JWT-like values, `key=value` pieces, and the
    segment after a word like `token`, `key`, `secret` or `signature`. This
    deliberately hides some harmless IDs as well.
  - The page says what was hidden ("Hidden: credentials, query string, 2
    path segments") without showing it.
  - A stored value that is not a valid `http(s)` URL is not shown at all.
- **Signed deliveries / No signing secret**: whether a signing secret
  exists. The secret is never read out of the database.
- **URL changed**: when the webhook URL last changed. Changes before
  2026-12-09 were not recorded, so older endpoints show "URL change time not
  recorded".
- **Last delivery**: the status, HTTP code and time of the most recent
  delivery attempt. Never its payload or customer data.

The endpoint is plain text, not a link. **Do not visit, ping or test a
merchant's endpoint** as part of a review. The page never contacts it, and
neither should you without a separate, approved reason.

No Super Admin API returns a merchant's full webhook URL. The other
Super Admin reads return the same redacted form as this page:

- `GET /v1/admin/merchants/{id}/webhook-config` returns an `endpoint`
  object with no `webhook_url`.
- `GET /v1/merchants`, `POST /v1/merchants` and, for a Super Admin who is
  not a member of that business, `GET /v1/merchants/{id}` return
  `webhook_url: null` and `webhook_endpoint_display` instead.
- `GET /v1/merchants/{id}/webhooks` and `/{event_id}` (the delivery log),
  for a Super Admin who is not a member of that business, return delivery
  status only: `target_url: null`, `payload: null`, and
  `target_endpoint_display` instead. Payloads carry payment details and
  are not shown to Super Admins.

A merchant's own team still sees their full URL in the merchant portal,
so they can check what they configured.

## Notes are private

The note is visible only to Super Admins on this page, and is limited to
2,000 characters. Do not paste the full webhook URL, secrets, customer
details or payment details into a note.

## Audit trail

Every change is written to the audit log (Super Admin → Audit Logs):

| Action | Metadata |
| --- | --- |
| `webhook_endpoint_review.state_changed` | `from_state`, `to_state` |
| `webhook_endpoint_review.note_changed` | `note_change`: `added`, `edited` or `removed` |

Each row records the Super Admin who made the change, the merchant, the time,
IP address and user agent. The **note text and the webhook URL are never
written** to the audit log or to application logs. Saving without changing
anything writes no audit row.

## Search, filters and paging

Search by business name, Merchant ID (merchant code) or internal merchant
id. Filter by review state, and by whether a webhook is configured. Search,
filters and paging run on the server, 20 businesses per page.

## Deployment notes (for engineers)

- Migration: `supabase/migrations/20261209100000_merchant_webhook_endpoint_review.sql`
  adds `merchant_webhook_reviews` (RLS on, no policies, no anon/authenticated
  access), `merchants.webhook_url_updated_at` with a trigger that fires only
  when `webhook_url` changes, and the read-only, service-role-only function
  `admin_list_webhook_endpoints`.
- Until the migration is applied, the page shows "could not be loaded" and
  the API answers 503 `webhook_review_unavailable`. Nothing else is affected.
- Rollback: drop the function, the trigger and its function, the table and
  the column. Nothing else reads them.
- API: `GET /v1/admin/webhook-endpoints`, `PUT /v1/admin/webhook-endpoints/{merchant_id}/review`
  (`app/routers/admin_webhook_endpoints.py`). Redaction:
  `app/core/webhook_url_display.py`.
- The SQL has its own tests in `apps/api/tests/test_webhook_endpoint_review_postgres.py`.
  They need `TEST_DATABASE_URL` pointing at a disposable database, and are
  skipped otherwise. A skipped run means the SQL was not tested.
