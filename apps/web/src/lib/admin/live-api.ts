import "server-only";

import type { AiBriefing, AiChatMessage, AiChatReply } from "@/lib/ai/types";
import type { AiLanguageChoice } from "@/lib/ai/i18n";
import { darEsSalaamDayBounds, dayInDarEsSalaam, recentDays } from "@/lib/dates";
import { getAccessToken } from "@/lib/supabase/session";

import type {
  EffectiveSettingsReport,
  AdminApiKeyPlatformRow,
  AdminApiKeyRow,
  AdminCustomerPlatformRow,
  AdminCustomerSummary,
  AdminReferralRow,
  AdminReferralSummary,
  AdminCollectionRow,
  AdminDisputeRow,
  AdminDocumentRequestRow,
  AdminFraudAlertRow,
  AdminInquiryRow,
  AdminInvoiceRow,
  AdminIpAllowlistRow,
  AdminNotificationRow,
  AdminTeamMember,
  AdminNotificationSettingsRow,
  AdminNotificationSettingsListRow,
  AdminPayoutAccessRow,
  AdminPayoutRow,
  AdminProviderHealth,
  AdminPayoutTariff,
  AdminOverview,
  AdminPayByLinkListRow,
  AdminPayByLinkRow,
  AdminPaymentLinkRow,
  AdminRefundRow,
  AdminTransactionRow,
  AdminWebhookEventRow,
  AdminWebhookEndpointRow,
  WebhookReviewState,
  AdminWithdrawalRow,
  DisbursementFloatBalance,
  WithdrawalAutomationPolicy,
  MerchantOption,
  AuditLogRow,
  CollectionPricingRuleRow,
  Merchant,
  MerchantAccountStatus,
  MerchantUserRow,
  PricingRuleRow,
  AdminSmsCampaignRow,
  AdminSmsDryRun,
  AdminSmsMessageRow,
  AdminSmsOverview,
  AdminSmsPreview,
  AdminSmsSettings,
  AdminPlatformHealth,
} from "./types";

/**
 * Live data-access boundary for the 11 in-scope Super Admin dashboard
 * resources (Command Center, Merchants, Merchant Users, Payment Links,
 * Invoices, Collections, Withdrawals, Transactions, Webhooks, Audit Logs,
 * Inquiries) — calls the real apps/api /v1/admin/* endpoints. Server-only, same shape as
 * lib/onboarding/api.ts: every caller is a Server Component or Server
 * Action under app/super-admin/*, so this can safely use the cookie-based
 * getAccessToken() with no Turbopack client/server bundling conflict.
 *
 * The remaining ~15 out-of-scope resources (customers, pricing, api-keys,
 * reconciliation, settlement, compliance-kyc, provider-status,
 * support-tickets, admin-team) stay in lib/admin/api.ts, still mock — that
 * file is still imported by 5 "use client" pages, so it deliberately has no
 * "server-only" marker and must not gain one.
 */

const API_BASE = process.env.NEXT_PUBLIC_API_URL;

// The API caps page_size at 100 (app/core/pagination.py). Asking for one
// page of 100 and rendering whatever came back is what every list here
// used to do, and it is silent: there is no pagination control and no
// "showing 100 of N", so the page simply stops. At 104 merchants that
// hid four businesses — one of them the operator's own account, which is
// how it was noticed. It also defeats the filters, which run in the
// browser over the rows already fetched, so searching for something past
// row 100 finds nothing however it is spelled.
const PAGE_SIZE = 100;

// A list that needs more than this is one that should be filtered and
// paged on the server instead of loaded whole — the audit log and the
// webhook queue are already tens of thousands of rows and deliberately
// still take one page. The ceiling is here so that a list which grows
// into that category degrades to "the first 2,000" rather than hanging
// the page on hundreds of sequential requests.
const MAX_PAGES = 20;

// Collections, transactions, the webhook queue and the audit log are in
// the tens of thousands of rows and are NOT loaded whole. They show the
// most recent page, which is a known limitation rather than an oversight
// — giving them real server-side paging and filtering is its own piece
// of work, and loading them completely would be the wrong fix.
const FIRST_PAGE_ONLY = "page=1&page_size=100";

interface PageMeta {
  page: number;
  page_size: number;
  total: number;
  total_pages: number;
}

interface ApiEnvelope<T> {
  success: boolean;
  data?: T;
  error?: { code: string; message: string };
  meta?: PageMeta | null;
}

export class AdminApiError extends Error {
  code?: string;
  constructor(message: string, code?: string) {
    super(message);
    this.code = code;
  }
}

