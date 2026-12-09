"use server";

import { revalidatePath } from "next/cache";

import {
  AI_MAX_MESSAGE_CHARS,
  AI_MAX_MESSAGES,
  type AiChatMessage,
  type AiBriefing,
  type AiChatReply,
} from "@/lib/ai/types";
import { isLanguageChoice, type AiLanguageChoice } from "@/lib/ai/i18n";

import {
  activateCollectionPricingRule,
  addRiskAlertNote,
  approveDocumentRequest,
  approveIpAllowlistEntry,
  approveMerchantOnboarding,
  approveWithdrawal,
  createMerchantCollectionPricingRule,
  createMerchantPricingRule,
  createPlatformFallbackCollectionPricingRule,
  createPlatformFallbackPricingRule,
  deactivateCollectionPricingRule,
  deactivatePricingRule,
  reconcilePendingWithdrawals,
  refreshWithdrawalStatus,
  retryWithdrawalPayout,
  confirmMerchantEmail,
  correctMerchantContactEmail,
  resendMerchantVerification,
  createAdminPayoutAccess,
  dismissAdminPayoutRequest,
  releaseAdminPayout,
  setAdminPayoutFee,
  setAdminPayoutLive,
  setAdminPayoutPause,
  setAdminPayoutSandbox,
  updateAdminPayoutTariff,
  createAdminSmsCampaign,
  deleteAdminSmsCampaign,
  dryRunAdminSms,
  duplicateAdminSmsCampaign,
  getAdminMerchantNotificationSettings,
  previewAdminSms,
  retryAdminSmsMessage,
  sendAdminSmsCampaign,
  updateAdminSmsCampaign,
  updateAdminWebhookEndpointReview,
  reinstateMerchantApiAccess,
  rejectDocumentRequest,
  rejectIpAllowlistEntry,
  rejectWithdrawal,
  requestDocumentsForAlert,
  requestInfoWithdrawal,
  requestRefundForDispute,
  revokeAdminApiKey,
  suspendMerchantApiAccess,
  updateAdminMerchantNotificationSettings,
  updateCollectionPricingRule,
  updateDisputeStatus,
  updateMerchantStatus,
  updatePricingRule,
  updateRefundStatus,
  updateRiskAlertStatus,
  updateWithdrawalAutomationPolicy,
  AdminApiError,
  askAdminInfinityAi,
  getAdminAiBriefing,
  type CollectionPricingRuleInput,
  type PricingRuleInput,
} from "./live-api";
import {
  EMPTY_POLICY_STATE,
  type MerchantAccountStatus,
  type PolicyActionState,
  type WebhookReviewState,
} from "./types";

export interface MerchantActionState {
  error: string | null;
  /** true once a submit completed successfully — drives the inline
   * confirmation in merchants-table.tsx. */
  ok: boolean;
  message: string | null;
}

/** Same silent-failure fix as runWithdrawalAction below (reported: "When I
 * click this button is not showing anything"). Approve/Suspend/Reactivate
 * in the Businesses table were bare `<form action>`: the audit log proved
 * Suspend had fired four times, but the row only changed after the
 * revalidated page came back, and a failed request threw straight out of
 * the action with nothing rendered. Either way the button looked dead. */
async function runMerchantAction(run: () => Promise<string>): Promise<MerchantActionState> {
  let message: string;
  try {
    message = await run();
  } catch (err) {
    return {
      error: err instanceof Error ? err.message : "Something went wrong. Try again.",
      ok: false,
      message: null,
    };
  }
  revalidatePath("/super-admin/merchants");
  return { error: null, ok: true, message };
}

export async function approveMerchantAction(merchantId: string): Promise<MerchantActionState> {
  return runMerchantAction(async () => {
    await approveMerchantOnboarding(merchantId);
    return "Approved — the business can trade.";
  });
}

const MERCHANT_STATUS_DONE: Record<MerchantAccountStatus, string> = {
  active: "Reactivated.",
  pending: "Set back to pending.",
  suspended: "Suspended — logins, payment links, invoices, API keys and withdrawals are blocked.",
  closed: "Closed.",
};

export async function setMerchantStatusAction(
  merchantId: string,
  status: MerchantAccountStatus,
): Promise<MerchantActionState> {
  return runMerchantAction(async () => {
    await updateMerchantStatus(merchantId, status);
    return MERCHANT_STATUS_DONE[status];
  });
}

/** Fix a mistyped signup email instead of the merchant creating a second
 * account. Every duplicate business in production was one merchant who
 * mistyped their address, never got the verification link, and signed up
 * again - signup now refuses that second attempt, so this is the way out.
 * The new address stays unverified until the merchant clicks the link. */
