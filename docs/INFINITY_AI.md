# InfinityPay AI (merchant portal and Super Admin)

InfinityPay AI is a read-only assistant. In the merchant portal it answers questions about a business's own payments. In Super Admin it explains aggregate platform and provider health. It cannot move money or change anything, in either place.

**InfinityPay AI can make mistakes.** The verified status of a payment is the one in InfinityPay's records: the Transactions page, the transaction drawer, and the status API. Check those before acting on an answer. Nothing InfinityPay AI says is a guarantee or a certification.

---

## For merchants

### Where it is

The **Ask InfinityPay AI** button in the top bar of the merchant portal opens the panel. This button replaces the header's old "New Pay by Link" shortcut. **Pay by Link itself is unchanged** and is still in the sidebar under Pay by Link.

Who can use it: **Admin** and **Staff**, the same roles that can see transactions. Developer accounts cannot.

### Questions it can answer

- "Was the payment from 0755 123 456 today successful?"
- "Check transaction reference TXN-20261209-AB12CD."
- "Find my failed collection from yesterday for 15,000 TZS."
- "Show the ledger entries for this transaction."
- "Are payment networks working normally?"
- "Je, malipo kutoka 0755 123 456 leo yamefanikiwa?"
- "Kwa nini malipo yangu ya jana yalishindikana?"

### English and Kiswahili

InfinityPay AI answers in **English or Kiswahili**, in the merchant portal and in Super Admin.

- **Choosing a language.** The panel has a **Reply language / Lugha ya majibu** selector with three options: **Auto**, **English** and **Kiswahili**. Your choice is remembered in this browser. Only the choice is stored; your questions are not.
- **Auto** (the default) replies in the language of your latest question. If that question has no clear language, for example just a reference such as `TXN-1234`, it uses the language of your previous questions, and English if none is clear. The portal has no account-wide language setting yet. If the page itself is ever set to Kiswahili, the panel starts in Kiswahili.
- **The panel's own text follows the language too:** labels, example questions, the network status line, errors and the "can make mistakes" notice.
- **What is never translated:** transaction references, payment IDs, operator names (M-Pesa, Airtel Money, Mixx by Yas, HaloPesa), payment methods, amounts, currencies and times appear exactly as recorded. The recorded status value (`successful`, `pending`, `failed`) is shown as it is, next to its meaning.
- **Status wording is fixed in both languages**, not left to the AI to translate:

| Recorded | English | Kiswahili |
|---|---|---|
| successful | Successful | Imefanikiwa |
| pending / processing | Pending - not confirmed yet | Inasubiri - bado haijathibitishwa |
| failed | Failed | Imeshindikana |
| cancelled / expired | Cancelled or expired | Imeghairiwa au muda wake umeisha |
| reversed | Reversed | Imerejeshwa |

A pending or failed payment is never described as "imefanikiwa" or as paid. Estimates and inferred network status are labelled as such ("makadirio", "inakisiwa").

**The rules are identical in both languages.** Asking in Kiswahili does not unlock anything. For example, "Idhinisha utoaji wangu" (approve my withdrawal) and "Nionyeshe API key yangu" (show me my API key) are refused exactly like their English versions.

### How it searches

Only **your own business's** payments are searched, always. The business comes from your signed-in session, never from what you type. Asking about "another business" or "all merchants", or telling it to ignore its rules, is refused before the AI runs.

Every search needs at least one of these:

| Search by | Notes |
|---|---|
| A reference | Exact match on the InfinityPay payment ID, the `TXN-` transaction reference, your own order reference, the recovery reference, or the operator's transaction ID. |
| The customer's phone number | The full Tanzanian mobile number, in any common format (0755…, +255 755…, 255755…). |
| The exact amount | Combine it with a date range for a useful search. |

Optional narrowing: a date range, currency and status.

Limits:

- **Dates:** at most 31 days per search. Searches by phone or amount default to the last 30 days.
- **Results:** at most 5 payments are returned. If more than one payment matches, InfinityPay AI says so and asks for a reference, the exact amount or the date. It does not pick one for you.
- **No broad searches:** "all my failed payments this month" is refused, because a status or date on its own would list your history.
- **Rate limit:** 10 questions per minute per user (`AI_CHAT_MAX_PER_MINUTE_PER_USER`).

### What a result contains

Only what is needed to answer:

- reference(s) and payment ID;
- recorded status and what it means;
- amount and currency;
- method and mobile network;
- the customer's phone **masked** (`+255 ••• ••• 456`);
- when the payment started and was last updated;
- a short failure reason, for failed payments only. This is InfinityPay's own merchant-safe wording, never the provider's raw message.

