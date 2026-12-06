"use client";

import { useEffect, useState } from "react";

import { DEFAULT_MINIMUM, MIXX_BY_YAS_MINIMUM, MobileNetwork, detectNetwork, minimumAmountError } from "@infinity/shared";

import { formatCurrency, formatDateTime } from "@/lib/format";
import type { PublicPaymentLink } from "@/lib/payment-links";

import { type ManualUssdNextAction, ManualUssdPanel } from "./manual-ussd-panel";
import { SelcomQrDisplay } from "./selcom-qr-display";
import { StatusCard } from "./status-card";

type PayMethod = "WALLET_PUSH" | "SELCOM_PESA" | "TANQR";

interface PayResponseBody {
  success: boolean;
  data?: {
    collection_id: string;
    method: PayMethod;
    status: string;
    message: string;
    qr: string | null;
    payment_token: string | null;
    payment_gateway_url: string | null;
    /** Present when no push was sent and the customer pays by USSD token. */
    next_action?: ManualUssdNextAction | null;
    /** Set only when status is "failed". A closed set of codes. */
    failure_reason_code?: string | null;
  };
  // `details` is only ever populated on a 422 (app/core/errors.py's
  // RequestValidationError handler) — the raw list of Pydantic field
  // errors, e.g. a rejected phone number. `message` alone is always the
  // generic "Invalid request" for that case, which tells a customer
  // nothing about what to fix — see firstValidationMessage below.
  error?: { message: string; details?: unknown };
}

// Pulls the actual reason out of a 422's field-level error list, so a
// customer sees e.g. "must be a valid Tanzanian phone number..." instead
// of a bare "Invalid request" with no indication of what to fix or that
// retrying with the same input will fail identically.
function firstValidationMessage(details: unknown): string | null {
  if (!Array.isArray(details) || details.length === 0) return null;
  const first = details[0];
  if (!first || typeof first !== "object" || typeof (first as { msg?: unknown }).msg !== "string") return null;
  // Pydantic v2 prefixes a field_validator's raised ValueError with
  // "Value error, " — strip it, it's an implementation detail no
  // customer should see.
  return (first as { msg: string }).msg.replace(/^Value error,\s*/, "");
}

interface CollectionStatusBody {
  success: boolean;
  data?: { status: string; message: string; failure_reason_code?: string | null };
}

// Distinct terminal outcomes for a push/QR attempt — a customer who
// cancelled or was rejected deserves more specific copy than a bare
// "payment failed".
const OUTCOME_COPY: Record<string, { title: string; message: string }> = {
  cancelled: { title: "Payment cancelled", message: "This payment was cancelled." },
  user_cancelled: { title: "Payment cancelled", message: "You cancelled this payment." },
  rejected: { title: "Payment rejected", message: "This payment was rejected." },
};

// Copy for a failure the customer can act on, keyed by the server's
// failure_reason_code. Written here, never taken from the response, so the
// customer only ever sees wording we chose. Swahili, the language a
// customer topping up a mobile-money wallet reads.
const FAILURE_CODE_COPY: Record<string, { title: string; message: string; lang: string }> = {
  insufficient_balance: {
    title: "Salio halitoshi",
    message: "Huna salio la kutosha kukamilisha malipo. Tafadhali ongeza salio, kisha jaribu tena.",
    lang: "sw",
  },
};

const METHOD_LABEL: Record<PayMethod, string> = {
  WALLET_PUSH: "Pay by Mobile Money Push",
  SELCOM_PESA: "Pay with Selcom Pesa",
  TANQR: "Scan QR / TanQR",
};

const POLL_INTERVAL_MS = 3000;
const POLL_TIMEOUT_MS = 5 * 60 * 1000;
// Dialling a USSD menu takes longer than approving a prompt, so the token
// flow checks less often and for longer. Every check reads our own
// database (the public status endpoint never calls the provider), and it
// stops on its own: after the deadline only the customer's own button
// checks again.
const MANUAL_USSD_POLL_INTERVAL_MS = 10000;
const MANUAL_USSD_POLL_TIMEOUT_MS = 15 * 60 * 1000;

