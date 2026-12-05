# Payment recovery reference: billing partner guide

For billing systems (for example Wi-Fi hotspot and ISP billing) that take
payments through InfinityPay collections.

**The problem this solves.** A customer pays, the payment succeeds, but
your system never activates their internet. Maybe your webhook endpoint
was down, or activation failed after the webhook arrived. The customer
paid and has nothing. With the payment recovery reference, they type a
10-character code into your captive portal. Your backend checks it with
InfinityPay and restores the service they originally bought.

**Who decides what.** InfinityPay supplies payment evidence. Your billing
system decides who gets internet. A recovery reference is **not**:

- a voucher or a transferable credit,
- proof of payment on its own,
- permission to move money, or
- a key that switches on internet for whoever types it.

---

## 1. What the reference is

| Property | Value |
|---|---|
| Field name | `recovery_reference` |
| Format | Exactly 10 characters: `23456789ABCDEFGHJKMNPQRSTUVWXYZ` (no `0`, `O`, `1`, `I` or `L`) |
| Scope | One payment attempt, for one merchant, in one environment (live or sandbox) |
| Lifetime | Fixed once issued; never changes |
| Uniqueness | Enforced by InfinityPay's database across all merchants |

It does **not** replace any identifier you already use:

| Field | Whose | Meaning (unchanged) |
|---|---|---|
| `collection_id` | InfinityPay | The payment's ID in every API response and webhook |
| `reference` / `merchant_reference` | **Yours** | The order or subscriber reference you sent when creating the payment |
| `recovery_reference` | InfinityPay → customer | The short code the customer can read and type |

### When a payment has one

- **Wallet push, Selcom Pesa and QR** (`POST /v1/collections/wallet-push`,
  `/selcom-pesa`, `/qr`, and the older `/ussd-push`, `/stk-push`,
  `/selcom-pesa-push`, `/dynamic-qr`): issued when the payment attempt is
  created, and returned in the create response.
- **Hosted payment page** (`POST /v1/collections`): that call only creates
  a reusable page, so it returns no reference. Each attempt the customer
  makes on the page gets one, and it appears in that collection's status
  and webhooks.
- **Retries of the same attempt** keep the same reference. That covers a
  replay with the same `Idempotency-Key`, and a retry on a payment-link
  order that already exists. A genuinely new attempt gets a new one.
- **Payments made before this feature** have `"recovery_reference": null`.
  None is created for them retrospectively. Handle `null` everywhere you
  read the field.

### Where it appears

| Place | Field |
|---|---|
| Create responses (`wallet-push`, `selcom-pesa`, `qr`) | `data.recovery_reference` |
| `GET /v1/collections/{collection_id}` | `data.recovery_reference` |
| Every `collection.*` webhook (live and sandbox) | `recovery_reference` |
| The customer's receipt page and receipt email | "Payment reference / Kumbukumbu ya malipo" |
| Merchant portal → transaction detail | "Customer payment reference" |
| Customer SMS from Selcom | The **Remarks** line. Confirmed on M-Pesa; see section 7 |

---

## 2. Verifying a reference from your backend

```
GET https://api.infinitypay.me/v1/collections/recovery/{recovery_reference}
Authorization: Bearer sk_live_YOUR_SECRET_KEY_HERE
```

- **Call it only from your backend.** Use that merchant's own API key, with
  the `collections:read` scope. Never put an API key in a captive portal,
  a browser or a mobile app.
- **The key decides the merchant and the environment.** There is no
  `merchant_id` parameter. A live key finds only that merchant's live
  payments; a sandbox key (`sk_test_…`) only its sandbox payments.
- **Typing slips are tolerated.** Outer spaces and lower case are fine:
  ` h4k7n2q9tw ` is read as `H4K7N2Q9TW`. Anything else that isn't exactly
  10 allowed characters is rejected.
- **The lookup is read-only.** It never contacts a payment provider,
  never changes a payment, and never marks a reference as used. Looking
  up the same reference twice gives the same answer.

### 200: payment found