export async function correctMerchantContactEmailAction(
  merchantId: string,
  email: string,
): Promise<MerchantActionState> {
  const trimmed = email.trim();
  if (!trimmed || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(trimmed)) {
    return { error: "Enter a valid email address.", ok: false, message: null };
  }
  return runMerchantAction(async () => {
    await correctMerchantContactEmail(merchantId, trimmed);
    return `Email changed to ${trimmed}. A verification link has been sent there.`;
  });
}

/** Send another verification link to the address already on file.
 *
 * The safe one, and the one to try first. Nine live businesses were
 * stranded unable to sign in because the only resend on the platform is
 * self-service, reached from a "check your email" screen a merchant who
 * closed the tab weeks ago cannot get back to. */
export async function resendMerchantVerificationAction(
  merchantId: string,
): Promise<MerchantActionState> {
  return runMerchantAction(async () => {
    await resendMerchantVerification(merchantId);
    return "Verification link sent. They still need to click it to sign in.";
  });
}

/** Mark the login email verified without the merchant clicking a link.
 *
 * The override. For an account stranded despite a correct address -
 * links sent repeatedly, none clicked, the business already approved
 * and KYC verified by a person. Audited with the address in full,
 * because the mistake that matters is confirming the WRONG one. */
export async function confirmMerchantEmailAction(
  merchantId: string,
): Promise<MerchantActionState> {
  return runMerchantAction(async () => {
    const state = await confirmMerchantEmail(merchantId);
    if (state.already_confirmed) {
      // Pressing this on a working account is not an error, but saying
      // "they can sign in now" is a lie about what just happened and
      // points the operator at the wrong thing. Verification is not
      // what is keeping this merchant out.
      return `Already verified${confirmedOn(state.email_confirmed_at)} — nothing changed. If they still can't sign in it's the password, not the email: send them a reset.`;
    }
    return "Email marked verified. They can sign in now.";
  });
}

/** " on 26 Nov 2026", or "" when the timestamp is unusable. The date is
 * the part that resolves it: an address confirmed weeks ago is a
 * different situation from one confirmed a minute ago, and the operator
 * cannot tell them apart from the button alone.
 *
 * The time zone is stated, not inherited. This runs as a Server Action,
 * so an unqualified toLocaleDateString formats in the *server's* zone -
 * UTC on Railway - and would show a Tanzanian operator the wrong day
 * for anything confirmed between 21:00 and midnight UTC. That three
 * hour gap has produced a real bug on this platform three times; dates
 * shown to a person here are Tanzanian days. */
function confirmedOn(timestamp: string | null): string {
  if (!timestamp) return "";
  const at = new Date(timestamp);
  if (Number.isNaN(at.getTime())) return "";
  return ` on ${at.toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "Africa/Dar_es_Salaam",
  })}`;
}

// --- Super Admin SMS ---------------------------------------------------

export interface SmsActionState {
  error: string | null;
  ok: boolean;
  message: string | null;
}

const SMS_IDLE: SmsActionState = { error: null, ok: false, message: null };

async function runSmsAction(run: () => Promise<string>): Promise<SmsActionState> {
  let message: string;
  try {
    message = await run();
  } catch (err) {
    return { error: err instanceof Error ? err.message : "Something went wrong. Try again.", ok: false, message: null };
  }
  revalidatePath("/super-admin/sms");
  return { error: null, ok: true, message };
}

/** Saves a draft. Sends nothing — that is the entire point of drafts. */
export async function saveSmsDraftAction(input: {
  title: string;
  body: string;
  merchantIds: string[] | null;
}): Promise<SmsActionState> {
  return runSmsAction(async () => {
    await createAdminSmsCampaign({
      title: input.title,
      body: input.body,
      merchant_ids: input.merchantIds,
    });
    return "Draft saved. Nothing has been sent.";
  });
}

export async function updateSmsDraftAction(
  campaignId: string,
  input: { title: string; body: string; merchantIds: string[] | null },
): Promise<SmsActionState> {
  return runSmsAction(async () => {
    await updateAdminSmsCampaign(campaignId, {
      title: input.title,
      body: input.body,
      merchant_ids: input.merchantIds,
    });
    return "Draft updated. Nothing has been sent.";
  });
}

export async function duplicateSmsDraftAction(campaignId: string): Promise<SmsActionState> {
  return runSmsAction(async () => {
    await duplicateAdminSmsCampaign(campaignId);
    return "Copied to a new draft.";
  });
}

