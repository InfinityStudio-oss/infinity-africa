import type { AiAttentionCode, AiLanguage, AiLanguageChoice } from "./i18n";

/** Shared between the merchant portal and Super Admin InfinityPay AI panels.
 * Mirrors apps/api/app/schemas/infinity_ai.py. */

export interface AiChatMessage {
  role: "user" | "assistant";
  content: string;
}

export interface AiChatReply {
  reply: string;
  status: "answered" | "refused" | "unavailable" | "limit_reached";
  /** The language the reply is in, after the API resolved "auto". */
  language: AiLanguage;
  /** Which read-only InfinityPay lookups the answer came from. */
  sources: string[];
  disclaimer: string;
  /** Questions today that reached the AI, and the daily allowance. */
  usage: AiUsage;
}

export interface AiUsage {
  used: number;
  limit: number;
}

export interface AiMoney {
  currency: string;
  amount: string;
}

/** The panel's opening view: figures from InfinityPay's records, no AI. */
export interface AiBriefing {
  scope: "merchant" | "super_admin";
  time_of_day: "morning" | "afternoon" | "evening";
  first_name: string | null;
  cards: {
    revenue_today?: AiMoney[];
    collections_today?: AiMoney[];
    successful_payments_today?: number;
    failed_payments_today?: number;
    pending_payments_today?: number;
    network_status?: "operating_normally" | "some_failures" | "partly_unknown" | "unknown";
    platform_health?: "operational" | "attention" | "partly_unknown";
  };
  attention: { code: AiAttentionCode | string; count: number }[];
  truncated: boolean;
  official_network_status_connected: boolean;
  usage: AiUsage;
  ai_enabled: boolean;
}

export type LoadAiBriefing = () => Promise<AiBriefing | null>;

export type AskInfinityAi = (messages: AiChatMessage[], language: AiLanguageChoice) => Promise<AiChatReply>;

/** The API accepts at most 12 messages of at most 2,000 characters. */
export const AI_MAX_MESSAGES = 12;
export const AI_MAX_MESSAGE_CHARS = 2000;

export type NetworkStatusWord = "operating_normally" | "some_failures" | "unknown";

export interface MerchantPlatformStatus {
  overall: "operating_normally" | "some_failures" | "partly_unknown" | "unknown";
  networks: { name: string; status: NetworkStatusWord }[];
  checked_at: string;
  window_minutes: number;
  basis: string;
  note: string;
}

/** Infinity AI Knowledge: facts the business gives InfinityPay AI. */
export type AiKnowledgeType =
  | "operating_hours"
  | "support_contact"
  | "payment_instructions"
  | "faq"
  | "policy"
  | "other";

export interface AiKnowledgeEntry {
  id: string;
  entry_type: AiKnowledgeType;
  title: string;
  content: string;
  customer_visible: boolean;
  created_at: string;
  updated_at: string;
}

export interface AiKnowledgeList {
  entries: AiKnowledgeEntry[];
  limit: number;
  can_edit: boolean;
}

export interface AiKnowledgeInput {
  entry_type: AiKnowledgeType;
  title: string;
  content: string;
  customer_visible: boolean;
}