async function authHeader(): Promise<Record<string, string>> {
  const token = await getAccessToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

/** Reads never throw — network failure, no session, or a non-2xx all
 * degrade to null/[]/error-state-in-the-UI, matching lib/onboarding/api.ts
 * and lib/portal/api.ts's established convention. */
async function apiGet<T>(path: string): Promise<T | null> {
  try {
    const res = await fetch(`${API_BASE}${path}`, { headers: await authHeader(), cache: "no-store" });
    if (!res.ok) return null;
    const body: ApiEnvelope<T> = await res.json();
    return body.success ? (body.data ?? null) : null;
  } catch {
    return null;
  }
}

async function apiList<T>(path: string): Promise<T[]> {
  return (await apiGet<T[]>(path)) ?? [];
}

/** How many rows a filtered list has, without fetching any of them.
 *
 * Asks for a single row and reads `meta.total`, which the API computes
 * over the whole filtered set rather than the page. That distinction is
 * the entire point: the list reads here are capped at
 * `page=1&page_size=100`, so counting what comes back would silently
 * report 100 for every busy day. The platform takes several thousand
 * collections a day, so a chart built that way would be a flat line of
 * identical bars that happened to look plausible.
 *
 * Returns null when the request failed, which the caller must render as
 * "unavailable" rather than as zero — a real zero is a quiet day and
 * means something quite different.
 */
async function apiCount(path: string): Promise<number | null> {
  try {
    const res = await fetch(`${API_BASE}${path}`, { headers: await authHeader(), cache: "no-store" });
    if (!res.ok) return null;
    const body: ApiEnvelope<unknown[]> = await res.json();
    if (!body.success) return null;
    const total = body.meta?.total;
    return typeof total === "number" ? total : null;
  } catch {
    return null;
  }
}

/** A list read that says whether it failed, rather than looking empty.
 *
 * `apiList` cannot tell "there is nothing here" apart from "the request
 * did not work", and every page that uses it renders both as the same
 * reassuring empty state. That has now hidden two separate production
 * faults: a withdrawal 409 in September, and the Super Admin Collections
 * page twice this week — both times the screen said no records existed
 * while tens of thousands did, and both times it cost hours to find out
 * why, because the one place that knew had thrown the answer away.
 *
 * Nothing throws, so callers keep degrading gracefully; they just get
 * told, and can say "could not be loaded" instead of "none yet".
 */
async function apiListResult<T>(path: string): Promise<{ rows: T[]; failure: string | null }> {
  try {
    const res = await fetch(`${API_BASE}${path}`, { headers: await authHeader(), cache: "no-store" });
    if (!res.ok) {
      // The body usually carries the real reason — a timeout, an auth
      // refusal, a validation complaint. Read it if it is there; a
      // gateway error (502/504) often has no JSON at all.
      let detail = "";
      try {
        const body = (await res.json()) as ApiEnvelope<T[]>;
        detail = body.error?.message || body.error?.code || "";
      } catch {
        /* not JSON */
      }
      const failure = `HTTP ${res.status}${detail ? ` — ${detail}` : res.statusText ? ` ${res.statusText}` : ""}`;
      console.error(`[admin-api] ${path} failed: ${failure}`);
      return { rows: [], failure };
    }
    const body: ApiEnvelope<T[]> = await res.json();
    if (!body.success) {
      const failure = body.error?.message || body.error?.code || "the API reported failure";
      console.error(`[admin-api] ${path} failed: ${failure}`);
      return { rows: [], failure };
    }
    return { rows: body.data ?? [], failure: null };
  } catch (err) {
    // A thrown fetch is the shape a timeout takes: the request never
    // came back at all, so there is no status to report. Saying which
    // is which is the whole point of this function.
    const failure = err instanceof Error ? err.message : String(err);
    console.error(`[admin-api] ${path} threw: ${failure}`);
    return { rows: [], failure };
  }
}

/** One page, with the paging meta the plain reads throw away. Degrades
 * the same way they do: a failure is an empty page, not an exception. */
async function apiPage<T>(path: string): Promise<{ rows: T[]; totalPages: number }> {
  try {
    const res = await fetch(`${API_BASE}${path}`, { headers: await authHeader(), cache: "no-store" });
    if (!res.ok) return { rows: [], totalPages: 0 };
    const body: ApiEnvelope<T[]> = await res.json();
    if (!body.success) return { rows: [], totalPages: 0 };
    return { rows: body.data ?? [], totalPages: body.meta?.total_pages ?? 1 };
  } catch {
    return { rows: [], totalPages: 0 };
  }
}

/** Every page of a list, not just the first.
 *
 * For the lists that are meant to be complete on screen — businesses,
 * team members, API keys, payouts and the like, all in the hundreds —
 * because a Super Admin looking for one of them has no other way to
 * reach it, and because the search and status filters on those tables
 * run in the browser over whatever this returned.
 *
 * A list that fits in one page costs exactly one request. Beyond that,
 * the first page is fetched alone - it is the one that says how many
 * there are - and the rest are fetched IN PARALLEL, in bounded waves,
 * rather than one after another.
 *
 * That matters because these run server-side on Vercel against the API
 * on Railway, so every page is a full network round trip and they were
 * strictly sequential. The withdrawals list is 427 rows, which is five
 * pages: five round trips stacked end to end before the page could
 * paint, where it now costs two.
 *
 * The waves are what keeps the early stop working. A list can SHRINK
 * between requests, leaving `total_pages` stale and the tail of the
 * range empty; firing every page at once would ask for all of them
 * regardless. Fetching a wave at a time means an empty page still ends
 * the read, and the most that can be wasted is one wave.
 *
 * Order is preserved: pages are concatenated by number, never by which
 * request happened to return first.
 */
const PAGE_CONCURRENCY = 4;

async function apiListAll<T>(path: string, params?: URLSearchParams): Promise<T[]> {
  const pageUrl = (page: number) => {
    const query = new URLSearchParams(params);
    query.set("page_size", String(PAGE_SIZE));
    query.set("page", String(page));
    return `${path}?${query.toString()}`;
  };

  const first = await apiPage<T>(pageUrl(1));
  if (first.rows.length === 0 || first.totalPages <= 1) return first.rows;

  const lastPage = Math.min(first.totalPages, MAX_PAGES);
  const rows = first.rows.slice();

  for (let page = 2; page <= lastPage; page += PAGE_CONCURRENCY) {
    const wave = await Promise.all(
      Array.from({ length: Math.min(PAGE_CONCURRENCY, lastPage - page + 1) }, (_, index) =>
        apiPage<T>(pageUrl(page + index)),
      ),
    );

    // Appended in page order, which is NOT the order they resolved in.
    // A table sorted newest-first would otherwise shuffle between loads.
    for (const result of wave) rows.push(...result.rows);

    // An empty page means the list shrank under us and the stale
    // total_pages is promising rows that are no longer there.
    if (wave.some((result) => result.rows.length === 0)) break;
  }

  return rows;
}

async function apiWrite<T>(
  path: string,
  method: "POST" | "PATCH" | "PUT" | "DELETE",
  input?: unknown,
): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, {
      method,
      headers: { "Content-Type": "application/json", ...(await authHeader()) },
      body: input !== undefined ? JSON.stringify(input) : undefined,
    });
  } catch {
    throw new AdminApiError("Couldn't reach InfinityPay. Check your connection and try again.");
  }

  const body: ApiEnvelope<T> = await res.json();
  if (!res.ok || !body.success || body.data === undefined) {
    const error = new AdminApiError(body.error?.message ?? "Request failed", body.error?.code);
    throw error;
  }
  return body.data;
}

// --- Command Center ----------------------------------------------------

export async function getAdminOverview(): Promise<AdminOverview | null> {
  return apiGet<AdminOverview>("/v1/admin/overview");
}

/** Collection statuses as the platform actually stores them.
 *
 * The full declared vocabulary from `AdminCollectionRow["status"]`, not
 * a subset chosen for the chart. Production currently only ever returns
 * the first four, but asking for all six means a reversal starts
 * appearing on the dashboard the day the first one happens, rather than
 * being silently absent because this list was written from a snapshot.
 * The doughnut drops any status whose count is zero, so the two that do
 * not occur yet cost nothing. */
export const ADMIN_COLLECTION_STATUSES = [
  "successful",
  "failed",
  "pending",
  "processing",
  "reversed",
  "pending_review",
] as const;

export type AdminCollectionStatus = (typeof ADMIN_COLLECTION_STATUSES)[number];

/** One day of the collections chart. `count` is null when the request
 * for that day failed, which must render as a gap rather than as a zero
 * bar — a zero bar is a claim that nothing came in. */
export interface AdminDailyCollectionPoint {
  date: string;
  count: number | null;
}

/**
 * Collections per day for the last `days` Dar es Salaam days.
 *
 * **Counts, not amounts.** There is no admin endpoint that sums
 * collection value per day, and the list endpoints are capped at 100
 * rows per page, so a per-day total could only be produced by adding up
 * a truncated page and presenting the result as money. The platform
 * takes several thousand collections a day, so that number would be
 * wrong on every busy day and wrong in the flattering direction.
 *
 * A count is a real figure this API can answer exactly, via `meta.total`
 * over the whole filtered set. The chart says it is a count, and the
 * summary records the missing per-day value aggregate as a gap.
 *
 * One request per day, fired together — each asks for a single row.
 */
