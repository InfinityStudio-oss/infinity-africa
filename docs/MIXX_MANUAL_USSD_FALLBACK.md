# Mixx by Yas payments below TZS 1,000: manual USSD token

For billing systems (for example Wi-Fi hotspot and ISP billing) that start
payments with `POST /v1/collections/wallet-push`.

> **Status: built, switched off.** This route is off by default and is
> turned on one merchant at a time, only after the token, shortcode and
> callback flow has been validated with Selcom. Until InfinityPay confirms
> it is on for your merchant, every request behaves exactly as it does
> today. See [Before you rely on it](#before-you-rely-on-it).

## The problem

Mixx by Yas refuses a mobile money push below TZS 1,000. Today such a
request is refused before anything is created:

```json
HTTP/1.1 400
{"success": false, "error": {"code": "AMOUNT_BELOW_OPERATOR_MINIMUM", "message": "Minimum amount for Tigo / Mixx by Yas is TZS 1,000. ..."}}
```

With this route, an eligible payment gets a Selcom payment token instead.
The customer dials a USSD code on their own phone and enters the token.
**No push is sent.** Your package price does not change.

## Who gets it

All of these must be true. If any is not, you get today's behaviour:

| Condition | Notes |
|---|---|
| You opted in on the request | `accepts_next_actions: ["manual_ussd"]` (below) |
| InfinityPay enabled it for the merchant | Off by default; enabled per merchant |
| A live key | Sandbox keys keep today's 400. See [Testing](#testing) |
| Currency is `TZS` | |
| Amount is at least TZS 200 and below TZS 1,000 | Below TZS 200 is still refused. TZS 1,000 and above is still a normal push |
| The phone number is Mixx by Yas | Worked out from the number's prefix (065, 067, 070, 071, 077), the same table the push minimum uses |

**About the prefix.** A number keeps its prefix when it is ported to
another network, so the prefix is not proof of the network. A customer on
another network who is shown these instructions can choose another
payment method.

## 1. Opting in

Add one field to the request you already send:

```
POST https://api.infinitypay.me/v1/collections/wallet-push
Authorization: Bearer sk_live_YOUR_SECRET_KEY_HERE
Idempotency-Key: 7d3c1a8e-5b2f-4c71-9e0a-2f6b8d4c1e90
Content-Type: application/json

{
  "amount": "500.00",
  "currency": "TZS",
  "phone": "+255715123456",
  "reference": "SUB-4471-DAY",
  "accepts_next_actions": ["manual_ussd"]
}
```

Only send the field once your system can actually display a token (step 4
below). It states what **your** screen can show. It does not switch
anything on by itself.

- The field is part of the request for `Idempotency-Key` purposes. The
  same key sent once with it and once without gets `409
  idempotency_key_reused`.
- Unknown values are rejected (`422`), not ignored.
- Requests without the field hash exactly as before, so keys already in
  use keep replaying.

## 2. The response

### Token issued: `202`, `processing`, with `next_action`

```json
{
  "success": true,
  "data": {
    "collection_id": "3f2a9c1e-6b7d-4e8f-9a0b-1c2d3e4f5a6b",
    "reference": "SUB-4471-DAY",
    "recovery_reference": "H4K7N2Q9TW",
    "status": "processing",
    "message": "Complete payment using the displayed token. No prompt was sent to the customer's phone.",
    "amount": "500.00",
    "currency": "TZS",
    "next_action": {
      "type": "manual_ussd",
      "reason": "MIXX_BELOW_PUSH_MINIMUM",
      "network": "MIXXBYYAS",
      "shortcode": "*150*50*1#",
      "payment_token": "80008000",
      "expires_at": null,
      "instructions_sw": [
        "Piga *150*50*1# kwenye simu yako yenye Mixx by Yas.",
        "Fuata maelekezo na ingiza token iliyoonyeshwa.",
        "Hakikisha taarifa za malipo, kisha thibitisha kwa PIN yako kwenye simu."
      ],
      "instructions_en": [
        "Dial *150*50*1# from your Mixx by Yas phone.",
        "Follow the prompts and enter the displayed payment token.",
        "Check the payment details and confirm using your PIN on your phone."
      ]
    }
  }
}
```

| Field | Meaning |
|---|---|
| `status: "processing"` | Waiting for the customer. **Not paid.** |
| `next_action.payment_token` | Selcom's own token, as a **string**. Keep it a string: leading zeros matter. Never parse it as a number. |
| `next_action.shortcode` | Show it exactly as given. Do not add menu numbers. |
| `next_action.expires_at` | `null`: no expiry is known, so do not show a countdown. See [Expiry](#expiry-and-late-payments). |
| `next_action.instructions_*` | Ready-to-show lines. The PIN is entered on the customer's phone, never in your portal. |
| `reference` | Your own reference, unchanged. |
| `recovery_reference` | The payment's recovery reference. See PAYMENT_RECOVERY_REFERENCE_PARTNER_GUIDE.md. |

When there is no `next_action`, nothing about the request changed: it was
a normal push (or a normal 400).

### No usable token: `202`, `failed`

```json
{
  "success": true,
  "data": {
    "collection_id": "9b1e...",
    "reference": "SUB-4471-DAY",
    "status": "failed",
    "message": "The payment provider was unavailable. Ask the customer to try again.",
    "amount": "500.00",
    "currency": "TZS",
    "next_action": null
  }
}
```

Selcom did not return a token we can show. Nothing can be paid on this
attempt. Show an error and let the customer retry or choose another
method. **Never display a token you did not receive in `next_action`.**

### Provider did not answer: `502`

No collection was created and no token was issued to you. A retry starts
a new attempt.

## 3. Checking status

```
GET https://api.infinitypay.me/v1/collections/{collection_id}
Authorization: Bearer sk_live_...
```

The response includes `next_action` **only while the token can still be
paid**. Once the collection is `successful`, `failed` (including
`expired`) or `reversed`, `next_action` is `null`: stop showing the token.

`method` reads `"qr"` for these payments. That is the existing name for a
payment the customer makes against a Selcom order from their own phone,
with no push. `next_action.type` is what tells you it was the USSD token
route.

Polling reads InfinityPay's own records and never reaches the provider.
Use the webhook as your main signal; if you poll as well, every 10 to 15
seconds is plenty.

## 4. What your captive portal shows

Ask the customer only for their Mixx by Yas phone number. Do not ask for
an email address: the request has no email field and nothing here needs
one. See "Ask for the phone number only" in
PAYMENT_RECOVERY_REFERENCE_PARTNER_GUIDE.md.

| Element | Swahili | English |
|---|---|---|
| Title | Lipa kwa Mixx by Yas | Pay with Mixx by Yas |
| Intro | Kwa malipo ya chini ya TZS 1,000, tumia token badala ya ombi la push. | For payments below TZS 1,000, use a token instead of a push request. |
| Amount | Kiasi: TZS 500 | Amount: TZS 500 |
| Token | Token ya malipo: 80008000 | Payment token: 80008000 |
| Instruction | Piga \*150\*50\*1# kwenye simu yako yenye Mixx by Yas, kisha fuata maelekezo na ingiza token hii kukamilisha malipo. | Dial \*150\*50\*1# from your Mixx by Yas phone, then follow the prompts and enter this token to complete the payment. |
| After paying | Baada ya malipo kuthibitishwa, mfumo wa mtoa huduma utajaribu kukuunganisha moja kwa moja. Usilipe tena ikiwa tayari umekatwa. | Once the payment is confirmed, your provider's system will try to connect you automatically. Don't pay again if you've already been charged. |
| Button | Nakili token | Copy token |
| Button | Angalia hali ya malipo | Check payment status |
| Button | Chagua njia nyingine | Choose another method |

Sample screen:

```
┌──────────────────────────────────────────────┐
│  Lipa kwa Mixx by Yas                        │
│  Kwa malipo ya chini ya TZS 1,000, tumia     │
│  token badala ya ombi la push.               │
│                                              │
│  Kiasi:            TZS 500                   │
│  Token ya malipo:  80008000    [Nakili token]│
│  Piga:             *150*50*1#                │
│                                              │
│  1. Piga *150*50*1# kwenye simu yako yenye   │
│     Mixx by Yas.                             │
│  2. Fuata maelekezo na ingiza token.         │
│  3. Thibitisha kwa PIN yako kwenye simu.     │
│                                              │
│  Usilipe tena ikiwa tayari umekatwa.         │
│                                              │
│  [ Angalia hali ya malipo ]                  │
│    Chagua njia nyingine                      │
└──────────────────────────────────────────────┘
```

Screen states to handle separately:

| State | Swahili | English |
|---|---|---|
| Waiting | Tunasubiri malipo yako… | Waiting for your payment… |
| Still waiting (long) | Bado hatujapokea uthibitisho. Ikiwa umeshalipa, usilipe tena. | We haven't received confirmation yet. If you've already paid, don't pay again. |
| Payment confirmed, activating | Malipo yamethibitishwa. Tunakuunganisha… | Payment confirmed. Connecting you… |
| Connected | Umeunganishwa. | You're connected. |
| Not completed | Malipo hayakukamilika. Tafadhali jaribu tena au chagua njia nyingine. | The payment was not completed. Please try again or choose another method. |
| No token | Token haipatikani. Tafadhali chagua njia nyingine. | The payment token is unavailable. Please choose another method. |

Keep **payment confirmed** and **connected** as separate states. The
first is InfinityPay's webhook; the second is your own system's
activation succeeding. Neither implies the other.

A `tel:` dial link is optional. Many captive-portal browsers ignore it, so
always show the shortcode as text the customer can read and type.

## 5. Requirements for your backend

InfinityPay cannot enforce these. Nothing in InfinityPay's tests covers
your implementation of them.

1. **Start the payment from your backend** with the merchant's server-side
   API key. The key never goes into the portal, a browser or an app.
2. **Detect `next_action.type == "manual_ussd"`** on the create response.
3. **Show the amount, token, shortcode and instructions** in the captive
   portal, exactly as returned.
4. **Stop showing "push sent"** and stop waiting for a prompt that will not
   arrive.
5. **Keep your own correlation**: the package, order and portal session
   you stored when you started the payment, against `collection_id` and
   your `reference`.
6. **Activate only on a verified `collection.success` webhook**, or on a
   status lookup from your backend showing `successful`.
7. **Verify the webhook** using the method in
   DIRECT_WALLET_PUSH_PARTNER_INTEGRATION.md ("Proving a webhook came from
   us"): the signature, or a status lookup.
8. **Deduplicate activation**, keyed on `collection_id`, with a unique
   constraint in your database. Webhooks are delivered at least once.
9. **Use one idempotent activation operation** for the webhook and for any
   recovery or reconciliation path, so two arriving together cannot
   activate twice.
10. **Never activate on a browser's say-so**: not on the token being
    displayed, a redirect, or an "I have paid" click.
11. **Restore the package selected at purchase**, at the price selected.
    Never silently raise the amount to reach TZS 1,000.
12. **Keep credentials out of browser JavaScript.**
13. **Show honest states**: waiting, still waiting, confirmed, connected,
    failed. Never show "connected" before your own activation has
    succeeded.
14. **Never ask an already-charged customer to pay again automatically.**
    If they are unsure, check status first; if it is still `processing`,
    tell them not to pay twice.

Delivery of a `2xx` to our webhook proves only that your server received
it. It does not mean the customer is online. Track activation yourself.

## Expiry and late payments

Nothing here invents an expiry. What already applies to every collection
applies here too:

- A collection still `processing` after about **30 minutes** is closed as
  `failed` with `failure_reason_code: "expired"`, and you receive
  `collection.failed`. We check with the provider first, so a payment
  that already went through is settled rather than expired.
- If Selcom later confirms the payment, the collection is reopened and
  settled: you receive `collection.success` for a collection you were
  told had failed. **Let the latest event win**, keyed on
  `collection_id`.

The token itself may still be payable on Selcom's side after our 30
minutes. If the same customer comes back through your portal for the
same purchase, start a new attempt: on the InfinityPay payment page the
same open order and the same token are reused, so one purchase is not
given two payable tokens. Over the API, each new request with a new
`Idempotency-Key` is a new attempt with a new order.

## Webhooks

Unchanged. No webhook is sent when a token is issued. You receive:

| Event | When |
|---|---|
| `collection.success` | Selcom confirmed the payment, InfinityPay checked it, and the wallet was credited |
| `collection.failed` | Terminal failure, including `expired` |

The payload, signature and retries are exactly those documented in
DIRECT_WALLET_PUSH_PARTNER_INTEGRATION.md.

## Testing

**Sandbox keys do not support this route yet.** The sandbox simulates
outcomes and has no Selcom order to take a real token from, and we will
not invent one. A sandbox key sent with the opt-in for an eligible
payment gets today's 400.

Test your screens and activation logic with your own stubbed responses
using the examples above. End-to-end testing with a real token is
arranged with InfinityPay, on one merchant, in small amounts, once the
route has been validated with Selcom.

## Before you rely on it

- The route is enabled per merchant by InfinityPay. Until you hear it is
  on for your merchant, expect today's 400.
- InfinityPay has evidence of successful small payments, but has **not**
  yet validated this exact flow (this token, at this shortcode, for every
  amount, followed by Selcom's callback) with Selcom. That validation
  comes before any merchant is enabled.
- This document does not make your integration complete. Your activation,
  deduplication and portal screens are yours to build and test.

---

# Operator notes (not for the partner)

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `MIXX_MANUAL_USSD_ENABLED` | `false` | Master switch. |
| `MIXX_MANUAL_USSD_MERCHANT_IDS` | `""` | Comma-separated merchant UUIDs allowed to use the route. Empty means nobody, even with the switch on. `*` means everyone; do not use it until the flow is proven. |
| `MIXX_MANUAL_USSD_SHORTCODE` | `*150*50*1#` | Shown verbatim. Blank disables the route. |

Both the switch and the allowlist are needed. The payment page is told
whether to offer the route (`manual_ussd_available` on
`GET /public/payment-links/{slug}`), and the server checks every
condition again when the customer pays.

## Rollout order

1. Local and isolated Postgres tests.
2. Code review.
3. Separately authorized Selcom sandbox validation of a token payment, the
   order correlation, and the callback.
4. Billing partner staging integration, including their activation
   deduplication.
5. Production migration `20261206090000_checkout_orders_manual_ussd_route.sql`,
   then deployment, **with the switch still off**. The migration is
   additive and safe with the current code; the new code needs the
   migration (it writes `checkout_orders.payment_route`).
6. Turn the switch on with exactly one compatible merchant on the
   allowlist.
7. Watch: collections with `metadata.payment_route = 'manual_ussd'` and
   their outcomes, `selcom_webhook_events` with "no matching collection",
   expired-then-paid collections, and the partner's own activation
   evidence.

## How it works

- `app/services/manual_ussd.py`. The routers branch into it **before**
  the push path, so the push minimum check itself is untouched.
- The order is written `preparing` with `payment_route = 'manual_ussd'`
  before Selcom is called (the existing durable pattern). A partial unique
  index allows one open (`preparing` or `created`) manual order per
  payment link; a concurrent second request fails on it before any
  provider call and gets `409 payment_already_in_progress`.
- The collection is `method = DYNAMIC_QR` with
  `metadata.payment_route = 'manual_ussd'`, `processing`, and it has its
  `processing` transaction. No ledger entry, no webhook, link not paid.
- Settlement is the existing path. The Selcom callback finds the
  collection by `order_id`, since no transid was ever generated, then
  re-queries Selcom, cross-checks the amount and settles once.

## Known gaps

- **Fees.** `DYNAMIC_QR` pricing rules apply to these collections, not
  `STK_PUSH` rules. Check the pricing table before enabling a merchant.
- **Scheduled late-payment recovery has a pre-existing bug.**
  `collection_expiry._provider_now_reports_paid` asks Selcom about the
  checkout order's database UUID instead of its `order_id`. So the sweep's
  24-hour recheck of expired collections cannot find a late payment, on
  any route. Late payments are still recovered when Selcom's callback
  arrives (the webhook handler reopens an expired collection). Fix it
  separately, with a guard so two collections that share one completed
  order cannot both be settled.
- **A crash between writing `preparing` and recording Selcom's answer**
  leaves that payment link's manual route blocked: the order may exist at
  Selcom with a token nobody saw. Such links need a manual check.
- **Whether Selcom sends the buyer the token itself** (by SMS) on order
  creation is not known. If it does, an order whose creation timed out
  could be paid. It would still be findable by its `order_id`, and its
  callback would be recorded in `selcom_webhook_events`.
- **Network from prefix.** Ported numbers can be misidentified, the same
  as for the existing push minimum.
