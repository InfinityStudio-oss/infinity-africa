/**
 * Row shapes for the super admin dashboard's platform-wide monitoring
 * tables. Each mirrors what a real "list across all merchants" apps/api
 * endpoint would return (the merchant-scoped equivalents already exist —
 * see lib/portal/types.ts — these add merchant_name for the admin view and
 * flatten to just what each table displays). Swapping to FastAPI happens
 * in lib/admin/api.ts only — no component here talks to mock data directly.
 */

import type { UserRole } from "@infinity/shared";

export interface AdminOverview {
  total_merchants: number;
  collections_today: string;
  /** Month to date, EAT. */
  collections_this_month: string;
  withdrawals_today: string;
  active_payment_links: number;
  paid_invoices_today: number;
  outstanding_invoice_value: string;
  failed_transactions: number;
  /** Since midnight EAT. */
  platform_revenue_today: string;
  /** Since the 1st, EAT. */
  platform_revenue: string;
  /** All time, no lower bound — so a month or year boundary does not
   * touch them. Null means the backend could not compute them, which is
   * NOT the same as zero and must never render as TZS 0.00: a lifetime
   * total of zero reads as "this platform has never earned anything". */
  collections_total: string | null;
  revenue_total: string | null;
  pending_onboarding_requests: number;
  pending_withdrawals: number;
}

/** Straight passthrough of merchants.status — see supabase/migrations'
 * merchants table CHECK constraint. Distinct from AccountStatus
 * (onboarding_submissions.review_status, @infinity/shared) — this is the
 * merchant record's own lifecycle, not the onboarding review lifecycle. */
export type MerchantAccountStatus = "pending" | "active" | "suspended" | "closed";

export interface Merchant {
  merchant_id: string;
  /** Human-friendly account ID (27 + 6 digits) — identification only,
   * never an auth secret. Null only for defensive typing; a real merchant
   * always has one after supabase/migrations/20260829010000. */
  merchant_code: string | null;
  business_name: string;
  owner_name: string | null;
  /** The business CONTACT address, free text on the merchant record.
   *  Allowed to differ from the address the owner signs in with. */
  email: string;
  /** The address the owner actually types into the login form, read
   *  from Supabase Auth. Null when that account cannot be read.
   *
   *  Shown separately because the two silently diverging cost a real
   *  support call: a capital I and a lowercase l are the same glyph in
   *  this font, so an operator reading the contact address aloud gave
   *  out an address that did not exist. */
  login_email: string | null;
  contact_phone: string | null;
  nature_of_business: string | null;
  physical_address: string | null;
  account_status: MerchantAccountStatus;
  kyc_status: string;
  api_access_suspended: boolean;
  /** Read-only: computed self-service eligibility (approved + verified +
   * a pricing rule resolves + not suspended) — there's no per-merchant
   * "enable production" switch anymore; production keys are self-service. */
  production_api_eligible: boolean;
  /** Holds an active LIVE API key but has no webhook URL configured, so
   * their system is never told a payment arrived. Silent by nature — a
   * wrong URL fails loudly and alerts, no URL queues nothing at all. */
  live_api_without_webhook: boolean;
  available_balance: string;
  created_at: string;
}

export interface MerchantUserRow {
  user_id: string;
  merchant_id: string;
  merchant_name: string;
  merchant_code: string | null;
  full_name: string | null;
  email: string | null;
  role: UserRole;
  status: "invited" | "active" | "suspended";
  created_at: string;
}

export interface AdminCollectionRow {
  collection_id: string;
  merchant_id: string;
  merchant_name: string;
  merchant_code: string | null;
  source: string | null;
  method: string;
  amount: string;
  currency: string;
  fee_amount: string | null;
  net_amount: string | null;
  phone: string | null;
  merchant_reference: string | null;
  provider_reference: string | null;
  api_key_id: string | null;
  payment_link_id: string | null;
  invoice_id: string | null;
  status: "successful" | "pending" | "processing" | "failed" | "reversed" | "pending_review";
  created_at: string;
  // Selcom Checkout reconciliation detail — see
  // docs/selcom-checkout-collections.md.
  order_id: string | null;
  provider_transid: string | null;
  channel: string | null;
  provider_payment_status: string | null;
  failure_reason: string | null;
  // Whether this merchant's own endpoint received the notification. null
  // means nothing to say — no webhook configured, or no event raised yet.
  webhook_delivery_status: string | null;
  webhook_response_code: number | null;
}

