# Merchant SMS (Upesi SMS)

> **Provider changed 2026-12-11:** OasisTech BulkSMS was replaced by
> [Upesi SMS](https://upesisms.com/docs). Configuration moved from
> `OASIS_SMS_*` to `UPESI_SMS_*`. The OasisTech delivery callback was removed,
> and the provider "dry run" is now a local estimate. The queue, templates,
> recipient rules, lease, rate limiting, retry/backoff, Super Admin
> authorization and audit trail are unchanged. Sections below the
> "Idempotency" heading describe Upesi; the earlier sections describe
> message content and are provider-independent.

Transactional payment alerts to merchants, and Super Admin announcements.

**Recipients are merchants only.** No code path here can address a paying
customer: every recipient is resolved from
`merchant_notification_settings.sms_notification_phone` or
`merchants.contact_phone`, and `sms_messages` has no column that could
hold a customer number. There was no earlier SMS implementation in this
repository, so there was no payer-notification behaviour to remove — the
only pre-existing mentions of SMS were marketing copy on the public site,
which is untouched.

**Nothing here can change a payment.** The dispatcher reads and writes
`sms_messages` and talks to the provider. It never touches a ledger
account, ledger entry, transaction or collection. An SMS that fails,
duplicates or never sends cannot alter what a merchant is owed, and an
SMS outage cannot delay a merchant webhook — webhook delivery is a
separate sweep with a separate lease.

## The message

```
InfinityPay: Umepokea TZS {amount}. Makato: TZS {fee}. Kiasi halisi: TZS {net}. Salio baada ya muamala: TZS {closing_balance}. Kumbukumbu: {reference}.
```

Every figure is copied from a committed record and none is recomputed.
`gross`/`fee`/`net`/`reference` come from the `transactions` row the
ledger posted against. `net` is read, never derived from `gross - fee` —
a second opinion in a text renderer is how two sources of truth start.

### Where the closing balance comes from, and why

`ledger_entries.balance_after` for that posting's merchant-wallet leg.
`post_ledger_entries()` writes it under the same row lock as the balance
check (`20260828020000`) and never updates it afterwards, so it is the
balance *this payment produced*.

It is deliberately **not** `transactions.balance_after`. That column's own
migration (`20260828030000`) documents it as tracking the *most recent*
posting for a transaction, so a later reversal rewrites it — which would
silently change the number in a message already queued or already sent.

The value is frozen into the `sms_messages` row at enqueue time, along
with the fully rendered body. A withdrawal or a second payment a minute
later cannot reach it.

**Postings with no snapshot are skipped, not estimated.** Rows predating
those columns have `balance_after = NULL`, and the migration is explicit
that there is no sound way to reconstruct one. The merchant gets no SMS
and the Super Admin screen shows the reason. A balance that is merely
plausible is worse than none.

## When an alert is queued

Only after `post_collection_entries` has committed, in the two paths that
credit a merchant:

- `resolve_collection()` — the funnel for the Selcom callback, the manual
  "Refresh status" action and the reconciliation sweep
- `finalize_pending_review_collection()` — a Super Admin clearing a
  self-payment risk alert

Never for initiated, pending, failed or cancelled payments. An accepted
STK prompt is not payment success and does not reach that branch.

### Duplicate protection

A partial unique index on `(collection_id, merchant_id, purpose)` for
`collection_alert` rows. The Selcom callback and the reconciliation sweep
routinely resolve the same collection at once; `resolve_collection`'s own
guard already prevents a double credit, and this is the equivalent
guarantee for the message. The loser of that race gets a constraint
violation, which is the correct outcome.

There is **no transactional outbox in this codebase** — `enqueue_webhook_event`
has always been a separate operation after the ledger posting, and SMS
follows the same shape deliberately. Coupling the enqueue into
`post_ledger_entries` would make an SMS failure capable of rolling back a
payment, which the brief forbids. The cost is a narrow window: a crash
between the ledger commit and the enqueue loses that one alert. It cannot
produce a wrong alert or a double credit.

## Idempotency

Every queued row carries a stable key, derived from the message subject
(for example `ipay-d-{disbursement_id.hex}` for a withdrawal
confirmation), written **before the first attempt**, at most 64 visible
ASCII characters. It is sent to Upesi as the documented `reference`
field.

Upesi documents: *"Sending the same reference again returns the first
result and is not charged twice"*, with `"duplicate": true` on the replay.
So every retry is safe: a timeout, a 5xx, a crash mid-send, a reclaimed
lock, a pause. All of them resend the identical message under the
identical reference. **No code path mints a new reference to retry.** The
only fresh reference is the Super Admin diagnostics "send" test, which is
a deliberate one-off and is never retried automatically.

Not documented by Upesi: how long a reference is remembered, whether it
is scoped to the account, and its allowed characters or length. See
"Gaps" below.

## Upesi API contract used

Source: https://upesisms.com/docs and https://upesisms.com/ai.md, read
2026-12-11.

| | |
|---|---|
| Base | `https://upesisms.com/v1`. **Fixed in code** (`app/services/sms_provider.py`); there is no base-URL variable. |
| Auth | `Authorization: Bearer <UPESI_SMS_API_KEY>`, `Content-Type: application/json` |
| Send | `POST /sms/send` with `{"to", "message", "sender_id", "type": "transactional", "reference"}`, one recipient per request |
| Balance | `GET /account/balance` → `data.credits` (display only) |
| Redirects | Never followed (`follow_redirects=False`), so the bearer key cannot be forwarded to another host |
| Timeout | `UPESI_SMS_TIMEOUT_SECONDS` (default 15, clamped 1–60) |
| Message size | At most 5 parts (765 GSM-7 / 335 UCS-2 characters). Longer messages are refused locally before any request is made, and a campaign longer than this cannot be dispatched. |

Not used: the bulk, OTP, events, history and message-status endpoints, the
`Idempotency-Key` header (the `reference` body field is used instead, so the two
can never disagree), `schedule_at`, `vars` and the reseller `X-Account-Id`.

### Outcomes

| Upesi answer | Outcome | Row status | Behaviour |
|---|---|---|---|
| 2xx `success:true`, message `queued`/`scheduled`/`awaiting_approval`/`submitted`/`sent`/`unknown`/`delivered` | `accepted` | `pending` | Accepted by Upesi. **Not delivered.** Terminal: never resent, no retry button. |
| 2xx with `"duplicate": true` | `duplicate` | `pending` | First send with this reference stands. Nothing new sent or charged. |
| 2xx, message `failed`/`rejected`/`expired`/`dnd`, or every recipient skipped | `rejected` | `failed`, parked | Same reference would replay the same result. |
| 402 `insufficient_credits` | `no_credits` | `failed`, parked | Nothing sent or charged. No retry storm. |
| 401 `missing_token`/`invalid_token`, 403 `permission_denied`/`ip_not_allowed`/`account_suspended`/…, 404, 422 `sender_not_approved`/`invalid_phone`/`too_long`/…, any other 4xx | `config` | `failed`, parked | A person must fix something. |
| 429 `rate_limited` | `throttled` | `queued` | Waits `Retry-After` (1–3600 s, default 60). Does not spend an attempt. |
| 503 `sending_paused` | `paused` | `queued` → `failed` after 5 attempts | Documented: nothing sent or charged. Retried every 5 min, same reference. |
| 5xx (incl. `server_error`, a 503 that is not the pause), timeout, network error, 3xx, unreadable/oversized/unfamiliar 2xx | `unknown` | `queued` → `unknown` after 5 attempts | Retried with the **same** reference. |

`failed` rows can be requeued by a Super Admin. `pending` and `unknown`
cannot, from the UI or the API: Upesi may already hold those messages.

### What is stored, logged and shown

- Stored on the row: Upesi `message_id` (in `provider_ref`, validated
  `[A-Za-z0-9_-]{1,64}`), a status word from the documented list, credits
  (bounded), and `last_error`, which is **our own wording** for an
  allowlisted error code. Upesi's free-text `error.message` and the raw
  response are never stored. An unrecognised code is shown as
  `HTTP <status>` only.
- Logged: `sms_provider_result outcome=… http=… code=…`. Never a phone
  number, message body, API key, header or provider text.
- `provider_sms_log_id` and `sms_provider_events` belonged to the previous
  provider. They are kept for history and are no longer written.

## Delivery status and callbacks: not available

- **Upesi documents no delivery callback** (no webhook, URL registration,
  signature or payload). The OasisTech HMAC route `POST
  /v1/sms/callbacks/oasis` has been **removed**. No route under `/v1/sms/`
  exists, and tests assert this. Nothing accepts an unsigned delivery
  report.
- **Delivery polling is not implemented.** Upesi documents `GET
  /v1/sms/{message_id}` and `GET /v1/sms/status?ids=…` (≤100 ids) with
  final states `delivered`/`failed`/`rejected`/`expired`/`dnd`. A bounded,
  read-only reconciliation sweep could be added later behind its own lease
  and rate budget, but it is out of scope for this change.
- So an accepted message stays **`pending` ("Accepted · delivery
  unconfirmed")** permanently, `sent_at` stays empty, and nothing in the
  API or UI says "delivered". If a merchant reports a missing SMS, look the
  `provider_ref` up in the Upesi dashboard.

## Preview, cost estimate and balance

Upesi has **no dry-run or quote endpoint**. Every call to `/sms/send` is a
real, chargeable message. Therefore:

- `POST /v1/admin/sms/preview` and `POST /v1/admin/sms/dry-run` are **local
  estimates**. They count parts from the text (GSM-7 160/153, UCS-2
  70/67), assume 1 credit per part per recipient, and multiply by
  `UPESI_SMS_ESTIMATED_CREDIT_COST_TZS`. They return `estimate_only: true`,
  `confirmed_by_provider: false`, `enough_credits: null`, and **never call
  Upesi**. The Compose screen's "Check cost with provider" button was
  removed.
- The diagnostics test endpoint's `dry_run` mode is a local check
  (key/sender configured, within 5 parts). It does **not** prove that the
  key works, that the sender is approved or that the account has credits.
- The **balance** (`GET /account/balance`) is a separate, display-only
  lookup on the overview and settings screens. When it cannot be read it is
  shown as "Unavailable", never as zero.

## Rate limiting

Upesi documents **10 requests/second per account** by default (600/min).
We send at **240/min** by default, and any configured value is clamped to
1–540.

This is an **in-process** counter. It is equivalent to an account-wide
limit *only because* the dispatch sweep holds the `sms_dispatch`
scheduler lease and therefore runs in exactly one replica at a time.
Remove that lease and this silently becomes a per-replica limit. The
dispatcher's 300-second row lock is far longer than the maximum 60-second
request timeout, so a slow request is never reclaimed while in flight.

## Cost

1 Upesi credit = 1 SMS part. GSM-7 is 160 characters (153 when split);
Unicode is 70 (67 when split). One curly quote, long dash or emoji moves a
message to Unicode and roughly doubles its cost. The Compose screen shows
the encoding and part count as you type.

A payment receipt is **not** assumed to fit one part. References and
amounts are never shortened to force a one-part message.

All TZS figures are **estimates** at `UPESI_SMS_ESTIMATED_CREDIT_COST_TZS`.
That is not the negotiated price, and Upesi never confirms it.

## Migrations

No migration is needed for Upesi. The existing tables (`sms_messages`,
`sms_campaigns`, `sms_provider_events`, the `sms_dispatch` lease) are
reused as they are. `sms_provider_events` is now unused. Historical
migrations still mention OasisTech in comments and are deliberately not
edited.

## Railway environment (API service only)

```
UPESI_SMS_ENABLED=false
UPESI_SMS_API_KEY=<Upesi key: set on the API service only, never in git>
UPESI_SMS_SENDER_ID=<sender ID already APPROVED on the Upesi account>
UPESI_SMS_DISPATCH_INTERVAL_SECONDS=0
UPESI_SMS_RATE_LIMIT_PER_MINUTE=240
UPESI_SMS_TIMEOUT_SECONDS=15
UPESI_SMS_BATCH_SIZE=50
UPESI_SMS_ANNOUNCEMENT_BATCH_SIZE=20
UPESI_SMS_WELCOME_ENABLED=false
UPESI_SMS_WITHDRAWAL_ENABLED=false
UPESI_SMS_ESTIMATED_CREDIT_COST_TZS=25
```

Remove the old `OASIS_SMS_*` variables (including `OASIS_SMS_WEBHOOK_SECRET`
and `OASIS_SMS_BASE_URL`); nothing reads them any more. Super Admin alert
variables (`SUPER_ADMIN_SMS_*`) are unchanged.

**None of these may be set in `apps/web` or `apps/mobile`.** No
`NEXT_PUBLIC_` variable exists for any of them, and the frontend secret
scan fails if `UPESI_SMS_API_KEY` appears in `apps/web/src`. The committed
secret scan also flags a `usms_live_…` key value anywhere in the repo.

## Provider prerequisites (not verified by any test)

Code tests use mocked HTTP only. None of the following is verified:

- The Upesi account is verified and able to send (`documents_required`
  otherwise).
- The sender ID is **approved** on the account (`sender_not_approved`
  otherwise).
- The negotiated price per credit, and enough credits on the account.
- The API key: valid, has permission to send (and to read the balance, if
  wanted), and is not IP-restricted to addresses Railway does not use.
- Real delivery to handsets on each Tanzanian network.

## Rollout (switching from OasisTech)

1. **Before deploying**, check the queue in Super Admin → SMS (or
   `sms_messages`) for rows in `queued`, `sending`, `failed` or `unknown`.
   Those rows were last offered to OasisTech, under keys Upesi has never
   seen. Upesi cannot recognise them as duplicates, so if OasisTech
   actually sent any of them, sending again through Upesi would deliver a
   second SMS. Cancel or review them before enabling Upesi.
2. Deploy the API. Without `UPESI_SMS_ENABLED=true` the dispatcher does
   not start and nothing is enqueued, so after this deploy **SMS is off
   until the new variables are set**, even if `OASIS_SMS_ENABLED=true` was
   set before.
3. Set `UPESI_SMS_API_KEY` and `UPESI_SMS_SENDER_ID` on the API service.
   Confirm Super Admin → SMS → Settings shows the key as Configured, the
   sender ID and a provider credit figure. "Unavailable" means the key,
   permission, IP restriction or network needs checking.
4. Diagnostics → test SMS: `preview`, then `dry_run` (local only), then one
   `send` to the operator number. Expect "accepted by the provider
   (queued) – delivery to the handset is not confirmed", then check that
   the phone actually received it and the Upesi dashboard shows it.
5. Set `UPESI_SMS_ENABLED=true` and `UPESI_SMS_DISPATCH_INTERVAL_SECONDS=30`.
   Turn on one automatic message (`UPESI_SMS_WITHDRAWAL_ENABLED` or
   `UPESI_SMS_WELCOME_ENABLED`) and watch the first real messages reach
   `Accepted · delivery unconfirmed` with a `provider_ref`.
6. Widen gradually. Enabling SMS never sends for events that already
   happened, because nothing is enqueued while the flag is off.

## Monitoring

- Super Admin → SMS → Overview: queue depth and age, accepted count, skip
  reasons, recent errors (our wording), provider credits.
- Log lines (`infinity.sms`): `scheduled_sms_dispatch`,
  `sms_provider_result`, `sms_reclaimed_abandoned`,
  `sms_dispatch_not_configured`, `sms_balance_unavailable`.
- Worth alerting on: queue age climbing, any `unknown` row, a run of
  `paused`/`no_credits`, and the balance falling. Upesi has no "credits
  low" callback, so watch the overview figure.

No phone number, message body, provider text, header or API key is ever
logged.

## Rollback

Set `UPESI_SMS_ENABLED=false` and redeploy (or restart).

Dispatch stops. Queued rows stay queued, history is kept, messages already
accepted by Upesi still go out (they are on Upesi's side), and **no
financial record changes**. There is nothing to undo in the database.

Going back to OasisTech requires reverting this code change and restoring
the `OASIS_SMS_*` variables. Configuration alone cannot do it.

## Gaps and open questions for Upesi

- HTTP status of a duplicate send: the docs show 201 for a first send, and
  ai.md says a duplicate returns 200. Both are handled (any 2xx).
- `reference` retention period, scope (per account?) and allowed
  format/length are not documented. Ours are ≤64 chars of `[a-z0-9-]`.
- Whether `{word}` in a message body is treated as a `vars` placeholder
  when no `vars` are sent is not documented. Our templates contain no braces;
  campaign text written by a Super Admin could.
- Announcements are sent as `transactional`, which is Upesi's default.
  Whether Upesi or TCRA expect `promotional` for merchant announcements
  (which Upesi holds outside 06:00–21:00) is a policy question.
- No sandbox or test key is documented. Every live test is a charged SMS.
- Redirect behaviour is not documented; we never follow redirects.

## What is deliberately not built

- **No merchant-facing view of `sms_messages`.** The table has no
  merchant RLS policy.
- **No retry button for `sent`, `pending` or `unknown`.** All are states
  where the provider may already hold the message.
- **No delivery-status sweep, no callback.** See above.
- **No scheduled sends, bulk endpoint or OTP.**
