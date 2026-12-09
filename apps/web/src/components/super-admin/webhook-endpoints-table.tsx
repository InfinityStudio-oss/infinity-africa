"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { Fragment, useActionState, useState, useTransition } from "react";
import { useFormStatus } from "react-dom";

import { tdClass, thClass } from "@/components/portal/card";
import { StatusBadge, type BadgeTone } from "@/components/portal/status-badge";
import { saveWebhookEndpointReviewAction, type WebhookReviewActionState } from "@/lib/admin/live-actions";
import type { AdminWebhookEndpointRow, WebhookReviewState } from "@/lib/admin/types";
import { formatDateTime } from "@/lib/format";

/**
 * Super Admin → Webhook endpoint review.
 *
 * A review screen over what is already in the database. Nothing here
 * links to, previews, or fetches a merchant's endpoint: the endpoint is
 * rendered as plain text (never an <a>), and it arrives already reduced
 * to scheme + host + redacted path by the API.
 *
 * Search, filters and paging are URL parameters handled on the server,
 * so the browser holds one page at a time.
 */

export const REVIEW_STATE_LABELS: Record<WebhookReviewState, string> = {
  unreviewed: "Unreviewed",
  legitimate_confirmed: "Legitimate business confirmed",
  needs_more_information: "Needs more information",
  escalated: "Escalated",
};

const REVIEW_STATE_TONES: Record<WebhookReviewState, BadgeTone> = {
  unreviewed: "neutral",
  legitimate_confirmed: "positive",
  needs_more_information: "pending",
  escalated: "negative",
};

const ACCOUNT_TONES: Record<string, BadgeTone> = {
  active: "positive",
  pending: "pending",
  suspended: "negative",
  closed: "neutral",
};

const KYC_TONES: Record<string, BadgeTone> = {
  verified: "positive",
  pending: "pending",
  rejected: "negative",
  unverified: "neutral",
};

const DELIVERY_TONES: Record<string, BadgeTone> = {
  delivered: "positive",
  pending: "pending",
  retrying: "pending",
  failed: "negative",
};

function titleCase(value: string): string {
  return value.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());
}

const IDLE: WebhookReviewActionState = { error: null, ok: false };

function SaveButton() {
  const { pending } = useFormStatus();
  return (
    <button
      type="submit"
      disabled={pending}
      className="rounded-lg bg-primary-container px-4 py-2 text-sm font-semibold text-on-primary hover:opacity-90 disabled:cursor-wait"
    >
      {pending ? "Saving…" : "Save review"}
    </button>
  );
}

function ReviewForm({ row, onDone }: { row: AdminWebhookEndpointRow; onDone: () => void }) {
  const [state, formAction] = useActionState<WebhookReviewActionState, FormData>(
    saveWebhookEndpointReviewAction.bind(null, row.merchant_id),
    IDLE,
  );
  const noteId = `note-${row.merchant_id}`;
  const stateId = `state-${row.merchant_id}`;

  return (
    <form action={formAction} className="space-y-3 max-w-2xl">
      <div className="flex flex-col sm:flex-row sm:items-end gap-3">
        <label htmlFor={stateId} className="text-xs font-semibold text-on-surface-variant flex flex-col gap-1">
          Review state
          <select
            id={stateId}
            name="review_state"
            defaultValue={row.review_state}
            className="px-3 py-2 bg-surface-container-low border border-surface-container-highest rounded-lg text-sm text-on-surface"
          >
            {(Object.keys(REVIEW_STATE_LABELS) as WebhookReviewState[]).map((value) => (
              <option key={value} value={value}>
                {REVIEW_STATE_LABELS[value]}
              </option>
            ))}
          </select>
        </label>
      </div>
      <label htmlFor={noteId} className="text-xs font-semibold text-on-surface-variant flex flex-col gap-1">
        Private note (Super Admins only — not shown to the business)
        <textarea
          id={noteId}
          name="note"
          defaultValue={row.review_note ?? ""}
          maxLength={2000}
          rows={3}
          placeholder="What evidence did you check? e.g. registration documents, website, contact with the owner."
          className="rounded-lg border border-outline-variant bg-transparent px-3 py-2 text-sm text-on-surface placeholder-outline focus:outline-none focus:border-primary-container"
        />
      </label>
      <p className="text-[11px] text-outline">
        A review state records a human decision. It does not suspend the business, change their
        webhook, or affect payments. A webhook URL on its own does not show whether a business is
        legitimate.
      </p>
      <div className="flex items-center gap-3">
        <SaveButton />
        <button
          type="button"
          onClick={onDone}
          className="rounded-lg border border-outline-variant px-4 py-2 text-sm font-semibold text-on-surface-variant hover:bg-surface-container-low"
        >
          Close
        </button>
        {state.ok && (
          <span role="status" className="text-xs text-primary">
            Saved.
          </span>
        )}
        {state.error && (
          <span role="alert" className="text-xs text-red-700">
            {state.error}
          </span>
        )}
      </div>
    </form>
  );
}