```json
{
  "success": true,
  "data": {
    "collection_id": "3f2a9c1e-6b7d-4e8f-9a0b-1c2d3e4f5a6b",
    "recovery_reference": "H4K7N2Q9TW",
    "reference": "SUB-4471-NOV",
    "status": "successful",
    "payment_confirmed": true,
    "amount": "15000.00",
    "currency": "TZS",
    "paid_at": "2026-12-05T08:01:10Z",
    "payment_link_id": null,
    "invoice_id": null,
    "created_at": "2026-12-05T08:00:02.114+00:00",
    "sandbox": false
  }
}
```

Response headers include `Cache-Control: no-store`.

| Field | Meaning |
|---|---|
| `payment_confirmed` | `true` **only** when `status` is `successful`. Every other status is `false`. |
| `paid_at` | When the payment was confirmed. Always `null` unless `payment_confirmed` is `true`. |
| `reference` | The reference **you** sent on the original request. Match this against your stored purchase. |
| `payment_link_id`, `invoice_id` | Set when the payment came through one of those; otherwise `null`. |
| `sandbox` | `true` for a sandbox payment. Never fulfil a sandbox payment. |

The response deliberately leaves out the phone number, customer name,
provider identifiers and raw provider data. If you need to know who
bought what, that must already be in your own records.

| `status` | `payment_confirmed` | Meaning |
|---|---|---|
| `successful` | `true` | The money arrived. |
| `created`, `processing` | `false` | Not finished yet. |
| `pending_clearance` | `false` | Received but held for review. Not confirmed. |
| `failed`, `cancelled` | `false` | Not paid. |
| `reversed` | `false` | It was paid, then reversed. Treat as not paid, and run your reversal process (section 4, step 12). |

If one payment attempt was retried (a failed push, then a successful
one), the lookup returns the successful one.

### Errors

| HTTP | `error.code` | When |
|---|---|---|
| 400 | `invalid_recovery_reference` | Not 10 allowed characters after trimming and upper-casing. |
| 401 | | Missing or invalid API key. |
| 403 | | The key lacks `collections:read`, or a dashboard session was used instead of an API key. |
| 404 | `not_found` | No such reference **for this key's merchant and environment**. An unknown reference, another merchant's reference, and a reference from the other environment all get this same response. |
| 429 | | Rate limited (default 30 a minute per key, 60 a minute per IP). Wait for `Retry-After`. |

```json
{
  "success": false,
  "error": {
    "code": "not_found",
    "message": "No payment was found for this reference.",
    "details": null
  }
}
```

---

## 3. Captive portal: what the customer sees

The portal talks only to **your** backend; your backend calls InfinityPay.
Never show customer information that came back from a lookup.

| Element | English | Swahili |
|---|---|---|
| Button | Already paid | Nimeshalipa |
| Field label | Payment reference | Kumbukumbu ya malipo |
| Field hint | The 10-character code on your payment receipt | Namba ya herufi 10 kwenye risiti yako ya malipo |
| Submit | Check payment | Hakiki malipo |

| State | English | Swahili |
|---|---|---|
| Loading | Checking your payment… | Tunahakiki malipo yako… |
| Invalid format, or not found | We couldn't find a payment with that reference. Check the code and try again. | Hatukupata malipo yenye kumbukumbu hiyo. Hakiki namba na ujaribu tena. |
| Not confirmed yet (`created`, `processing`) | Your payment hasn't been confirmed yet. Please wait a moment and try again. | Malipo yako bado hayajathibitishwa. Tafadhali subiri kidogo kisha ujaribu tena. |
| Unsuccessful (`failed`, `cancelled`, `reversed`, `pending_clearance`) | This payment was not completed. Please contact support. | Malipo haya hayakukamilika. Tafadhali wasiliana na huduma kwa wateja. |
| Restored | You're connected. | Umeunganishwa. |
| Already connected | This payment is already active on your account. | Malipo haya tayari yanatumika kwenye akaunti yako. |
| Cannot match safely | We couldn't match this payment to your session. Please contact support. | Hatukuweza kuoanisha malipo haya na kipindi chako. Tafadhali wasiliana na huduma kwa wateja. |

