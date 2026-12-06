# Direct Wallet Push — Partner Integration

For a billing platform collecting payments on behalf of InfinityPay
merchants. Written to be handed to the integrating engineer as-is.

Public reference pages: `/developers/collections`, `/developers/webhooks`,
`/developers/authentication`, `/developers/transaction-status`.

## How the pieces fit

```
Billing system ──API key──▶ InfinityPay ──▶ Selcom ──▶ Customer's wallet
       ▲                          │
       └────── webhook ───────────┘
```

The merchant integrates with **InfinityPay only**. InfinityPay holds the
Selcom relationship and calls Selcom from its own whitelisted backend
addresses. A merchant never holds, sees, or configures Selcom credentials,
and none appear in any API response, webhook payload, log line or doc.

A merchant's own IP allowlist governs access **to the InfinityPay API**.
It has nothing to do with Selcom's IP whitelist, which covers InfinityPay's
servers and is not a merchant concern.

## Merchant onboarding sequence

1. Merchant creates an InfinityPay account.
2. Super Admin verifies and approves the merchant. **Live keys do not work
   before approval.**
3. Merchant generates API credentials at `/portal/api-credentials`.
4. Merchant pastes the **secret key** into the billing system.
5. Merchant sets a webhook URL. A signing secret is optional — see
   **Proving a webhook came from us** below.
6. Billing system initiates Direct Wallet Push.

## Authentication

Send the secret key as a bearer token:

```
Authorization: Bearer sk_live_YOUR_SECRET_KEY_HERE
```

- `sk_live_…` — live money. `sk_test_…` — sandbox, no provider call, no
  real money.
- `pk_…` is a **public identifier, not a credential**. It cannot
  authenticate and is rejected outright if sent as a bearer token.
- The secret is shown **once**, at creation, and stored only as a
  SHA-256 hash. It cannot be recovered — rotate if lost.
- Server-side only. Never ship a secret key in a browser, mobile app, or
  anything a customer can open.
- Revoke at any time in the portal; a revoked key stops working
  immediately.

### There is no request signing today

Requests are authenticated by the bearer key over HTTPS, optionally
narrowed by an IP allowlist. **InfinityPay does not currently verify an
HMAC signature on inbound API requests** — do not build one expecting it
to be checked.

This is stated plainly rather than glossed: the protections in place are a
192-bit secret, TLS, per-key scopes, an optional IP allowlist, rate
limiting, and idempotency. Request signing is tracked as a follow-up and
would be additive — adding it will not break a key-only integration.

**Outbound** webhooks *are* signed. That is a separate mechanism, covered
below.

## Direct Wallet Push

```
POST https://api.infinitypay.me/v1/collections/wallet-push
Authorization: Bearer sk_live_YOUR_SECRET_KEY_HERE
Idempotency-Key: 8f1c2d3e-4b5a-6c7d-8e9f-0a1b2c3d4e5f
Content-Type: application/json
```

```json
{
  "amount": "5000.00",
  "currency": "TZS",
  "phone": "+255712345678",
  "customer_name": "Asha Mushi",
  "reference": "INV-2026-000412",
  "description": "March broadband subscription"
}
```

| Field | Required | Notes |
|---|---|---|
| `amount` | yes | Decimal string |
| `phone` | yes | Customer's wallet number |
| `currency` | no | Defaults to `TZS` |
| `customer_name` | no | |
| `reference` | no | Your order/invoice id, echoed back everywhere |
| `description` | no | |
| `merchant_id` | no | **You do not need this.** The API key already identifies the merchant. Accepted if sent, and rejected if it is not the key's own merchant. |

**There is no account id to look up.** Your API key is the only thing that
identifies the merchant — nothing else has to be fetched or configured
before your first call.

`Idempotency-Key` is a **required header**, not a body field.

### Response — 202 Accepted

```json
{
  "success": true,
  "data": {
    "collection_id": "3f2a...",
    "reference": "INV-2026-000412",
    "recovery_reference": "H4K7N2Q9TW",
    "status": "processing",
    "message": "Payment prompt sent. Please approve on your phone."
  }
}
```