export interface AdminPaymentLinkRow {
  link_id: string;
  merchant_id: string;
  merchant_name: string;
  merchant_code: string | null;
  customer_name: string | null;
  customer_phone: string | null;
  amount: string;
  currency: string;
  /** Mirrors PaymentLinkStatus (@infinity/shared) — the Stitch mockup's
   * "Deactivated" label maps to CANCELLED, the real enum's terminal-cancel
   * state. */
  status: "ACTIVE" | "PAID" | "EXPIRED" | "CANCELLED";
  expires_at: string | null;
  created_at: string;
  /** Which Merchant Portal surface (or external API) created this link —
   * "pay_by_link" for a customer submission through a merchant's
   * permanent Pay by Link page, "payment_link" for the ordinary
   * merchant-generated one, "request_collection" for the Request
   * Collection form (same underlying row/endpoint), "api" for
   * POST /v1/collections (external developer API). */
  created_via: "payment_link" | "request_collection" | "api" | "pay_by_link";
}

export interface AdminInvoiceRow {
  invoice_id: string;
  invoice_number: string;
  merchant_id: string;
  merchant_name: string;
  merchant_code: string | null;
  customer_name: string | null;
  customer_phone: string | null;
  customer_email: string | null;
  total_amount: string;
  due_date: string;
  status: "DRAFT" | "SENT" | "PAID" | "PARTIALLY_PAID" | "OVERDUE" | "CANCELLED";
  created_at: string;
  /** Set only once the payment-request email actually goes out. */
  sent_at: string | null;
  /** Most recent email_deliveries row for this invoice, if any. */
  email_status: "sent" | "failed" | null;
  email_provider_message_id: string | null;
  email_failed_reason: string | null;
}

export interface AdminCustomerRow {
  id: string;
  name: string;
  phone: string;
  merchants: string[];
  total_spent: string;
  last_transaction_at: string;
  status: "active" | "inactive";
}

export interface AdminWithdrawalRow {
  withdrawal_id: string;
  merchant_id: string;
  merchant_name: string;
  merchant_code: string | null;
  method: "SELCOM_PESA" | "MOBILE_MONEY" | "BANK_ACCOUNT";
  amount: string;
  currency: string;
  destination: string;
  destination_code: string | null;
  destination_identifier: string;
  status:
    | "PENDING_ADMIN_APPROVAL"
    | "INFO_REQUESTED"
    | "PROCESSING"
    | "SUCCESS"
    | "FAILED"
    | "REJECTED"
    | "NEEDS_ADMIN_ATTENTION"
    | "NEEDS_RECONCILIATION"
    | "BLOCKED_IP_WHITELIST"
    | "REVERSED";
  requires_approval: boolean;
  /** True if this withdrawal skipped Super Admin approval via the
   * automated eligibility check. auto_decision_reason explains why,
   * whichever way the check went. */
  auto_approved: boolean;
  auto_decision_reason: string | null;
  /** The automation decision in the three forms an auditor needs: a
   * stable code, the policy version that decided it, and when. Null on
   * payouts decided before the policy existed. */
  auto_decision_code: string | null;
  auto_policy_version: number | null;
  auto_decided_at: string | null;
  provider_reference: string | null;
  total_charges: string;
  total_reserved_amount: string | null;
  recipient_net_amount: string | null;
  /** The merchant's current wallet balance (not a request-time snapshot) — see
   * apps/api/app/schemas/admin.py::AdminWithdrawalResponse.available_balance. */
  available_balance: string;
  pricing_rule_id: string | null;
  rejection_reason: string | null;
  admin_status_reason: string | null;
  created_at: string;
  // Delivery status of the two emails a withdrawal can trigger — see
  // app/services/email.py::send_withdrawal_request_notification_email /
  // send_withdrawal_success_email. null means that email hasn't been
  // attempted yet.
  request_email_status: "sent" | "failed" | null;
  success_email_status: "sent" | "failed" | null;
}

/** The platform's own Selcom disbursement float — the money payouts are
 * actually made from, which is separate from any merchant's wallet.
 *
 * `available` is null when it could not be established, and `reason`
 * says why. It is deliberately never a guess: this is the figure an
 * operator decides to approve a payout on, so a wrong number would be
 * worse than no number. */
export interface DisbursementFloatBalance {
  available: string | null;
  currency: string;
  reason: "not_configured" | "provider_unavailable" | "unrecognised_response" | null;
}