export async function deleteSmsDraftAction(campaignId: string): Promise<SmsActionState> {
  return runSmsAction(async () => {
    await deleteAdminSmsCampaign(campaignId);
    return "Draft deleted.";
  });
}

/** The only action here that can cause an SMS to be sent. The backend
 * refuses a second send, so a double-click reports a conflict rather than
 * quietly queueing a second round. */
export async function sendSmsCampaignAction(campaignId: string): Promise<SmsActionState> {
  return runSmsAction(async () => {
    const campaign = await sendAdminSmsCampaign(campaignId);
    return `Queued for ${campaign.recipient_count} merchant${campaign.recipient_count === 1 ? "" : "s"}.`;
  });
}

export async function retrySmsMessageAction(messageId: string): Promise<SmsActionState> {
  return runSmsAction(async () => {
    await retryAdminSmsMessage(messageId);
    return "Requeued.";
  });
}

export async function dryRunSmsAction(input: { body: string; merchantIds: string[] | null }) {
  return dryRunAdminSms({ body: input.body, merchant_ids: input.merchantIds });
}

export async function previewSmsAction(input: { body: string; merchantIds: string[] | null }) {
  return previewAdminSms({ body: input.body, merchant_ids: input.merchantIds });
}

export async function revokeAdminApiKeyAction(apiKeyId: string) {
  await revokeAdminApiKey(apiKeyId);
  revalidatePath("/super-admin/api-keys");
}

export async function suspendMerchantApiAccessAction(merchantId: string) {
  await suspendMerchantApiAccess(merchantId);
  revalidatePath(`/super-admin/merchants/${merchantId}`);
}

export async function reinstateMerchantApiAccessAction(merchantId: string) {
  await reinstateMerchantApiAccess(merchantId);
  revalidatePath(`/super-admin/merchants/${merchantId}`);
}

export async function approveIpAllowlistEntryAction(entryId: string, merchantId: string) {
  await approveIpAllowlistEntry(entryId);
  revalidatePath(`/super-admin/merchants/${merchantId}`);
}

export async function rejectIpAllowlistEntryAction(entryId: string, merchantId: string) {
  await rejectIpAllowlistEntry(entryId);
  revalidatePath(`/super-admin/merchants/${merchantId}`);
}

export interface WithdrawalActionState {
  error: string | null;
  /** true once a submit completed successfully — drives the inline
   * confirmation in withdrawals-table.tsx. */
  ok: boolean;
  /** Optional success detail, e.g. the reconcile summary. */
  message: string | null;
}

/** Same silent-failure fix as runPricingRuleAction / runRiskAlertAction
 * (reported: "Reconcile Pending button is not working"). Every action in
 * the Withdrawal Approval Queue was a bare `<form action>` — a successful
 * Approve/Reject just revalidated with no confirmation, and a failed
 * request (an API 5xx, a stale-status 409, …) threw straight out with
 * nothing shown, so on an approval screen you couldn't tell whether the
 * money moved. Threading state through useActionState fixes both. */
async function runWithdrawalAction(run: () => Promise<string | void>): Promise<WithdrawalActionState> {
  let message: string | void;
  try {
    message = await run();
  } catch (err) {
    return { error: err instanceof Error ? err.message : "Something went wrong. Try again.", ok: false, message: null };
  }
  revalidatePath("/super-admin/withdrawals");
  return { error: null, ok: true, message: message ?? null };
}

/** Saving the automation policy. PolicyActionState and
 * EMPTY_POLICY_STATE live in ./types because this file is "use server"
 * and such a module may export only async functions. */
export async function saveWithdrawalAutomationPolicyAction(
  _prevState: PolicyActionState | null,
  formData: FormData,
): Promise<PolicyActionState> {
  const enabled = formData.get("enabled") === "on" || formData.get("enabled") === "true";
  // Kept as text the whole way. Trimmed only, never parsed: Number()
  // here would turn "100000.10" into a float and hand the backend a
  // different limit than the operator typed.
  const maxAmountTzs = String(formData.get("max_amount_tzs") ?? "").trim();
  const merchantRolling24hLimitTzs = String(formData.get("merchant_rolling_24h_limit_tzs") ?? "").trim();
  const version = Number(formData.get("version"));
  const confirm = formData.get("confirm") === "true";

  if (!maxAmountTzs || !merchantRolling24hLimitTzs) {
    return { ...EMPTY_POLICY_STATE, error: "Enter both limits." };
  }
  if (!Number.isInteger(version) || version < 1) {
    // The page could not have rendered a form without a version, so this
    // means the policy failed to load. Saving against a guessed version
    // is exactly what the version check exists to prevent.
    return {
      ...EMPTY_POLICY_STATE,
      error: "Couldn't tell which version of the policy you were editing. Reload the page and try again.",
    };
  }

  try {
    const policy = await updateWithdrawalAutomationPolicy({
      enabled,
      maxAmountTzs,
      merchantRolling24hLimitTzs,
      version,
      confirm,
    });
    revalidatePath("/super-admin/withdrawals");
    return {
      error: null,
      ok: true,
      conflict: false,
      policy,
      message: policy.automation_active
        ? "Saved. Automatic processing is ON."
        : "Saved. Every withdrawal requires manual approval.",
    };
  } catch (err) {
    const code = err instanceof AdminApiError ? err.code : undefined;
    return {
      ...EMPTY_POLICY_STATE,
      conflict: code === "conflict",
      error:
        err instanceof Error ? err.message : "Couldn't save the policy. Nothing was changed. Try again.",
    };
  }
}