> **`202` means the prompt was sent, not that payment succeeded.** Never
> mark an order paid from this response. Wait for the
> `collection.success` webhook, or poll
> `GET /v1/collections/{collection_id}`.

`recovery_reference` is a 10-character code the customer can be shown and
later type into an "Already paid" screen. It is a lookup key, not proof of
payment, and it is `null` on payments made before it was introduced. See
[PAYMENT_RECOVERY_REFERENCE_PARTNER_GUIDE.md](PAYMENT_RECOVERY_REFERENCE_PARTNER_GUIDE.md).

### Optional: Mixx by Yas below TZS 1,000 by USSD token

Instead of the 400 below, a Mixx by Yas payment from TZS 200 to below
TZS 1,000 can be paid by the customer entering a Selcom payment token over
USSD. No push is sent. It applies only if you send
`"accepts_next_actions": ["manual_ussd"]` and InfinityPay has enabled it
for the merchant (off by default). The response then carries a
`next_action`. See
[MIXX_MANUAL_USSD_FALLBACK.md](MIXX_MANUAL_USSD_FALLBACK.md). Without the
field, nothing below changes.

### Response — 400 Amount below the network minimum

Some networks refuse small pushes. We check the amount against the
customer's network **before** anything is created:

| Network | Minimum | Prefixes |
|---|---|---|
| Tigo / Mixx by Yas | TZS 1,000 | 065, 067, 070, 071, 077 |
| M-Pesa, Airtel Money, HaloPesa, TTCL Pesa | TZS 200 | all others |

Below the minimum, for example TZS 500 or TZS 999 to a Mixx by Yas
number, you get this response:

```
HTTP/1.1 400 Bad Request
```

```json
{
  "success": false,
  "error": {
    "code": "AMOUNT_BELOW_OPERATOR_MINIMUM",
    "message": "Minimum amount for Tigo / Mixx by Yas is TZS 1,000. Please enter TZS 1,000 or more, or use another mobile money network.",
    "details": null
  }
}
```

TZS 1,000 exactly is accepted. Below TZS 200 on any other network, the
code is the same and the message is `Minimum payment amount is TZS 200.`

**What did not happen:** no collection, no transaction and no checkout
order was created. No prompt was sent to the customer's phone, and no
`collection_id` was returned. There is nothing to look up and nothing will
arrive by webhook.

**What your billing system must do:**

1. **Show `error.message` to the customer as it is.** It is written for
   them, names their network, and tells them both ways forward. Do not
   replace it with a generic "Payment failed" or "Please wait".
2. **Stop the loading state immediately.** This is a final answer, not a
   pending one. Do not show "Waiting for approval…" or "Pending".
3. **Do not poll.** There is no `collection_id`. Polling
   `GET /v1/collections/{collection_id}` or a status endpoint for this
   request will never return a result.
4. **Do not retry automatically.** The same amount to the same number
   will be refused every time. Only send a new request after the customer
   changes the amount (at least TZS 1,000) or the number (another
   network). Use a new `Idempotency-Key` for that new request.

Branch on `error.code`, not on the HTTP status or the message text.
`400` is also used for other request errors. The message is for display,
and the code is what your code should check.

```js
if (!res.ok && body.error?.code === "AMOUNT_BELOW_OPERATOR_MINIMUM") {
  setLoading(false);
  showError(body.error.message); // display unchanged
  return; // no polling, no retry
}
```

Applies to `POST /v1/collections/wallet-push`,
`POST /v1/collections/selcom-pesa` and the older
`/v1/collections/ussd-push`, `/stk-push` and `/selcom-pesa-push`. It does
**not** apply the Mixx by Yas minimum to `POST /v1/collections` (hosted
payment page) or `POST /v1/collections/qr`. There the customer chooses
their network when they pay, so only the TZS 200 minimum applies.

> Sandbox keys (`sk_test_…`) run the same check and return the same
> response, whatever `simulate_status` you send, so you can test your
> handling of this error without a live key.

## Idempotency

Retry with the **same `Idempotency-Key`** and you get the original result
back — no second prompt to the customer, no second Selcom attempt. Reusing
a key with a *different* body is rejected rather than silently returning
the wrong result.

