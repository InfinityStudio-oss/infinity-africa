import type { AiLanguage, AiLanguageChoice } from "./i18n";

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
}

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