/** The withdrawal automation policy, as the Super Admin page renders it.
 *
 * Two sets of numbers on purpose. `enabled` / `max_amount_tzs` /
 * `merchant_rolling_24h_limit_tzs` are what is STORED, and are what the
 * form edits. `automation_active` / `effective_*` are what the platform
 * will actually DO once the deployment override and the deployment
 * ceilings have been applied. They disagree whenever a deployment
 * variable is tighter than the policy, and the page has to show the
 * effective ones as the truth — a green switch over a deployment override
 * that is forcing manual approval would be a lie about money.
 *
 * Every amount is a string. The API sends decimal strings and they stay
 * strings all the way to the input field; parsing them into a JS number
 * would put binary floating point between an operator and a limit that
 * decides whether a payout needs a human. */
export interface WithdrawalAutomationPolicy {
  automation_active: boolean;
  effective_max_amount_tzs: string;
  effective_rolling_24h_limit_tzs: string;

  enabled: boolean;
  max_amount_tzs: string | null;
  merchant_rolling_24h_limit_tzs: string | null;
  version: number | null;
  updated_at: string | null;
  updated_by: string | null;
  updated_by_email: string | null;

  blocked_reason_code: string | null;
  blocked_explanation: string | null;

  manual_only_override: boolean;
  deployment_automation_allowed: boolean;
  hard_max_amount_tzs: string;
  hard_rolling_24h_limit_tzs: string;
  policy_unavailable: boolean;

  platform_min_withdrawal_amount_tzs: string;
  platform_max_withdrawal_amount_tzs: string;
  platform_rolling_24h_limit_tzs: string;
}

/** Result of saving the withdrawal automation policy.
 *
 * Its own shape rather than reusing WithdrawalActionState because the
 * card needs two things the other withdrawal actions do not: the fresh
 * policy to re-render from, and a `conflict` flag. A conflict is not an
 * ordinary error - it means another administrator saved first, and the
 * right response is to reload and show their values rather than ask this
 * operator to retype theirs.
 *
 * Declared here, not in live-actions.ts, because that file is
 * "use server" and such a module may export only async functions -
 * EMPTY_POLICY_STATE there builds under tsc and fails `next build`. */
export interface PolicyActionState {
  error: string | null;
  ok: boolean;
  message: string | null;
  conflict: boolean;
  policy: WithdrawalAutomationPolicy | null;
}

export const EMPTY_POLICY_STATE: PolicyActionState = {
  error: null,
  ok: false,
  message: null,
  conflict: false,
  policy: null,
};

/** One row of Super Admin -> Notifications -> Email.
 *
 * `configured` is the field that matters most and the one easiest to
 * misread: a merchant with no settings row is NOT off. The sending path
 * treats a missing row as enabled and falls back to the account email,
 * so a blank here means "nobody has looked at this merchant", not "they
 * receive nothing".
 *
 * `effective_recipient` is what an email would actually go to today, so
 * nobody has to re-derive the fallback rule by hand. Null when
 * notifications are off, because then there is no recipient. */
export interface AdminNotificationSettingsListRow {
  merchant_id: string;
  merchant_name: string;
  merchant_code: string | null;
  collection_notifications_enabled: boolean;
  primary_notification_email: string | null;
  secondary_notification_email: string | null;
  effective_recipient: string | null;
  uses_account_email_fallback: boolean;
  configured: boolean;
  updated_at: string | null;
}

export interface PricingRuleRow {
  id: string;
  merchant_id: string | null;
  channel: "SELCOM_PESA" | "MOBILE_MONEY" | "BANK_ACCOUNT" | null;
  destination_code: string | null;
  percentage_fee: string;
  flat_fee: string;
  minimum_fee: string | null;
  maximum_fee: string | null;
  processor_fee_flat: string;
  processor_fee_pass_through: boolean;
  effective_from: string;
  effective_to: string | null;
  is_active: boolean;
  label: string | null;
  created_by: string | null;
  created_at: string;
  updated_at: string;
}

/** merchant_collection_pricing_rules — the collection-side sibling of
 * PricingRuleRow above (which, per the 2026-08-31 "fees apply to
 * collections only" policy, no longer charges anything — see
 * docs/collection-and-withdrawal-pricing.md). `channel` mirrors
 * CollectionMethod (how the customer paid), not DisbursementMethod. */
export interface CollectionPricingRuleRow {
  id: string;
  merchant_id: string | null;
  channel: "USSD_PUSH" | "STK_PUSH" | "SELCOM_PESA_PUSH" | "DYNAMIC_QR" | "HOSTED_CHECKOUT" | null;
  percentage_fee: string;
  flat_fee: string;
  minimum_fee: string | null;
  maximum_fee: string | null;
  effective_from: string;
  effective_to: string | null;
  is_active: boolean;
  label: string | null;
  notes: string | null;
  created_by: string | null;
  created_at: string;
  updated_at: string;
}