Generate one key per payment attempt (a UUID is fine) and reuse it for
every retry of that attempt. Do not reuse it for a genuinely new payment.

## Webhooks

The merchant sets the URL **in the portal**, signed in to their own
account.

**Your API key cannot do this for them.** `PATCH
/v1/merchant/webhook-config` exists but requires a dashboard session, not
an API key, so there is no way to register a receiving URL
programmatically. If you are a platform onboarding merchants, show each
one the URL you expect to receive on and have them paste it in
themselves.

**A signing secret is optional.** A merchant who never generates one
still receives every event; the delivery simply carries no
`X-Infinity-Signature` header. Which way you prove a delivery is genuine
is covered below.

Delivery is automatic. Events relevant here:

| Event | When |
|---|---|
| `collection.success` | Payment confirmed and the wallet credited |
| `collection.failed` | Terminal failure — see reason codes |
| `collection.pending_review` | Held for review; not yet credited |

### Payload

```json
{
  "event": "collection.failed",
  "merchant_code": "27048391",
  "collection_id": "3f2a...",
  "reference": "INV-2026-000412",
  "merchant_reference": "INV-2026-000412",
  "amount": "5000.00",
  "currency": "TZS",
  "status": "failed",
  "failure_reason_code": "user_cancelled",
  "failure_reason_message": "The customer cancelled the payment.",
  "failed_at": "2026-09-27T09:14:22Z",
  "cancelled_at": "2026-09-27T09:14:22Z",
  "timestamp": "2026-09-27T09:14:22Z"
}
```

`transaction_id`, `fee` and `net_amount` appear once a transaction exists
(i.e. on success). Never present: API keys, signing secrets, Selcom
credentials, or the provider's raw response.

### Proving a webhook came from us

Your callback URL is not a secret. It appears in config screens, support
threads, server logs and screenshots, so assume someone has it. Without a
check, anyone who does can POST `{"event":"collection.success", ...}` and
be believed.

Two ways to close that. **Pick one** — they are equally good, and neither
is more official than the other.

#### Option A — confirm by lookup (no secret needed)

Take `collection_id` from the delivery, ignore everything else it claims,
and ask us what actually happened:

```
GET https://api.infinitypay.me/v1/collections/{collection_id}
Authorization: Bearer sk_live_YOUR_SECRET_KEY
```

No query string and no `merchant_id` — your key already says which
merchant you are. (Until 2026-10-16 this route wrongly required a
`merchant_id` query parameter and returned `422` without it, while the
create endpoints did not. If you see
`{"loc": ["query", "merchant_id"], "msg": "Field required"}`, you are
talking to an API build from before that fix.)

**`{collection_id}` is the id we returned**, not your own reference. It
arrives as `collection_id` in the create response and in every webhook
delivery. Looking up your own `merchant_reference` instead — the value
you sent us, like `ORDER-12345` — returns `404`, because it is your
identifier for the payment and not ours. Store our `collection_id`
against your order when you create the payment, and use it for every
later lookup.

Act only on the `status` in **our** reply. A forged webhook then achieves
nothing: it makes you ask us a question, and we answer truthfully. The
forger cannot fake the answer without your secret key.

This needs no new credential, nothing to distribute or rotate, and it is
what InfinityPay itself does with its own provider's unsigned callbacks.
It costs one extra HTTP call per event.

#### Option B — verify the signature

Generate a signing secret in the portal. Every delivery then carries
`X-Infinity-Signature`: an HMAC-SHA256 hex digest of the **exact raw
body**, keyed with that secret. Sign the bytes you received — parsing and
re-serialising changes them.

```python
import hmac, hashlib
expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
if not hmac.compare_digest(expected, request.headers["X-Infinity-Signature"]):
    return 401
```

No extra HTTP call, but a second credential to carry to every merchant
and rotate when it leaks.

#### Whichever you pick

Also sent: `X-Infinity-Event`, `X-Infinity-Delivery` (dedupe on this), and
`X-Infinity-Timestamp` (Unix seconds; **not** signed — verify over the
body alone).

Check the `amount` and `reference` against the order you are about to
settle. Both options prove the event is real; neither proves it belongs to
the invoice you had in mind, and a genuine small payment must not settle a
large one.

