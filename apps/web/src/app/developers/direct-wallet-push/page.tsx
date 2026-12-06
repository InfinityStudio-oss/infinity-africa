import { Callout } from "@/components/docs/callout";
import { CodeBlock } from "@/components/docs/code-block";
import { DocsPager } from "@/components/docs/docs-pager";
import { EndpointRow } from "@/components/docs/endpoint-row";

export const metadata = {
  alternates: { canonical: "/developers/direct-wallet-push" },
  title: "Direct Wallet Push — Partner Integration",
  description:
    "End-to-end integration guide for collecting payments with InfinityPay Direct Wallet Push: authentication, idempotency, webhooks, failure reasons and go-live steps.",
};

function Code({ children }: { children: React.ReactNode }) {
  return <code className="font-mono text-xs bg-surface-container-low px-1.5 py-0.5 rounded">{children}</code>;
}

const REQUEST_FIELDS: Array<{ field: string; required: string; notes: React.ReactNode }> = [
  {
    field: "amount",
    required: "Yes",
    notes: (
      <>
        Decimal string, e.g. <Code>&quot;5000.00&quot;</Code>. Minimums are set by the customer&apos;s own
        network — see Minimum amounts below.
      </>
    ),
  },
  { field: "phone", required: "Yes", notes: "The customer's mobile money number." },
  { field: "currency", required: "No", notes: <>Defaults to <Code>TZS</Code>.</> },
  { field: "customer_name", required: "No", notes: "Shown on the business's records." },
  { field: "reference", required: "No", notes: "Your order or invoice id. Echoed back on every response and webhook." },
  { field: "description", required: "No", notes: "Free text." },
];

const STATUSES: Array<{ status: string; meaning: string; action: string }> = [
  { status: "processing", meaning: "Prompt sent, customer has not acted yet.", action: "Wait for the webhook." },
  { status: "successful", meaning: "Paid, and the business wallet is credited.", action: "Fulfil the order." },
  { status: "failed", meaning: "Terminal failure.", action: "Read failure_reason_code." },
  { status: "pending_clearance", meaning: "Held for review.", action: "Wait. Do not fulfil." },
  { status: "reversed", meaning: "Reversed after completing.", action: "Reverse your fulfilment." },
];

const EN = "You do not have enough balance to complete this payment. Please top up your mobile-money wallet and try again.";
const SW = "Huna salio la kutosha kukamilisha malipo. Tafadhali ongeza salio, kisha jaribu tena.";

const INSUFFICIENT_BALANCE_FIELDS: Array<{ field: string; value: React.ReactNode; audience: string }> = [
  {
    field: "failure_reason_code",
    value: <Code>insufficient_balance</Code>,
    audience: "Your code. Switch on this.",
  },
  {
    field: "failure_reason_message",
    value: "The customer does not have enough balance.",
    audience: "The business (dashboards, support).",
  },
  { field: "failure_customer_message_en", value: EN, audience: "The customer, in English." },
  { field: "failure_customer_message_sw", value: SW, audience: "The customer, in Swahili." },
];

const REASONS: Array<{ code: string; meaning: string }> = [
  { code: "user_cancelled", meaning: "The customer cancelled the prompt." },
  { code: "provider_declined", meaning: "Declined by the payment provider." },
  { code: "reversed", meaning: "Reversed after it had completed." },
  { code: "expired", meaning: "Expired before the customer approved it." },
  { code: "provider_unavailable", meaning: "Provider unreachable. Retryable." },
  { code: "unknown_provider_error", meaning: "The cause could not be identified." },
  { code: "insufficient_balance", meaning: "The customer's mobile-money wallet did not have enough balance." },
  { code: "wrong_pin", meaning: "Wrong PIN, or authorization failed." },
  { code: "timeout", meaning: "Authorization timed out." },
];