export async function getAdminDailyCollectionCounts(days = 14): Promise<AdminDailyCollectionPoint[]> {
  const wanted = recentDays(days);
  return Promise.all(
    wanted.map(async (date) => {
      const { from, to } = darEsSalaamDayBounds(date);
      const params = new URLSearchParams({
        page: "1",
        page_size: "1",
        status: "successful",
        date_from: from,
        date_to: to,
      });
      return { date, count: await apiCount(`/v1/admin/collections?${params.toString()}`) };
    }),
  );
}

/**
 * How many collections are in each status right now, platform-wide.
 *
 * Each entry is a real `meta.total` for that status, so the doughnut's
 * segments and its centre total are the same numbers the Collections
 * page would show under the same filter. A null means that one request
 * failed and is rendered as unavailable rather than as zero.
 */
export async function getAdminCollectionStatusCounts(): Promise<
  { status: AdminCollectionStatus; count: number | null }[]
> {
  return Promise.all(
    ADMIN_COLLECTION_STATUSES.map(async (status) => {
      const params = new URLSearchParams({ page: "1", page_size: "1", status });
      return { status, count: await apiCount(`/v1/admin/collections?${params.toString()}`) };
    }),
  );
}

/** Successful collections today, as a count.
 *
 * `AdminOverview` carries today's collection *value* but no count of
 * successful transactions, so this asks the collections list for the
 * total under the same filter the Collections page would apply. Null
 * means the request failed and must render as unavailable, not zero. */
export async function getAdminSuccessfulCollectionsToday(): Promise<number | null> {
  const { from, to } = darEsSalaamDayBounds(dayInDarEsSalaam());
  const params = new URLSearchParams({
    page: "1",
    page_size: "1",
    status: "successful",
    date_from: from,
    date_to: to,
  });
  return apiCount(`/v1/admin/collections?${params.toString()}`);
}

/** Businesses whose account is active, counted from the real list.
 *
 * `AdminOverview.total_merchants` counts every business including
 * suspended and rejected ones, so it cannot answer "active merchants".
 * The list is already fetched in full elsewhere on this portal and runs
 * to a few hundred rows. */
export async function getAdminActiveMerchantCount(): Promise<number | null> {
  const merchants = await listAdminMerchants();
  if (merchants.length === 0) return null;
  return merchants.filter((merchant) => merchant.account_status === "active").length;
}

// --- Merchants -----------------------------------------------------------

/** Just enough to fill a "filter by business" dropdown.
 *
 * listAdminMerchants() below is for the Businesses page, which shows an
 * owner's name — and paying for that costs one Supabase Auth call per
 * merchant owner on the backend. Four pages were calling it only to list
 * names in a select, so each one waited on owner lookups it never
 * rendered, and the wait grew with the merchant count. */
export async function listAdminMerchantOptions(): Promise<MerchantOption[]> {
  return apiList<MerchantOption>(`/v1/admin/merchants/directory`);
}

export async function listAdminMerchants(): Promise<Merchant[]> {
  return apiListAll<Merchant>("/v1/admin/merchants");
}

export async function getAdminMerchant(merchantId: string): Promise<Merchant | null> {
  return apiGet<Merchant>(`/v1/admin/merchants/${merchantId}`);
}

export async function listAdminMerchantApiKeys(merchantId: string): Promise<AdminApiKeyRow[]> {
  return apiList<AdminApiKeyRow>(`/v1/admin/merchants/${merchantId}/api-keys`);
}

/** Null when the merchant hasn't created their permanent Pay by Link
 * page yet — see docs/PAY_BY_LINK.md. */
export async function getAdminMerchantPayByLink(merchantId: string): Promise<AdminPayByLinkRow | null> {
  return apiGet<AdminPayByLinkRow>(`/v1/admin/merchants/${merchantId}/pay-by-link`);
}

/** Super Admin's Notification Details for one merchant — settings plus
 * delivery summary. Null only on a network/auth failure (the backend
 * itself lazily creates a default settings row on first read, so a
 * merchant who's never configured anything still returns a real row). */
export async function getAdminMerchantNotificationSettings(
  merchantId: string,
): Promise<AdminNotificationSettingsRow | null> {
  return apiGet<AdminNotificationSettingsRow>(`/v1/admin/merchants/${merchantId}/notification-settings`);
}

export interface NotificationSettingsInput {
  /** Omitted means "leave unchanged" on the backend, never "off". */
  collection_sms_enabled?: boolean;
  announcement_sms_enabled?: boolean;
  sms_notification_phone?: string;
  primary_notification_email: string | null;
  secondary_notification_email: string | null;
  collection_notifications_enabled: boolean;
  /** 'per_payment' or 'daily_summary'. Omitted means leave unchanged,
   * so a caller that predates this never moves a merchant onto a daily
   * email they did not ask for. */
  collection_notification_frequency?: string;
}

export async function updateAdminMerchantNotificationSettings(
  merchantId: string,
  input: NotificationSettingsInput,
): Promise<AdminNotificationSettingsRow> {
  return apiWrite<AdminNotificationSettingsRow>(
    `/v1/admin/merchants/${merchantId}/notification-settings`,
    "PATCH",
    input,
  );
}

// --- Super Admin SMS ---------------------------------------------------
// Every one of these is Super Admin only on the backend, including the
// reads: an SMS list carries merchant phone numbers and message bodies.

export async function getAdminSmsOverview(): Promise<AdminSmsOverview | null> {
  return apiGet<AdminSmsOverview>("/v1/admin/sms/overview");
}

export async function getAdminSmsSettings(): Promise<AdminSmsSettings | null> {
  return apiGet<AdminSmsSettings>("/v1/admin/sms/settings");
}

export async function listAdminSmsMessages(filters?: {
  status?: string;
  purpose?: string;
  campaignId?: string;
}): Promise<AdminSmsMessageRow[]> {
  const params = new URLSearchParams();
  if (filters?.status) params.set("status_filter", filters.status);
  if (filters?.purpose) params.set("purpose", filters.purpose);
  if (filters?.campaignId) params.set("campaign_id", filters.campaignId);
  const query = params.toString();
  return apiList<AdminSmsMessageRow>(`/v1/admin/sms/messages${query ? `?${query}` : ""}`);
}

export async function listAdminSmsCampaigns(): Promise<AdminSmsCampaignRow[]> {
  return apiList<AdminSmsCampaignRow>("/v1/admin/sms/campaigns");
}

export async function previewAdminSms(input: {
  body: string;
  merchant_ids?: string[] | null;
}): Promise<AdminSmsPreview> {
  return apiWrite<AdminSmsPreview>("/v1/admin/sms/preview", "POST", input);
}

/** Asks the provider to price the message. Sends nothing, charges
 * nothing and consumes no idempotency key. */
export async function dryRunAdminSms(input: {
  body: string;
  merchant_ids?: string[] | null;
}): Promise<AdminSmsDryRun> {
  return apiWrite<AdminSmsDryRun>("/v1/admin/sms/dry-run", "POST", input);
}