/** True when this payment can be paid by Mixx by Yas token instead of
 * being refused: the merchant has the route (link.manual_ussd_available,
 * decided by the server), the number is Mixx by Yas, and the amount sits
 * between the shared floor and the Mixx push minimum. The server checks
 * all of it again; this only decides what to show. */
function mixxTokenFallback(link: PublicPaymentLink, phone: string): boolean {
  if (!link.manual_ussd_available) return false;
  const amount = Number(link.amount);
  if (!Number.isFinite(amount) || amount < DEFAULT_MINIMUM || amount >= MIXX_BY_YAS_MINIMUM) return false;
  return detectNetwork(phone) === MobileNetwork.MIXXBYYAS;
}
const REDIRECT_DELAY_MS = 2500;

/**
 * Three active payment methods only — Mobile Money Push, Selcom Pesa,
 * Scan QR / TanQR — dispatched through the single unified
 * POST .../pay endpoint (app/services/collection_payment.py). Hosted
 * checkout / card are never shown here; see
 * docs/selcom-checkout-collections.md for why hosted checkout stays
 * inactive.
 */
export function PaymentForm({ slug, link }: { slug: string; link: PublicPaymentLink }) {
  const [method, setMethod] = useState<PayMethod | null>(null);
  const [phone, setPhone] = useState(link.customer_phone ?? "");
  const [state, setState] = useState<
    "choose" | "phone_entry" | "submitting" | "awaiting_confirmation" | "manual_ussd" | "success" | "failed"
  >("choose");
  const [nextAction, setNextAction] = useState<ManualUssdNextAction | null>(null);
  const [manualWaitingTooLong, setManualWaitingTooLong] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [outcome, setOutcome] = useState<string | null>(null);
  const [failureCode, setFailureCode] = useState<string | null>(null);
  const [pendingMessage, setPendingMessage] = useState<string | null>(null);
  const [collectionId, setCollectionId] = useState<string | null>(null);
  const [qr, setQr] = useState<string | null>(null);
  const [paymentToken, setPaymentToken] = useState<string | null>(null);
  const [idempotencyKey, setIdempotencyKey] = useState(() => crypto.randomUUID());
  const [manualRefreshing, setManualRefreshing] = useState(false);

  // Shared by the automatic poll below and the customer-facing "Refresh
  // status" button — both just want one status check against the same
  // endpoint, applying the same completed/terminal/still-pending logic.
  async function checkStatusOnce(currentCollectionId: string): Promise<"completed" | "terminal" | "pending"> {
    try {
      const response = await fetch(
        `${process.env.NEXT_PUBLIC_API_URL}/public/payment-links/${slug}/collections/${currentCollectionId}/status`,
        { cache: "no-store" },
      );
      const body: CollectionStatusBody = await response.json();
      const status = body.data?.status;

      if (status === "completed") {
        setState("success");
        return "completed";
      }
      if (status && status !== "pending") {
        // cancelled / user_cancelled / rejected / failed
        setOutcome(status);
        setFailureCode(body.data?.failure_reason_code ?? null);
        setErrorMessage(body.data?.message ?? null);
        setState("failed");
        return "terminal";
      }
    } catch {
      // Transient network blip — caller decides what "no signal" means.
    }
    return "pending";
  }

  useEffect(() => {
    if (state !== "awaiting_confirmation" || !collectionId) return;

    const deadline = Date.now() + POLL_TIMEOUT_MS;
    let cancelled = false;

    async function poll() {
      if (cancelled) return;

      const result = await checkStatusOnce(collectionId as string);
      if (result !== "pending" || cancelled) return;

      if (Date.now() >= deadline) {
        setState("failed");
        setErrorMessage("We didn't receive confirmation in time. If you completed the payment, it may still be processing.");
        return;
      }

      setTimeout(poll, POLL_INTERVAL_MS);
    }

    const timer = setTimeout(poll, POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- checkStatusOnce is stable in behavior across renders; re-running the effect only on state/collectionId/slug matches the original poll effect's own deps
  }, [state, collectionId, slug]);

  useEffect(() => {
    if (state !== "manual_ussd" || !collectionId) return;

    const deadline = Date.now() + MANUAL_USSD_POLL_TIMEOUT_MS;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;

    async function poll() {
      if (cancelled) return;
      const result = await checkStatusOnce(collectionId as string);
      if (result !== "pending" || cancelled) return;
      if (Date.now() >= deadline) {
        // Not a failure: the provider may still accept the token. Stop
        // asking automatically and say so honestly.
        setManualWaitingTooLong(true);
        return;
      }
      timer = setTimeout(poll, MANUAL_USSD_POLL_INTERVAL_MS);
    }

    timer = setTimeout(poll, MANUAL_USSD_POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- same reasoning as the poll effect above
  }, [state, collectionId, slug]);

  async function handleManualRefresh() {
    if (!collectionId) return;
    setManualRefreshing(true);
    await checkStatusOnce(collectionId);
    setManualRefreshing(false);
  }

  useEffect(() => {
    const redirectUrl =
      state === "success" ? link.success_redirect_url : state === "failed" ? link.failure_redirect_url : null;
    if (!redirectUrl) return;

    const timer = setTimeout(() => {
      window.location.href = redirectUrl;
    }, REDIRECT_DELAY_MS);
    return () => clearTimeout(timer);
  }, [state, link.success_redirect_url, link.failure_redirect_url]);

  async function submitPay(chosenMethod: PayMethod, chosenPhone: string) {
    setState("submitting");
    setErrorMessage(null);
    setOutcome(null);
    setFailureCode(null);

    try {
      const response = await fetch(`${process.env.NEXT_PUBLIC_API_URL}/public/payment-links/${slug}/pay`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
        body: JSON.stringify({
          method: chosenMethod,
          customer_phone: chosenPhone.trim() || null,
          // This page can show a USSD token, so it says so. That is a
          // statement of what the page can render, not permission: the
          // server decides whether the route applies at all.
          ...(chosenMethod === "WALLET_PUSH" ? { accepts_next_actions: ["manual_ussd"] } : {}),
        }),
      });
      const body: PayResponseBody = await response.json();

      if (!response.ok || !body.success || !body.data) {
        setState("failed");
        setErrorMessage(
          firstValidationMessage(body.error?.details) ?? body.error?.message ?? "Something went wrong. Please try again.",
        );
        return;
      }

      if (body.data.status === "failed") {
        setFailureCode(body.data.failure_reason_code ?? null);
        setState("failed");
        setErrorMessage(body.data.message);
        return;
      }

      if (body.data.next_action?.type === "manual_ussd") {
        setCollectionId(body.data.collection_id);
        setNextAction(body.data.next_action);
        setManualWaitingTooLong(false);
        setState("manual_ussd");
        return;
      }

      setPendingMessage(body.data.message);
      setCollectionId(body.data.collection_id);
      setQr(body.data.qr);
      setPaymentToken(body.data.payment_token);
      setState("awaiting_confirmation");
    } catch {
      setState("failed");
      setErrorMessage("We couldn't reach InfinityPay. Check your connection and try again.");
    }
  }

  function handleChooseMethod(chosenMethod: PayMethod) {
    setMethod(chosenMethod);
    // TANQR never needs a phone typed in — submit right away so the QR
    // shows as fast as possible. The push methods need a phone; if the
    // link already has one on file, skip straight to submitting too.
    // Otherwise move to a dedicated phone_entry phase — a stable state,
    // not re-derived from the live `phone` value, so typing into the
    // field doesn't flip the UI back to the chooser mid-entry.
    if (chosenMethod === "TANQR") {
      submitPay(chosenMethod, "");
    } else if (
      phone.trim() &&
      (!minimumAmountError(link.amount, phone) || (chosenMethod === "WALLET_PUSH" && mixxTokenFallback(link, phone)))
    ) {
      submitPay(chosenMethod, phone);
    } else {
      // Either no number yet, or the one on file cannot pay this amount
      // on its own network — both need the entry step, which is where
      // the explanation is shown.
      setState("phone_entry");
    }
  }

  function handlePhoneSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (!method || !phone.trim()) return;
    // Belt and braces with the disabled button: a form can still be
    // submitted by keyboard while the button is disabled in some
    // browsers, and this must not reach the API.
    if (minimumAmountError(link.amount, phone) && !(method === "WALLET_PUSH" && mixxTokenFallback(link, phone))) return;
    submitPay(method, phone);
  }

  function handleRetry() {
    // A fresh key — retrying with the same one would just replay the
    // failed result instead of trying again.
    setIdempotencyKey(crypto.randomUUID());
    setErrorMessage(null);
    setOutcome(null);
    setFailureCode(null);
    setPendingMessage(null);
    setCollectionId(null);
    setQr(null);
    setPaymentToken(null);
    setNextAction(null);
    setManualWaitingTooLong(false);
    setMethod(null);
    setState("choose");
  }

  if (state === "submitting") {
    return (
      <StatusCard
        variant="processing"
        title="Processing your payment"
        message="This will only take a moment. Please don't close this page."
      />
    );
  }

  if (state === "awaiting_confirmation") {
    return (
      <StatusCard
        variant="processing"
        title={method === "TANQR" ? "Scan to pay" : "Payment pending confirmation"}
        message={pendingMessage ?? "This page will update automatically."}
      >
        {method === "TANQR" && qr && (
          <div className="w-full">
            <SelcomQrDisplay qr={qr} />
            {paymentToken && <p className="mt-2 text-center text-xs text-on-surface-variant">Token: {paymentToken}</p>}
            <ul className="mt-4 space-y-1.5 text-left text-xs text-on-surface-variant">
              {[
                "Open your supported payment app.",
                "Choose Scan QR / TanQR.",
                "Scan the QR shown here.",
                "Confirm payment in your app.",
              ].map((tip) => (
                <li key={tip} className="flex items-start gap-2">
                  <span aria-hidden className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-on-surface-variant" />
                  {tip}
                </li>
              ))}
            </ul>
          </div>
        )}

        <button
          type="button"
          onClick={handleManualRefresh}
          disabled={manualRefreshing}
          className="mt-5 rounded border border-outline-variant px-3 py-1.5 text-xs font-semibold text-on-surface-variant hover:bg-surface-container-low disabled:opacity-60"
        >
          {manualRefreshing ? "Checking…" : "Refresh status"}
        </button>
      </StatusCard>
    );
  }

  if (state === "manual_ussd" && nextAction) {
    return (
      <ManualUssdPanel
        action={nextAction}
        amount={link.amount}
        currency={link.currency}
        checking={manualRefreshing}
        waitingTooLong={manualWaitingTooLong}
        onCheckStatus={handleManualRefresh}
        onChooseAnother={handleRetry}
      />
    );
  }

  if (state === "success") {
    return (
      <StatusCard
        variant="success"
        title="Payment completed"
        message={
          link.success_redirect_url
            ? "Thank you! Redirecting you back to the merchant…"
            : "Thank you! Your payment has been received."
        }
        summary={{ merchantName: link.merchant_name, amount: link.amount, currency: link.currency }}
      >
        {!link.success_redirect_url && collectionId && (
          <a
            href={`/pay/${slug}/receipt/${collectionId}`}
            className="mt-5 block w-full rounded bg-primary-container px-4 py-3 text-center text-sm font-semibold text-on-primary shadow-sm transition-colors hover:bg-primary"
          >
            View & Download Receipt
          </a>
        )}
      </StatusCard>
    );
  }

  if (state === "failed") {
    // A specific cause the customer can act on comes first, then the
    // cancelled/rejected copy, then whatever the server said.
    const codeCopy = failureCode ? FAILURE_CODE_COPY[failureCode] : undefined;
    const outcomeCopy = outcome ? OUTCOME_COPY[outcome] : null;
    const title = codeCopy?.title ?? outcomeCopy?.title ?? "Payment reversed/failed";
    const baseMessage =
      codeCopy?.message ?? errorMessage ?? outcomeCopy?.message ?? "Your payment could not be completed.";
    const redirecting = Boolean(link.failure_redirect_url);

    return (
      <StatusCard
        variant="error"
        title={title}
        // The redirect note is English, so the card is only marked as
        // Swahili when it carries Swahili alone.
        lang={codeCopy && !redirecting ? codeCopy.lang : undefined}
        message={redirecting ? `${baseMessage} Redirecting you back to the merchant…` : baseMessage}
      >
        {!link.failure_redirect_url && (
          <button
            type="button"
            onClick={handleRetry}
            className="mt-5 w-full rounded bg-primary-container px-4 py-3 text-sm font-semibold text-on-primary shadow-sm transition-colors hover:bg-primary"
          >
            Try again
          </button>
        )}
      </StatusCard>
    );
  }

  // state === "choose" | "phone_entry"
  const needsPhoneStep = state === "phone_entry";

  // Mixx by Yas (Tigo) refuses a push below TZS 1,000. Catching it here
  // means the customer is told while they are still typing, instead of
  // watching a prompt that was never going to arrive. Null until the
  // number is complete enough to name a network — warning someone
  // mid-entry is noise. The API enforces the same rule regardless.
  // ...except where this payment can be paid by Mixx by Yas token
  // instead: then the customer is offered that, not refused.
  const tokenFallback = method === "WALLET_PUSH" && mixxTokenFallback(link, phone);
  const minimumError = tokenFallback ? null : minimumAmountError(link.amount, phone);

  return (
    <div>
      <div className="bg-primary p-6 text-on-primary sm:p-8">
        <div className="flex items-start justify-between gap-3">
          <p className="text-xs font-semibold uppercase tracking-wide text-on-primary/70">Payment Request</p>
          <span className="flex shrink-0 items-center">
            <span className="text-sm font-bold tracking-tight text-on-primary">InfinityPay</span>
          </span>
        </div>
        <p className="mt-2 text-3xl font-bold">{formatCurrency(link.amount, link.currency)}</p>

        {link.description && <p className="mt-2 text-sm text-on-primary/80">{link.description}</p>}

        {(link.customer_name || link.customer_phone) && (
          <p className="mt-3 text-sm text-on-primary/80">
            For {[link.customer_name, link.customer_phone].filter(Boolean).join(" · ")}
          </p>
        )}

        {link.expires_at && <p className="mt-1 text-xs text-on-primary/70">Expires {formatDateTime(link.expires_at)}</p>}
      </div>

      <div className="p-6 sm:p-8">
        {needsPhoneStep ? (
          <form onSubmit={handlePhoneSubmit}>
            <label htmlFor="phone" className="block text-sm font-medium text-on-surface">
              Phone number
            </label>
            <input
              id="phone"
              type="tel"
              required
              autoFocus
              value={phone}
              onChange={(event) => setPhone(event.target.value)}
              placeholder="e.g. 0700 000 000"
              className="mt-1 w-full rounded border border-outline-variant px-3 py-2 text-sm text-on-surface focus:border-primary-container focus:outline-none focus:ring-1 focus:ring-primary-container"
            />
            {minimumError && (
              <p role="alert" className="mt-2 text-sm text-error">
                {minimumError}
              </p>
            )}
            {tokenFallback && (
              <div className="mt-3 rounded border border-outline-variant bg-accent px-3 py-2.5 text-sm text-on-surface">
                <p className="font-semibold">Lipa kwa Mixx by Yas</p>
                <p lang="sw" className="mt-1 text-xs">
                  Kwa malipo ya chini ya TZS 1,000, tumia token badala ya ombi la push.
                </p>
                <p className="mt-0.5 text-xs text-on-surface-variant">
                  Below TZS 1,000 Mixx by Yas pays by token instead of a push prompt. Your amount stays the same.
                </p>
              </div>
            )}
            <button
              type="submit"
              disabled={!phone.trim() || Boolean(minimumError)}
              className="mt-4 w-full rounded bg-primary-container px-4 py-3 text-sm font-semibold text-on-primary shadow-sm transition-colors hover:bg-primary disabled:cursor-not-allowed disabled:opacity-50"
            >
              {tokenFallback
                ? "Pata token ya malipo · Get payment token"
                : method === "SELCOM_PESA"
                  ? "Send Selcom Pesa prompt"
                  : method
                    ? METHOD_LABEL[method]
                    : "Continue"}
            </button>
            <button
              type="button"
              onClick={() => {
                setMethod(null);
                setState("choose");
              }}
              className="mt-2 w-full text-center text-xs font-medium text-on-surface-variant hover:underline"
            >
              Choose a different method
            </button>
          </form>
        ) : (
          <>
            <p className="text-sm font-medium text-on-surface mb-3">Choose how you want to pay</p>
            <div className="space-y-2.5">
              <PaymentMethodButton
                icon={<MobileMoneyIcon />}
                label={METHOD_LABEL.WALLET_PUSH}
                description="Approve with your mobile money PIN"
                onClick={() => handleChooseMethod("WALLET_PUSH")}
              />
              <PaymentMethodButton
                icon={<WalletIcon />}
                label={METHOD_LABEL.SELCOM_PESA}
                description="Approve in your Selcom Pesa app"
                onClick={() => handleChooseMethod("SELCOM_PESA")}
              />
              <PaymentMethodButton
                icon={<QrIcon />}
                label={METHOD_LABEL.TANQR}
                description="Scan with any supported payment app"
                onClick={() => handleChooseMethod("TANQR")}
              />
            </div>
          </>
        )}
      </div>
    </div>
  );
}