/** GET /v1/admin/customers — derived from real collections (grouped by
 * merchant + customer phone), not read from a table; see the backend's
 * own admin_customers.py docstring for why. Distinct from the older,
 * still-mock AdminCustomerRow below (lib/admin/api.ts / /admin/customers). */
/** The Customers page's KPI cards, counted server-side across every
 * customer. Counting the rows a page returned is what made them read
 * 100 when the real total was 940. */
export interface AdminCustomerSummary {
  total_customers: number;
  new_this_month: number;
  repeat_customers: number;
}

export interface AdminCustomerPlatformRow {
  id: string;
  merchant_id: string;
  merchant_name: string;
  merchant_code: string | null;
  full_name: string | null;
  phone: string;
  currency: string;
  total_spent: string;
  transaction_count: number;
  first_seen_at: string | null;
  last_transaction_at: string | null;
}

export interface AdminApiKeyRow {
  id: string;
  name: string;
  environment: string;
  key_prefix: string;
  key_last4: string | null;
  scopes: string[];
  status: string;
  ip_whitelist_enabled: boolean;
  last_used_at: string | null;
  last_used_ip: string | null;
  revoked_at: string | null;
  created_at: string;
  updated_at: string;
}

/** A merchant's permanent public "Pay by Link" page, as seen by Super
 * Admin — same shape as apps/web's own PayByLink (lib/portal/types.ts),
 * duplicated here rather than shared since lib/admin and lib/portal are
 * deliberately independent data-access boundaries (see this file's own
 * module docstring). */
export interface AdminPayByLinkRow {
  id: string;
  merchant_id: string;
  slug: string;
  public_url: string;
  display_name: string;
  description: string | null;
  is_active: boolean;
  created_at: string;
  updated_at: string;
  last_used_at: string | null;
}

/** One email_deliveries row, narrowed to email_type =
 * 'merchant_collection_notification' — Super Admin's per-recipient
 * delivery history on the Notification Details card. */
export interface NotificationDeliveryLogRow {
  id: string;
  recipient_email: string;
  status: "sent" | "failed" | "skipped";
  provider_message_id: string | null;
  error_message: string | null;
  related_resource_id: string | null;
  created_at: string;
}

/** GET/PATCH /v1/admin/merchants/{id}/notification-settings — Super
 * Admin's Notification Details view for one merchant: the same settings
 * shape as apps/web's own NotificationSettings (lib/portal/types.ts),
 * plus the delivery summary a Super Admin needs to spot a merchant whose
 * notification email is silently failing. */
export interface AdminNotificationSettingsRow {
  id: string;
  merchant_id: string;
  merchant_name: string;
  merchant_code: string | null;
  primary_notification_email: string | null;
  secondary_notification_email: string | null;
  collection_notifications_enabled: boolean;
  /** 'per_payment' or 'daily_summary'. Optional because a response
   * produced before migration 20261101010000 has no such field — and
   * absent must read as per_payment, the behaviour that existed before
   * the setting did. */
  collection_notification_frequency?: string;
  /** Transactional payment alerts by SMS. Optional for backwards
   * compatibility with a response produced before these columns existed. */
  collection_sms_enabled?: boolean;
  announcement_sms_enabled?: boolean;
  sms_notification_phone?: string | null;
  last_notification_sent_at: string | null;
  last_notification_status: "sent" | "failed" | "skipped" | null;
  failed_notification_count: number;
  recent_deliveries: NotificationDeliveryLogRow[];
  created_at: string;
  updated_at: string;
  updated_by: string | null;
}

/** One row of GET /v1/admin/pay-by-link — the platform-wide Pay by Link
 * Monitoring list. Distinct from AdminPayByLinkRow above (a single
 * merchant's own page, shown on their detail page, no merchant_name/code
 * since the caller already has that context). */
export interface AdminPayByLinkListRow {
  pay_by_link_id: string;
  merchant_id: string;
  merchant_name: string;
  merchant_code: string | null;
  slug: string;
  display_name: string;
  is_active: boolean;
  created_at: string;
  last_used_at: string | null;
}

export interface AdminIpAllowlistRow {
  id: string;
  merchant_id: string;
  merchant_name: string;
  merchant_code: string | null;
  api_key_id: string | null;
  key_prefix: string | null;
  environment: "sandbox" | "live";
  label: string;
  ip_address_or_cidr: string;
  status: "pending" | "active" | "rejected";
  notes: string | null;
  created_by: string | null;
  approved_by: string | null;
  created_at: string;
  updated_at: string;
}