export async function createAdminSmsCampaign(input: {
  title: string;
  body: string;
  merchant_ids?: string[] | null;
}): Promise<AdminSmsCampaignRow> {
  return apiWrite<AdminSmsCampaignRow>("/v1/admin/sms/campaigns", "POST", input);
}

export async function updateAdminSmsCampaign(
  campaignId: string,
  input: { title: string; body: string; merchant_ids?: string[] | null },
): Promise<AdminSmsCampaignRow> {
  return apiWrite<AdminSmsCampaignRow>(`/v1/admin/sms/campaigns/${campaignId}`, "PATCH", input);
}

export async function duplicateAdminSmsCampaign(campaignId: string): Promise<AdminSmsCampaignRow> {
  return apiWrite<AdminSmsCampaignRow>(`/v1/admin/sms/campaigns/${campaignId}/duplicate`, "POST");
}

export async function deleteAdminSmsCampaign(campaignId: string): Promise<void> {
  await apiWrite(`/v1/admin/sms/campaigns/${campaignId}`, "DELETE");
}

/** The only call here that can cause an SMS to be sent. */
export async function sendAdminSmsCampaign(campaignId: string): Promise<AdminSmsCampaignRow> {
  return apiWrite<AdminSmsCampaignRow>(`/v1/admin/sms/campaigns/${campaignId}/send`, "POST");
}

export async function retryAdminSmsMessage(messageId: string): Promise<void> {
  await apiWrite(`/v1/admin/sms/messages/${messageId}/retry`, "POST");
}

export async function correctMerchantContactEmail(merchantId: string, email: string): Promise<void> {
  await apiWrite(`/v1/admin/merchants/${merchantId}/correct-contact-email`, "POST", { email });
}

/** Another verification link to the address already on file. Changes
 * nothing - the merchant still proves they can receive mail there. */
export async function resendMerchantVerification(merchantId: string): Promise<void> {
  await apiWrite(`/v1/admin/merchants/${merchantId}/resend-verification`, "POST");
}

export interface MerchantEmailVerificationState {
  email: string | null;
  email_confirmed_at: string | null;
  last_sign_in_at: string | null;
  can_sign_in: boolean;
  /** Whether the address was ALREADY verified, so this call changed
   * nothing. `can_sign_in` cannot answer that - it is true either way. */
  already_confirmed: boolean | null;
}

/** Mark the login email verified without the merchant clicking a link.
 * An override of a security control, for an account stranded despite a
 * correct address. A WRONG address wants correctMerchantContactEmail
 * instead, which leaves the new one unverified.
 *
 * Returns the state so the caller can tell a real override from a
 * no-op. Confirming an already-verified account is not an error, but
 * reporting it as a fix sends the operator after the wrong problem. */
export async function confirmMerchantEmail(
  merchantId: string,
): Promise<MerchantEmailVerificationState> {
  return apiWrite<MerchantEmailVerificationState>(
    `/v1/admin/merchants/${merchantId}/confirm-email`,
    "POST",
  );
}

export async function suspendMerchantApiAccess(merchantId: string): Promise<void> {
  await apiWrite(`/v1/admin/merchants/${merchantId}/api-access/suspend`, "POST");
}

export async function reinstateMerchantApiAccess(merchantId: string): Promise<void> {
  await apiWrite(`/v1/admin/merchants/${merchantId}/api-access/reinstate`, "POST");
}

export async function listAdminIpAllowlist(filters?: { merchantId?: string }): Promise<AdminIpAllowlistRow[]> {
  const params = new URLSearchParams();
  if (filters?.merchantId) params.set("merchant_id", filters.merchantId);
  return apiListAll<AdminIpAllowlistRow>("/v1/admin/ip-allowlist", params);
}

export async function approveIpAllowlistEntry(entryId: string): Promise<void> {
  await apiWrite(`/v1/admin/ip-allowlist/${entryId}/approve`, "POST");
}

export async function rejectIpAllowlistEntry(entryId: string): Promise<void> {
  await apiWrite(`/v1/admin/ip-allowlist/${entryId}/reject`, "POST");
}

export async function listAdminApiKeys(filters?: {
  merchantId?: string;
  status?: string;
  environment?: string;
}): Promise<AdminApiKeyPlatformRow[]> {
  const params = new URLSearchParams();
  if (filters?.merchantId) params.set("merchant_id", filters.merchantId);
  if (filters?.status) params.set("status", filters.status);
  if (filters?.environment) params.set("environment", filters.environment);
  return apiListAll<AdminApiKeyPlatformRow>("/v1/admin/api-keys", params);
}

export async function revokeAdminApiKey(apiKeyId: string): Promise<AdminApiKeyPlatformRow> {
  return apiWrite<AdminApiKeyPlatformRow>(`/v1/admin/api-keys/${apiKeyId}/revoke`, "PATCH");
}

export async function listAdminCustomers(filters?: { merchantId?: string }): Promise<AdminCustomerPlatformRow[]> {
  const params = new URLSearchParams();
  if (filters?.merchantId) params.set("merchant_id", filters.merchantId);
  return apiListAll<AdminCustomerPlatformRow>("/v1/admin/customers", params);
}

export async function getAdminCustomerSummary(
  filters?: { merchantId?: string },
): Promise<AdminCustomerSummary | null> {
  const params = new URLSearchParams();
  if (filters?.merchantId) params.set("merchant_id", filters.merchantId);
  const query = params.toString();
  return apiGet<AdminCustomerSummary>(`/v1/admin/customers/summary${query ? `?${query}` : ""}`);
}

export async function listAdminReferrals(filters?: { status?: string }): Promise<AdminReferralRow[]> {
  const params = new URLSearchParams();
  if (filters?.status) params.set("status", filters.status);
  return apiListAll<AdminReferralRow>("/v1/admin/referrals", params);
}

/** Counted server-side across every referral, so the cards cannot report
 * a page size as a total. */
export async function getAdminReferralSummary(): Promise<AdminReferralSummary | null> {
  return apiGet<AdminReferralSummary>("/v1/admin/referrals/summary");
}

export async function approveReferralCommission(commissionId: string): Promise<void> {
  await apiWrite(`/v1/admin/referrals/commissions/${commissionId}/approve`, "POST", {});
}

export async function rejectReferralCommission(commissionId: string, reason: string): Promise<void> {
  await apiWrite(`/v1/admin/referrals/commissions/${commissionId}/reject`, "POST", { reason });
}

/** Records a payout made elsewhere. This does not pay anything. */
export async function markReferralCommissionPaid(commissionId: string, note?: string): Promise<void> {
  await apiWrite(`/v1/admin/referrals/commissions/${commissionId}/paid`, "POST", { note: note ?? null });
}

export async function setReferralFraudHold(referralId: string, reason: string): Promise<void> {
  await apiWrite(`/v1/admin/referrals/${referralId}/fraud-hold`, "POST", { reason });
}

export async function clearReferralFraudHold(referralId: string): Promise<void> {
  await apiWrite(`/v1/admin/referrals/${referralId}/fraud-hold`, "DELETE");
}