// The approve/refresh/reconcile actions don't read the form body, so they
// omit the (prevState, formData) params useActionState would pass — a
// shorter function is still assignable to the longer callback type.
export async function approveWithdrawalAction(withdrawalId: string): Promise<WithdrawalActionState> {
  return runWithdrawalAction(async () => {
    await approveWithdrawal(withdrawalId);
    return "Approved — sent to the provider.";
  });
}

export async function rejectWithdrawalAction(
  withdrawalId: string,
  _prevState: WithdrawalActionState | null,
  formData: FormData,
): Promise<WithdrawalActionState> {
  const rejectionReason = String(formData.get("rejection_reason") ?? "").trim();
  if (!rejectionReason) return { error: "Enter a reason for rejecting this withdrawal.", ok: false, message: null };
  return runWithdrawalAction(async () => {
    await rejectWithdrawal(withdrawalId, rejectionReason);
    return "Withdrawal rejected.";
  });
}

export async function requestInfoWithdrawalAction(
  withdrawalId: string,
  _prevState: WithdrawalActionState | null,
  formData: FormData,
): Promise<WithdrawalActionState> {
  const message = String(formData.get("message") ?? "").trim();
  if (!message) return { error: "Enter what you need from the merchant.", ok: false, message: null };
  const requestedDocuments = String(formData.get("requested_documents") ?? "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  return runWithdrawalAction(async () => {
    await requestInfoWithdrawal(withdrawalId, { message, requestedDocuments });
    return "Information requested from the merchant.";
  });
}

export async function refreshWithdrawalStatusAction(withdrawalId: string): Promise<WithdrawalActionState> {
  return runWithdrawalAction(async () => {
    await refreshWithdrawalStatus(withdrawalId);
    return "Status refreshed.";
  });
}

export async function retryWithdrawalPayoutAction(withdrawalId: string): Promise<WithdrawalActionState> {
  return runWithdrawalAction(async () => {
    await retryWithdrawalPayout(withdrawalId);
    return "Retried — sent to the provider again.";
  });
}

export async function reconcilePendingWithdrawalsAction(): Promise<WithdrawalActionState> {
  return runWithdrawalAction(async () => {
    const summary = await reconcilePendingWithdrawals();
    return `Checked ${summary.checked} · resolved ${summary.resolved} · still pending ${summary.still_pending}.`;
  });
}

// --- Risk monitoring ---------------------------------------------------------

export interface RiskAlertActionState {
  error: string | null;
  /** true once a submit has completed successfully — drives the inline
   * "Updated" confirmation in risk-monitoring-table.tsx. A "use server"
   * module can only export async functions, so the matching idle value
   * ({ error: null, ok: false }) is declared in that component, not here. */
  ok: boolean;
}

/** Same silent-failure fix as runPricingRuleAction above (reported:
 * "Update Status button is not responsive"). These forms were bare
 * `<form action={fn.bind(...)}>` — on success they showed nothing, and a
 * failed request (non-2xx from the API) threw straight out of the action
 * with no error boundary, so the form just sat there. Threading state
 * through useActionState gives the admin a pending state, an "Updated"
 * confirmation, and a visible error. */
async function runRiskAlertAction(
  run: () => Promise<unknown>,
  ...extraPaths: string[]
): Promise<RiskAlertActionState> {
  try {
    await run();
  } catch (err) {
    return { error: err instanceof Error ? err.message : "Something went wrong. Try again.", ok: false };
  }
  revalidatePath("/super-admin/risk-monitoring");
  for (const path of extraPaths) revalidatePath(path);
  return { error: null, ok: true };
}