export default function DirectWalletPushPage() {
  return (
    <div>
      <p className="text-xs font-semibold text-primary uppercase tracking-wide mb-2">Partner Integration</p>
      <h1 className="text-3xl md:text-4xl font-bold text-on-surface tracking-tight mb-4">Direct Wallet Push</h1>
      <p className="text-lg text-on-surface-variant leading-relaxed mb-10 max-w-2xl">
        A complete integration guide for a billing platform, ecommerce site, or app collecting payments on behalf of
        InfinityPay businesses and service providers — from the first API call through to handling a failed payment.
      </p>

      <section className="mb-12">
        <h2 className="text-xl font-semibold text-on-surface mb-3">How it fits together</h2>
        <CodeBlock language="text">{`Your system ──API key──▶ InfinityPay ──▶ Mobile money ──▶ Customer's wallet
      ▲                        │
      └──────  webhook  ───────┘`}</CodeBlock>
        <p className="text-sm text-on-surface-variant leading-relaxed mt-4">
          You integrate with InfinityPay and nothing else. InfinityPay holds the provider relationships and reaches
          them from its own approved infrastructure. You never hold, see, or configure provider credentials.
        </p>
        <p className="text-sm text-on-surface-variant leading-relaxed mt-3">
          A business&apos;s IP allowlist governs access <em>to the InfinityPay API</em>. It is unrelated to any
          provider-side allowlist, which covers InfinityPay&apos;s own servers and is not your concern.
        </p>
      </section>

      <section className="mb-12">
        <h2 className="text-xl font-semibold text-on-surface mb-3">What the business sets up first</h2>
        <ol className="text-sm text-on-surface-variant leading-relaxed space-y-2 list-decimal pl-5">
          <li>Creates an InfinityPay account and completes verification.</li>
          <li>
            Generates API credentials at <Code>/portal/api-credentials</Code>. Sandbox keys work immediately; live
            keys become available once the account is approved, verified, and priced — there is no per-key approval
            step.
          </li>
          <li>Gives you the secret key.</li>
          <li>
            Sets a <strong>webhook URL</strong> at <Code>/portal/webhooks</Code>. A signing secret is optional
            — see <strong>Proving a webhook came from us</strong> below.
          </li>
        </ol>
        <Callout title="The webhook URL is not optional in practice">
          With no webhook URL configured, no events are sent at all — silently, with no error. If you plan to react
          to payment outcomes rather than poll for them, confirm the business has set one before going live.
        </Callout>
        <Callout title="You cannot set the webhook URL for them">
          Steps 3 and 4 are done by hand, in the portal, by someone signed in to that business&apos;s own account.
          There is no API-key route to register a receiving URL. If you onboard businesses at scale, show each one
          the URL you expect to receive on and have them paste it in.
        </Callout>
        <Callout title="A signing secret is optional">
          A business that never generates one still receives every event; the delivery simply carries no{" "}
          <Code>X-Infinity-Signature</Code> header. How you prove a delivery is genuine is your choice — both
          options are below, and neither is more official than the other.
        </Callout>
      </section>

      <section className="mb-12">
        <h2 className="text-xl font-semibold text-on-surface mb-3">Authentication</h2>
        <p className="text-sm text-on-surface-variant leading-relaxed mb-4">
          Send the secret key as a bearer token, or as <Code>X-API-Key</Code> — both are accepted.
        </p>
        <CodeBlock language="bash">{`Authorization: Bearer sk_live_YOUR_SECRET_KEY_HERE`}</CodeBlock>
        <ul className="text-sm text-on-surface-variant leading-relaxed mt-4 space-y-2 list-disc pl-5">
          <li>
            <Code>sk_live_…</Code> moves real money. <Code>sk_test_…</Code> is sandbox — no provider call, no money.
          </li>
          <li>
            <Code>pk_…</Code> is a public identifier, <strong>not a credential</strong>. It cannot authenticate and
            is rejected if sent as a token.
          </li>
          <li>
            The secret is shown once at creation and stored only as a hash. It cannot be recovered — rotate if lost.
          </li>
          <li>Server-side only. Never ship a secret key in a browser or mobile app.</li>
        </ul>
        <Callout title="There is no request signing today">
          Requests are authenticated by the bearer key over HTTPS, optionally narrowed by an IP allowlist.
          InfinityPay does <strong>not</strong> currently verify an HMAC signature on inbound API requests — do not
          build one expecting it to be checked. Outbound webhooks <em>are</em> signed; that is separate and covered
          below.
        </Callout>
      </section>

      <section className="mb-12">
        <h2 className="text-xl font-semibold text-on-surface mb-3">Sending a push</h2>
        <EndpointRow
          method="POST"
          path="/v1/collections/wallet-push"
          description="Send a payment prompt to the customer's phone."
          auth="API key (collections:write)"
        />
        <div className="mt-4">
          <CodeBlock language="bash">{`curl -X POST https://api.infinitypay.me/v1/collections/wallet-push \\
  -H "Authorization: Bearer sk_live_YOUR_SECRET_KEY_HERE" \\
  -H "Idempotency-Key: 8f1c2d3e-4b5a-6c7d-8e9f-0a1b2c3d4e5f" \\
  -H "Content-Type: application/json" \\
  -d '{
    "amount": "5000.00",
    "currency": "TZS",
    "phone": "+255712345678",
    "customer_name": "Asha Mushi",
    "reference": "INV-2026-000412",
    "description": "March broadband subscription"
  }'`}</CodeBlock>
        </div>

        <div className="overflow-x-auto mt-6">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-outline-variant/40">
                <th className="py-2 pr-4 font-semibold text-on-surface">Field</th>
                <th className="py-2 pr-4 font-semibold text-on-surface">Required</th>
                <th className="py-2 font-semibold text-on-surface">Notes</th>
              </tr>
            </thead>
            <tbody>
              {REQUEST_FIELDS.map((row) => (
                <tr key={row.field} className="border-b border-outline-variant/20 align-top">
                  <td className="py-2 pr-4"><Code>{row.field}</Code></td>
                  <td className="py-2 pr-4 text-on-surface-variant">{row.required}</td>
                  <td className="py-2 text-on-surface-variant">{row.notes}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <p className="text-sm text-on-surface-variant leading-relaxed mt-4">
          <Code>Idempotency-Key</Code> is a required <em>header</em>, not a body field.
        </p>
        <p className="text-sm text-on-surface-variant leading-relaxed mt-3">
          There is no account identifier to look up or send. Your API key is the only thing that identifies the
          business — nothing else has to be fetched or configured before your first call.
        </p>

        <h3 className="text-base font-semibold text-on-surface mt-8 mb-3">Phone number formats</h3>
        <p className="text-sm text-on-surface-variant leading-relaxed mb-4">
          Send the number however you already store it. All of these are accepted and normalised to the same
          number, so you do not need to reformat anything before calling:
        </p>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-outline-variant/40">
                <th className="py-2 pr-4 font-semibold text-on-surface">You send</th>
                <th className="py-2 font-semibold text-on-surface">Treated as</th>
              </tr>
            </thead>
            <tbody>
              {[
                "+255712345678",
                "255712345678",
                "0712345678",
                "712345678",
                "0712 345 678",
                "+255-712-345-678",
              ].map((input) => (
                <tr key={input} className="border-b border-outline-variant/20">
                  <td className="py-2 pr-4"><Code>{input}</Code></td>
                  <td className="py-2"><Code>255712345678</Code></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="text-sm text-on-surface-variant leading-relaxed mt-4">
          Spaces, dashes, brackets and a leading <Code>+</Code> are all stripped. Anything that is not a
          recognisable Tanzanian mobile number is rejected with a <Code>422</Code> before any payment is attempted,
          so a mistyped number fails immediately rather than becoming a failed transaction.
        </p>

        <div className="mt-6">
          <CodeBlock language="json">{`{
  "success": true,
  "data": {
    "collection_id": "3f2a8c1e-...",
    "reference": "INV-2026-000412",
    "status": "processing",
    "message": "Payment prompt sent. Please approve on your phone."
  }
}`}</CodeBlock>
        </div>

        <Callout title="202 means the prompt was sent, not that payment succeeded">
          Never mark an order paid from this response. Wait for the <Code>collection.success</Code> webhook, or poll{" "}
          <Code>GET /v1/collections/{"{collection_id}"}</Code>.
        </Callout>
      </section>

      <section className="mb-12">
        <h2 className="text-xl font-semibold text-on-surface mb-3">Minimum amounts</h2>
        <p className="text-sm text-on-surface-variant leading-relaxed mb-4">
          Mobile money networks set their own floor, and a push below it is refused by the network itself — not by us.
          We check before sending, so a request under the minimum is rejected immediately and the customer is never
          shown a prompt that cannot work.
        </p>

        <div className="overflow-x-auto mb-4">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-outline-variant text-left">
                <th className="py-2 pr-4 font-semibold text-on-surface">Network</th>
                <th className="py-2 pr-4 font-semibold text-on-surface">Minimum</th>
                <th className="py-2 font-semibold text-on-surface">Prefixes</th>
              </tr>
            </thead>
            <tbody className="text-on-surface-variant">
              <tr className="border-b border-outline-variant">
                <td className="py-2 pr-4">Tigo / Mixx by Yas</td>
                <td className="py-2 pr-4 font-semibold text-on-surface">TZS 1,000</td>
                <td className="py-2 font-mono text-xs">065, 067, 070, 071, 077</td>
              </tr>
              <tr>
                <td className="py-2 pr-4">M-Pesa, Airtel Money, HaloPesa, TTCL Pesa</td>
                <td className="py-2 pr-4 font-semibold text-on-surface">TZS 200</td>
                <td className="py-2 font-mono text-xs">all others</td>
              </tr>
            </tbody>
          </table>
        </div>

        <p className="text-sm text-on-surface-variant leading-relaxed mb-4">
          Below the minimum you get a <Code>400</Code> with the code <Code>AMOUNT_BELOW_OPERATOR_MINIMUM</Code>. No
          collection is created and no prompt is sent, so there is nothing to cancel and nothing to reconcile — fix the
          amount and send a new request. TZS 1,000 exactly is accepted. Below TZS 200 on any other network the code is
          the same and the message is <Code>Minimum payment amount is TZS 200.</Code>
        </p>

        <div className="mb-4">
          <CodeBlock language="json">{`{
  "success": false,
  "error": {
    "code": "AMOUNT_BELOW_OPERATOR_MINIMUM",
    "message": "Minimum amount for Tigo / Mixx by Yas is TZS 1,000. Please enter TZS 1,000 or more, or use another mobile money network.",
    "details": null
  }
}`}</CodeBlock>
        </div>

        <Callout title="What your billing system must do">
          <ol className="list-decimal pl-5 space-y-1">
            <li>
              Show <Code>error.message</Code> to the customer as it is. It is written for them and is safe to display.
            </li>
            <li>Stop the loading state immediately. This is a final answer, not a pending one.</li>
            <li>
              Do not poll. No <Code>collection_id</Code> is returned, so there is nothing to look up and no webhook will
              arrive.
            </li>
            <li>
              Do not retry automatically. The same amount to the same number is refused every time. Send a new request,
              with a new <Code>Idempotency-Key</Code>, only after the customer changes the amount or the number.
            </li>
          </ol>
          <p className="mt-2">
            Branch on <Code>error.code</Code>, not on the HTTP status or the message text. Checking the prefix on your
            side first saves the customer a round trip.
          </p>
        </Callout>

        <p className="text-sm text-on-surface-variant leading-relaxed mt-4">
          This applies to every push endpoint: <Code>wallet-push</Code>, <Code>selcom-pesa</Code> and the older{" "}
          <Code>ussd-push</Code>, <Code>stk-push</Code> and <Code>selcom-pesa-push</Code>. The hosted payment page (
          <Code>POST /v1/collections</Code>) and <Code>POST /v1/collections/qr</Code> only apply the TZS 200 minimum,
          because the customer chooses their network when they pay. Sandbox keys run the same check and return the same response.
        </p>
      </section>

      <section className="mb-12">
        <h2 className="text-xl font-semibold text-on-surface mb-3">Idempotency</h2>
        <p className="text-sm text-on-surface-variant leading-relaxed mb-4">
          Retry with the <strong>same</strong> <Code>Idempotency-Key</Code> and you get the original result back — no
          second prompt to the customer, no second payment attempt. Reusing a key with a <em>different</em> body is
          rejected rather than silently returning the wrong result.
        </p>
        <p className="text-sm text-on-surface-variant leading-relaxed">
          Generate one key per payment attempt and reuse it for every retry of that attempt. Do not reuse it for a
          genuinely new payment.
        </p>
      </section>

      <section className="mb-12">
        <h2 className="text-xl font-semibold text-on-surface mb-3">Webhooks</h2>
        <p className="text-sm text-on-surface-variant leading-relaxed mb-4">
          Events relevant to this flow: <Code>collection.success</Code>, <Code>collection.failed</Code>, and{" "}
          <Code>collection.pending_review</Code>. Full details, signature verification examples and the retry
          schedule are on the{" "}
          <a href="/developers/webhooks" className="text-primary font-semibold hover:underline">
            Webhooks
          </a>{" "}
          page.
        </p>
        <CodeBlock language="json">{`{
  "event": "collection.failed",
  "merchant_code": "27048391",
  "collection_id": "3f2a8c1e-...",
  "reference": "INV-2026-000412",
  "merchant_reference": "INV-2026-000412",
  "amount": "5000.00",
  "currency": "TZS",
  "status": "failed",
  "failure_reason_code": "user_cancelled",
  "failure_reason_message": "The customer cancelled the payment.",
  "failed_at": "2026-09-27T09:14:22Z",
  "timestamp": "2026-09-27T09:14:22Z"
}`}</CodeBlock>
        <h3 className="text-base font-semibold text-on-surface mt-8 mb-3">Headers on every delivery</h3>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-outline-variant/40">
                <th className="py-2 pr-4 font-semibold text-on-surface">Header</th>
                <th className="py-2 font-semibold text-on-surface">Purpose</th>
              </tr>
            </thead>
            <tbody>
              <tr className="border-b border-outline-variant/20 align-top">
                <td className="py-2 pr-4"><Code>X-Infinity-Signature</Code></td>
                <td className="py-2 text-on-surface-variant">
                  HMAC-SHA256 hex digest of the exact raw body, keyed with the webhook secret.
                </td>
              </tr>
              <tr className="border-b border-outline-variant/20 align-top">
                <td className="py-2 pr-4"><Code>X-Infinity-Event</Code></td>
                <td className="py-2 text-on-surface-variant">
                  The event name, e.g. <Code>collection.success</Code>.
                </td>
              </tr>
              <tr className="border-b border-outline-variant/20 align-top">
                <td className="py-2 pr-4"><Code>X-Infinity-Delivery</Code></td>
                <td className="py-2 text-on-surface-variant">
                  Unique per event. Deduplicate on this — deliveries are at-least-once.
                </td>
              </tr>
              <tr className="border-b border-outline-variant/20 align-top">
                <td className="py-2 pr-4"><Code>X-Infinity-Timestamp</Code></td>
                <td className="py-2 text-on-surface-variant">
                  Unix seconds at send time, for rejecting very old replays. <strong>Not</strong> part of the signed
                  material — verify the signature over the body alone.
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <h3 className="text-base font-semibold text-on-surface mt-8 mb-3">Proving a webhook came from us</h3>
        <p className="text-sm text-on-surface-variant leading-relaxed mb-4">
          Your callback URL is not a secret — it appears in config screens, support threads, server logs and
          screenshots, so assume someone has it. Without a check, anyone who does can POST{" "}
          <Code>{`{"event":"collection.success", ...}`}</Code> and be believed. Two ways to close that; pick one,
          neither is more official than the other.
        </p>

        <h4 className="text-sm font-semibold text-on-surface mt-6 mb-2">Option A — confirm by lookup (no secret needed)</h4>
        <p className="text-sm text-on-surface-variant leading-relaxed mb-4">
          Take <Code>collection_id</Code> from the delivery, ignore everything else it claims, and ask us what
          actually happened. Act only on the status in <em>our</em> reply.
        </p>
        <CodeBlock language="python">{`def handle_webhook(request):
    payload = request.get_json(silent=True) or {}
    collection_id = payload.get("collection_id")
    # Always acknowledge: a non-2xx just earns a retry of something
    # we have decided to ignore.
    if not collection_id:
        return "", 200

    # Ask us, over TLS, with your own secret key.
    confirmed = requests.get(
        f"https://api.infinitypay.me/v1/collections/{collection_id}",
        headers={"Authorization": f"Bearer {SECRET_KEY}"},
        timeout=10,
    ).json().get("data")

    if not confirmed or confirmed["status"] != "successful":
        return "", 200                            # not paid, or not confirmable

    fulfil(confirmed["reference"], confirmed["amount"])
    return "", 200`}</CodeBlock>
        <p className="text-sm text-on-surface-variant leading-relaxed mt-4">
          A forged webhook then achieves nothing: it makes you ask us a question and we answer truthfully, and the
          forger cannot fake that answer without your secret key. No new credential to distribute or rotate. This
          is what InfinityPay itself does with its own provider&apos;s unsigned callbacks.
        </p>

        <h4 className="text-sm font-semibold text-on-surface mt-6 mb-2">Option B — verify the signature</h4>
        <p className="text-sm text-on-surface-variant leading-relaxed mb-4">
          Generate a signing secret in the portal. Every delivery then carries{" "}
          <Code>X-Infinity-Signature</Code>. No extra HTTP call, but a second credential to carry to every
          business and rotate when it leaks.
        </p>
        <CodeBlock language="python">{`import hashlib
import hmac
import json

def handle_webhook(request):
    raw = request.get_data()                      # raw BYTES, before any JSON parse
    sent = request.headers.get("X-Infinity-Signature", "")
    expected = hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()

    if not hmac.compare_digest(expected, sent):   # constant-time
        return "", 401

    payload = json.loads(raw)
    if payload.get("test") or payload.get("sandbox"):
        return "", 200                            # acknowledge, do not fulfil

    # Store it, return 200, then process. Do not process before responding.
    enqueue_for_processing(payload)
    return "", 200`}</CodeBlock>
        <p className="text-sm text-on-surface-variant leading-relaxed mt-4">
          Sign the <strong>raw bytes</strong> you received. Parsing the JSON and re-serialising it changes the bytes
          and the digest will not match — this is the single most common integration mistake.
        </p>
        <Callout title="Whichever you pick, check the amount and reference">
          Both options prove the event is real. Neither proves it belongs to the order you had in mind, and a
          genuine small payment must not settle a large invoice.
        </Callout>

        <h3 className="text-base font-semibold text-on-surface mt-8 mb-3">Retries</h3>
        <p className="text-sm text-on-surface-variant leading-relaxed mb-4">
          Any <Code>2xx</Code> counts as delivered. Anything else — a non-2xx, a timeout, or an unreachable host — is
          retried up to <strong>5 attempts</strong>, spaced <strong>immediately, then after 1, 5, 15 and 30
          minutes</strong>. After the fifth the event is marked failed and is not retried again.
        </p>
        <p className="text-sm text-on-surface-variant leading-relaxed">
          The timeout is <strong>8 seconds</strong>, so return <Code>200</Code> as soon as you have stored the event
          and do your processing afterwards — a slow handler burns a retry. If your endpoint was down long enough to
          exhaust them, poll{" "}
          <a href="/developers/transaction-status" className="text-primary font-semibold hover:underline">
            Transaction Status
          </a>{" "}
          to catch up.
        </p>

        <h3 className="text-base font-semibold text-on-surface mt-8 mb-3">Three kinds of delivery — only one to act on</h3>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-outline-variant/40">
                <th className="py-2 pr-4 font-semibold text-on-surface">Source</th>
                <th className="py-2 pr-4 font-semibold text-on-surface">Marker</th>
                <th className="py-2 font-semibold text-on-surface">Fulfil?</th>
              </tr>
            </thead>
            <tbody>
              <tr className="border-b border-outline-variant/20">
                <td className="py-2 pr-4 text-on-surface-variant">Send Test Webhook</td>
                <td className="py-2 pr-4"><Code>&quot;test&quot;: true</Code></td>
                <td className="py-2 text-on-surface-variant">No</td>
              </tr>
              <tr className="border-b border-outline-variant/20">
                <td className="py-2 pr-4 text-on-surface-variant">Sandbox push</td>
                <td className="py-2 pr-4"><Code>&quot;sandbox&quot;: true</Code></td>
                <td className="py-2 text-on-surface-variant">No</td>
              </tr>
              <tr className="border-b border-outline-variant/20">
                <td className="py-2 pr-4 text-on-surface-variant">Live push</td>
                <td className="py-2 pr-4 text-on-surface-variant">Neither field present</td>
                <td className="py-2 font-semibold text-on-surface">Yes</td>
              </tr>
            </tbody>
          </table>
        </div>
        <Callout title="A test delivery deliberately looks like a real success">
          Its body reads <Code>event: collection.success</Code> so that your real handler is what gets exercised. A
          handler keying only on that field would fulfil a fake order — check <Code>test</Code> and{" "}
          <Code>sandbox</Code> explicitly.
        </Callout>
      </section>

      <section className="mb-12">
        <h2 className="text-xl font-semibold text-on-surface mb-3">Testing without spending money</h2>
        <p className="text-sm text-on-surface-variant leading-relaxed mb-4">
          A sandbox key (<Code>sk_test_…</Code>) queues the same events a live push would, so you can exercise your
          real handler end to end for free. Use <Code>simulate_status</Code> on the create call to choose the
          outcome — <Code>successful</Code>, <Code>failed</Code>, <Code>pending_clearance</Code> or{" "}
          <Code>reversed</Code>.
        </p>
        <CodeBlock language="json">{`{
  "amount": "1000.00",
  "phone": "+255712345678",
  "reference": "TEST-001",
  "simulate_status": "failed"
}`}</CodeBlock>
      </section>

      <section className="mb-12">
        <h2 className="text-xl font-semibold text-on-surface mb-3">Statuses</h2>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-outline-variant/40">
                <th className="py-2 pr-4 font-semibold text-on-surface">Status</th>
                <th className="py-2 pr-4 font-semibold text-on-surface">Meaning</th>
                <th className="py-2 font-semibold text-on-surface">What to do</th>
              </tr>
            </thead>
            <tbody>
              {STATUSES.map((row) => (
                <tr key={row.status} className="border-b border-outline-variant/20 align-top">
                  <td className="py-2 pr-4"><Code>{row.status}</Code></td>
                  <td className="py-2 pr-4 text-on-surface-variant">{row.meaning}</td>
                  <td className="py-2 text-on-surface-variant">{row.action}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="mb-12">
        <h2 className="text-xl font-semibold text-on-surface mb-3">Failure reason codes</h2>
        <p className="text-sm text-on-surface-variant leading-relaxed mb-4">
          <Code>failure_reason_code</Code> is a closed set, safe to switch on.{" "}
          <Code>failure_reason_message</Code> is a sentence about the payment, written for the merchant. Handle
          unknown codes gracefully — the set can grow.
        </p>
        <p className="text-sm text-on-surface-variant leading-relaxed mb-4">
          To show the <strong>customer</strong> something, use <Code>failure_customer_message_en</Code> or{" "}
          <Code>failure_customer_message_sw</Code>. They are set only for codes with customer wording, today{" "}
          <Code>insufficient_balance</Code>, and are <Code>null</Code> otherwise. See{" "}
          <a href="#insufficient-balance" className="text-primary font-semibold hover:underline">
            Insufficient customer balance
          </a>{" "}
          below.
        </p>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-outline-variant/40">
                <th className="py-2 pr-4 font-semibold text-on-surface">Code</th>
                <th className="py-2 font-semibold text-on-surface">Meaning</th>
              </tr>
            </thead>
            <tbody>
              {REASONS.map((row) => (
                <tr key={row.code} className="border-b border-outline-variant/20 align-top">
                  <td className="py-2 pr-4"><Code>{row.code}</Code></td>
                  <td className="py-2 text-on-surface-variant">{row.meaning}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section id="insufficient-balance" className="mb-12 scroll-mt-24">
        <h2 className="text-xl font-semibold text-on-surface mb-3">Insufficient customer balance</h2>
        <p className="text-sm text-on-surface-variant leading-relaxed mb-4">
          When the customer&apos;s mobile-money wallet cannot cover the payment, the collection fails with{" "}
          <Code>failure_reason_code: &quot;insufficient_balance&quot;</Code> and a ready-to-show customer message in
          English and Swahili. Your captive portal shows that message, stops waiting, and lets the customer top up
          and pay again.
        </p>
        <div className="overflow-x-auto mb-4">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="border-b border-outline-variant/40">
                <th className="py-2 pr-4 font-semibold text-on-surface">Field</th>
                <th className="py-2 pr-4 font-semibold text-on-surface">Value</th>
                <th className="py-2 font-semibold text-on-surface">For</th>
              </tr>
            </thead>
            <tbody>
              {INSUFFICIENT_BALANCE_FIELDS.map((row) => (
                <tr key={row.field} className="border-b border-outline-variant/20 align-top">
                  <td className="py-2 pr-4"><Code>{row.field}</Code></td>
                  <td className="py-2 pr-4 text-on-surface-variant">{row.value}</td>
                  <td className="py-2 text-on-surface-variant">{row.audience}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="text-sm text-on-surface-variant leading-relaxed mb-4">
          All four fields are <Code>null</Code> while a payment is <Code>processing</Code> and on any collection that
          did not fail, so a customer who paid is never shown a balance message. This is the customer&apos;s wallet;
          it is unrelated to a business&apos;s InfinityPay wallet being short for a payout.
        </p>
        <p className="text-sm text-on-surface-variant leading-relaxed mb-4">
          We report <Code>insufficient_balance</Code> only when the provider confirms it with a code we have
          verified. A decline, timeout, expiry or unidentified cause keeps its own code and is never reported as a
          balance problem.
        </p>

        <h3 className="text-base font-semibold text-on-surface mt-6 mb-2">In the create response</h3>
        <p className="text-sm text-on-surface-variant leading-relaxed mb-4">
          A short balance is usually refused straight away, so it arrives in the response to the push itself. The
          HTTP status is still <Code>202</Code>: read <Code>data.status</Code>.{" "}
          <strong className="text-on-surface">No <Code>collection.failed</Code> webhook is sent for a push refused
          here</strong>, so do not wait for one.
        </p>
        <CodeBlock language="json">{`{
  "success": true,
  "data": {
    "collection_id": "3f2a8c1e-...",
    "reference": "INV-2026-000412",
    "recovery_reference": "H4K7N2Q9TW",
    "status": "failed",
    "message": "The customer does not have enough balance.",
    "failure_reason_code": "insufficient_balance",
    "failure_reason_message": "The customer does not have enough balance.",
    "failure_customer_message_en": "${EN}",
    "failure_customer_message_sw": "${SW}",
    "amount": null,
    "currency": null,
    "next_action": null
  }
}`}</CodeBlock>

        <h3 className="text-base font-semibold text-on-surface mt-6 mb-2">In the collection.failed webhook</h3>
        <p className="text-sm text-on-surface-variant leading-relaxed mb-4">
          When the failure is learned after the push was accepted, the <Code>collection.failed</Code> delivery
          carries the same fields. Prove it came from us as described under Webhooks above, and switch on{" "}
          <Code>failure_reason_code</Code>, not on <Code>reason</Code>, which is older free text.
        </p>
        <CodeBlock language="json">{`{
  "event": "collection.failed",
  "merchant_code": "27048391",
  "collection_id": "3f2a8c1e-...",
  "reference": "INV-2026-000412",
  "merchant_reference": "INV-2026-000412",
  "recovery_reference": "H4K7N2Q9TW",
  "amount": 5000.0,
  "currency": "TZS",
  "status": "failed",
  "reason": "...",
  "failure_reason_code": "insufficient_balance",
  "failure_reason_message": "The customer does not have enough balance.",
  "failure_customer_message_en": "${EN}",
  "failure_customer_message_sw": "${SW}",
  "failed_at": "2026-12-06T09:14:22Z",
  "timestamp": "2026-12-06T09:14:22Z"
}`}</CodeBlock>

        <h3 className="text-base font-semibold text-on-surface mt-6 mb-2">In the status lookup</h3>
        <p className="text-sm text-on-surface-variant leading-relaxed mb-4">
          <Code>GET /v1/collections/{"{collection_id}"}</Code> always returns the fields, however the failure
          arrived. A failed payment is still a successful lookup: <Code>200</Code> with{" "}
          <Code>&quot;status&quot;: &quot;failed&quot;</Code>. <Code>failed_at</Code> can be <Code>null</Code> for a
          push refused straight away, so rely on <Code>status</Code>.
        </p>
        <CodeBlock language="json">{`{
  "success": true,
  "data": {
    "collection_id": "3f2a8c1e-...",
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
    "failure_customer_message_en": "${EN}",
    "failure_customer_message_sw": "${SW}",
    "failed_at": null,
    "cancelled_at": null,
    "created_at": "2026-12-06T09:14:20Z",
    "updated_at": "2026-12-06T09:14:21Z",
    "next_action": null
  }
}`}</CodeBlock>

        <h3 className="text-base font-semibold text-on-surface mt-6 mb-2">What your captive portal must do</h3>
        <ol className="list-decimal pl-5 space-y-2 text-sm text-on-surface-variant leading-relaxed">
          <li>
            <strong className="text-on-surface">Read the outcome on your server</strong>, from the create response,
            the verified webhook or the status lookup.
          </li>
          <li>
            <strong className="text-on-surface">Show the customer the localized message</strong>,{" "}
            <Code>failure_customer_message_sw</Code> or <Code>failure_customer_message_en</Code>, as plain text,
            never as HTML.
          </li>
          <li>
            <strong className="text-on-surface">Stop waiting for that attempt.</strong> It is final: stop polling and
            clear any &quot;waiting for approval&quot; spinner.
          </li>
          <li>
            <strong className="text-on-surface">Keep the selected package on screen</strong>, so the customer can
            top up and press pay again.
          </li>
          <li>
            <strong className="text-on-surface">Never activate internet for a failed payment.</strong> Activate only
            on <Code>collection.success</Code> or a status lookup that says <Code>successful</Code>.
          </li>
          <li>
            <strong className="text-on-surface">Never retry the push automatically.</strong> A new attempt needs the
            customer&apos;s own action and a new <Code>Idempotency-Key</Code>; the old key returns the old result.
          </li>
          <li>
            <strong className="text-on-surface">Never put your API key in browser JavaScript.</strong> The portal
            page asks your server, and your server calls InfinityPay.
          </li>
        </ol>
        <Callout title="Using an InfinityPay payment link instead?">
          The hosted payment page already does all of this. On insufficient balance it shows{" "}
          <strong>Salio halitoshi</strong> with the Swahili message, stops checking, and offers{" "}
          <strong>Try again</strong>, which starts a new attempt only when the customer taps it.
        </Callout>
      </section>

      <section className="mb-12">
        <h2 className="text-xl font-semibold text-on-surface mb-3">A push does not stay pending forever</h2>
        <p className="text-sm text-on-surface-variant leading-relaxed mb-4">
          If the customer never acts — dismisses the prompt, walks away, mistypes their PIN — the collection is
          closed after about <strong>30 minutes</strong> with <Code>collection.failed</Code> and{" "}
          <Code>failure_reason_code: &quot;expired&quot;</Code>. Every push you start reaches a terminal state, so
          nothing sits in your system awaiting payment indefinitely. We ask the provider one final time before
          closing anything, so a payment that quietly succeeded is settled rather than expired.
        </p>
        <Callout title="A failed can, rarely, be followed by a success">
          For 24 hours after expiring a collection we keep asking the provider about it. If the customer did pay
          after all, it settles properly and you receive <Code>collection.success</Code> for a collection you were
          already told had failed. Key on <Code>collection_id</Code> and let the latest event win. Concretely:
          don&apos;t cut off a subscriber irreversibly the instant an <Code>expired</Code> failure lands, or make
          reactivation automatic when the later success arrives. Every other failure code is final.
        </Callout>
      </section>

      <section className="mb-12">
        <h2 className="text-xl font-semibold text-on-surface mb-3">Rate limits</h2>
        <p className="text-sm text-on-surface-variant leading-relaxed mb-4">
          Creation endpoints are limited on two dimensions at once, per minute: <strong>30 per API key</strong> and{" "}
          <strong>60 per source address</strong>. If you are a platform calling on behalf of several businesses,
          they all reach us from your servers and therefore share the second limit — so that is the one a bulk run
          hits first. The per-key limit exists so one business&apos;s billing cycle cannot consume the whole
          allowance and lock out its neighbours.
        </p>
        <p className="text-sm text-on-surface-variant leading-relaxed">
          Over either limit you get <Code>429</Code> with a <Code>Retry-After</Code> header in seconds. For a bulk
          run, pace at roughly one request per second per key. A refused request still counts against the address
          limit, so retrying hard into a <Code>429</Code> makes the queue longer, not shorter.
        </p>
      </section>

      <section className="mb-12">
        <h2 className="text-xl font-semibold text-on-surface mb-3">IP allowlist (optional)</h2>
        <p className="text-sm text-on-surface-variant leading-relaxed">
          Off by default — a valid key works from any address. Enabled per key in the portal, it restricts that key
          to specific addresses; a request from anywhere else is rejected with a generic error that reveals nothing
          about the allowlist, and the rejection is recorded in the audit log. If you use it, add every egress
          address your servers can present, and update it when your infrastructure changes.
        </p>
      </section>

      <section className="mb-12">
        <h2 className="text-xl font-semibold text-on-surface mb-3">Go-live checklist</h2>
        <ol className="text-sm text-on-surface-variant leading-relaxed space-y-2 list-decimal pl-5">
          <li>Business account created, approved and verified.</li>
          <li>Live API key generated. Secret stored server-side only.</li>
          <li>Webhook URL set. Signing secret generated only if you intend to verify signatures rather than confirm by lookup.</li>
          <li><strong>Send Test Webhook</strong> from the portal. Confirm your verifier accepts the signature.</li>
          <li>Sandbox run with <Code>sk_test_…</Code>, including a <Code>simulate_status: &quot;failed&quot;</Code> case.</li>
          <li>Optional: enable the IP allowlist and confirm a request still succeeds.</li>
          <li>One live push at the smallest workable amount, to a phone you control.</li>
          <li>
            Confirm the whole chain: <Code>202</Code> → webhook delivered → collection <Code>successful</Code> →
            business wallet credited.
          </li>
          <li>
            Confirm a deliberate failure — decline the prompt — arrives as <Code>collection.failed</Code> with{" "}
            <Code>failure_reason_code: &quot;user_cancelled&quot;</Code>.
          </li>
        </ol>
      </section>

      <DocsPager currentHref="/developers/direct-wallet-push" />
    </div>
  );
}