export async function updateMerchantStatus(merchantId: string, status: MerchantAccountStatus): Promise<void> {
  await apiWrite(`/v1/merchants/${merchantId}/status`, "PATCH", { status });
}

export async function approveMerchantOnboarding(merchantId: string): Promise<void> {
  await apiWrite(`/v1/admin/onboarding/${merchantId}/approve`, "PATCH");
}

// --- Merchant Users (read-only — no mutation endpoint requested) ---------

export async function listAdminMerchantUsers(): Promise<MerchantUserRow[]> {
  return apiListAll<MerchantUserRow>("/v1/admin/merchant-users");
}

// --- Payment Links / Invoices / Collections --------------------------------

export async function listAdminPaymentLinks(filters?: { merchantId?: string }): Promise<AdminPaymentLinkRow[]> {
  const params = new URLSearchParams();
  if (filters?.merchantId) params.set("merchant_id", filters.merchantId);
  return apiListAll<AdminPaymentLinkRow>("/v1/admin/payment-links", params);
}

/** Platform-wide Pay by Link Monitoring — every merchant's permanent
 * checkout page, separate from listAdminPaymentLinks above (which lists
 * payments, including ones created through a Pay by Link page). */
export async function listAdminPayByLinks(filters?: {
  merchantId?: string;
  isActive?: boolean;
  search?: string;
}): Promise<AdminPayByLinkListRow[]> {
  const params = new URLSearchParams();
  if (filters?.merchantId) params.set("merchant_id", filters.merchantId);
  if (filters?.isActive !== undefined) params.set("is_active", String(filters.isActive));
  if (filters?.search) params.set("search", filters.search);
  return apiListAll<AdminPayByLinkListRow>("/v1/admin/pay-by-link", params);
}

export async function listAdminInvoices(filters?: {
  merchantId?: string;
  search?: string;
  status?: string;
  /** A Tanzanian calendar date, YYYY-MM-DD. Invoices due on or before it. */
  dueBefore?: string;
}): Promise<AdminInvoiceRow[]> {
  const params = new URLSearchParams();
  if (filters?.merchantId) params.set("merchant_id", filters.merchantId);
  if (filters?.search) params.set("search", filters.search);
  if (filters?.status) params.set("status", filters.status);
  if (filters?.dueBefore) params.set("due_before", filters.dueBefore);
  return apiListAll<AdminInvoiceRow>("/v1/admin/invoices", params);
}

export async function listAdminCollections(filters?: {
  merchantId?: string;
  source?: string;
  method?: string;
  status?: string;
  dateFrom?: string;
  dateTo?: string;
  customerPhone?: string;
  merchantReference?: string;
  apiKeyId?: string;
  paymentLinkId?: string;
  invoiceId?: string;
}): Promise<AdminCollectionRow[]> {
  const params = new URLSearchParams(FIRST_PAGE_ONLY);
  if (filters?.merchantId) params.set("merchant_id", filters.merchantId);
  if (filters?.source) params.set("source", filters.source);
  if (filters?.method) params.set("method", filters.method);
  if (filters?.status) params.set("status", filters.status);
  if (filters?.dateFrom) params.set("date_from", filters.dateFrom);
  if (filters?.dateTo) params.set("date_to", filters.dateTo);
  if (filters?.customerPhone) params.set("customer_phone", filters.customerPhone);
  if (filters?.merchantReference) params.set("merchant_reference", filters.merchantReference);
  if (filters?.apiKeyId) params.set("api_key_id", filters.apiKeyId);
  if (filters?.paymentLinkId) params.set("payment_link_id", filters.paymentLinkId);
  if (filters?.invoiceId) params.set("invoice_id", filters.invoiceId);
  return apiList<AdminCollectionRow>(`/v1/admin/collections?${params.toString()}`);
}

/** The same read, but able to say it failed — see apiListResult.
 *
 * Kept beside listAdminCollections rather than replacing it, so the
 * merchant detail page is untouched by this change.
 */
export async function listAdminCollectionsResult(filters?: Parameters<typeof listAdminCollections>[0]) {
  const params = new URLSearchParams(FIRST_PAGE_ONLY);
  if (filters?.merchantId) params.set("merchant_id", filters.merchantId);
  if (filters?.source) params.set("source", filters.source);
  if (filters?.method) params.set("method", filters.method);
  if (filters?.status) params.set("status", filters.status);
  if (filters?.dateFrom) params.set("date_from", filters.dateFrom);
  if (filters?.dateTo) params.set("date_to", filters.dateTo);
  if (filters?.customerPhone) params.set("customer_phone", filters.customerPhone);
  if (filters?.merchantReference) params.set("merchant_reference", filters.merchantReference);
  if (filters?.apiKeyId) params.set("api_key_id", filters.apiKeyId);
  if (filters?.paymentLinkId) params.set("payment_link_id", filters.paymentLinkId);
  if (filters?.invoiceId) params.set("invoice_id", filters.invoiceId);
  return apiListResult<AdminCollectionRow>(`/v1/admin/collections?${params.toString()}`);
}

// Manual Selcom Checkout order-status refresh is a client-side
// interactive action (loading state, inline result) — see
// lib/admin/refresh-collection-status-client.ts, which this
// "server-only" file cannot host.

// --- Withdrawals -----------------------------------------------------------

export async function listAdminWithdrawals(filters?: {
  status?: string;
  requiresApproval?: boolean;
  merchantId?: string;
}): Promise<AdminWithdrawalRow[]> {
  const params = new URLSearchParams();
  if (filters?.status) params.set("status", filters.status);
  if (filters?.requiresApproval !== undefined) params.set("requires_approval", String(filters.requiresApproval));
  if (filters?.merchantId) params.set("merchant_id", filters.merchantId);
  return apiListAll<AdminWithdrawalRow>("/v1/admin/withdrawals", params);
}

export async function approveWithdrawal(disbursementId: string): Promise<void> {
  await apiWrite(`/v1/admin/withdrawals/${disbursementId}/approve`, "POST");
}

/** The withdrawal automation policy, or null if it cannot be read.
 *
 * Reads degrade to null here like every other read in this file, and the
 * card renders an explicit "couldn't load" state rather than an empty
 * form — a blank switch would read as OFF, and "I looked and it said off"
 * is exactly the wrong thing to believe about a control over payouts.
 *
 * Never cached. `apiGet` already sends `cache: "no-store"`, and this is
 * the screen an operator checks to confirm automation is off. */
export async function getWithdrawalAutomationPolicy(): Promise<WithdrawalAutomationPolicy | null> {
  return apiGet<WithdrawalAutomationPolicy>("/v1/admin/withdrawal-automation/policy");
}

export interface WithdrawalAutomationPolicyInput {
  enabled: boolean;
  /** Decimal strings, straight from the form. Never parsed into a number
   * on the way through — the backend validates and stores the text. */
  maxAmountTzs: string;
  merchantRolling24hLimitTzs: string;
  /** The version the operator was looking at. The backend refuses the
   * write if it is no longer current. */
  version: number;
  /** Required by the backend for any change that widens what can happen
   * without a human. */
  confirm: boolean;
}