export async function updateRiskAlertStatusAction(
  alertId: string,
  _prevState: RiskAlertActionState | null,
  formData: FormData,
): Promise<RiskAlertActionState> {
  const status = String(formData.get("status") ?? "");
  if (!status) return { error: "Pick a status first.", ok: false };
  return runRiskAlertAction(() => updateRiskAlertStatus(alertId, status));
}

export async function addRiskAlertNoteAction(
  alertId: string,
  _prevState: RiskAlertActionState | null,
  formData: FormData,
): Promise<RiskAlertActionState> {
  const note = String(formData.get("note") ?? "").trim();
  if (!note) return { error: "Enter a note first.", ok: false };
  return runRiskAlertAction(() => addRiskAlertNote(alertId, note));
}

export async function requestDocumentsForAlertAction(
  alertId: string,
  _prevState: RiskAlertActionState | null,
  formData: FormData,
): Promise<RiskAlertActionState> {
  const requestedDocuments = String(formData.get("requested_documents") ?? "")
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  const reason = String(formData.get("reason") ?? "").trim();
  if (requestedDocuments.length === 0 || !reason) {
    return { error: "Enter at least one document and a reason.", ok: false };
  }
  return runRiskAlertAction(
    () => requestDocumentsForAlert(alertId, { requested_documents: requestedDocuments, reason }),
    "/super-admin/document-requests",
  );
}

// --- Document requests -------------------------------------------------------

export async function approveDocumentRequestAction(requestId: string) {
  await approveDocumentRequest(requestId);
  revalidatePath("/super-admin/document-requests");
}

export async function rejectDocumentRequestAction(requestId: string) {
  await rejectDocumentRequest(requestId);
  revalidatePath("/super-admin/document-requests");
}

// --- Disputes ------------------------------------------------------------------

export async function updateDisputeStatusAction(disputeId: string, formData: FormData) {
  const status = String(formData.get("status") ?? "");
  if (!status) return;
  const note = String(formData.get("note") ?? "").trim() || undefined;
  await updateDisputeStatus(disputeId, status, note);
  revalidatePath("/super-admin/disputes");
}

export async function requestRefundForDisputeAction(disputeId: string, formData: FormData) {
  const amount = String(formData.get("amount") ?? "").trim();
  if (!amount) return;
  await requestRefundForDispute(disputeId, amount);
  revalidatePath("/super-admin/disputes");
}

export async function updateRefundStatusAction(disputeId: string, formData: FormData) {
  const status = String(formData.get("status") ?? "");
  if (!status) return;
  await updateRefundStatus(disputeId, status);
  revalidatePath("/super-admin/disputes");
}

// --- Pricing rules -------------------------------------------------------------

function pricingRuleInputFromFormData(formData: FormData): PricingRuleInput {
  const get = (key: string) => {
    const value = String(formData.get(key) ?? "").trim();
    return value ? value : undefined;
  };
  return {
    channel: get("channel") ?? null,
    destination_code: get("destination_code") ?? null,
    percentage_fee: get("percentage_fee") ?? "0",
    flat_fee: get("flat_fee") ?? "0",
    minimum_fee: get("minimum_fee") ?? null,
    maximum_fee: get("maximum_fee") ?? null,
    processor_fee_flat: get("processor_fee_flat") ?? "0",
    processor_fee_pass_through: formData.get("processor_fee_pass_through") === "on",
    effective_from: get("effective_from") ?? null,
    effective_to: get("effective_to") ?? null,
    label: get("label") ?? null,
  };
}

export interface PricingRuleActionState {
  error: string | null;
}

/** A failed create/save previously threw straight out of the form
 * action with nothing to show for it — apiWrite's error still reaches
 * the browser console, but the form itself just sits there looking like
 * the button did nothing (reported: "Save Changes is not clickable").
 * Catching here and returning the message via useActionState (see
 * pricing-rules-view.tsx's RuleEditForm/RuleCreateForm) makes a real
 * failure (a validation rule like maximum_fee < minimum_fee, a network
 * error, ...) visible instead of silent. */
async function runPricingRuleAction(run: () => Promise<unknown>): Promise<PricingRuleActionState> {
  try {
    await run();
  } catch (err) {
    return { error: err instanceof Error ? err.message : "Couldn't save this pricing rule. Try again." };
  }
  revalidatePath("/super-admin/pricing-rules");
  return { error: null };
}

export async function createMerchantPricingRuleAction(
  merchantId: string,
  _prevState: PricingRuleActionState | null,
  formData: FormData,
): Promise<PricingRuleActionState> {
  return runPricingRuleAction(() => createMerchantPricingRule(merchantId, pricingRuleInputFromFormData(formData)));
}