function EndpointCell({ row }: { row: AdminWebhookEndpointRow }) {
  const endpoint = row.endpoint;
  if (!endpoint.configured) {
    return <span className="text-outline">Not configured</span>;
  }
  const removed: string[] = [];
  if (endpoint.had_credentials) removed.push("credentials");
  if (endpoint.had_query) removed.push("query string");
  if (endpoint.had_fragment) removed.push("fragment");
  if (endpoint.redacted_segments > 0) {
    removed.push(`${endpoint.redacted_segments} path segment${endpoint.redacted_segments === 1 ? "" : "s"}`);
  }
  return (
    <div className="space-y-1 max-w-[22rem]">
      {endpoint.unparseable || !endpoint.endpoint_display ? (
        <span className="text-amber-700 text-xs">Stored value is not a valid http(s) URL — not shown</span>
      ) : (
        // Plain text, never a link: this screen must not lead anyone,
        // or any browser prefetch, to the merchant's endpoint.
        <code className="block break-all font-mono text-xs text-on-background" translate="no">
          {endpoint.endpoint_display}
        </code>
      )}
      {removed.length > 0 && <p className="text-[11px] text-outline">Hidden: {removed.join(", ")}</p>}
      <p className="text-[11px] text-outline">
        {endpoint.has_signing_secret ? "Signed deliveries" : "No signing secret"}
        {" · "}
        {endpoint.updated_at ? `URL changed ${formatDateTime(endpoint.updated_at)}` : "URL change time not recorded"}
      </p>
    </div>
  );
}

function EndpointRow({ row }: { row: AdminWebhookEndpointRow }) {
  const [open, setOpen] = useState(false);
  const delivery = row.last_delivery;
  return (
    <Fragment>
      <tr className="border-t border-surface-container-highest align-top">
        <td className={tdClass}>
          <Link
            href={`/super-admin/merchants/${row.merchant_id}`}
            className="font-medium text-on-background hover:underline"
          >
            {row.business_name}
          </Link>
          <div className="font-mono text-xs text-on-surface-variant">{row.merchant_code ?? row.merchant_id}</div>
        </td>
        <td className={`${tdClass} space-y-1`}>
          {row.account_status && (
            <div>
              <StatusBadge label={titleCase(row.account_status)} tone={ACCOUNT_TONES[row.account_status] ?? "neutral"} />
            </div>
          )}
          {row.kyc_status && (
            <div className="text-[11px] text-on-surface-variant">
              KYC:{" "}
              <StatusBadge label={titleCase(row.kyc_status)} tone={KYC_TONES[row.kyc_status] ?? "neutral"} />
            </div>
          )}
        </td>
        <td className={tdClass}>
          <EndpointCell row={row} />
        </td>
        <td className={`${tdClass} text-xs`}>
          {delivery?.status ? (
            <div className="space-y-1">
              <StatusBadge label={titleCase(delivery.status)} tone={DELIVERY_TONES[delivery.status] ?? "neutral"} />
              <p className="text-[11px] text-outline">
                {delivery.response_code ? `HTTP ${delivery.response_code} · ` : ""}
                {delivery.at ? formatDateTime(delivery.at) : ""}
              </p>
            </div>
          ) : (
            <span className="text-outline">No deliveries</span>
          )}
        </td>
        <td className={tdClass}>
          <StatusBadge label={REVIEW_STATE_LABELS[row.review_state]} tone={REVIEW_STATE_TONES[row.review_state]} />
          {row.reviewed_at && (
            <p className="text-[11px] text-outline mt-1">
              {row.reviewed_by_name ?? "A Super Admin"} · {formatDateTime(row.reviewed_at)}
            </p>
          )}
          {row.review_note && <p className="text-[11px] text-outline mt-0.5">Has a private note</p>}
        </td>
        <td className={`${tdClass} text-right`}>
          <button
            type="button"
            aria-expanded={open}
            onClick={() => setOpen((v) => !v)}
            className="text-xs font-semibold text-primary-container hover:underline"
          >
            {open ? "Hide" : "Review"}
          </button>
        </td>
      </tr>
      {open && (
        <tr className="bg-surface-container-low">
          <td className={tdClass} colSpan={6}>
            <ReviewForm row={row} onDone={() => setOpen(false)} />
          </td>
        </tr>
      )}
    </Fragment>
  );
}