export async function updateWithdrawalAutomationPolicy(
  input: WithdrawalAutomationPolicyInput,
): Promise<WithdrawalAutomationPolicy> {
  return apiWrite<WithdrawalAutomationPolicy>("/v1/admin/withdrawal-automation/policy", "PUT", {
    enabled: input.enabled,
    max_amount_tzs: input.maxAmountTzs,
    merchant_rolling_24h_limit_tzs: input.merchantRolling24hLimitTzs,
    version: input.version,
    confirm: input.confirm,
  });
}

/** One page of merchants with their collection-email state.
 *
 * Searched and paged in the DATABASE, not here. This list is
 * platform-wide and grows with the merchant count, so filtering a single
 * fetched page in the browser is the mistake the Businesses page already
 * made — it silently stops at the page boundary and the filters then
 * search only what happened to arrive.
 */
export async function listAdminNotificationSettings(options?: {
  search?: string;
  page?: number;
}): Promise<{ rows: AdminNotificationSettingsListRow[]; totalPages: number }> {
  const query = new URLSearchParams();
  query.set("page", String(options?.page ?? 1));
  query.set("page_size", String(PAGE_SIZE));
  if (options?.search) query.set("search", options.search);
  return apiPage<AdminNotificationSettingsListRow>(`/v1/admin/notification-settings?${query.toString()}`);
}

export async function rejectWithdrawal(disbursementId: string, rejectionReason: string): Promise<void> {
  await apiWrite(`/v1/admin/withdrawals/${disbursementId}/reject`, "POST", { rejection_reason: rejectionReason });
}

export async function requestInfoWithdrawal(
  disbursementId: string,
  input: { message: string; requestedDocuments: string[] },
): Promise<void> {
  await apiWrite(`/v1/admin/withdrawals/${disbursementId}/request-info`, "POST", {
    message: input.message,
    requested_documents: input.requestedDocuments,
  });
}

export async function refreshWithdrawalStatus(disbursementId: string): Promise<void> {
  await apiWrite(`/v1/admin/withdrawals/${disbursementId}/refresh-status`, "POST");
}

export async function retryWithdrawalPayout(disbursementId: string): Promise<void> {
  await apiWrite(`/v1/admin/withdrawals/${disbursementId}/retry`, "POST");
}

/** The platform's own Selcom disbursement float. Never throws for a
 * caller: the endpoint reports `available: null` with a reason rather
 * than failing, so a provider outage cannot take the withdrawals page
 * down with it. */
export async function getDisbursementFloatBalance(): Promise<DisbursementFloatBalance> {
  return (
    (await apiGet<DisbursementFloatBalance>(`/v1/admin/withdrawals/float-balance`)) ?? {
      available: null,
      currency: "TZS",
      reason: "provider_unavailable",
    }
  );
}

export async function reconcilePendingWithdrawals(): Promise<{ checked: number; resolved: number; still_pending: number }> {
  return apiWrite(`/v1/admin/withdrawals/reconcile-pending`, "POST");
}

// --- Pricing rules -----------------------------------------------------------

export async function listPricingRulesForMerchant(merchantId: string): Promise<PricingRuleRow[]> {
  return apiList<PricingRuleRow>(`/v1/admin/merchants/${merchantId}/pricing-rules`);
}

export async function listPlatformFallbackPricingRules(): Promise<PricingRuleRow[]> {
  return apiList<PricingRuleRow>(`/v1/admin/pricing-rules`);
}

export interface PricingRuleInput {
  channel?: string | null;
  destination_code?: string | null;
  percentage_fee?: string;
  flat_fee?: string;
  minimum_fee?: string | null;
  maximum_fee?: string | null;
  processor_fee_flat?: string;
  processor_fee_pass_through?: boolean;
  effective_from?: string | null;
  effective_to?: string | null;
  label?: string | null;
}

export async function createMerchantPricingRule(merchantId: string, input: PricingRuleInput): Promise<PricingRuleRow> {
  return apiWrite<PricingRuleRow>(`/v1/admin/merchants/${merchantId}/pricing-rules`, "POST", input);
}

export async function createPlatformFallbackPricingRule(input: PricingRuleInput): Promise<PricingRuleRow> {
  return apiWrite<PricingRuleRow>(`/v1/admin/pricing-rules/platform-fallback`, "POST", input);
}

export async function updatePricingRule(ruleId: string, input: Partial<PricingRuleInput>): Promise<PricingRuleRow> {
  return apiWrite<PricingRuleRow>(`/v1/admin/pricing-rules/${ruleId}`, "PATCH", input);
}

export async function deactivatePricingRule(ruleId: string): Promise<PricingRuleRow> {
  return apiWrite<PricingRuleRow>(`/v1/admin/pricing-rules/${ruleId}/deactivate`, "POST");
}

// --- Collection pricing rules (LIVE) — the collection-side sibling of the
// (now inactive-for-fees) withdrawal pricing rules above. -------------------

export async function listCollectionPricingRulesForMerchant(merchantId: string): Promise<CollectionPricingRuleRow[]> {
  return apiList<CollectionPricingRuleRow>(`/v1/admin/merchants/${merchantId}/collection-pricing-rules`);
}

export async function listPlatformFallbackCollectionPricingRules(): Promise<CollectionPricingRuleRow[]> {
  return apiList<CollectionPricingRuleRow>(`/v1/admin/collection-pricing-rules`);
}

export interface CollectionPricingRuleInput {
  channel?: string | null;
  percentage_fee?: string;
  flat_fee?: string;
  minimum_fee?: string | null;
  maximum_fee?: string | null;
  effective_from?: string | null;
  effective_to?: string | null;
  is_active?: boolean;
  label?: string | null;
  notes?: string | null;
}

export async function createMerchantCollectionPricingRule(
  merchantId: string,
  input: CollectionPricingRuleInput,
): Promise<CollectionPricingRuleRow> {
  return apiWrite<CollectionPricingRuleRow>(`/v1/admin/merchants/${merchantId}/collection-pricing-rules`, "POST", input);
}

export async function createPlatformFallbackCollectionPricingRule(
  input: CollectionPricingRuleInput,
): Promise<CollectionPricingRuleRow> {
  return apiWrite<CollectionPricingRuleRow>(`/v1/admin/collection-pricing-rules/platform-fallback`, "POST", input);
}

export async function updateCollectionPricingRule(
  ruleId: string,
  input: Partial<CollectionPricingRuleInput>,
): Promise<CollectionPricingRuleRow> {
  return apiWrite<CollectionPricingRuleRow>(`/v1/admin/collection-pricing-rules/${ruleId}`, "PATCH", input);
}

export async function deactivateCollectionPricingRule(ruleId: string): Promise<CollectionPricingRuleRow> {
  return apiWrite<CollectionPricingRuleRow>(`/v1/admin/collection-pricing-rules/${ruleId}/deactivate`, "POST");
}