/** Platform-wide view (GET /v1/admin/api-keys) — same shape as
 * AdminApiKeyRow plus which merchant owns the key; no updated_at
 * (the endpoint doesn't return it). */
export interface AdminApiKeyPlatformRow {
  id: string;
  merchant_id: string;
  merchant_name: string;
  merchant_code: string | null;
  name: string;
  environment: string;
  key_prefix: string;
  key_last4: string | null;
  scopes: string[];
  status: string;
  ip_whitelist_enabled: boolean;
  last_used_at: string | null;
  last_used_ip: string | null;
  revoked_at: string | null;
  created_at: string;
}

export interface AdminTransactionRow {
  transaction_id: string;
  merchant_id: string;
  merchant_name: string;
  merchant_code: string | null;
  type: "collection" | "disbursement" | "payout" | "fee" | "refund" | "reversal" | "adjustment";
  reference: string;
  provider_reference: string | null;
  method: string;
  gross_amount: string;
  fee_amount: string;
  net_amount: string;
  currency: string;
  status: "successful" | "pending" | "processing" | "failed" | "reversed" | "cancelled";
  /** Merchant-wallet balance snapshot around this transaction's most recent
   * ledger posting. Null for rows created before this was captured, or with
   * no wallet-affecting leg — render as "Not available", never computed. */
  balance_before: string | null;
  balance_after: string | null;
  direction: "debit" | "credit" | null;
  /** The paying customer's number, read from the collection this
   * transaction belongs to. Null for anything that is not a collection,
   * and for a collection with no number recorded. */
  customer_phone: string | null;
  /** InfinityPay's payment id (collections.id) - the `collection_id` a
   * billing integration holds. Null for anything that is not a payment. */
  collection_id?: string | null;
  created_at: string;
}

export interface PlatformApiKeyRow {
  id: string;
  merchant_name: string;
  key_masked: string;
  environment: "Live" | "Sandbox";
  last_used_at: string;
  status: "Active" | "Revoked";
}

/** Inbound provider callback log (selcom_webhook_events) — not the outbound
 * merchant webhook deliveries table, which already has its own
 * merchant-scoped view (see lib/portal/types.ts's WebhookDelivery). */
export interface AdminWebhookEventRow {
  webhook_event_id: string;
  provider: string;
  event_type: string;
  reference: string;
  status: "received" | "processed" | "failed";
  processed_at: string | null;
  created_at: string;
  processing_error: string | null;
}

export interface FailedCallbackRow {
  id: string;
  provider: string;
  event_type: string;
  reference: string;
  received_at: string;
  error: string;
}

export interface UnmatchedTransactionRow {
  id: string;
  reference: string;
  provider: string;
  amount: string;
  received_at: string;
}

export interface DuplicateReferenceRow {
  id: string;
  reference: string;
  occurrences: number;
  first_seen: string;
  last_seen: string;
}

export interface ProviderCallbackLogRow {
  id: string;
  timestamp: string;
  provider: string;
  event: string;
  reference: string;
  http_status: number;
  match_status: "Matched" | "Failed" | "Unmatched" | "Duplicate";
}

export interface SettlementAccountRow {
  id: string;
  provider: string;
  account_reference: string;
  balance: string;
  last_settled_at: string;
  status: "Active" | "Under Review";
}

export interface KycReviewRow {
  id: string;
  merchant_name: string;
  document_type: string;
  submitted_at: string;
}

export interface ComplianceFlagRow {
  id: string;
  merchant_name: string;
  reason: string;
  flagged_at: string;
  risk_level: "High" | "Medium" | "Low";
}

export interface ProviderHealth {
  id: string;
  name: string;
  status: "operational" | "degraded" | "down";
  uptime_month: string;
  avg_response_ms: number | null;
}

export interface IncidentRow {
  id: string;
  provider: string;
  incident: string;
  start_time: string;
  duration: string;
  status: "Ongoing" | "Resolved";
}

export interface AuditLogRow {
  audit_id: string;
  actor: string | null;
  action: string;
  entity_type: string;
  entity_id: string | null;
  metadata: Record<string, unknown>;
  ip_address: string | null;
  created_at: string;
}

/** A "contact us" submission from the public marketing site (POST
 * /v1/public/inquiries) — read-only here, the CEO is notified by email
 * as each one arrives (see docs/email-delivery.md). */