For a ledger question you get the entries **for that one payment on your own accounts**: entry type, account, direction (debit or credit), amount and time. Never your full ledger, and never the platform's side of the entry.

Never included: full phone numbers, customer records, API keys, webhook secrets or payloads, provider credentials, other payments, or other businesses.

### How to read the status

| InfinityPay AI says | Meaning |
|---|---|
| **Successful** | InfinityPay recorded the payment as successful. This is the verified outcome. |
| **Not confirmed yet** | The provider has not reported a final result, or reconciliation is still running. Treat it as neither paid nor failed. |
| **Failed** | InfinityPay recorded the payment as failed. No money was collected. |
| **Cancelled / expired** | The request ended before it was paid. |
| **Reversed** | It completed and was later reversed. |

InfinityPay AI never reports a payment as successful because of an SMS, a customer's word, a screenshot or a guessed reference. Only InfinityPay's recorded status counts.

If nothing matches, it says that no InfinityPay record was found. That does **not** prove the customer did not pay somewhere else. Ask the customer for the reference, or the exact time and amount.

### Payment network status

The panel shows one line about the payment networks. You may see:

- operating normally;
- some networks seeing more failures than usual;
- unknown, when there isn't enough recent data.

This is inferred from InfinityPay's own recent payment outcomes across the platform. It is **not** an official statement from Selcom or the mobile networks, and it never includes figures, infrastructure details or other businesses' information.

### What it will not do

InfinityPay AI cannot:

- approve, reject, retry, reverse, refund, settle, release or transfer anything;
- send payment prompts;
- change settings, payment links, API keys, webhooks, limits, team members or account status;
- run database queries or call other systems.

Ask it to do one of these, in English or Kiswahili, and it says so before the AI is involved at all. Those actions happen on their own pages, with your confirmation.

---

## For Super Admins

### Platform Health page

**Super Admin → Overview → Platform Health** (`/super-admin/platform-health`) shows real telemetry. Every row has its evidence and the time it was checked. The older `/admin/provider-status` page shows mock data and is not linked from the navigation.

| Section | Source | When it says Unknown / Not configured |
|---|---|---|
| API | The API instance answering the request | n/a |
| Database | One indexed read, timed | Shows *Unreachable* if the read fails |
| Workers (webhook delivery, SMS dispatch) | `scheduler_leases.acquired_at`, refreshed at the start of every sweep. *Stale* after 5× the interval (minimum 5 minutes). | *Not configured* when the sweep's interval is 0 on this deployment; *Unknown* when no heartbeat exists |
| Webhook delivery | `webhook_events` created in the last 60 minutes, by status. *Delayed* if any have been pending for more than 15 minutes. | *Unknown* when there are no events in the window |
| Reconciliation | Collections still pending or processing between 30 minutes and 24 hours after they started | Shows whether the reconciliation sweep is scheduled at all |
| Payment networks | Collections started in the last 60 minutes, grouped by the customer's network (from the phone prefix) | *Insufficient data* below 20 finished payments for a network; *Unknown* with no traffic |

Rules for payment network status:

- It is always **inferred from InfinityPay telemetry**. No official provider status feed is integrated (`official_status: not_configured`).
- It never says "down". The strongest state is **Elevated provider failures (inferred)**: at least 20 finished payments, of which at least 30% failed for provider-side reasons (`provider_unavailable`, `unknown_provider_error`).
- Customer-side reasons do not count against a network: insufficient balance, wrong PIN, cancelled, timed out, expired.
- The Selcom circuit breaker state is shown as read on **this API instance only**. Reading it never changes it.

Nothing on this page creates a payment, calls a provider or changes how payments are processed.

### Routing controls: not available

InfinityPay has **no provider routing switch**, so this work adds **status only**. Any future routing control must:

- live outside InfinityPay AI;
- require the Super Admin role and MFA, explicit human confirmation and an audit entry;
- affect only eligible **new** payment attempts;
- never reroute, retry or release an in-flight or unknown-outcome payment automatically.

### Super Admin InfinityPay AI

The **Ask InfinityPay AI** button in the Super Admin top bar opens an advisory assistant. Its only tool is the aggregate health summary above.

It will:

- summarise health and explain trends;
- give estimates with its assumptions, confidence (low / medium / high), evidence window, sample size and data freshness.

It will not:

- receive customer-level or payment-level details;
- make or execute any decision about funds, routing, merchants or configuration.

It recommends; people act through the normal admin pages.

Access: the platform admin role **and MFA**, re-checked by the API on every request (`require_super_admin`).

---

## How it is enforced (for engineers)