Use the same message for "invalid format" and "not found", so the
portal doesn't reveal which references exist.

### Ask for the phone number only

When a customer buys a package, ask only for the mobile money number that
will pay. **Do not ask for an email address.** InfinityPay's push
endpoints (`wallet-push`, `selcom-pesa`) take a phone number and have no
email field. The receipt, the payment SMS and this recovery flow all work
without one, and an email box is an extra step on a small phone screen.

Send the number as the customer types it. These are all accepted:
`0747730270`, `747730270`, `255747730270`, `+255 747 730 270`. Spaces,
dashes and brackets are ignored.

| Element | English | Swahili |
|---|---|---|
| Field label | Mobile money number | Namba ya simu ya kulipia |
| Field hint | The number that will pay, e.g. 0747 730 270 | Namba itakayolipa, mfano 0747 730 270 |
| Invalid number | Enter a valid Tanzanian phone number. | Weka namba sahihi ya simu ya Tanzania. |

---

## 4. Required behaviour in your backend

These are requirements for **your** system. InfinityPay cannot enforce
them, and has not tested any partner's implementation of them.

1. **Get the reference through the customer's existing purchase or
   session.** The portal sends it to your backend together with the
   session or device context you already trust.
2. **Verify the payment from your backend**, using the lookup above.
3. **Match it against the purchase you stored when the payment was
   created:** the merchant (implied by the key), the environment
   (`sandbox` is `false`), your order or package (`reference`), `amount`,
   `currency`, and the original customer or session.
4. **Don't let the customer choose a package after the lookup.** Restore
   the package recorded at purchase time, and nothing else.
5. **A phone number, a reference or a browser-supplied device ID is never
   enough on its own** to prove who owns an entitlement.
6. **If you can't match the purchase and session safely, send the customer
   to support.** Don't activate automatically.
7. **Use one fulfilment operation for both paths.** The
   `collection.success` webhook and manual recovery must call the same
   idempotent operation, keyed on `collection_id`.
8. **Enforce it in your database:** a unique constraint on the
   payment-to-entitlement relationship (for example, unique on
   `collection_id` in your entitlements table).
9. **Handle the race.** A webhook and a recovery request can arrive at the
   same moment, and must never issue two packages. The unique constraint
   in step 8 is what guarantees that; an in-memory check is not enough.
10. **If an entitlement already exists, reconnect it** using your existing
    ownership and reconnection controls. Don't create a new one.
11. **If activation is asynchronous, queue it durably** (a job table or an
    outbox) and make provisioning idempotent. Don't rely on the browser
    retrying.
12. **Handle later reversals** with your documented process. A payment
    that was `successful` can later become `reversed`.

Be clear about what each signal means:

- **The InfinityPay lookup confirms payment state, not connectivity.**
  `payment_confirmed: true` means the money arrived. It does not mean the
  customer is entitled to a new service, or that any service is running.
- **A 2xx response to our webhook proves only that your server received
  it.** It doesn't establish that activation succeeded. Track fulfilment
  in your own system.
- **Never expose a "connect any customer by reference" capability.** A
  reference recovers that customer's own original purchase, matched to
  their own session, and nothing more.

### Illustrative pseudocode

**Illustrative only. This is not InfinityPay code and not a working
implementation.** Adapt it to your own data model, locking and
provisioning.