export interface AdminInquiryRow {
  id: string;
  full_name: string;
  business_name: string | null;
  email: string;
  phone: string | null;
  message: string;
  source: string;
  created_at: string;
}

export interface SupportTicketRow {
  id: string;
  ticket_number: string;
  merchant_name: string;
  subject: string;
  priority: "Urgent" | "High" | "Medium" | "Low";
  status: "Open" | "Awaiting Merchant" | "Resolved" | "Closed";
  updated_at: string;
}

// --- Risk monitoring / document requests / disputes -------------------------

export type FraudRiskLevel = "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";
export type FraudAlertStatus = "OPEN" | "UNDER_REVIEW" | "DOCUMENTS_REQUESTED" | "CLEARED" | "ESCALATED" | "CLOSED";

export interface AdminFraudAlertRow {
  alert_id: string;
  merchant_id: string;
  merchant_name: string | null;
  merchant_code: string | null;
  transaction_id: string | null;
  customer_phone: string | null;
  rule_code: string;
  risk_level: FraudRiskLevel;
  reason: string;
  status: FraudAlertStatus;
  metadata: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export type DocumentRequestStatus = "PENDING" | "SUBMITTED" | "APPROVED" | "REJECTED";

export interface AdminDocumentRequestFile {
  id: string;
  document_label: string;
  original_filename: string;
  mime_type: string;
  size_bytes: number;
  signed_url: string | null;
  created_at: string;
}

export interface AdminDocumentRequestRow {
  request_id: string;
  merchant_id: string;
  merchant_name: string | null;
  merchant_code: string | null;
  transaction_id: string | null;
  alert_id: string | null;
  requested_documents: string[];
  reason: string;
  status: DocumentRequestStatus;
  due_date: string | null;
  created_at: string;
  updated_at: string;
  files: AdminDocumentRequestFile[];
}

export type DisputeStatus =
  | "SUBMITTED"
  | "MERCHANT_NOTIFIED"
  | "UNDER_REVIEW"
  | "REFUND_REQUESTED"
  | "REFUNDED"
  | "REJECTED"
  | "CLOSED";

export interface AdminDisputeRow {
  dispute_id: string;
  merchant_id: string | null;
  merchant_name: string | null;
  merchant_code: string | null;
  transaction_id: string | null;
  customer_name: string;
  customer_phone: string;
  customer_email: string | null;
  transaction_reference: string | null;
  amount: string | null;
  reason_category: string;
  description: string;
  status: DisputeStatus;
  evidence_files: Array<{ file_path: string; original_filename: string }>;
  created_at: string;
  updated_at: string;
}

export type RefundStatus = "REQUESTED" | "APPROVED" | "PROCESSING" | "SUCCESS" | "FAILED" | "CANCELLED";

export interface AdminRefundRow {
  id: string;
  dispute_id: string;
  transaction_id: string;
  merchant_id: string;
  amount: string;
  currency: string;
  status: RefundStatus;
  requested_by: "merchant" | "admin";
  provider_reference: string | null;
  created_at: string;
  updated_at: string;
}

export interface AdminNotificationRow {
  id: string;
  notification_type: string;
  title: string;
  body: string;
  related_resource_type: string | null;
  related_resource_id: string | null;
  is_read: boolean;
  created_at: string;
}

export interface AdminTeamMember {
  id: string;
  user_id: string;
  email: string | null;
  full_name: string | null;
  /** Always SUPER_ADMIN: platform_admins.role has a CHECK constraint that
   * permits nothing else. The Operations/Support tiers an older mock
   * displayed never existed. */
  role: string;
  /** null means this account has never signed in — a backup admin that is
   * unproven rather than merely new. */
  last_sign_in_at: string | null;
  created_at: string;
}

/** A merchant as a dropdown entry. Mirrors the backend's
 * AdminMerchantOptionResponse — deliberately a subset of Merchant, so a
 * filter list never pulls owner details it does not show. */
export interface MerchantOption {
  merchant_id: string;
  business_name: string;
  merchant_code: string | null;
}

/** One referral relationship, with its current commission attached.
 * GET /v1/admin/referrals. */
export interface AdminReferralRow {
  id: string;
  referrer_merchant_id: string;
  referrer_name: string | null;
  referrer_code: string | null;
  referred_merchant_id: string;
  referred_name: string | null;
  referred_code: string | null;
  referral_code_used: string;
  status: string;
  signup_at: string;
  referred_approved_at: string | null;
  referral_period_start_at: string | null;
  referral_period_end_at: string | null;
  qualification_volume_threshold: string;
  commission_rate_bps: number;
  minimum_payout_amount: string;
  currency: string;
  ineligible_reason: string | null;
  fraud_flag_reason: string | null;
  commission_id: string | null;
  commission_status: string | null;
  successful_volume: string | null;
  infinitypay_net_revenue: string | null;
  commission_amount: string | null;
  /** Whether this could be approved right now — the question a reviewer
   * is actually asking. */
  payout_eligible: boolean;
}

/** Counted across every referral, not the page received. */
export interface AdminReferralSummary {
  total_referrals: number;
  active_referrals: number;
  fraud_holds: number;
  awaiting_review: number;
  pending_review_amount: string;
  approved_unpaid_amount: string;
  paid_amount: string;
}

/** One outbound SMS to a MERCHANT — never to a payer. `recipient_phone`
 * arrives masked from the list endpoint (2557****5678); the backend keeps
 * the full number. */
export interface AdminSmsMessageRow {
  id: string;
  merchant_id: string;
  business_name: string | null;
  merchant_code: string | null;
  purpose: "welcome" | "withdrawal_complete" | "announcement" | "collection_alert";
  /** 'sent' means the gateway accepted it, NOT that a handset received it.
   * 'unknown' means we called the provider and never learned the outcome —
   * deliberately distinct from 'failed', which is safe to retry. */
  status:
    | "queued"
    | "sending"
    | "sent"
    | "pending"
    | "failed"
    | "skipped"
    | "unknown"
    | "cancelled";
  recipient_phone: string;
  body: string | null;
  skipped_reason: string | null;
  last_error: string | null;
  attempts: number | null;
  segments: number | null;
  credits_used: number | null;
  provider_ref: string | null;
  provider_status: string | null;
  reference: string | null;
  created_at: string;
  sent_at: string | null;
}

export interface AdminSmsOverview {
  enabled: boolean;
  sender_id: string | null;
  dispatch_interval_seconds: number;
  counts: Record<string, number>;
  oldest_waiting_at: string | null;
  queue_depth: number;
  provider_credits: number | null;
  recent_errors: { error: string; at: string }[];
  recent_skips: { reason: string; at: string }[];
}

export interface AdminSmsCampaignRow {
  id: string;
  title: string;
  body: string;
  status: "draft" | "sending" | "sent" | "cancelled";
  recipient_count: number;
  excluded_count: number;
  estimated_segments: number | null;
  estimated_credits: number | null;
  created_by: string | null;
  dispatched_by: string | null;
  dispatched_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface AdminSmsPreview {
  recipient_count: number;
  excluded_count: number;
  excluded: { merchant_id: string; business_name: string | null; merchant_code: string | null; reason: string }[];
  recipients: { merchant_id: string; business_name: string | null; merchant_code: string | null; phone: string }[];
  encoding: string;
  characters: number;
  segments_per_message: number;
  /** Our own figure from the rendered text, not a provider-confirmed
   * quote — labelled as an estimate wherever it is shown. Upesi SMS has
   * no quote or dry-run endpoint, so nothing can confirm it. */
  estimated_credits: number;
  /** Estimated credits × the estimate-only tariff. Never a price. */
  estimated_cost_tzs?: string;
  estimate_only: boolean;
}

export interface AdminSmsSettings {
  enabled: boolean;
  /** The two automatic messages, each switchable on its own. Collection
   * alerts are absent because they were retired, not switched off. */
  welcome_enabled?: boolean;
  withdrawal_enabled?: boolean;
  provider?: string;
  /** Estimate-only tariff. Configuration, never financial logic, never
   * confirmed by the provider. */
  credit_cost_tzs?: string;
  credit_cost_is_estimate?: boolean;
  sender_id: string | null;
  api_key_configured: boolean;
  /** Always false with Upesi: no documented delivery callback and no
   * status polling, so acceptance is never confirmed as delivery. */
  delivery_status_available?: boolean;
  dispatch_interval_seconds: number;
  rate_limit_per_minute: number;
  batch_size: number;
  announcement_batch_size: number;
  max_attempts: number;
  max_parts?: number;
  provider_credits: number | null;
}

/** One operational setting as the running API resolved it. */
export interface EffectiveSetting {
  value: string | number | boolean | null;
  /** "env" - something supplied it. "default" - nothing did. */
  source: "env" | "default";
}

export interface EffectiveSettingsReport {
  settings: Record<string, EffectiveSetting>;
}

/** One merchant's payout access, as Super Admin → Payouts shows it.
 *
 * `fee_percentage` null means no negotiated rate — this merchant pays
 * the platform tariff. Reported as null rather than resolved to the
 * tariff's number so the screen can say "standard" instead of showing a
 * figure an operator would read as this merchant's own deal. */
export interface AdminPayoutAccessRow {
  merchant_id: string;
  business_name: string | null;
  merchant_code: string | null;
  enabled: boolean;
  sandbox_enabled: boolean;
  live_enabled: boolean;
  paused: boolean;
  paused_reason: string | null;
  per_payout_limit_tzs: string | null;
  daily_limit_tzs: string | null;
  fee_flat_tzs: string | null;
  fee_percentage: string | null;
  /** When the merchant asked for access. Null means they never asked —
   * which is not the same as having been refused. */
  access_requested_at: string | null;
  version: number;
  updated_at: string | null;
  wallet_available: string;
  wallet_reserved: string;
  wallet_environment: string;
}

export interface AdminPayoutTariff {
  percentage_fee: string;
  flat_fee: string;
  version: number;
  updated_at: string | null;
}

export interface AdminPayoutRow {
  id: string;
  merchant_id: string;
  business_name: string | null;
  merchant_code: string | null;
  environment: string;
  status: string;
  amount: string;
  fee_amount: string;
  total_debit: string;
  currency: string;
  failure_code: string | null;
  failure_reason: string | null;
  /** The provider took it, so it may have been paid. Releasing is refused. */
  provider_acknowledged: boolean;
  dispatch_attempts: number;
  created_at: string;
  completed_at: string | null;
}

export interface AdminProviderHealth {
  environment: string;
  reachable: boolean;
  detail: string;
  checked_at: string;
}

// --- Webhook endpoint review (Super Admin) ------------------------------

export type WebhookReviewState =
  | "unreviewed"
  | "legitimate_confirmed"
  | "needs_more_information"
  | "escalated";

/** What the API is willing to say about a merchant's webhook endpoint.
 * Deliberately has no field for the full URL: `endpoint_display` is
 * scheme + host + redacted path, and the booleans say what was removed. */
export interface AdminWebhookEndpointView {
  configured: boolean;
  endpoint_display: string | null;
  scheme: string | null;
  host: string | null;
  path: string | null;
  had_credentials: boolean;
  had_query: boolean;
  had_fragment: boolean;
  redacted_segments: number;
  unparseable: boolean;
  has_signing_secret: boolean;
  updated_at: string | null;
}

export interface AdminWebhookEndpointRow {
  merchant_id: string;
  merchant_code: string | null;
  business_name: string;
  account_status: string | null;
  kyc_status: string | null;
  endpoint: AdminWebhookEndpointView;
  last_delivery: { status: string | null; response_code: number | null; at: string | null } | null;
  review_state: WebhookReviewState;
  review_note: string | null;
  reviewed_by: string | null;
  reviewed_by_name: string | null;
  reviewed_at: string | null;
}

// --- Platform health (GET /v1/admin/platform-health) ----------------------
// Aggregates only. Every section carries its own evidence and checked time;
// "unknown" / "not_configured" / "insufficient_data" mean there is no
// evidence, never that things are fine.

export interface HealthSection {
  status: string;
  evidence?: string;
  checked_at?: string;
  [key: string]: unknown;
}

export interface HealthWorker extends HealthSection {
  name: string;
  last_heartbeat_at?: string;
  heartbeat_age_seconds?: number;
}

export interface HealthOperator {
  name: string;
  status: "operating_normally" | "elevated_failures" | "insufficient_data";
  attempts: number;
  finished: number;
  successful: number;
  failed_provider_side: number;
  failed_customer_side: number;
  failed_other: number;
  pending: number;
  provider_failure_rate: number | null;
}

export interface AdminPlatformHealth {
  generated_at: string;
  window_minutes: number;
  api: HealthSection;
  database: HealthSection & { latency_ms?: number };
  workers: HealthWorker[];
  webhook_delivery: HealthSection & {
    sample_size?: number;
    delivered?: number;
    pending_or_retrying?: number;
    failed_after_all_attempts?: number;
  };
  reconciliation: HealthSection & { unresolved_payments?: number; reconciliation_scheduled?: boolean };
  providers: HealthSection & {
    basis: string;
    official_status: string;
    official_status_note: string;
    minimum_sample: number;
    sample_size?: number;
    latest_payment_at?: string | null;
    operators: HealthOperator[];
    selcom_circuit_breaker?: { state: string; consecutive_failures: number; failure_threshold: number; scope: string };
  };
  route_controls: { available: boolean; note: string };
}