export async function activateCollectionPricingRule(ruleId: string): Promise<CollectionPricingRuleRow> {
  return apiWrite<CollectionPricingRuleRow>(`/v1/admin/collection-pricing-rules/${ruleId}/activate`, "POST");
}

// --- Transactions / Webhooks / Audit Logs (read-only) ----------------------

export async function listAdminTransactions(filters?: {
  merchantId?: string;
  type?: string;
  status?: string;
  providerReference?: string;
  transactionId?: string;
  collectionId?: string;
  customerPhone?: string;
  dateFrom?: string;
  dateTo?: string;
}): Promise<AdminTransactionRow[]> {
  const params = new URLSearchParams(FIRST_PAGE_ONLY);
  if (filters?.merchantId) params.set("merchant_id", filters.merchantId);
  if (filters?.type) params.set("type", filters.type);
  if (filters?.status) params.set("status", filters.status);
  if (filters?.providerReference) params.set("provider_reference", filters.providerReference);
  if (filters?.transactionId) params.set("transaction_id", filters.transactionId);
  if (filters?.collectionId) params.set("collection_id", filters.collectionId);
  if (filters?.customerPhone) params.set("customer_phone", filters.customerPhone);
  if (filters?.dateFrom) params.set("date_from", filters.dateFrom);
  if (filters?.dateTo) params.set("date_to", filters.dateTo);
  return apiList<AdminTransactionRow>(`/v1/admin/transactions?${params.toString()}`);
}

export async function listAdminWebhookEvents(): Promise<AdminWebhookEventRow[]> {
  return apiList<AdminWebhookEventRow>(`/v1/admin/webhooks?${FIRST_PAGE_ONLY}`);
}

export async function listAdminAuditLogs(): Promise<AuditLogRow[]> {
  return apiList<AuditLogRow>(`/v1/admin/audit-logs?${FIRST_PAGE_ONLY}`);
}

export async function listAdminInquiries(): Promise<AdminInquiryRow[]> {
  return apiListAll<AdminInquiryRow>("/v1/admin/inquiries");
}

// --- Risk monitoring -------------------------------------------------------

export async function listAdminRiskAlerts(filters?: { merchantId?: string }): Promise<AdminFraudAlertRow[]> {
  const params = new URLSearchParams();
  if (filters?.merchantId) params.set("merchant_id", filters.merchantId);
  return apiListAll<AdminFraudAlertRow>("/v1/admin/risk-alerts", params);
}

export async function updateRiskAlertStatus(alertId: string, status: string, note?: string): Promise<void> {
  await apiWrite(`/v1/admin/risk-alerts/${alertId}/status`, "PATCH", { status, note });
}

export async function addRiskAlertNote(alertId: string, note: string): Promise<void> {
  await apiWrite(`/v1/admin/risk-alerts/${alertId}/notes`, "POST", { note });
}

export async function requestDocumentsForAlert(
  alertId: string,
  input: { requested_documents: string[]; reason: string; due_date?: string },
): Promise<void> {
  await apiWrite(`/v1/admin/risk-alerts/${alertId}/request-documents`, "POST", input);
}

// --- Document requests -----------------------------------------------------

export async function listAdminDocumentRequests(): Promise<AdminDocumentRequestRow[]> {
  return apiList<AdminDocumentRequestRow>("/v1/admin/document-requests");
}

export async function approveDocumentRequest(requestId: string): Promise<void> {
  await apiWrite(`/v1/admin/document-requests/${requestId}/approve`, "PATCH");
}

export async function rejectDocumentRequest(requestId: string): Promise<void> {
  await apiWrite(`/v1/admin/document-requests/${requestId}/reject`, "PATCH");
}

// --- Disputes ----------------------------------------------------------------

export async function listAdminDisputes(): Promise<AdminDisputeRow[]> {
  return apiList<AdminDisputeRow>("/v1/admin/disputes");
}

export async function updateDisputeStatus(disputeId: string, status: string, note?: string): Promise<void> {
  await apiWrite(`/v1/admin/disputes/${disputeId}/status`, "PATCH", { status, note });
}

export async function requestRefundForDispute(disputeId: string, amount: string): Promise<AdminRefundRow> {
  return apiWrite<AdminRefundRow>(`/v1/admin/disputes/${disputeId}/request-refund`, "POST", { amount });
}

export async function updateRefundStatus(
  disputeId: string,
  status: string,
  providerReference?: string,
): Promise<AdminRefundRow> {
  return apiWrite<AdminRefundRow>(`/v1/admin/disputes/${disputeId}/refund-status`, "PATCH", {
    status,
    provider_reference: providerReference,
  });
}

// --- Notifications -----------------------------------------------------------

export async function listAdminNotifications(): Promise<AdminNotificationRow[]> {
  return apiList<AdminNotificationRow>("/v1/admin/notifications");
}

/**
 * Returns null when the roster could not be READ, as distinct from an
 * empty array meaning there are genuinely no admins.
 *
 * apiList collapses both into []: apiGet swallows a 404, a 500, an
 * expired token and a dropped connection alike and returns null. For
 * most lists that is a reasonable trade. For this one it is not -- "no
 * platform admins found" shown to a signed-in super admin is impossible
 * by definition, so rendering it means the page is lying about something
 * it could simply have said it did not know.
 */
export async function listAdminTeam(): Promise<AdminTeamMember[] | null> {
  return apiGet<AdminTeamMember[]>("/v1/admin/team");
}

/**
 * The operational switches as the running API actually resolved them.
 *
 * Added after an evening spent unable to answer "is this variable
 * actually set?" from outside the process. A variable that is absent,
 * misspelled or unreadable all produce the same outcome - the field's
 * default - and two of those three are completely silent. Selcom
 * callbacks kept being rejected after the flag enabling them had
 * reportedly been set; 177 went unprocessed after a confirmed deploy
 * before the cause turned out to be that the process had never seen it.
 *
 * `source` is the field that answers it: "env" means something supplied
 * the value, "default" means nothing did.
 */
export async function getEffectiveSettings(): Promise<EffectiveSettingsReport | null> {
  return apiGet<EffectiveSettingsReport>("/v1/admin/diagnostics/settings");
}

// --- Super Admin payouts -----------------------------------------------
// Who may send money through the Disbursement API, within what limits,
// at what price. Super Admin only on the backend, reads included.

export async function listAdminPayoutAccess(options?: {
  page?: number;
}): Promise<{ rows: AdminPayoutAccessRow[]; totalPages: number }> {
  const query = new URLSearchParams();
  if (options?.page) query.set("page", String(options.page));
  return apiPage<AdminPayoutAccessRow>(`/v1/admin/payout-access?${query.toString()}`);
}

/** Null when the tariff row is missing, which means the migration has
 * not been applied yet. Distinguished from "0%" on purpose: the screen
 * must not report free payouts because a table is absent. */
export async function getAdminPayoutTariff(): Promise<AdminPayoutTariff | null> {
  return apiGet<AdminPayoutTariff>("/v1/admin/payout-tariff");
}