/** Inline SVG rather than a Material Symbols ligature.
 *
 * A ligature IS its own name in the markup, so until the icon font loads
 * the browser paints the word — "smartphone", "qr_code_scanner" — over
 * the card. app/layout.tsx hides those until the font is usable, but a
 * guard can only ever be as good as its timing, and this is the one
 * screen where a customer is deciding whether to hand over money. An SVG
 * has nothing to fall back to and cannot flash.
 *
 * aria-hidden throughout: each card already carries a readable label.
 */
function MobileMoneyIcon() {
  return (
    <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <rect x="6" y="2" width="12" height="20" rx="2.5" />
      <path d="M11 18.5h2" />
    </svg>
  );
}

function WalletIcon() {
  return (
    <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M3 7.5A2.5 2.5 0 0 1 5.5 5H18a2 2 0 0 1 2 2v1" />
      <path d="M3 7.5V17a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-3" />
      <path d="M21 10.5h-4a1.75 1.75 0 0 0 0 3.5h4z" />
    </svg>
  );
}

function QrIcon() {
  return (
    <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M3 8V5.5A2.5 2.5 0 0 1 5.5 3H8" />
      <path d="M16 3h2.5A2.5 2.5 0 0 1 21 5.5V8" />
      <path d="M21 16v2.5a2.5 2.5 0 0 1-2.5 2.5H16" />
      <path d="M8 21H5.5A2.5 2.5 0 0 1 3 18.5V16" />
      <path d="M7 12h10" />
    </svg>
  );
}

function PaymentMethodButton({
  icon,
  label,
  description,
  onClick,
}: {
  icon: React.ReactNode;
  label: string;
  description: string;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="w-full flex items-center gap-3.5 rounded border border-outline-variant px-4 py-3.5 text-left transition-colors hover:border-primary-container hover:bg-primary-container/5"
    >
      <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-accent text-primary">
        {icon}
      </span>
      <span className="flex-1 min-w-0">
        <span className="block text-sm font-semibold text-on-surface">{label}</span>
        <span className="block text-xs text-on-surface-variant">{description}</span>
      </span>
      <ChevronIcon />
    </button>
  );
}

function ChevronIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" strokeWidth={2} stroke="currentColor" className="h-4 w-4 shrink-0 text-on-surface-variant">
      <path strokeLinecap="round" strokeLinejoin="round" d="M9 5l7 7-7 7" />
    </svg>
  );
}