```python
# ILLUSTRATIVE ONLY - partner-side sketch, not provided or tested by InfinityPay.

def recover_by_reference(session, typed_reference):
    purchase = db.purchases.find_pending_or_recent_for_session(session)  # your trusted record
    if purchase is None:
        return "contact_support"

    evidence = infinitypay_get(f"/v1/collections/recovery/{typed_reference}")  # backend call
    if evidence.status_code in (400, 404):
        return "not_found"
    data = evidence.json()["data"]

    if data["sandbox"]:
        return "contact_support"            # never fulfil sandbox
    if not data["payment_confirmed"]:
        return "not_confirmed" if data["status"] in ("created", "processing") else "unsuccessful"

    matches = (
        data["reference"] == purchase.order_reference
        and data["amount"] == purchase.amount
        and data["currency"] == purchase.currency
    )
    if not matches:
        return "contact_support"            # never let the user pick a package

    # The SAME function the collection.success webhook calls.
    return fulfil_payment(collection_id=data["collection_id"], purchase=purchase)


def fulfil_payment(collection_id, purchase):
    # Unique constraint on entitlements.collection_id makes this safe when the
    # webhook and a recovery request race: exactly one insert wins.
    try:
        db.entitlements.insert(collection_id=collection_id, package=purchase.package, owner=purchase.owner)
    except UniqueViolation:
        return reconnect_existing(collection_id, purchase.owner)   # your ownership checks
    outbox.enqueue("provision", collection_id=collection_id)       # durable, idempotent
    return "restored"
```

---

## 5. Webhook payload

Every `collection.*` event now carries `recovery_reference`, next to the
fields it already had. Signing, retries, event IDs and deduplication are
unchanged.

```json
{
  "event": "collection.success",
  "merchant_code": "27048391",
  "collection_id": "3f2a9c1e-6b7d-4e8f-9a0b-1c2d3e4f5a6b",
  "reference": "SUB-4471-NOV",
  "merchant_reference": "SUB-4471-NOV",
  "recovery_reference": "H4K7N2Q9TW",
  "amount": "15000.00",
  "currency": "TZS",
  "status": "successful",
  "timestamp": "2026-12-05T08:01:11.402+00:00",
  "transaction_id": "9b8c7d6e-5f4a-4b3c-8d2e-1f0a9b8c7d6e",
  "fee": "300.00",
  "net_amount": "14700.00"
}
```

`recovery_reference` is `null` for payments created before this feature.

---

## 6. Create and status responses

`POST /v1/collections/wallet-push` (202):

```json
{
  "success": true,
  "data": {
    "collection_id": "3f2a9c1e-6b7d-4e8f-9a0b-1c2d3e4f5a6b",
    "reference": "SUB-4471-NOV",
    "recovery_reference": "H4K7N2Q9TW",
    "status": "processing",
    "message": "Payment prompt sent. Please approve on your phone."
  }
}
```

`GET /v1/collections/{collection_id}` gains the same
`recovery_reference` field. Nothing else changed in either response.

---

## 7. The reference in the customer's SMS

The reference is printed in the **Remarks** line of the payment SMS the
customer receives from Selcom:

```
Selcom Pay
<BUSINESS NAME>
Merchant# 12345678
TZS 400.00
TransID AB1CD2EF3G
Ref 1234567890
Channel Vodacom M-pesa
...
---
Remarks
H4K7N2Q9TW
```

The value under **Remarks** is the payment reference. It is the same code
shown on the receipt, and the one the customer types after tapping
"Already paid". Do not confuse it with `TransID` or `Ref`: those are
Selcom's own numbers and are not accepted by the recovery lookup.

What has been checked: a live Vodacom M-Pesa payment, with the reference
on the receipt matching the SMS. Airtel Money, Mixx by Yas and HaloPesa
have not been checked yet.

Customers can use the reference from either the SMS or the receipt. Don't
depend on the SMS alone: a request Selcom accepts is not proof that an
SMS was delivered, and a customer can delete it. Your support process
should still be able to find a payment by its time and amount.

Suggested field hint, once you mention the SMS:

| English | Swahili |
|---|---|
| The 10-character code under "Remarks" in your payment SMS, or on your receipt | Namba ya herufi 10 chini ya "Remarks" kwenye SMS ya malipo, au kwenye risiti yako |

---

## 8. Testing in sandbox

A sandbox key (`sk_test_…`) gives every sandbox push its own reference,
returned in the create response and the simulated webhook. Look it up
with the same sandbox key; a live key will get a 404 for it. Use
`simulate_status` to rehearse the confirmed, failed and held states.
Sandbox lookups always return `"sandbox": true`, and you must never
fulfil on them.