### Test deliveries look like real ones — on purpose

**Send Test Webhook** posts a payload whose body reads
`"event": "collection.success"` with `"status": "successful"`. That is
deliberate: it means your real success handler is the thing being
exercised, not a special-cased branch you would never run in production.

It also means a handler that keys only on the body's `event` field will
treat a test as a real payment. **Reject test deliveries explicitly**,
using either signal:

```python
if payload.get("test") is True:
    return 200          # acknowledge, do not fulfil
if request.headers.get("X-Infinity-Event") == "webhook.test":
    return 200
```

A test delivery also carries all-zero UUIDs for `collection_id` and
`transaction_id`, and the reference `TXN-TEST0000`, so any of those is a
reliable tell. Real events never set `test`.

### Testing your handler without spending money

A sandbox push (`sk_test_…`) queues the **same events a live one would** —
`collection.success`, `collection.failed`, `collection.pending_review` —
so you can exercise your real handler end to end before any money is
involved. Use `simulate_status` on the create call to choose the outcome.

Every sandbox event carries `"sandbox": true`. Treat it exactly like
`"test": true`: acknowledge it, never fulfil on it.

That gives you three distinct things to handle, and you should handle all
three before going live:

| Source | Marker | Fulfil? |
|---|---|---|
| Send Test Webhook | `"test": true` | No |
| Sandbox push | `"sandbox": true` | No |
| Live push | neither field present | **Yes** |

### Retries

Any `2xx` is success. Anything else retries up to **5 attempts** —
immediately, then after 1, 5, 15 and 30 minutes — then the event is marked
`failed` and dropped. Timeout is 8 seconds, so return `200` as soon as
you have stored the event and process afterwards.

Treat deliveries as **at-least-once** and make handling idempotent.

Inspect attempts at `GET /v1/merchant/webhook-events`.

## Statuses

| Status | Meaning | What to do |
|---|---|---|
| `processing` | Prompt sent, customer has not acted | Wait |
| `successful` | Paid and credited | Fulfil |
| `failed` | Terminal failure | Read `failure_reason_code` |
| `pending_review` | Held for review | Wait; do not fulfil |
| `reversed` | Reversed after completing | Reverse fulfilment |

## Failure reason codes