export async function updateAdminPayoutTariff(input: {
  percentage_fee: string;
  flat_fee: string;
  version: number;
}): Promise<AdminPayoutTariff> {
  return apiWrite<AdminPayoutTariff>("/v1/admin/payout-tariff", "PATCH", input);
}

export async function setAdminPayoutSandbox(
  merchantId: string,
  input: { sandbox_enabled: boolean; version: number },
): Promise<AdminPayoutAccessRow> {
  return apiWrite<AdminPayoutAccessRow>(
    `/v1/admin/payout-access/${merchantId}/sandbox`,
    "PATCH",
    input,
  );
}

/** `acknowledge` is required by the backend to turn live ON and ignored
 * when turning it off. Passing it from here rather than defaulting it in
 * the action keeps the deliberate step visible at the call site. */
export async function setAdminPayoutLive(
  merchantId: string,
  input: { live_enabled: boolean; version: number; acknowledge?: boolean },
): Promise<AdminPayoutAccessRow> {
  return apiWrite<AdminPayoutAccessRow>(`/v1/admin/payout-access/${merchantId}/live`, "PATCH", input);
}

export async function setAdminPayoutPause(
  merchantId: string,
  input: { paused: boolean; version: number; reason?: string | null },
): Promise<AdminPayoutAccessRow> {
  return apiWrite<AdminPayoutAccessRow>(`/v1/admin/payout-access/${merchantId}/pause`, "PATCH", input);
}

export async function setAdminPayoutFee(
  merchantId: string,
  input: { version: number; fee_percentage: string | null; fee_flat_tzs: string | null },
): Promise<AdminPayoutAccessRow> {
  return apiWrite<AdminPayoutAccessRow>(`/v1/admin/payout-access/${merchantId}/fee`, "PATCH", input);
}

export async function createAdminPayoutAccess(merchantId: string): Promise<AdminPayoutAccessRow> {
  return apiWrite<AdminPayoutAccessRow>(`/v1/admin/payout-access/${merchantId}`, "POST", {});
}

/** Defaults to payouts parked in reconciliation — the only status that
 * needs a human. Those are money held with no answer from the provider. */
export async function listAdminPayouts(options?: {
  status?: string;
  environment?: string;
}): Promise<{ rows: AdminPayoutRow[]; totalPages: number }> {
  const query = new URLSearchParams();
  if (options?.status) query.set("status_filter", options.status);
  if (options?.environment) query.set("environment", options.environment);
  return apiPage<AdminPayoutRow>(`/v1/admin/payouts?${query.toString()}`);
}

/** Null on a network/auth failure — distinct from a reachable:false
 * answer, which is the provider genuinely being unreachable. */
export async function getAdminProviderHealth(environment: string): Promise<AdminProviderHealth | null> {
  return apiGet<AdminProviderHealth>(`/v1/admin/payouts/provider-health?environment=${environment}`);
}

export async function releaseAdminPayout(
  payoutId: string,
  input: { reason: string; acknowledge: boolean },
): Promise<unknown> {
  return apiWrite(`/v1/admin/payouts/${payoutId}/release`, "POST", input);
}

/** Clears a pending access request. Grants nothing and blocks nothing —
 * the merchant keeps the same not-enabled screen and can ask again. */
export async function dismissAdminPayoutRequest(
  merchantId: string,
  input: { version: number; reason: string },
): Promise<AdminPayoutAccessRow> {
  return apiWrite<AdminPayoutAccessRow>(
    `/v1/admin/payout-access/${merchantId}/dismiss-request`,
    "PATCH",
    input,
  );
}

// --- Webhook endpoint review -------------------------------------------

export const WEBHOOK_ENDPOINTS_PAGE_SIZE = 20;

export interface AdminWebhookEndpointPage {
  rows: AdminWebhookEndpointRow[];
  total: number;
  totalPages: number;
  /** Set when the request failed, so the page can say "could not be
   * loaded" instead of rendering an empty list as if nothing existed. */
  failure: string | null;
}

/** One server-side page. Search, filters and paging all run in the API;
 * the browser never receives more than WEBHOOK_ENDPOINTS_PAGE_SIZE rows,
 * and never a full webhook URL. */
export async function listAdminWebhookEndpoints(options: {
  search?: string;
  reviewState?: WebhookReviewState;
  configured?: "configured" | "unconfigured";
  page?: number;
}): Promise<AdminWebhookEndpointPage> {
  const query = new URLSearchParams();
  query.set("page", String(options.page ?? 1));
  query.set("page_size", String(WEBHOOK_ENDPOINTS_PAGE_SIZE));
  if (options.search) query.set("search", options.search);
  if (options.reviewState) query.set("review_state", options.reviewState);
  if (options.configured) query.set("configured", options.configured);
  const path = `/v1/admin/webhook-endpoints?${query.toString()}`;
  try {
    const res = await fetch(`${API_BASE}${path}`, { headers: await authHeader(), cache: "no-store" });
    let body: ApiEnvelope<AdminWebhookEndpointRow[]> | null = null;
    try {
      body = (await res.json()) as ApiEnvelope<AdminWebhookEndpointRow[]>;
    } catch {
      /* not JSON - a gateway error */
    }
    if (!res.ok || !body?.success) {
      const detail = body?.error?.message || body?.error?.code || res.statusText;
      // Path only - it carries the operator's search, never a webhook URL.
      console.error(`[admin-api] webhook-endpoints failed: HTTP ${res.status}`);
      return { rows: [], total: 0, totalPages: 0, failure: `HTTP ${res.status}${detail ? ` — ${detail}` : ""}` };
    }
    return {
      rows: body.data ?? [],
      total: body.meta?.total ?? 0,
      totalPages: body.meta?.total_pages ?? 1,
      failure: null,
    };
  } catch (err) {
    return { rows: [], total: 0, totalPages: 0, failure: err instanceof Error ? err.message : String(err) };
  }
}

export async function updateAdminWebhookEndpointReview(
  merchantId: string,
  input: { review_state?: WebhookReviewState; note?: string | null },
): Promise<void> {
  await apiWrite(`/v1/admin/webhook-endpoints/${encodeURIComponent(merchantId)}/review`, "PUT", input);
}

// --- Platform health & InfinityPay AI (read-only) ----------------------------

export async function getAdminPlatformHealth(): Promise<AdminPlatformHealth | null> {
  return apiGet<AdminPlatformHealth>("/v1/admin/platform-health");
}

/** Platform-wide figures and health for the Super Admin AI panel. No AI call. */
export async function getAdminAiBriefing(): Promise<AiBriefing | null> {
  return apiGet<AiBriefing>("/v1/admin/ai/briefing");
}

/** Advisory, aggregate-only questions. The API re-checks the Super Admin
 * role and MFA, and the assistant has no tool that changes anything. */
export async function askAdminInfinityAi(
  messages: AiChatMessage[],
  language: AiLanguageChoice = "auto",
): Promise<AiChatReply> {
  return apiWrite<AiChatReply>("/v1/admin/ai/chat", "POST", { messages, language });
}
