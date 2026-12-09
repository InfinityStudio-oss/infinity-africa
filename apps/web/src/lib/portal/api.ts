/**
 * Data-access boundary for the merchant portal.
 *
 * Payment links, invoices, collections, withdrawals (disbursements),
 * transactions, API keys, webhooks, and the wallet ledger call the real
 * apps/api /v1/merchant/* endpoints — see docs/api.md. Everything else
 * (customers, team, support) still resolves against the in-memory
 * mock-data.ts arrays, since no corresponding self-service endpoint exists
 * yet; each section below is labeled LIVE or MOCK accordingly.
 *
 * No component should import mock-data.ts directly — only this file does.
 */

import type {
  AiBriefing,
  AiChatMessage,
  AiChatReply,
  AiKnowledgeEntry,
  AiKnowledgeInput,
  AiKnowledgeList,
  MerchantPlatformStatus,
} from "@/lib/ai/types";
import type { AiLanguageChoice } from "@/lib/ai/i18n";
import { getAccessTokenClient } from "@/lib/supabase/client-session";

import { mockSupportTickets, MOCK_MERCHANT_ID } from "./mock-data";
import type {
  MerchantReferralSummary,
  AllowedIpDraft,
  ApiEnvelope,
  ApiKey,
  ApiRequestLog,
  AppNotification,
  Collection,
  Customer,
  Disbursement,
  MerchantOverviewReport,
  Payout,
  PayoutWallet,
  Dispute,
  DisputeWithMessages,
  DocumentRequest,
  FeeBreakdown,
  FraudAlert,
  HostedCheckoutCollection,
  Invoice,
  InvoiceItem,
  IpAllowlistEntry,
  MerchantProfile,
  MerchantUser,
  NotificationSettings,
  PayByLink,
  PaymentLink,
  PaymentTracking,
  Refund,
  SupportTicket,
  Transaction,
  WalletLedgerEntry,
  GeneratedReport,
  ReportType,
  WebhookConfig,
  WebhookConfigWithSecret,
  WebhookEvent,
  WebhookTestResult,
} from "./types";

const API_BASE = process.env.NEXT_PUBLIC_API_URL;

/**
 * Attaches the signed-in merchant's Supabase access token as
 * `Authorization: Bearer <token>`. Every page that calls into this file is
 * a Client Component (including transactions/page.tsx, converted from a
 * Server Component specifically so this file could stay single and
 * client-only) — so the client-safe getAccessTokenClient() is the only
 * token getter this module ever needs. A "server-only"-marked getter
 * must never be imported here, even dynamically: Turbopack's production
 * build still traces a dynamic import() into the module graph for the
 * server-only check, so it fails the build the same as a static import
 * would — this file, and everything it imports, must stay client-safe.
 */