`failure_reason_code` is a closed set, safe to `switch` on.
`failure_reason_message` is a sentence about the payment, written for the
merchant (for example "The customer does not have enough balance."). To
show the **customer** something, use `failure_customer_message_en` /
`failure_customer_message_sw` where they are set; see
[Insufficient customer balance](#insufficient-customer-balance-captive-portals).

| Code | Meaning |
|---|---|
| `user_cancelled` | Customer cancelled |
| `provider_declined` | Declined by the provider |
| `reversed` | Reversed after completing |
| `expired` | Expired before approval |
| `provider_unavailable` | Provider unreachable; retryable |
| `insufficient_balance` | Not enough balance |
| `wrong_pin` | Wrong PIN / authorization failed |
| `timeout` | Authorization timed out |
| `unknown_provider_error` | Cause not identifiable |

Handle unknown codes gracefully — the set can grow.

## Insufficient customer balance (captive portals)

When the customer's mobile-money wallet cannot cover the payment, the
collection fails with:

| Field | Value |
|---|---|
| `status` | `failed` |
| `failure_reason_code` | `insufficient_balance` |
| `failure_reason_message` | `The customer does not have enough balance.` (for the merchant) |
| `failure_customer_message_en` | `You do not have enough balance to complete this payment. Please top up your mobile-money wallet and try again.` |
| `failure_customer_message_sw` | `Huna salio la kutosha kukamilisha malipo. Tafadhali ongeza salio, kisha jaribu tena.` |

This is not the same as a merchant's InfinityPay wallet being short for a
withdrawal or payout. That is an API error on the payout call, with its
own `insufficient_balance` error code in the error envelope, and has
nothing to do with a customer's payment.

We report `insufficient_balance` only when the provider has confirmed it
with a code we have verified. A decline, an expiry or a cause we cannot
identify keeps its own code (`provider_declined`, `expired`,
`unknown_provider_error`) and is never reported as a balance problem.

`failure_customer_message_en` and `failure_customer_message_sw` are set
only for codes that have customer wording; today that is
`insufficient_balance` alone. For every other code they are `null`: show
your own generic message.

### Where you receive it

**In the create response**, when the provider refuses the push straight
away. This is the usual case for a short balance. No `collection.failed`
webhook is sent for a push that fails here, so read this response.

```json
{
  "success": true,
  "data": {
    "collection_id": "3f2a...",
    "reference": "INV-2026-000412",
    "recovery_reference": "H4K7N2Q9TW",
    "status": "failed",
    "message": "The customer does not have enough balance.",
    "failure_reason_code": "insufficient_balance",
    "failure_reason_message": "The customer does not have enough balance.",
    "failure_customer_message_en": "You do not have enough balance to complete this payment. Please top up your mobile-money wallet and try again.",
    "failure_customer_message_sw": "Huna salio la kutosha kukamilisha malipo. Tafadhali ongeza salio, kisha jaribu tena.",
    "amount": null,
    "currency": null,
    "next_action": null
  }
}
```

The HTTP status is still `202`. When the response says `processing`, the
four failure fields are `null`: the outcome is not known yet, and a
`processing` push is never a payment.

**In the `collection.failed` webhook**, when the failure is learned after
the push was accepted (through the provider's verified callback or our own
status check):

```json
{
  "event": "collection.failed",
  "merchant_code": "27048391",
  "collection_id": "3f2a...",
  "reference": "INV-2026-000412",
  "merchant_reference": "INV-2026-000412",
  "recovery_reference": "H4K7N2Q9TW",
  "amount": 5000.0,
  "currency": "TZS",
  "status": "failed",
  "reason": "...",
  "failure_reason_code": "insufficient_balance",
  "failure_reason_message": "The customer does not have enough balance.",
  "failure_customer_message_en": "You do not have enough balance to complete this payment. Please top up your mobile-money wallet and try again.",
  "failure_customer_message_sw": "Huna salio la kutosha kukamilisha malipo. Tafadhali ongeza salio, kisha jaribu tena.",
  "failed_at": "2026-12-06T09:14:22Z",
  "timestamp": "2026-12-06T09:14:22Z"
}
```

Verify it as described in [Proving a webhook came from us](#proving-a-webhook-came-from-us).
Switch on `failure_reason_code`, not on `reason`: `reason` is older free
text, kept for existing integrations.

**In `GET /v1/collections/{collection_id}`**, always, whichever way the
failure arrived. A failed payment is still a successful lookup: `200`
with `"status": "failed"`.

```json
{
  "success": true,
  "data": {
    "collection_id": "3f2a...",
    "reference": "INV-2026-000412",
    "recovery_reference": "H4K7N2Q9TW",
    "status": "failed",
    "amount": "5000.00",
    "currency": "TZS",
    "method": "wallet_push",
    "provider_payment_status": null,
    "failure_reason": "The customer does not have enough balance.",
    "failure_reason_code": "insufficient_balance",
    "failure_reason_message": "The customer does not have enough balance.",
    "failure_customer_message_en": "You do not have enough balance to complete this payment. Please top up your mobile-money wallet and try again.",
    "failure_customer_message_sw": "Huna salio la kutosha kukamilisha malipo. Tafadhali ongeza salio, kisha jaribu tena.",
    "failed_at": null,
    "cancelled_at": null,
    "created_at": "2026-12-06T09:14:20Z",
    "updated_at": "2026-12-06T09:14:21Z",
    "next_action": null
  }
}
```

Payments that failed before this mapping existed are reported the same way
here, even though their webhook said `provider_declined` at the time.

### What your captive portal should do

1. **Read the outcome on your server**, from the create response, the
   verified `collection.failed` webhook or the status lookup.
2. **Show the customer the localized message**: `failure_customer_message_sw`
   or `failure_customer_message_en`, as text, not HTML.
3. **Stop waiting for that attempt.** It is final. Stop polling and clear
   any "waiting for approval" spinner.
4. **Keep the selected package on screen**, so the customer can top up and
   press pay again.
5. **Never activate internet for a failed payment.** Activate only on
   `collection.success` or a status lookup that says `successful`.
6. **Never retry the push automatically.** A new attempt needs the
   customer's own action, and it is a new request with a **new**
   `Idempotency-Key`. Reusing the old key returns the old, failed result.
7. **Never put your API key in browser JavaScript.** The portal page asks
   your server, and your server calls InfinityPay.

## A push does not stay pending forever

If the customer never acts — dismisses the prompt, walks away, mistypes
their PIN — the collection is closed after about **30 minutes** with
`collection.failed` and `failure_reason_code: "expired"`.

This matters if you are billing subscribers: every push you start now
reaches a terminal state, so nothing sits in your system as "awaiting
payment" indefinitely. Before this existed, an abandoned push simply
never resolved.

We ask the provider one final time before closing anything, so a payment
that quietly succeeded is settled rather than expired.

### A `failed` can, rarely, be followed by a `success`

For **24 hours** after expiring a collection we keep asking the provider
about it. If it turns out the customer did pay after all, the collection
is settled properly: the wallet is credited and you receive
`collection.success` for a collection you were already told had failed.

This is deliberate. The alternative is keeping quiet for a day, or
crediting a merchant for money we told you never arrived.

Handle it by keying on `collection_id` and **letting the latest event
win**, rather than ignoring anything that arrives after a terminal one.
Concretely: don't cancel a subscriber's service irreversibly the instant
`collection.failed` lands for an `expired` reason — or if you do, make
reactivation automatic when the later `success` arrives. Every other
`failure_reason_code` is final and will not be revisited.

## Rate limits

Creation endpoints are limited on two dimensions at once, per minute:

| Limit | Default | Applies to |
|---|---|---|
| Per API key | 30 | Each key independently |
| Per source address | 60 | Everything arriving from one address |

Both matter to a platform. Your merchants share the second one, because
they all reach us from your servers — so the address limit, not the key
limit, is what a bulk run hits first. The key limit is there so one
merchant's billing cycle cannot consume the whole allowance and lock out
its neighbours.

Over either limit you get `429` with a `Retry-After` header in seconds.
Honour it: the limits are deliberately close to what our payment
provider will accept downstream, so pacing against `Retry-After` is
faster end to end than retrying hard and being refused again.

For a bulk run, pace at roughly **one request per second per key** and
spread merchants across the run rather than finishing one before
starting the next. A refused request still counts against the address
limit, so retrying into a `429` makes the queue longer, not shorter.

If your volume needs more than this, ask before the run rather than
discovering it mid-cycle — the ceiling is a provider limit, not an
arbitrary one, and raising it is a conversation with them.

## IP allowlist (optional)

Off by default: a valid key from any address works.

Enabled per key in the portal, it restricts that key to your billing
servers' addresses. A request from anywhere else is rejected with a
generic error that reveals nothing about the allowlist, and the rejection
is written to the audit log.

If you use it, add every egress address your servers can present, and
remember to update it when your infrastructure changes — a silent IP
change looks exactly like a compromised key.

## Go-live checklist

1. Merchant account created and **approved** by Super Admin.
2. Live API key generated; secret stored server-side only.
3. Webhook URL set. Signing secret generated **only if** you intend to
   verify signatures rather than confirm by lookup.
4. **Send Test Webhook** from the portal; confirm your verifier accepts it.
5. Optional: enable the IP allowlist and confirm a request still succeeds.
6. Sandbox run with `sk_test_…` — no real money, no provider call.
7. One live push at the smallest workable amount, to a phone you control.
8. Confirm: `202` received → webhook delivered → collection `successful`
   → merchant wallet ledger credited, showing the customer's phone.
9. Confirm a deliberate failure (customer declines the prompt) arrives as
   `collection.failed` with `failure_reason_code: "user_cancelled"`.

## Live testing caution

Every live push moves real money and consumes the shared outbound Selcom
budget. Use the smallest workable amount, keep the number of live tests
low, and get explicit owner approval first. Prefer `sk_test_…` for
anything repeatable.

---

# Operator notes (not for the partner)

## Deploy order

1. **Apply the migration first**, before the API deploy:
   `supabase/migrations/20260927010000_collection_failure_reason_codes.sql`.
   It is purely additive (`add column if not exists`), rewrites nothing,
   and backfills nothing — historical rows keep their existing
   `failure_reason` untouched. Deploying the API first is safe too: the new
   columns are only written on a failure, so the worst case is a brief
   window where a failed collection has no normalized code.

2. **Then set `WEBHOOK_DELIVERY_INTERVAL_SECONDS=30`** in Railway.

   Until that variable is set, **nothing is delivered** — the default is 0,
   which disables the scheduler exactly like the two reconciliation loops.
   The queue keeps filling and will drain once it is switched on. This is
   the single most important step: without it the partner's integration
   silently falls back to polling.

## What actually changed behind the docs

`enqueue_webhook_event` has written `webhook_events` rows since the
beginning and **nothing ever read them** — its own docstring called
delivery "future work for a background worker". So the Collections API
told partners to wait for `collection.success` while that event was never
sent. `app/services/webhook_delivery.py` is that worker.

Because delivery was never live, no merchant has a receiver that has ever
been hit by real traffic. Expect first-delivery failures from endpoints
that were configured optimistically months ago and never tested; they will
retry five times and then stop, which is the intended behaviour.

## Known gaps, stated plainly

- **No inbound request signing.** API key + TLS + optional IP allowlist
  only. The partner doc says so explicitly rather than implying HMAC. This
  is the main follow-up before a second large partner.
- **`wrong_pin` and `timeout` never fire yet.** The codes exist and are
  documented, but no confirmed Selcom response distinguishes those cases,
  so they resolve to `provider_declined` or `unknown_provider_error`. Add
  the mapping in `app/services/failure_reasons.py` once a real response
  proves the code — nothing else needs to change.

  **`insufficient_balance` now fires**, as of 2026-12-02, on Selcom
  resultcode `9009`. The evidence: of 13,019 collections carrying that
  code, the number whose provider message is not about balance is zero.
  It is also the largest single failure cause here — 13,005 of the 16,413
  collections stored as `provider_declined` are this, so most of what
  this API used to call "declined" meant the customer had no money.
  Expect to see it often, and treat it as a retry-later rather than an
  error on your side.

  Payments that failed *before* this mapping existed report it too. The
  stored code is re-derived on read, so a payment that failed last week
  answers `insufficient_balance` today — but any webhook you already
  received for it said `provider_declined`. The refinement only ever
  makes a vague code specific and never changes one that already named a
  cause, so the two can disagree only in that direction.

  `expired` was in this list until `app/services/collection_expiry.py`
  existed. Note that in practice it now absorbs most of what those three
  codes would have described: Selcom reports a wrong PIN or an ignored
  prompt as an indefinite `PENDING`, not as a distinguishable failure, so
  a customer who mistyped their PIN reaches the merchant as `expired`.
  That is honest — we genuinely do not know which it was — but it means
  `expired` is not a rare code, it is the normal outcome for any push the
  customer did not complete.
- **Delivery is single-replica.** The sweep has no cross-process lock, so
  two API replicas would each deliver the same event. Same constraint as
  the in-memory rate limiter, and fine at one replica.

## Before the partner's first live run

- Confirm `SELCOM_OUTBOUND_MAX_PER_MINUTE` against Selcom's real limit.
  It is currently a guess (60), and a billing run across hundreds of
  subscribers is exactly the burst it was set for.

  This number is now load-bearing twice over:
  `COLLECTION_CREATE_MAX_PER_MINUTE_PER_IP` defaults to the same 60,
  deliberately, so we reject at the door rather than queueing requests
  behind a provider slot that will not free in time. If Selcom confirms
  a higher limit, raise both together; raising only the inbound one
  moves the queue rather than removing it.

- The inbound creation limit was per-IP only, at 20/min, which one
  aggregator's billing run exhausted in seconds while also starving
  every other merchant behind the same address. It is now per-IP **and**
  per-key (`COLLECTION_CREATE_MAX_PER_MINUTE_PER_KEY`, default 30). The
  per-key half is what makes an aggregator workable; the per-IP half is
  what stops one host multiplying its allowance by opening more keys.
- Bound the reconciliation sweep, which polls Selcom once per pending
  collection and shares that same budget.