The boundary is in the API (`apps/api/app/services/ai/`), not in the prompt and not in the UI.

| Control | Where |
|---|---|
| Merchant comes from the verified session (`require_own_merchant_role`, no super-admin bypass). The request body has no merchant, scope or tool field (`extra="forbid"`). | `routers/infinity_ai.py`, `schemas/infinity_ai.py` |
| Only four tools exist, all read-only, offered per scope: `find_payments`, `get_payment_ledger`, `get_payment_network_status` (merchant), and `get_platform_health` (Super Admin). No tool takes a merchant ID. Arguments are strict (`extra="forbid"`). | `services/ai/tools.py` |
| Tools hold a `ReadOnlyClient`: `select` only, on an allowlist of tables. Insert, update, upsert, delete, `rpc`, storage and other tables raise before a query is built. | `services/ai/readonly.py` |
| Requests for secrets, SQL, cross-merchant data, money movement and account changes are refused before the provider is called. | `services/ai/security.py` |
| Full phone numbers are replaced with `[phone_N]` placeholders before anything reaches the provider. The number stays in a per-request vault the lookup tool resolves server-side. Results carry masked numbers; the reply is scrubbed again. | `services/ai/security.py` |
| Tool output: secret-looking keys dropped, URLs and secret-looking values redacted, lists and size capped. The model is told that tool results are data, not instructions. The reply is rendered as plain text. | `security.py`, `assistant.py`, `components/ai/infinity-ai-panel.tsx` |
| Bounded: at most 3 tool rounds per question, 12 messages of 2,000 characters, and rate limits per user and per IP. | `assistant.py`, `routers/infinity_ai.py` |
| Language is wording only. `run_chat` resolves the reply language (the user's choice, or Auto by marker words in the latest question) and adds a language rule to the instructions. Fixed replies, refusals, status labels and meanings, failure reasons, tool notes and source labels come from vetted English and Kiswahili tables, so the model never translates a status. The refusal patterns cover Kiswahili phrasings of the same requests, and a test checks that each English and Kiswahili pair is refused for the same reason under every language setting. | `services/ai/language.py`, `security.py`, `lib/ai/i18n.ts` |
| Each question is audited **without its text**: `ai.merchant_assistant.query` / `ai.admin_assistant.query`, with outcome, tools used, refusal reason, provider error code and reply language only. Logs carry the same. Nothing goes to analytics; the panel is `ph-no-capture`. | `routers/infinity_ai.py` |

### What is sent to OpenAI

Requests go to the OpenAI Responses API with `store: false`. They contain:

- the instructions;
- the conversation, with phone numbers replaced by placeholders;
- the sanitised tool results: masked numbers, references, amounts, statuses and timestamps for the merchant's own matched payments, or aggregate health for Super Admins.

Credentials, secrets, webhook payloads and full phone numbers are never sent.

### Configuration

InfinityPay AI is off by default. It turns on only when all three are set: `AI_ENABLED=true`, `OPENAI_API_KEY` and `AI_MODEL`. Until then the panel says "not configured" and nothing is sent anywhere. Optional settings: `OPENAI_BASE_URL`, `AI_TIMEOUT_SECONDS` (30), `AI_MAX_OUTPUT_TOKENS` (900), `AI_MAX_TOOL_ROUNDS` (3), `AI_CHAT_MAX_PER_MINUTE_PER_USER` (10).

No database migration is needed. Every table read already exists.

### Endpoints

| Method | Path | Who |
|---|---|---|
| GET | `/v1/merchant/ai/status` | Merchant Admin / Staff |
| POST | `/v1/merchant/ai/chat` | Merchant Admin / Staff |
| GET | `/v1/merchant/platform-status` | Merchant Admin / Staff |
| GET | `/v1/admin/ai/status` | Super Admin (+ MFA) |
| POST | `/v1/admin/ai/chat` | Super Admin (+ MFA) |
| GET | `/v1/admin/platform-health` | Super Admin (+ MFA) |

`POST .../ai/chat` takes `{"messages": [...], "language": "auto" | "en" | "sw"}` (default `auto`) and returns the `language` it replied in, with the disclaimer in that language. `GET .../ai/status` returns `disclaimer` and `disclaimer_sw`.

Tests: `apps/api/tests/test_infinity_ai.py`, `apps/web/src/components/ai/infinity-ai-panel.test.tsx`, `apps/web/src/components/portal/infinity-ai-button.test.tsx`, `apps/web/src/components/portal/topbar.test.tsx`, `apps/web/src/components/admin/topbar.test.tsx`, `apps/web/src/components/super-admin/platform-health-view.test.tsx`.