async function getAuthHeader(): Promise<Record<string, string>> {
  const token = await getAccessTokenClient();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

function idempotencyKey(): string {
  return typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `idem-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

/** Reads never throw on a network failure (backend unreachable, DNS,
 * timeout) — same "return null, let the caller decide what to show"
 * convention as lib/payment-links.ts's fetchPublicPaymentLink. */
async function apiGet<T>(path: string): Promise<T | null> {
  try {
    const res = await fetch(`${API_BASE}${path}`, { headers: await getAuthHeader(), cache: "no-store" });
    if (!res.ok) return null;
    const body: ApiEnvelope<T> = await res.json();
    return body.success ? (body.data ?? null) : null;
  } catch {
    return null;
  }
}

async function apiWrite<T>(
  path: string,
  method: "POST" | "PATCH" | "DELETE",
  input: unknown,
  { idempotent = false }: { idempotent?: boolean } = {},
): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, {
      method,
      headers: {
        "Content-Type": "application/json",
        ...(idempotent ? { "Idempotency-Key": idempotencyKey() } : {}),
        ...(await getAuthHeader()),
      },
      body: JSON.stringify(input),
    });
  } catch {
    // Network failure (backend unreachable, DNS, timeout) — not a response
    // the backend sent, so there's no error.code to preserve.
    throw new Error("Couldn't reach InfinityPay. Check your connection and try again.");
  }

  const body: ApiEnvelope<T> = await res.json();
  if (!res.ok || !body.success || body.data === undefined) {
    const error = new Error(body.error?.message ?? "Request failed") as Error & { code?: string };
    error.code = body.error?.code;
    throw error;
  }
  return body.data;
}

// --- Payment Links (LIVE) ---------------------------------------------------

export async function listPaymentLinks(): Promise<PaymentLink[]> {
  return (await apiGet<PaymentLink[]>("/v1/merchant/payment-links")) ?? [];
}

export async function getPaymentLink(id: string): Promise<PaymentLink | null> {
  return apiGet<PaymentLink>(`/v1/merchant/payment-links/${id}`);
}

export interface CreatePaymentLinkInput {
  amount: string;
  currency: string;
  customer_name: string | null;
  customer_phone: string | null;
  customer_email: string | null;
  description: string | null;
  // No longer collected from the merchant (2026-08-23) — every payment
  // link now always offers the single "Pay securely" hosted-checkout
  // flow. Backend defaults this when omitted; kept optional only for
  // backward compatibility.
  allowed_payment_methods?: PaymentLink["allowed_payment_methods"];
  expires_at: string | null;
  merchant_reference: string | null;
  success_redirect_url: string | null;
  failure_redirect_url: string | null;
  // "request_collection" for the Request Collection form; omitted (backend
  // defaults to "payment_link") for the Payment Links page — a label only,
  // for Super Admin's source filter, never security-relevant.
  origin?: "payment_link" | "request_collection";
}

export async function createPaymentLink(input: CreatePaymentLinkInput): Promise<PaymentLink> {
  return apiWrite<PaymentLink>("/v1/merchant/payment-links", "POST", input, { idempotent: true });
}

export type UpdatePaymentLinkInput = Partial<CreatePaymentLinkInput>;

export async function updatePaymentLink(id: string, input: UpdatePaymentLinkInput): Promise<PaymentLink> {
  return apiWrite<PaymentLink>(`/v1/merchant/payment-links/${id}`, "PATCH", input);
}

export async function cancelPaymentLink(id: string): Promise<PaymentLink> {
  return apiWrite<PaymentLink>(`/v1/merchant/payment-links/${id}/cancel`, "PATCH", {});
}

// --- Pay by Link (LIVE) -------------------------------------------------------
// The merchant's one permanent public checkout page — see
// docs/PAY_BY_LINK.md. Additive to Payment Links above, never a
// replacement for it.

export async function getMyPayByLink(): Promise<PayByLink | null> {
  return apiGet<PayByLink>("/v1/merchant/pay-by-link/me");
}

export interface CreatePayByLinkInput {
  display_name?: string | null;
  slug?: string | null;
  description?: string | null;
}

export async function createPayByLink(input: CreatePayByLinkInput): Promise<PayByLink> {
  return apiWrite<PayByLink>("/v1/merchant/pay-by-link", "POST", input);
}

export interface UpdatePayByLinkInput {
  display_name?: string;
  slug?: string;
  description?: string;
  is_active?: boolean;
}

export async function updatePayByLink(input: UpdatePayByLinkInput): Promise<PayByLink> {
  return apiWrite<PayByLink>("/v1/merchant/pay-by-link/me", "PATCH", input);
}

export async function checkPayByLinkSlugAvailability(
  slug: string,
): Promise<{ available: boolean; reason?: string }> {
  const result = await apiGet<{ available: boolean; reason?: string }>(
    `/v1/merchant/pay-by-link/slug-availability?slug=${encodeURIComponent(slug)}`,
  );
  return result ?? { available: false, reason: "Couldn't check availability. Try again." };
}

// --- Invoices (LIVE) ---------------------------------------------------------

export async function listInvoices(): Promise<Invoice[]> {
  return (await apiGet<Invoice[]>("/v1/merchant/invoices")) ?? [];
}

export interface CreateInvoiceInput {
  customer_name: string;
  customer_phone: string | null;
  customer_email: string | null;
  due_date: string;
  notes: string | null;
  items: Array<Pick<InvoiceItem, "description" | "quantity" | "unit_price">>;
  send_now: boolean;
}

export async function createInvoice(input: CreateInvoiceInput): Promise<Invoice> {
  const invoice = await apiWrite<Invoice>("/v1/merchant/invoices", "POST", {
    customer_name: input.customer_name,
    customer_phone: input.customer_phone,
    customer_email: input.customer_email,
    due_date: input.due_date,
    notes: input.notes,
    items: input.items.map((item) => ({ description: item.description, quantity: item.quantity, unit_price: item.unit_price })),
  });

  if (input.send_now) {
    return apiWrite<Invoice>(`/v1/merchant/invoices/${invoice.id}/send`, "POST", {});
  }
  return invoice;
}

/** Generates (or returns the existing) Pay Now payment link for a sent
 * invoice — backs the invoices table's "Copy Pay Now link" action. */
export async function generateInvoicePaymentLink(invoiceId: string): Promise<PaymentLink> {
  return apiWrite<PaymentLink>(`/v1/merchant/invoices/${invoiceId}/payment-link`, "POST", {});
}

// --- Collections (LIVE) ----------------------------------------------------

const COLLECTION_METHOD_PATHS: Record<Collection["method"], string> = {
  USSD_PUSH: "ussd-push",
  STK_PUSH: "stk-push",
  SELCOM_PESA_PUSH: "selcom-pesa-push",
  DYNAMIC_QR: "dynamic-qr",
  // Never actually used by createCollection() below — HOSTED_CHECKOUT
  // collections go through createHostedCheckoutCollection() instead.
  // Listed only so this Record stays exhaustive over CollectionMethod.
  HOSTED_CHECKOUT: "hosted-checkout",
};

export async function listCollections(search?: string): Promise<Collection[]> {
  // Filtered server-side, for the same reason listTransactions is: this
  // endpoint is paginated, so narrowing the page already fetched would
  // report "not found" for a payment sitting on page two - the worst
  // possible answer to "did my customer pay?".
  const term = search?.trim();
  const path = term
    ? `/v1/merchant/collections?search=${encodeURIComponent(term)}`
    : "/v1/merchant/collections";
  return (await apiGet<Collection[]>(path)) ?? [];
}

/** Manual Selcom Checkout order-status reconciliation for a collection
 * stuck "processing" — same completion logic a webhook would apply, safe
 * to call repeatedly (backend enforces it never double-credits). */
export async function refreshCollectionStatus(collectionId: string): Promise<Collection> {
  return apiWrite<Collection>(`/v1/merchant/collections/${collectionId}/refresh-status`, "POST", undefined);
}

export interface CreateCollectionInput {
  customer_name: string;
  customer_phone: string;
  customer_email?: string | null;
  amount: string;
  method: Collection["method"];
  description: string | null;
  callback_url?: string | null;
  invoice_id?: string | null;
}

export async function createCollection(input: CreateCollectionInput): Promise<Collection> {
  const path = `/v1/merchant/collections/${COLLECTION_METHOD_PATHS[input.method]}`;
  return apiWrite<Collection>(
    path,
    "POST",
    {
      amount: input.amount,
      currency: "TZS",
      customer_phone: input.customer_phone,
      customer_name: input.customer_name,
      customer_email: input.customer_email ?? null,
      description: input.description,
      callback_url: input.callback_url ?? null,
      invoice_id: input.invoice_id ?? null,
    },
    { idempotent: true },
  );
}

export interface CreateHostedCheckoutCollectionInput {
  customer_name?: string | null;
  customer_phone?: string | null;
  customer_email?: string | null;
  amount: string;
  description?: string | null;
  merchant_reference?: string | null;
}

/** "Request Collection" (2026-08-23) — no channel to pick; Selcom's own
 * hosted checkout page shows whichever methods are enabled on the
 * account. Returns the collection plus its decoded payment_gateway_url. */
export async function createHostedCheckoutCollection(
  input: CreateHostedCheckoutCollectionInput,
): Promise<HostedCheckoutCollection> {
  return apiWrite<HostedCheckoutCollection>(
    "/v1/merchant/collections/hosted-checkout",
    "POST",
    {
      amount: input.amount,
      currency: "TZS",
      customer_name: input.customer_name ?? null,
      customer_phone: input.customer_phone ?? null,
      customer_email: input.customer_email ?? null,
      description: input.description ?? null,
      merchant_reference: input.merchant_reference ?? null,
    },
    { idempotent: true },
  );
}

export interface CreateCollectionRequestInput {
  customer_name?: string | null;
  customer_phone?: string | null;
  customer_email?: string | null;
  amount: string;
  description?: string | null;
  merchant_reference?: string | null;
}

/** "Request Collection" (2026-08-24) — the merchant picks no channel;
 * this creates a payment link under the hood (no expiry, no redirect
 * URLs) and hands back its public_url for the merchant to share. The
 * customer opens that page and chooses Mobile Money Push / Selcom Pesa /
 * Scan QR themselves — see PaymentForm. Same underlying resource as
 * createPaymentLink() above, just a lighter-weight call shape for this
 * quicker form. */
export async function createCollectionRequest(input: CreateCollectionRequestInput): Promise<PaymentLink> {
  return createPaymentLink({
    amount: input.amount,
    currency: "TZS",
    customer_name: input.customer_name ?? null,
    customer_phone: input.customer_phone ?? null,
    customer_email: input.customer_email ?? null,
    description: input.description ?? null,
    expires_at: null,
    merchant_reference: input.merchant_reference ?? null,
    success_redirect_url: null,
    failure_redirect_url: null,
    origin: "request_collection",
  });
}

// --- Withdrawals (LIVE — /v1/merchant/withdrawals; frontend keeps calling
// this "disbursement" internally, matching the existing Disbursement type
// and the established "Withdrawals" (UI) / "disbursement" (code) naming
// convention already used elsewhere in the portal). ------------------------

export async function listDisbursements(): Promise<Disbursement[]> {
  return (await apiGet<Disbursement[]>("/v1/merchant/withdrawals")) ?? [];
}

/** Just the balance. Kept alongside getWalletTotals for callers that
 * need nothing else — the withdrawals screen checks it before letting a
 * payout be requested. */
export async function getAvailableBalance(): Promise<string> {
  return (await getWalletTotals()).available_balance;
}

export interface WalletTotals {
  available_balance: string;
  collections_today: string;
  withdrawals_today: string;
}

/** The three figures the Wallet page heads with, from one request — they
 * all come off the same overview payload, so fetching them separately
 * would be three round trips for one row of cards. */
export async function getWalletTotals(): Promise<WalletTotals> {
  const overview = await apiGet<WalletTotals>("/v1/merchant/overview");
  return {
    available_balance: overview?.available_balance ?? "0",
    collections_today: overview?.collections_today ?? "0",
    withdrawals_today: overview?.withdrawals_today ?? "0",
  };
}

export interface CreateDisbursementInput {
  method: Disbursement["method"];
  /** No recipient name. The merchant does not type one and no provider
   * lookup resolves one, so the backend derives its own display label
   * from the destination rather than being handed an unverified name. */
  destination_identifier: string;
  /** Identifies the bank or the mobile-money network on its own, so
   * neither is collected separately — the backend derives them from it. */
  destination_code: string;
  amount: string;
  description?: string | null;
}

export class InsufficientBalanceError extends Error {}

export async function createDisbursement(input: CreateDisbursementInput): Promise<WithdrawalOtpChallenge> {
  const isBank = input.method === "BANK_ACCOUNT";
  const payload = {
    method: input.method,
    amount: input.amount,
    currency: "TZS",
    destination_code: input.destination_code,
    destination_phone: isBank ? null : input.destination_identifier,
    bank_account_number: isBank ? input.destination_identifier : null,
    description: input.description ?? null,
  };

  try {
    // Returns an OTP challenge, NOT a withdrawal. Nothing is created until
    // verifyWithdrawalOtp() succeeds — see the backend endpoint's docstring.
    return await apiWrite<WithdrawalOtpChallenge>("/v1/merchant/withdrawals", "POST", payload, {
      idempotent: true,
    });
  } catch (err) {
    const error = err as Error & { code?: string };
    if (error.code === "insufficient_balance") {
      throw new InsufficientBalanceError(error.message);
    }
    throw err;
  }
}

export interface QuoteWithdrawalChargesInput {
  amount: string;
  method: Disbursement["method"];
  destination_code: string;
  destination_identifier: string;
  recipient_name?: string | null;
}

/** POST /v1/merchant/withdrawals/quote — read-only, no withdrawal created,
 * no funds reserved, Selcom never called. Shows the merchant the full fee
 * breakdown before they submit; the actual submission
 * (createDisbursement, above) recalculates and freezes the same breakdown
 * server-side rather than trusting this response. */
export async function calculateWithdrawalCharges(input: QuoteWithdrawalChargesInput): Promise<FeeBreakdown> {
  return apiWrite<FeeBreakdown>("/v1/merchant/withdrawals/quote", "POST", {
    amount: input.amount,
    method: input.method,
    destination_code: input.destination_code,
    destination_identifier: input.destination_identifier,
    recipient_name: input.recipient_name ?? null,
  });
}

// --- Transactions (LIVE) ----------------------------------------------------

export interface TransactionFilters {
  search?: string;
  type?: string;
  status?: string;
  /** A Tanzanian calendar date, YYYY-MM-DD, inclusive. The backend
   * anchors it to midnight in Dar es Salaam, not midnight UTC - the
   * three-hour difference is 100-odd real payments on a busy day. */
  dateFrom?: string;
  dateTo?: string;
  /** Payment method as stored (e.g. MOBILE_MONEY) - what the Overview
   * chart's legend links to. */
  method?: string;
}

function transactionQuery(f: TransactionFilters): URLSearchParams {
  const params = new URLSearchParams();
  const term = f.search?.trim();
  if (term) params.set("search", term);
  if (f.type) params.set("type", f.type);
  if (f.status) params.set("status", f.status);
  if (f.dateFrom) params.set("date_from", f.dateFrom);
  if (f.dateTo) params.set("date_to", f.dateTo);
  if (f.method) params.set("method", f.method);
  return params;
}

export interface TransactionPage {
  rows: Transaction[];
  /** Every row the filters match, across all pages - computed by the
   * API over the same filtered query the page was cut from. */
  total: number;
  totalPages: number;
  /** Set when the request failed. The caller must show this rather than
   * an empty table: "nothing matched" and "it did not load" are
   * different answers about a merchant's money. */
  error: string | null;
}

/** One page of the filtered ledger, with the paging meta and the error
 * that listTransactions throws away.
 *
 * listTransactions turns every failure into [], which is how a filter
 * that failed to load read as "No transactions match these filters" -
 * the merchant was told nothing was Successful when the request had
 * simply not worked. It also only ever fetched page 1. */
export async function readTransactionsPage(
  filters: TransactionFilters,
  { page = 1, pageSize = 50 }: { page?: number; pageSize?: number } = {},
): Promise<TransactionPage> {
  const params = transactionQuery(filters);
  params.set("page", String(page));
  params.set("page_size", String(pageSize));
  let res: Response;
  try {
    res = await fetch(`${API_BASE}/v1/merchant/transactions?${params.toString()}`, {
      headers: await getAuthHeader(),
      cache: "no-store",
    });
  } catch {
    return { rows: [], total: 0, totalPages: 0, error: "Couldn't reach InfinityPay. Check your connection and try again." };
  }
  let body: ApiEnvelope<Transaction[]> | null = null;
  try {
    body = (await res.json()) as ApiEnvelope<Transaction[]>;
  } catch {
    body = null;
  }
  if (!res.ok || !body?.success) {
    const message =
      res.status === 422
        ? "One of these filters isn't valid. Clear filters and choose again."
        : (body?.error?.message ?? `Transactions could not be loaded (HTTP ${res.status}).`);
    return { rows: [], total: 0, totalPages: 0, error: message };
  }
  const rows = body.data ?? [];
  return {
    rows,
    total: body.meta?.total ?? rows.length,
    totalPages: body.meta?.total_pages ?? (rows.length ? 1 : 0),
    error: null,
  };
}

/** Rows the CSV export will fetch at most. Past this the export says it
 * is partial rather than quietly stopping. */
export const TRANSACTION_EXPORT_LIMIT = 10_000;

/** Every row the current filters match, for the CSV export - the same
 * filters as the table, every page, not just the one on screen.
 *
 * Pages are fetched one after another, in order, so the file is newest
 * first like the table. Any page failing fails the whole export: a CSV
 * that silently lacks a page is worse than none. */
export async function fetchAllTransactionsForExport(
  filters: TransactionFilters,
): Promise<{ rows: Transaction[]; total: number; truncated: boolean; error: string | null }> {
  const pageSize = 100;
  const rows: Transaction[] = [];
  let total = 0;
  for (let page = 1; rows.length < TRANSACTION_EXPORT_LIMIT; page += 1) {
    const result = await readTransactionsPage(filters, { page, pageSize });
    if (result.error) return { rows: [], total: 0, truncated: false, error: result.error };
    total = result.total;
    rows.push(...result.rows);
    if (result.rows.length < pageSize || page >= result.totalPages) break;
  }
  const exported = rows.slice(0, TRANSACTION_EXPORT_LIMIT);
  return { rows: exported, total, truncated: total > exported.length, error: null };
}

/** The payment / webhook / activation timeline for one transaction. */
export async function getTransactionTracking(transactionId: string): Promise<ApiReadResult<PaymentTracking>> {
  return apiRead<PaymentTracking>(`/v1/merchant/transactions/${encodeURIComponent(transactionId)}/tracking`);
}

export async function listTransactions(filters?: string | TransactionFilters): Promise<Transaction[]> {
  // Filtered server-side: this endpoint is paginated, so narrowing the
  // page already fetched would report "not found" for a transaction
  // sitting on page two.
  //
  // A bare string is still accepted, because that is what the topbar
  // search box passes.
  const f: TransactionFilters = typeof filters === "string" ? { search: filters } : (filters ?? {});
  const query = transactionQuery(f).toString();
  return (await apiGet<Transaction[]>(query ? `/v1/merchant/transactions?${query}` : "/v1/merchant/transactions")) ?? [];
}

// --- API Keys (LIVE) ---------------------------------------------------------

export async function listApiKeys(): Promise<ApiKey[]> {
  return (await apiGet<ApiKey[]>("/v1/merchant/api-keys")) ?? [];
}

export async function createApiKey(input: {
  name: string;
  environment: ApiKey["environment"];
  scopes: string[];
  /** Omitted means "standard", so every existing caller is unchanged.
   * A payout key's scopes are validated against the type server-side. */
  key_type?: ApiKey["key_type"];
  // Part 6's per-key choice: enable IP whitelisting (with the allowed IPs
  // added inline, right here), or explicitly continue without it. Exactly
  // one is true — the backend reconciles this if both/neither are sent.
  ip_whitelist_enabled?: boolean;
  continue_without_ip_whitelist?: boolean;
  // Required (min 1), enforced server-side, when ip_whitelist_enabled is
  // true — the inline "Allowed server IPs" list on the same form.
  allowed_ips?: AllowedIpDraft[];
}): Promise<{ key: ApiKey; plaintext_key: string }> {
  const created = await apiWrite<ApiKey & { plaintext_key: string }>("/v1/merchant/api-keys", "POST", input);
  const { plaintext_key, ...key } = created;
  return { key: key as ApiKey, plaintext_key };
}

export async function renameApiKey(apiKeyId: string, name: string): Promise<ApiKey> {
  return apiWrite<ApiKey>(`/v1/merchant/api-keys/${apiKeyId}`, "PATCH", { name });
}

/** Switch an existing key between "Enable"/"Continue without" IP
 * whitelisting — the backend rejects enabling if the key has no linked,
 * non-rejected allowlist entry yet (add one first via createIpAllowlistEntry
 * with this key's id). */
export async function updateApiKeyIpWhitelist(apiKeyId: string, ipWhitelistEnabled: boolean): Promise<ApiKey> {
  return apiWrite<ApiKey>(`/v1/merchant/api-keys/${apiKeyId}/ip-whitelist`, "PATCH", {
    ip_whitelist_enabled: ipWhitelistEnabled,
  });
}

export async function revokeApiKey(apiKeyId: string): Promise<ApiKey> {
  return apiWrite<ApiKey>(`/v1/merchant/api-keys/${apiKeyId}/revoke`, "PATCH", {});
}

/** Revokes the given key and creates a fresh one with the same name/
 * environment/scopes in one action — the new plaintext key is shown
 * exactly once, same rule as createApiKey. */
export async function rotateApiKey(apiKeyId: string): Promise<{ key: ApiKey; plaintext_key: string }> {
  const created = await apiWrite<ApiKey & { plaintext_key: string }>(
    `/v1/merchant/api-keys/${apiKeyId}/rotate`,
    "POST",
    {},
  );
  const { plaintext_key, ...key } = created;
  return { key: key as ApiKey, plaintext_key };
}

// --- IP Allowlist (LIVE) -------------------------------------------------------

export async function listIpAllowlist(filters?: { apiKeyId?: string }): Promise<IpAllowlistEntry[]> {
  const params = filters?.apiKeyId ? `?api_key_id=${encodeURIComponent(filters.apiKeyId)}` : "";
  return (await apiGet<IpAllowlistEntry[]>(`/v1/merchant/ip-allowlist${params}`)) ?? [];
}

export async function createIpAllowlistEntry(input: {
  environment: IpAllowlistEntry["environment"];
  label: string;
  ip_address_or_cidr: string;
  notes?: string | null;
  api_key_id?: string | null;
}): Promise<IpAllowlistEntry> {
  return apiWrite<IpAllowlistEntry>("/v1/merchant/ip-allowlist", "POST", input);
}

export async function deleteIpAllowlistEntry(entryId: string): Promise<void> {
  await apiWrite(`/v1/merchant/ip-allowlist/${entryId}`, "DELETE", {});
}

// --- API Logs (LIVE) -----------------------------------------------------------

export async function listApiLogs(): Promise<ApiRequestLog[]> {
  return (await apiGet<ApiRequestLog[]>("/v1/merchant/api-logs")) ?? [];
}

// --- Overview (LIVE) ---------------------------------------------------------

export interface MerchantOverview {
  merchant: {
    id: string;
    merchant_code: string | null;
    business_name: string;
    currency: string;
    status: string;
    kyc_status: string;
  };
  total_collections: string;
  available_balance: string;
  pending_transactions: number;
  successful_withdrawals: number;
  active_payment_links: number;
  unpaid_invoices: number;
}

/** Returns null on any non-2xx (no real merchant yet for this user, token
 * expired, network error) — the merchant overview page falls back to the
 * onboarding-status view in that case rather than erroring. */
export async function getMerchantOverview(): Promise<MerchantOverview | null> {
  return apiGet<MerchantOverview>("/v1/merchant/overview");
}

/** The same call, but able to say WHY it failed.
 *
 * apiGet folds every outcome into null, and the Overview page used that
 * null to choose between the dashboard and the first-run welcome screen.
 * So any failure of this one request - a 500, an expired token, the API
 * briefly unreachable - presented a verified, trading merchant with
 * "Welcome to InfinityPay" and a setup checklist, indefinitely. That is
 * what this exists to tell apart. */
export async function readMerchantOverview(): Promise<ApiReadResult<MerchantOverview>> {
  return apiRead<MerchantOverview>("/v1/merchant/overview");
}

// --- Business profile (LIVE) -------------------------------------------------

export async function getMyMerchant(): Promise<MerchantProfile | null> {
  return apiGet<MerchantProfile>("/v1/merchant/me");
}

export interface UpdateMerchantProfileInput {
  business_name?: string;
  legal_name?: string;
  contact_phone?: string;
}

export async function updateMyMerchantProfile(
  merchantId: string,
  input: UpdateMerchantProfileInput,
): Promise<MerchantProfile> {
  return apiWrite<MerchantProfile>(`/v1/merchants/${merchantId}`, "PATCH", input);
}

// --- Notification settings (LIVE) ----------------------------------------------
// Where THIS merchant wants collection transaction notifications emailed —
// separate from the customer's own payment receipt, which is never
// configurable.

export async function getMyNotificationSettings(): Promise<NotificationSettings | null> {
  return apiGet<NotificationSettings>("/v1/merchant/notification-settings");
}

// updateMyNotificationSettings was removed on 2026-11-01. Collection
// notification settings became an InfinityPay control, and the backend
// now refuses PATCH /v1/merchant/notification-settings with a 403 — so a
// client function for it could only ever fail, while sitting in the file
// looking like a supported call for the next person to wire up.
//
// The read above stays: the portal shows a read-only summary, which is
// what a merchant needs in order to know what to ask support for.
// Changes go through Super Admin → Notifications → Email.

// --- Team / Users (LIVE) ------------------------------------------------------

/** The signed-in user's own membership (name/email/role) — what the
 * portal topbar's account menu reads from. Available to every merchant
 * role, not admin-only. */
export async function getMyMembership(): Promise<MerchantUser | null> {
  return apiGet<MerchantUser>("/v1/merchant/users/me");
}

/** Admin-only — every other function in this section is too. */
export async function listMerchantUsers(): Promise<MerchantUser[]> {
  return (await apiGet<MerchantUser[]>("/v1/merchant/users")) ?? [];
}

export interface CreateMerchantUserInput {
  full_name: string;
  email: string;
  role: MerchantUser["role"];
}

export async function createMerchantUser(input: CreateMerchantUserInput): Promise<MerchantUser> {
  return apiWrite<MerchantUser>("/v1/merchant/users", "POST", input);
}

export interface UpdateMerchantUserInput {
  role?: MerchantUser["role"];
  status?: MerchantUser["status"];
}

export async function updateMerchantUser(userRowId: string, input: UpdateMerchantUserInput): Promise<MerchantUser> {
  return apiWrite<MerchantUser>(`/v1/merchant/users/${userRowId}`, "PATCH", input);
}

export async function deactivateMerchantUser(userRowId: string): Promise<MerchantUser> {
  return apiWrite<MerchantUser>(`/v1/merchant/users/${userRowId}/deactivate`, "POST", {});
}

/** Only valid while the invited teammate is still status "invited" — for
 * when the original invite email failed to send, or just got lost. */
export async function resendMerchantUserInvite(userRowId: string): Promise<MerchantUser> {
  return apiWrite<MerchantUser>(`/v1/merchant/users/${userRowId}/resend-invite`, "POST", {});
}

/** Called once by a newly-invited staff member right after they set their
 * password on /dashboard/invite/accept — flips their own merchant_users row
 * from 'invited' to 'active'. Not admin-only, unlike everything else in
 * this section: the caller isn't a team member yet, they're the person
 * accepting the invite. merchant_id is resolved backend-side from the
 * caller's own JWT + their existing merchant_users row — never sent here. */
export async function acceptMyInvite(): Promise<MerchantUser> {
  return apiWrite<MerchantUser>("/v1/merchant/users/me/accept-invite", "POST", {});
}

// ============================================================================
// Everything below is still MOCK — no /v1/merchant/* endpoint exists yet for
// customers or support. (Wallet ledger is LIVE — see below; linked
// withdrawal accounts has no backend concept at all yet, not even mocked.)
// ============================================================================

const mockStore = {
  // Starts empty, not seeded with mockCustomers()'s demo rows (Grace
  // Mwakalinga, Juma Traders, ...) — those were fabricated data with no
  // backend behind them. A merchant can still add real entries via the
  // "Add Customer" form below; they just won't persist past this
  // session/reload until a real /v1/merchant/customers endpoint exists.
  customers: [] as Customer[],
  supportTickets: mockSupportTickets(),
};

let sequence = 1;
function generateId(prefix: string): string {
  sequence += 1;
  return `${prefix}-${Date.now().toString(36)}${sequence}`;
}

function nowIso(): string {
  return new Date().toISOString();
}

// --- Customers (MOCK) --------------------------------------------------------

export async function listCustomers(): Promise<Customer[]> {
  return mockStore.customers;
}

export interface CreateCustomerInput {
  name: string;
  phone: string | null;
  email: string | null;
}

export async function createCustomer(input: CreateCustomerInput): Promise<Customer> {
  const customer: Customer = {
    id: generateId("cus"),
    merchant_id: MOCK_MERCHANT_ID,
    name: input.name,
    phone: input.phone,
    email: input.email,
    total_spent: "0.00",
    last_transaction_at: null,
    status: "active",
    created_at: nowIso(),
  };
  mockStore.customers = [customer, ...mockStore.customers];
  return customer;
}

// --- Wallet ---------------------------------------------------------------

export interface WalletLedgerDateRange {
  start_date?: string;
  end_date?: string;
}

export async function listWalletLedger(filters?: WalletLedgerDateRange): Promise<WalletLedgerEntry[]> {
  const params = new URLSearchParams({ page_size: "100" });
  if (filters?.start_date) params.set("start_date", filters.start_date);
  if (filters?.end_date) params.set("end_date", filters.end_date);
  return (await apiGet<WalletLedgerEntry[]>(`/v1/merchant/wallet/ledger?${params.toString()}`)) ?? [];
}

/** Downloads the Wallet Ledger Excel export for the given date range as a
 * Blob — the caller turns it into a browser download (see
 * apps/web/src/app/portal/wallet/page.tsx). A plain <a href> can't be used
 * here: the export endpoint requires the merchant's own bearer token,
 * which only a fetch() with an Authorization header can attach. Throws
 * with a user-facing message on any failure — same convention as
 * apiWrite — so the caller can show it as an error banner. */
export async function exportWalletLedger({ start_date, end_date }: Required<WalletLedgerDateRange>): Promise<Blob> {
  const params = new URLSearchParams({ start_date, end_date, format: "xlsx" });
  let res: Response;
  try {
    res = await fetch(`${API_BASE}/v1/merchant/wallet/ledger/export?${params.toString()}`, {
      headers: await getAuthHeader(),
    });
  } catch {
    throw new Error("Couldn't reach InfinityPay. Check your connection and try again.");
  }

  if (!res.ok) {
    let message = "Couldn't export the wallet ledger. Please try again.";
    try {
      const body: ApiEnvelope<never> = await res.json();
      message = body.error?.message ?? message;
    } catch {
      // Non-JSON error body — fall back to the generic message above.
    }
    throw new Error(message);
  }
  return res.blob();
}

// --- Support (MOCK) ------------------------------------------------------------

export async function listSupportTickets(): Promise<SupportTicket[]> {
  return mockStore.supportTickets;
}

export async function createSupportTicket(input: { subject: string; category: string }): Promise<SupportTicket> {
  const ticket: SupportTicket = {
    id: generateId("tkt"),
    subject: input.subject,
    category: input.category,
    status: "open",
    created_at: nowIso(),
  };
  mockStore.supportTickets = [ticket, ...mockStore.supportTickets];
  return ticket;
}

// --- Webhooks (LIVE) ---------------------------------------------------------

/** This merchant's own referral code and what it has earned. Counts and
 * money only — who they referred is not theirs to see. */
export async function getMerchantReferrals(): Promise<MerchantReferralSummary | null> {
  return apiGet<MerchantReferralSummary>("/v1/merchant/referrals");
}

/** Issues the code, or returns the one they already have. Idempotent: it
 * never rotates an existing code, which would orphan every link already
 * shared. */
export async function createMerchantReferralCode(): Promise<MerchantReferralSummary> {
  return apiWrite<MerchantReferralSummary>("/v1/merchant/referrals/code", "POST", {});
}

export async function getWebhookConfig(): Promise<WebhookConfig | null> {
  return apiGet<WebhookConfig>("/v1/merchant/webhook-config");
}

export interface UpdateWebhookConfigInput {
  webhook_url?: string;
  subscribed_events?: string[];
  regenerate_secret?: boolean;
}

export async function updateWebhookConfig(input: UpdateWebhookConfigInput): Promise<WebhookConfigWithSecret> {
  return apiWrite<WebhookConfigWithSecret>("/v1/merchant/webhook-config", "PATCH", input);
}

export async function sendTestWebhook(): Promise<WebhookTestResult> {
  return apiWrite<WebhookTestResult>("/v1/merchant/webhook-config/test", "POST", {});
}

export async function listWebhookEvents(): Promise<WebhookEvent[]> {
  return (await apiGet<WebhookEvent[]>("/v1/merchant/webhook-events")) ?? [];
}

// --- Risk monitoring (LIVE) --------------------------------------------------

export async function listMyRiskAlerts(): Promise<FraudAlert[]> {
  return (await apiGet<FraudAlert[]>("/v1/merchant/risk-alerts")) ?? [];
}

// --- Document requests (LIVE) ------------------------------------------------

export async function listMyDocumentRequests(): Promise<DocumentRequest[]> {
  return (await apiGet<DocumentRequest[]>("/v1/merchant/document-requests")) ?? [];
}

export async function submitDocumentRequestFile(
  requestId: string,
  documentLabel: string,
  file: File,
): Promise<DocumentRequest> {
  const formData = new FormData();
  formData.append("document_label", documentLabel);
  formData.append("file", file);

  let res: Response;
  try {
    res = await fetch(`${API_BASE}/v1/merchant/document-requests/${requestId}/submit`, {
      method: "POST",
      headers: await getAuthHeader(),
      body: formData,
    });
  } catch {
    throw new Error("Couldn't reach InfinityPay. Check your connection and try again.");
  }
  const body: ApiEnvelope<DocumentRequest> = await res.json();
  if (!res.ok || !body.success || body.data === undefined) {
    const error = new Error(body.error?.message ?? "Request failed") as Error & { code?: string };
    error.code = body.error?.code;
    throw error;
  }
  return body.data;
}

// --- Disputes (LIVE) -----------------------------------------------------------

export async function listMyDisputes(): Promise<Dispute[]> {
  return (await apiGet<Dispute[]>("/v1/merchant/disputes")) ?? [];
}

export async function getMyDispute(disputeId: string): Promise<DisputeWithMessages | null> {
  return apiGet<DisputeWithMessages>(`/v1/merchant/disputes/${disputeId}`);
}

export async function respondToDispute(disputeId: string, body: string): Promise<DisputeWithMessages> {
  return apiWrite<DisputeWithMessages>(`/v1/merchant/disputes/${disputeId}/respond`, "POST", { body });
}

export async function acceptRefund(disputeId: string, amount: string): Promise<Refund> {
  return apiWrite<Refund>(`/v1/merchant/disputes/${disputeId}/accept-refund`, "POST", { amount });
}

// --- Notifications (LIVE) ----------------------------------------------------

export async function listMyNotifications(): Promise<AppNotification[]> {
  return (await apiGet<AppNotification[]>("/v1/merchant/notifications")) ?? [];
}


/** The challenge returned by POST /v1/merchant/withdrawals. Carries no code
 *  and no hash — only enough to render the verification step. */
export interface WithdrawalOtpChallenge {
  otp_required: boolean;
  challenge_id: string;
  masked_email: string;
  expires_at: string;
  resend_cooldown_seconds: number;
  max_attempts: number;
}

/** Verifies the emailed code. Only this creates the withdrawal, and only as
 *  PENDING_ADMIN_APPROVAL — payment still needs a Super Admin. */
export async function verifyWithdrawalOtp(challengeId: string, code: string): Promise<Disbursement> {
  return apiWrite<Disbursement>(`/v1/merchant/withdrawals/${challengeId}/verify`, "POST", { code });
}

/** Sends a fresh code for the same challenge. The withdrawal details are
 *  fixed at request time, so a resend cannot change what was asked for. */
export async function resendWithdrawalOtp(challengeId: string): Promise<WithdrawalOtpChallenge> {
  return apiWrite<WithdrawalOtpChallenge>(`/v1/merchant/withdrawals/${challengeId}/resend`, "POST", {});
}

// --- Reports (LIVE) ---------------------------------------------------------

/** Generates the report server-side and emails it, with the file
 * attached, to the merchant's account email plus any extra recipients.
 * The backend always includes the account email, so `recipients` here is
 * strictly additional. */
export async function generateReport(input: {
  report_type: ReportType;
  start_date: string;
  end_date: string;
  recipients: string[];
}): Promise<GeneratedReport> {
  return apiWrite<GeneratedReport>("/v1/merchant/reports", "POST", input);
}

/** Who owns a withdrawal destination, for the review step.
 *
 * Returns null whenever the name could not be established — an
 * unsupported channel, an account that does not exist, or a provider that
 * did not answer. Never throws: a withdrawal must not be blocked because
 * a courtesy lookup failed, so a rejected request is also just "unknown".
 */
export async function resolveWithdrawalRecipient(input: {
  method: Disbursement["method"];
  destination_code: string;
  destination_identifier: string;
}): Promise<string | null> {
  try {
    const result = await apiWrite<{ recipient_name: string | null }>(
      "/v1/merchant/withdrawals/resolve-recipient",
      "POST",
      input,
    );
    return result.recipient_name ?? null;
  } catch {
    return null;
  }
}

// --- Payouts (LIVE) ---------------------------------------------------------
//
// These use apiRead rather than apiGet. apiGet turns every failure into
// null, which on a money page cannot be told apart from "you have no
// payouts" - and this product's own history has an empty Collections page
// that was diagnosed four different wrong ways before someone read the
// actual error. A merchant who has not been granted payout access, and a
// merchant whose request failed, must see different screens.

export interface ApiReadResult<T> {
  data: T | null;
  /** Set when the backend answered with an error, carrying its message. */
  error: string | null;
  /** True when the account has no payout access at all, as opposed to
   * having access and no payouts. */
  noAccess: boolean;
}

async function apiRead<T>(path: string): Promise<ApiReadResult<T>> {
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, { headers: await getAuthHeader(), cache: "no-store" });
  } catch {
    return {
      data: null,
      error: "Couldn't reach InfinityPay. Check your connection and try again.",
      noAccess: false,
    };
  }

  let body: ApiEnvelope<T> | null = null;
  try {
    body = (await res.json()) as ApiEnvelope<T>;
  } catch {
    body = null;
  }

  if (res.status === 404) {
    return { data: null, error: body?.error?.message ?? null, noAccess: true };
  }
  if (!res.ok || !body?.success) {
    return { data: null, error: body?.error?.message ?? "Request failed", noAccess: false };
  }
  return { data: body.data ?? null, error: null, noAccess: false };
}

export async function getPayoutWallet(environment?: string): Promise<ApiReadResult<PayoutWallet>> {
  const query = environment ? `?environment=${encodeURIComponent(environment)}` : "";
  return apiRead<PayoutWallet>(`/v1/merchant/payout-wallet${query}`);
}

export async function listPayouts(environment?: string): Promise<ApiReadResult<Payout[]>> {
  const query = environment ? `?environment=${encodeURIComponent(environment)}` : "";
  return apiRead<Payout[]>(`/v1/merchant/payouts${query}`);
}

export async function getPayout(id: string): Promise<ApiReadResult<Payout>> {
  return apiRead<Payout>(`/v1/merchant/payouts/${id}`);
}

export interface FundPayoutWalletInput {
  amount: string;
  currency?: string;
  environment?: string;
}

/** POST /v1/merchant/payout-wallet/fund.
 *
 * Idempotent, because this moves money and a retry after a timeout must
 * not fund twice. Throws on refusal so the page can show the reason -
 * step-up MFA, a paused account, or not enough in Collections - rather
 * than a generic failure.
 */
export interface PayoutAccessRequestResult {
  status: "requested" | "already_requested" | "already_enabled";
  requested_at: string | null;
}

/** Asks for Disbursement API access. Grants nothing — a Super Admin
 * still decides, one environment at a time. */
export async function requestPayoutAccess(): Promise<PayoutAccessRequestResult> {
  return apiWrite<PayoutAccessRequestResult>("/v1/merchant/payout-access-request", "POST", {});
}

/** Starts funding: emails a 6-digit code and moves NOTHING. The money
 * only moves in verifyPayoutWalletFunding, from the amount stored on
 * the challenge.
 *
 * Funding used to require Supabase step-up MFA, which no merchant could
 * ever reach - enrolment exists only for Super Admins - so this was a
 * dead end for everyone. It now uses the same emailed OTP as a
 * withdrawal. */
export async function startPayoutWalletFunding(
  input: FundPayoutWalletInput,
): Promise<WithdrawalOtpChallenge> {
  return apiWrite<WithdrawalOtpChallenge>("/v1/merchant/payout-wallet/fund", "POST", input);
}

export async function verifyPayoutWalletFunding(
  challengeId: string,
  code: string,
): Promise<PayoutWallet> {
  return apiWrite<PayoutWallet>(
    `/v1/merchant/payout-wallet/fund/${challengeId}/verify`,
    "POST",
    { code },
    { idempotent: true },
  );
}


export async function getOverviewReport(
  params: { days?: number } | { startDate: string; endDate: string },
): Promise<ApiReadResult<MerchantOverviewReport>> {
  const query =
    "days" in params && params.days !== undefined
      ? `days=${params.days}`
      : `start_date=${encodeURIComponent((params as { startDate: string }).startDate)}&end_date=${encodeURIComponent(
          (params as { endDate: string }).endDate,
        )}`;
  // apiRead, not apiGet: a failed load and an empty period are different
  // screens, and showing zeros for a failure tells a merchant they took
  // nothing when they may not have.
  return apiRead<MerchantOverviewReport>(`/v1/merchant/overview-report?${query}`);
}

// --- InfinityPay AI (LIVE, read-only) ------------------------------------------
//
// POST /v1/merchant/ai/chat. The browser sends only the conversation; which
// business it is about comes from the signed-in session on the server, and
// every lookup behind the answer is read-only and limited to that business.
// Phone numbers typed here are swapped for placeholders on the server before
// anything reaches the AI provider. Nothing here is sent to analytics.

export async function askInfinityAi(messages: AiChatMessage[], language: AiLanguageChoice = "auto"): Promise<AiChatReply> {
  return apiWrite<AiChatReply>("/v1/merchant/ai/chat", "POST", { messages, language });
}

/** Today's figures for the InfinityPay AI panel, for the signed-in
 * business only. No AI call; null when they cannot be loaded. */
export async function getMerchantAiBriefing(): Promise<AiBriefing | null> {
  return apiGet<AiBriefing>("/v1/merchant/ai/briefing");
}

/** Infinity AI Knowledge for the signed-in business. Anyone who can use
 * the assistant can read it; only an Admin can add or delete (enforced on
 * the server, `can_edit` only hides the controls). Null when it cannot be
 * loaded. */
export async function getAiKnowledge(): Promise<AiKnowledgeList | null> {
  return apiGet<AiKnowledgeList>("/v1/merchant/ai/knowledge");
}

export async function addAiKnowledge(input: AiKnowledgeInput): Promise<AiKnowledgeEntry> {
  return apiWrite<AiKnowledgeEntry>("/v1/merchant/ai/knowledge", "POST", input);
}

export async function deleteAiKnowledge(id: string): Promise<void> {
  await apiWrite<{ deleted: boolean }>(`/v1/merchant/ai/knowledge/${encodeURIComponent(id)}`, "DELETE", {});
}

/** One word per payment network, inferred from recent platform-wide
 * outcomes. No figures, infrastructure or configuration. */
export async function getMerchantPlatformStatus(): Promise<MerchantPlatformStatus | null> {
  return apiGet<MerchantPlatformStatus>("/v1/merchant/platform-status");
}