export async function createPlatformFallbackPricingRuleAction(
  _prevState: PricingRuleActionState | null,
  formData: FormData,
): Promise<PricingRuleActionState> {
  return runPricingRuleAction(() => createPlatformFallbackPricingRule(pricingRuleInputFromFormData(formData)));
}

export async function updatePricingRuleAction(
  ruleId: string,
  _prevState: PricingRuleActionState | null,
  formData: FormData,
): Promise<PricingRuleActionState> {
  return runPricingRuleAction(() => updatePricingRule(ruleId, pricingRuleInputFromFormData(formData)));
}

export async function deactivatePricingRuleAction(ruleId: string) {
  await deactivatePricingRule(ruleId);
  revalidatePath("/super-admin/pricing-rules");
}

// --- Collection pricing rules ---------------------------------------------------

function collectionPricingRuleInputFromFormData(formData: FormData): CollectionPricingRuleInput {
  const get = (key: string) => {
    const value = String(formData.get(key) ?? "").trim();
    return value ? value : undefined;
  };
  return {
    channel: get("channel") ?? null,
    percentage_fee: get("percentage_fee") ?? "0",
    // flat_fee/minimum_fee/maximum_fee have no input in RuleFields
    // anymore (collection-pricing-rules-view.tsx) — left as `undefined`
    // (not defaulted to "0"/null) so JSON.stringify drops them from the
    // request body entirely. On create, the backend's own Pydantic
    // defaults apply (flat_fee=0, min/max=null); on update, PATCH's
    // exclude_unset=True then leaves whatever a rule already has
    // untouched, rather than silently resetting it to 0/null on every
    // edit through this simplified form.
    flat_fee: get("flat_fee"),
    minimum_fee: get("minimum_fee"),
    maximum_fee: get("maximum_fee"),
    effective_from: get("effective_from") ?? null,
    effective_to: get("effective_to") ?? null,
    label: get("label") ?? null,
    notes: get("notes") ?? null,
  };
}

export type CollectionPricingRuleActionState = PricingRuleActionState;

async function runCollectionPricingRuleAction(run: () => Promise<unknown>): Promise<CollectionPricingRuleActionState> {
  try {
    await run();
  } catch (err) {
    return { error: err instanceof Error ? err.message : "Couldn't save this collection pricing rule. Try again." };
  }
  revalidatePath("/super-admin/pricing-rules");
  return { error: null };
}

export async function createMerchantCollectionPricingRuleAction(
  merchantId: string,
  _prevState: CollectionPricingRuleActionState | null,
  formData: FormData,
): Promise<CollectionPricingRuleActionState> {
  return runCollectionPricingRuleAction(() =>
    createMerchantCollectionPricingRule(merchantId, collectionPricingRuleInputFromFormData(formData)),
  );
}

export async function createPlatformFallbackCollectionPricingRuleAction(
  _prevState: CollectionPricingRuleActionState | null,
  formData: FormData,
): Promise<CollectionPricingRuleActionState> {
  return runCollectionPricingRuleAction(() =>
    createPlatformFallbackCollectionPricingRule(collectionPricingRuleInputFromFormData(formData)),
  );
}

export async function updateCollectionPricingRuleAction(
  ruleId: string,
  _prevState: CollectionPricingRuleActionState | null,
  formData: FormData,
): Promise<CollectionPricingRuleActionState> {
  return runCollectionPricingRuleAction(() =>
    updateCollectionPricingRule(ruleId, collectionPricingRuleInputFromFormData(formData)),
  );
}

export async function deactivateCollectionPricingRuleAction(ruleId: string) {
  await deactivateCollectionPricingRule(ruleId);
  revalidatePath("/super-admin/pricing-rules");
}

export async function activateCollectionPricingRuleAction(ruleId: string) {
  await activateCollectionPricingRule(ruleId);
  revalidatePath("/super-admin/pricing-rules");
}

// --- Notification settings (Super Admin editing a merchant's own) --------------

export type NotificationSettingsActionState = PricingRuleActionState;