export function WebhookEndpointsTable({
  rows,
  search,
  reviewState,
  configured,
  page,
  totalPages,
  total,
  failure,
}: {
  rows: AdminWebhookEndpointRow[];
  search: string;
  reviewState: WebhookReviewState | "";
  configured: "configured" | "unconfigured" | "";
  page: number;
  totalPages: number;
  total: number;
  failure: string | null;
}) {
  const router = useRouter();
  const params = useSearchParams();
  const [term, setTerm] = useState(search);
  const [stateFilter, setStateFilter] = useState(reviewState);
  const [configuredFilter, setConfiguredFilter] = useState(configured);
  // A filter change re-renders the page on the server, which takes a
  // moment. Without this the screen did nothing visible in between, and
  // read as a button that was not responding.
  const [pending, startTransition] = useTransition();

  function go(next: { q?: string; review_state?: string; configured?: string; page?: number }) {
    const query = new URLSearchParams(params.toString());
    let filtersChanged = false;
    for (const key of ["q", "review_state", "configured"] as const) {
      const value = next[key];
      if (value === undefined) continue;
      filtersChanged = true;
      if (value) query.set(key, value);
      else query.delete(key);
    }
    // A new filter starts at page one, or it can land on an empty page
    // that reads as "no results".
    if (filtersChanged) query.delete("page");
    if (next.page !== undefined) query.set("page", String(next.page));
    const qs = query.toString();
    startTransition(() => {
      router.push(`/super-admin/webhook-endpoints${qs ? `?${qs}` : ""}`);
    });
  }

  const filtered = Boolean(search || reviewState || configured);
  const selectClass =
    "px-3 py-2 bg-surface-container-low border border-surface-container-highest rounded-lg text-sm text-on-surface";

  return (
    <div className="space-y-4">
      <form
        role="search"
        onSubmit={(event) => {
          event.preventDefault();
          go({ q: term.trim(), review_state: stateFilter, configured: configuredFilter });
        }}
        className="flex flex-col sm:flex-row sm:flex-wrap gap-2"
      >
        <input
          type="search"
          value={term}
          maxLength={100}
          onChange={(event) => setTerm(event.target.value)}
          placeholder="Search by business name or Merchant ID"
          aria-label="Search businesses"
          // Same light panel as the two selects beside it. This form sits
          // straight on the admin gradient, where `bg-transparent` left the
          // typed text (panel ink) at 1.2:1 - unreadable. On the panel:
          // text 11.1:1, placeholder (on-surface-variant) 5.0:1. `outline`
          // would only reach 3.2:1 there, so the placeholder changes too.
          className="flex-1 min-w-0 sm:min-w-[16rem] rounded-lg border border-surface-container-highest bg-surface-container-low px-3 py-2 text-sm text-on-surface placeholder:text-on-surface-variant focus:outline-none focus:border-primary-container focus-visible:ring-2 focus-visible:ring-primary-container/40"
        />
        <select
          aria-label="Review state"
          value={stateFilter}
          onChange={(event) => {
            // Applies straight away - picking a filter and seeing nothing
            // happen until Apply was the other half of "not responding".
            const value = event.target.value as WebhookReviewState | "";
            setStateFilter(value);
            go({ q: term.trim(), review_state: value, configured: configuredFilter });
          }}
          className={selectClass}
        >
          <option value="">All review states</option>
          {(Object.keys(REVIEW_STATE_LABELS) as WebhookReviewState[]).map((value) => (
            <option key={value} value={value}>
              {REVIEW_STATE_LABELS[value]}
            </option>
          ))}
        </select>
        <select
          aria-label="Webhook configured"
          value={configuredFilter}
          onChange={(event) => {
            const value = event.target.value as "configured" | "unconfigured" | "";
            setConfiguredFilter(value);
            go({ q: term.trim(), review_state: stateFilter, configured: value });
          }}
          className={selectClass}
        >
          <option value="">Configured and not</option>
          <option value="configured">Webhook configured</option>
          <option value="unconfigured">No webhook</option>
        </select>
        <button
          type="submit"
          disabled={pending}
          className="rounded-lg bg-primary-container px-4 py-2 text-sm font-semibold text-on-primary hover:opacity-90 disabled:cursor-wait"
        >
          {pending ? "Applying…" : "Apply"}
        </button>
        {filtered && (
          <button
            type="button"
            disabled={pending}
            onClick={() => {
              setTerm("");
              setStateFilter("");
              setConfiguredFilter("");
              go({ q: "", review_state: "", configured: "" });
            }}
            className="rounded-lg border border-white/40 px-4 py-2 text-sm font-semibold on-gradient hover:bg-white/10 disabled:cursor-wait"
          >
            Clear
          </button>
        )}
      </form>

      <div aria-busy={pending} className={pending ? "opacity-60 transition-opacity" : "transition-opacity"}>
      {failure ? (
        <div role="alert" className="rounded-xl border border-red-200 bg-red-50 p-6 text-center">
          <p className="text-sm font-semibold text-red-700">Webhook endpoints could not be loaded.</p>
          <p className="text-xs text-red-700 mt-1">{failure}</p>
        </div>
      ) : rows.length === 0 ? (
        <div className="rounded-xl border border-outline-variant bg-surface p-8 text-center">
          <p className="text-sm text-on-surface-variant">
            {filtered ? "No business matches these filters." : "No businesses yet."}
          </p>
        </div>
      ) : (
        <div className="rounded-xl border border-outline-variant bg-surface overflow-x-auto">
          <table className="w-full text-left min-w-[980px]">
            <thead>
              <tr className="text-on-surface-variant text-xs font-semibold">
                <th className={thClass}>Business</th>
                <th className={thClass}>Account</th>
                <th className={thClass}>Endpoint</th>
                <th className={thClass}>Last delivery</th>
                <th className={thClass}>Review</th>
                <th className={`${thClass} text-right`}>
                  <span className="sr-only">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody className="text-sm">
              {rows.map((row) => (
                <EndpointRow key={row.merchant_id} row={row} />
              ))}
            </tbody>
          </table>
        </div>
      )}
      </div>

      {!failure && totalPages > 0 && (
        <div className="flex items-center justify-between">
          {/* On the gradient, not a panel - panel ink here was invisible. */}
          <p className="text-xs on-gradient-muted">
            {total.toLocaleString()} {total === 1 ? "business" : "businesses"} · Page {page} of {Math.max(totalPages, 1)}
          </p>
          {totalPages > 1 && (
            <div className="flex gap-2">
              <button
                type="button"
                disabled={page <= 1 || pending}
                onClick={() => go({ page: page - 1 })}
                className="rounded-lg border border-white/40 px-3 py-1.5 text-xs font-semibold on-gradient hover:bg-white/10 disabled:opacity-40 disabled:hover:bg-transparent"
              >
                Previous
              </button>
              <button
                type="button"
                disabled={page >= totalPages || pending}
                onClick={() => go({ page: page + 1 })}
                className="rounded-lg border border-white/40 px-3 py-1.5 text-xs font-semibold on-gradient hover:bg-white/10 disabled:opacity-40 disabled:hover:bg-transparent"
              >
                Next
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
