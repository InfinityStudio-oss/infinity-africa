"use client";

import { CopyButton } from "@/components/portal/copy-button";
import { formatCurrency } from "@/lib/format";

/** What the API returns as `next_action` for a Mixx by Yas payment below
 * TZS 1,000 (apps/api/app/services/manual_ussd.py). */
export interface ManualUssdNextAction {
  type: "manual_ussd";
  reason: "MIXX_BELOW_PUSH_MINIMUM";
  network: "MIXXBYYAS";
  shortcode: string;
  payment_token: string;
  expires_at: string | null;
  instructions_sw: string[];
  instructions_en: string[];
}

/**
 * The customer pays this one themselves: dial the shortcode, enter the
 * token. No prompt is sent to their phone, so nothing here says one was.
 *
 * - The token is shown exactly as the API gave it, as text, so leading
 *   zeros stay visible. It is never formatted as a number.
 * - The shortcode is always shown and copyable. A dial link is offered
 *   too, but captive-portal browsers often ignore tel: links, so it is
 *   never the only way.
 * - `waitingTooLong` only stops automatic checking. It does not mean the
 *   token stopped working, so the token stays on screen and the customer
 *   is told not to pay twice.
 * - The customer is never asked for a PIN here. The PIN is entered on
 *   their own phone, in the network's own menu.
 */
export function ManualUssdPanel({
  action,
  amount,
  currency,
  checking,
  waitingTooLong,
  onCheckStatus,
  onChooseAnother,
}: {
  action: ManualUssdNextAction;
  amount: string;
  currency: string;
  checking: boolean;
  waitingTooLong: boolean;
  onCheckStatus: () => void;
  onChooseAnother: () => void;
}) {
  const token = typeof action.payment_token === "string" ? action.payment_token : "";

  return (
    <section aria-labelledby="manual-ussd-title" className="p-6 sm:p-8">
      <h2 id="manual-ussd-title" className="text-lg font-bold text-on-surface">
        Lipa kwa Mixx by Yas
      </h2>
      <p className="mt-1 text-xs text-on-surface-variant">Pay with Mixx by Yas</p>

      <p lang="sw" className="mt-3 text-sm text-on-surface">
        Kwa malipo ya chini ya TZS 1,000, tumia token badala ya ombi la push.
      </p>
      <p className="mt-1 text-xs text-on-surface-variant">
        For payments below TZS 1,000, use a token instead of a push request.
      </p>

      <dl className="mt-5 space-y-3 rounded-lg border border-outline-variant bg-surface-container-low p-4">
        <div className="flex items-center justify-between gap-3">
          <dt className="text-sm text-on-surface-variant">Kiasi · Amount</dt>
          <dd className="text-sm font-semibold text-on-surface">{formatCurrency(amount, currency)}</dd>
        </div>
        <div>
          <dt className="text-sm text-on-surface-variant">Token ya malipo · Payment token</dt>
          {token ? (
            <dd className="mt-1 flex items-center justify-between gap-3">
              <span
                // CopyButton selects this element by id when the clipboard
                // is unavailable, so the customer can still copy by hand.
                id="copyable-payment-token"
                className="font-mono text-2xl font-bold tracking-[0.12em] text-on-surface"
              >
                {token}
              </span>
              <CopyButton value={token} label="Nakili token · Copy token" describes="payment token" />
            </dd>
          ) : (
            <dd role="alert" className="mt-1 text-sm text-error">
              Token haipatikani. Tafadhali chagua njia nyingine. · The payment token is unavailable. Please choose another
              method.
            </dd>
          )}
        </div>
        <div>
          <dt className="text-sm text-on-surface-variant">Piga · Dial</dt>
          <dd className="mt-1 flex items-center justify-between gap-3">
            <span id="copyable-USSD-code" className="font-mono text-lg font-semibold text-on-surface">
              {action.shortcode}
            </span>
            <span className="flex items-center gap-2">
              <a
                href={`tel:${encodeURIComponent(action.shortcode)}`}
                className="rounded border border-outline-variant px-2 py-1 text-xs font-semibold text-on-surface-variant hover:bg-surface-container"
              >
                Piga · Dial
              </a>
              <CopyButton value={action.shortcode} label="Nakili · Copy" describes="USSD code" />
            </span>
          </dd>
        </div>
      </dl>

      <p lang="sw" className="mt-4 text-sm text-on-surface">
        Piga {action.shortcode} kwenye simu yako yenye Mixx by Yas, kisha fuata maelekezo na ingiza token hii kukamilisha
        malipo.
      </p>
      <ol lang="sw" className="mt-3 list-decimal space-y-1 pl-5 text-xs text-on-surface-variant">
        {action.instructions_sw.map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ol>
      <ol className="mt-3 list-decimal space-y-1 pl-5 text-xs text-on-surface-variant">
        {action.instructions_en.map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ol>

      <p lang="sw" className="mt-4 rounded bg-accent px-3 py-2 text-xs text-on-surface">
        Baada ya malipo kuthibitishwa, mfumo wa mtoa huduma utajaribu kukuunganisha moja kwa moja. Usilipe tena ikiwa
        tayari umekatwa.
      </p>

      <p role="status" aria-live="polite" className="mt-4 text-xs text-on-surface-variant">
        {waitingTooLong
          ? "Bado hatujapokea uthibitisho. Ikiwa umeshalipa, usilipe tena — bonyeza “Angalia hali ya malipo”. · We haven't received confirmation yet. If you've already paid, don't pay again — check the payment status."
          : "Tunasubiri malipo yako… · Waiting for your payment…"}
      </p>

      <button
        type="button"
        onClick={onCheckStatus}
        disabled={checking}
        className="mt-4 w-full rounded bg-primary-container px-4 py-3 text-sm font-semibold text-on-primary shadow-sm transition-colors hover:bg-primary disabled:opacity-60"
      >
        {checking ? "Inaangalia… · Checking…" : "Angalia hali ya malipo · Check payment status"}
      </button>
      <button
        type="button"
        onClick={onChooseAnother}
        className="mt-2 w-full text-center text-xs font-medium text-on-surface-variant hover:underline"
      >
        Chagua njia nyingine · Choose another method
      </button>
    </section>
  );
}