export async function updateAdminMerchantNotificationSettingsAction(
  merchantId: string,
  _prevState: NotificationSettingsActionState | null,
  formData: FormData,
): Promise<NotificationSettingsActionState> {
  const get = (key: string) => {
    const value = String(formData.get(key) ?? "").trim();
    return value ? value : null;
  };
  try {
    await updateAdminMerchantNotificationSettings(merchantId, {
      primary_notification_email: get("primary_notification_email"),
      secondary_notification_email: get("secondary_notification_email"),
      collection_notifications_enabled: formData.get("collection_notifications_enabled") === "on",
      // Only ever one of the two the select offers. Anything else is
      // refused by the backend and by a CHECK constraint, so a tampered
      // form cannot store a frequency the sweep would not recognise.
      collection_notification_frequency:
        formData.get("collection_notification_frequency") === "daily_summary"
          ? "daily_summary"
          : "per_payment",
      // Super Admin is how SMS is enabled merchant by merchant during
      // rollout, so this form has to carry it. Sent explicitly rather
      // than omitted, because the form knows the real state of both
      // checkboxes — omitting would mean "leave unchanged" and the
      // operator would not be able to turn anything off.
      collection_sms_enabled: formData.get("collection_sms_enabled") === "on",
      sms_notification_phone: String(formData.get("sms_notification_phone") ?? "").trim(),
    });
  } catch (err) {
    return { error: err instanceof Error ? err.message : "Couldn't save notification settings. Try again." };
  }
  revalidatePath(`/super-admin/merchants/${merchantId}`);
  return { error: null };
}

/** The Collection-emails switch in Super Admin → Notifications → Email.
 *
 * Deliberately narrow: it changes `collection_notifications_enabled` and
 * nothing else.
 *
 * The two addresses are re-read here rather than posted from the
 * browser. The PATCH body is a whole-record shape — an absent
 * primary_notification_email is stored as NULL, it is not left alone —
 * so a toggle that did not carry them would silently wipe a merchant's
 * configured recipients. Reading them server-side also means a table the
 * operator rendered ten minutes ago cannot overwrite an address someone
 * changed in between, and that a tampered client cannot use this action
 * to rewrite addresses it was never shown.
 *
 * Frequency and the SMS fields are omitted on purpose: the backend reads
 * an absent field as "leave unchanged", so this switch can never move a
 * merchant onto a daily digest or silence their SMS alerts as a side
 * effect.
 */
export async function setCollectionEmailsEnabledAction(
  merchantId: string,
  enabled: boolean,
): Promise<{ error: string | null }> {
  try {
    const current = await getAdminMerchantNotificationSettings(merchantId);
    // Null here is a network/auth failure, not "never configured" — the
    // backend creates a default row on read. Saving anyway would post
    // two nulls over whatever is really stored.
    if (!current) {
      return { error: "Couldn't read this business's current settings, so nothing was changed. Try again." };
    }
    await updateAdminMerchantNotificationSettings(merchantId, {
      primary_notification_email: current.primary_notification_email ?? null,
      secondary_notification_email: current.secondary_notification_email ?? null,
      collection_notifications_enabled: enabled,
    });
  } catch (err) {
    return {
      error: err instanceof Error ? err.message : "Couldn't change collection emails. Try again.",
    };
  }
  revalidatePath("/super-admin/notifications/email");
  revalidatePath(`/super-admin/merchants/${merchantId}`);
  return { error: null };
}

// --- Super Admin payouts -----------------------------------------------

export interface PayoutActionState {
  error: string | null;
}

const PAYOUTS_PATH = "/super-admin/payouts";

async function runPayoutAction(work: () => Promise<unknown>): Promise<PayoutActionState> {
  try {
    await work();
  } catch (err) {
    // The backend's own message, not a generic one. A 409 here means
    // "someone else changed this, re-read" and a 422 means the
    // acknowledgement was missing - both are things the operator needs
    // to read rather than a flat "try again".
    return { error: err instanceof Error ? err.message : "Couldn't apply that change. Try again." };
  }
  revalidatePath(PAYOUTS_PATH);
  return { error: null };
}

export async function setPayoutSandboxAction(
  merchantId: string,
  enabled: boolean,
  version: number,
): Promise<PayoutActionState> {
  return runPayoutAction(() =>
    setAdminPayoutSandbox(merchantId, { sandbox_enabled: enabled, version }),
  );
}

/** Turning live ON sends `acknowledge: true`, which the backend demands.
 * The acknowledgement the operator actually gives is the confirmation in
 * the UI; this flag is what stops the request being forgeable by
 * replaying the sandbox call. Turning live OFF sends nothing extra -
 * withdrawing access must never be harder than granting it. */
export async function setPayoutLiveAction(
  merchantId: string,
  enabled: boolean,
  version: number,
): Promise<PayoutActionState> {
  return runPayoutAction(() =>
    setAdminPayoutLive(
      merchantId,
      enabled ? { live_enabled: true, version, acknowledge: true } : { live_enabled: false, version },
    ),
  );
}

export async function setPayoutPauseAction(
  merchantId: string,
  paused: boolean,
  version: number,
  reason: string | null,
): Promise<PayoutActionState> {
  return runPayoutAction(() => setAdminPayoutPause(merchantId, { paused, version, reason }));
}

/** Both fields null is the instruction "charge them the platform
 * tariff", not an omission - which is why this action takes them
 * explicitly rather than skipping undefined values. */
export async function setPayoutFeeAction(
  merchantId: string,
  version: number,
  feePercentage: string | null,
  feeFlat: string | null,
): Promise<PayoutActionState> {
  return runPayoutAction(() =>
    setAdminPayoutFee(merchantId, {
      version,
      fee_percentage: feePercentage,
      fee_flat_tzs: feeFlat,
    }),
  );
}

export async function updatePayoutTariffAction(
  percentage: string,
  flat: string,
  version: number,
): Promise<PayoutActionState> {
  return runPayoutAction(() =>
    updateAdminPayoutTariff({ percentage_fee: percentage, flat_fee: flat, version }),
  );
}

export async function createPayoutAccessAction(merchantId: string): Promise<PayoutActionState> {
  return runPayoutAction(() => createAdminPayoutAccess(merchantId));
}

/** Hands a stuck payout's reserve back to the merchant.
 *
 * `acknowledge` is sent from here because the acknowledgement the
 * operator actually gives is the confirmation in the UI; the flag is
 * what stops the request being forgeable. The backend refuses outright
 * unless the payout is parked AND the provider never acknowledged it,
 * so a wrong click cannot release money that may already have gone. */
export async function releasePayoutAction(
  payoutId: string,
  reason: string,
): Promise<PayoutActionState> {
  return runPayoutAction(() => releaseAdminPayout(payoutId, { reason, acknowledge: true }));
}

/** Takes a request out of the queue without granting or refusing
 * anything. The reason is stored in the audit entry, because clearing
 * the stamp destroys the only trace on the row that anyone asked. */
export async function dismissPayoutRequestAction(
  merchantId: string,
  version: number,
  reason: string,
): Promise<PayoutActionState> {
  return runPayoutAction(() => dismissAdminPayoutRequest(merchantId, { version, reason }));
}

// --- Webhook endpoint review -------------------------------------------

export interface WebhookReviewActionState {
  error: string | null;
  ok: boolean;
}

const WEBHOOK_REVIEW_STATES = new Set([
  "unreviewed",
  "legitimate_confirmed",
  "needs_more_information",
  "escalated",
]);

/** Records a Super Admin's review decision and private note. Changes
 * nothing about the merchant or their webhook - the backend only writes
 * the review record and its audit rows. The API re-checks the Super Admin
 * role and MFA on this call; nothing here is trusted for that. */
export async function saveWebhookEndpointReviewAction(
  merchantId: string,
  _prev: WebhookReviewActionState | null,
  formData: FormData,
): Promise<WebhookReviewActionState> {
  const state = String(formData.get("review_state") ?? "");
  const note = String(formData.get("note") ?? "");
  if (!WEBHOOK_REVIEW_STATES.has(state)) {
    return { error: "Choose a review state.", ok: false };
  }
  if (note.length > 2000) {
    return { error: "Keep the note under 2,000 characters.", ok: false };
  }
  try {
    await updateAdminWebhookEndpointReview(merchantId, {
      review_state: state as WebhookReviewState,
      note: note.trim() ? note : null,
    });
  } catch (err) {
    return { error: err instanceof Error ? err.message : "Couldn't save the review. Try again.", ok: false };
  }
  revalidatePath("/super-admin/webhook-endpoints");
  return { error: null, ok: true };
}

/** Super Admin InfinityPay AI. Advisory and read-only: the API re-checks the
 * Super Admin role and MFA, audits the question without its text, and the
 * assistant only has aggregate tools (platform health and activity). */
export async function askAdminInfinityAiAction(
  messages: AiChatMessage[],
  language: AiLanguageChoice = "auto",
): Promise<AiChatReply> {
  const trimmed = messages
    .slice(-AI_MAX_MESSAGES)
    .map((m) => ({ role: m.role, content: String(m.content).slice(0, AI_MAX_MESSAGE_CHARS) }));
  try {
    // A server action is callable with any argument: never forward an
    // unexpected language value, fall back to auto.
    return await askAdminInfinityAi(trimmed, isLanguageChoice(language) ? language : "auto");
  } catch (err) {
    throw new Error(err instanceof Error && err.message ? err.message : "InfinityPay AI couldn't answer just now.");
  }
}

/** Platform-wide figures and health for the Super Admin AI panel's opening
 * view. The API re-checks the Super Admin role and MFA; no AI call. */
export async function getAdminAiBriefingAction(): Promise<AiBriefing | null> {
  return getAdminAiBriefing();
}
