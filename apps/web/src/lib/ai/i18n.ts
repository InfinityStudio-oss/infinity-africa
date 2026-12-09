/**
 * English and Kiswahili for the InfinityPay AI panels.
 *
 * Wording only. Which business, which tools, what is refused and how
 * phone numbers are masked are decided by the API the same way in both
 * languages; nothing here changes that.
 *
 * Choosing a language: the panel's selector offers Auto, English and
 * Kiswahili. The choice is kept in localStorage (it is not personal data;
 * the conversation itself is never stored). With no stored choice the
 * panel uses the page's `lang` if it is Kiswahili, otherwise Auto. Auto
 * replies in the language of the latest question; the API decides, and
 * the panel follows the language of the reply.
 */

export type AiLanguage = "en" | "sw";
export type AiLanguageChoice = "auto" | AiLanguage;

export const AI_LANGUAGE_STORAGE_KEY = "infinitypay.ai.language";

export function isLanguageChoice(value: unknown): value is AiLanguageChoice {
  return value === "auto" || value === "en" || value === "sw";
}

/** The stored choice; else Kiswahili if the page is in Kiswahili (a
 * future portal-wide language setting would set `lang`); else Auto. */
export function initialLanguageChoice(): AiLanguageChoice {
  if (typeof window === "undefined") return "auto";
  try {
    const stored = window.localStorage.getItem(AI_LANGUAGE_STORAGE_KEY);
    if (isLanguageChoice(stored)) return stored;
  } catch {
    // Storage blocked (private mode, policy): fall through.
  }
  return document.documentElement.lang?.toLowerCase().startsWith("sw") ? "sw" : "auto";
}

export function storeLanguageChoice(choice: AiLanguageChoice): void {
  try {
    window.localStorage.setItem(AI_LANGUAGE_STORAGE_KEY, choice);
  } catch {
    // Not stored; the choice still applies until the page is reloaded.
  }
}

// Mirrors apps/api/app/services/ai/language.py, only to pick the panel's
// own wording (for example the "checking…" line) before the reply says
// which language it is in. The API makes the real decision.
const SW_WORDS = new Set(
  (
    "je nini gani lini wapi vipi kwanini mbona kwa ya wa za la na ni hii hiyo huu hizi hilo hayo " +
    "yangu wangu langu zangu yako wako lako malipo muamala miamala mteja wateja pesa fedha kiasi leo " +
    "jana juzi tafadhali naomba nataka nisaidie habari asante ndiyo hapana sawa kama lakini bado hali " +
    "imefika imeingia imefanikiwa yamefanikiwa imeshindwa yameshindikana yalishindikana ujumbe mtandao " +
    "mitandao namba simu kumbukumbu salio utoaji biashara kutoka kwenye katika angalia nionyeshe niambie " +
    "tafuta iko ipo kuna hakuna"
  ).split(" "),
);
const EN_WORDS = new Set(
  (
    "the is was did does do what why how when where which my from to of for payment payments customer " +
    "today yesterday show find check please status has have been it a an and failed successful pending " +
    "network networks with this that are any platform there can i you"
  ).split(" "),
);

export function guessLanguage(text: string): AiLanguage | null {
  const words = text.toLowerCase().match(/[a-z']+/g) ?? [];
  let sw = 0;
  let en = 0;
  for (const word of words) {
    if (SW_WORDS.has(word)) sw += 1;
    if (EN_WORDS.has(word)) en += 1;
  }
  if (sw > en) return "sw";
  if (en > sw) return "en";
  return null;
}

export type AiAttentionCode =
  | "failed_payments_today"
  | "pending_payments_today"
  | "networks_with_failures"
  | "stale_pending_payments"
  | "stale_workers"
  | "failed_webhooks"
  | "delayed_webhooks"
  | "unresolved_reconciliation";

export interface AiPanelStrings {
  title: string;
  close: string;
  newChat: string;
  history: string;
  backToChat: string;
  noHistory: string;
  historyNote: string;
  deleteConversation: string;
  languageLabel: string;
  languageAuto: string;
  suggested: string;
  youAsked: string;
  aiSaid: string;
  sourcesPrefix: string;
  checking: string;
  inputLabel: string;
  placeholder: string;
  send: string;
  error: string;
  rateLimited: string;
  dailyLimit: string;
  disclaimer: string;
  usage: (used: number, limit: number) => string;
  greeting: (timeOfDay: "morning" | "afternoon" | "evening", name: string | null) => string;
  allClear: string;
  needsAttention: string;
  attention: Record<AiAttentionCode, (count: number) => string>;
  cards: {
    revenue_today: string;
    collections_today: string;
    successful_payments_today: string;
    failed_payments_today: string;
    pending_payments_today: string;
    network_status: string;
    platform_health: string;
  };
  networkWords: Record<"operating_normally" | "some_failures" | "partly_unknown" | "unknown", string>;
  healthWords: Record<"operational" | "attention" | "partly_unknown", string>;
  networkInferred: string;
  truncated: string;
  briefingUnavailable: string;
  aiOff: string;
}

const plural = (n: number, one: string, many: string) => (n === 1 ? one : many.replace("{n}", String(n)));

export const AI_PANEL_STRINGS: Record<AiLanguage, AiPanelStrings> = {
  en: {
    title: "InfinityPay AI",
    close: "Close InfinityPay AI",
    newChat: "New chat",
    history: "Conversation history",
    backToChat: "Back to chat",
    noHistory: "No earlier conversations in this tab.",
    historyNote: "Kept in this browser tab only, and forgotten when the tab closes.",
    deleteConversation: "Delete conversation",
    languageLabel: "Reply language",
    languageAuto: "Auto (match my question)",
    suggested: "Suggested questions",
    youAsked: "You asked: ",
    aiSaid: "InfinityPay AI: ",
    sourcesPrefix: "From: ",
    checking: "Checking InfinityPay records…",
    inputLabel: "Your question",
    placeholder: "Ask InfinityPay AI anything…",
    send: "Send question",
    error: "InfinityPay AI couldn't answer just now. Please try again in a moment.",
    rateLimited: "Too many questions in a short time. Please wait a minute and try again.",
    dailyLimit: "You've used today's InfinityPay AI questions. The allowance resets at midnight.",
    disclaimer:
      "InfinityPay AI can make mistakes. It never moves money or changes settings. A payment's verified status is the one in InfinityPay's records.",
    usage: (used, limit) => `${used} of ${limit} messages today`,
    greeting: (timeOfDay, name) => {
      const base = { morning: "Good morning", afternoon: "Good afternoon", evening: "Good evening" }[timeOfDay];
      return name ? `${base}, ${name}` : base;
    },
    allClear: "Nothing needs attention today.",
    needsAttention: "Needs attention",
    attention: {
      failed_payments_today: (n) => plural(n, "1 failed payment today", "{n} failed payments today"),
      pending_payments_today: (n) => plural(n, "1 payment still pending", "{n} payments still pending"),
      networks_with_failures: (n) =>
        plural(n, "1 network seeing more failures than usual", "{n} networks seeing more failures than usual"),
      stale_pending_payments: (n) =>
        plural(n, "1 payment pending for over 30 minutes", "{n} payments pending for over 30 minutes"),
      stale_workers: (n) => plural(n, "1 background worker is stale", "{n} background workers are stale"),
      failed_webhooks: (n) => plural(n, "1 webhook failed after all retries", "{n} webhooks failed after all retries"),
      delayed_webhooks: (n) => plural(n, "1 webhook delayed", "{n} webhooks delayed"),
      unresolved_reconciliation: (n) =>
        plural(n, "1 payment awaiting reconciliation", "{n} payments awaiting reconciliation"),
    },
    cards: {
      revenue_today: "Revenue Today",
      collections_today: "Collections Today",
      successful_payments_today: "Successful Today",
      failed_payments_today: "Failed Payments",
      pending_payments_today: "Pending Payments",
      network_status: "Payment Networks",
      platform_health: "Platform Health",
    },
    networkWords: {
      operating_normally: "Operating normally",
      some_failures: "Some failures",
      partly_unknown: "Partly unknown",
      unknown: "Unknown",
    },
    healthWords: { operational: "Operational", attention: "Needs attention", partly_unknown: "Partly unknown" },
    networkInferred:
      "Network status is inferred from InfinityPay's recent payments. An official network status feed is not connected.",
    truncated: "Busy day: these figures cover the first 5,000 payments, so they are a minimum.",
    briefingUnavailable: "Today's figures couldn't be loaded.",
    aiOff:
      "InfinityPay AI answers are not switched on yet. Today's figures above come straight from InfinityPay's records.",
  },
  sw: {
    title: "InfinityPay AI",
    close: "Funga InfinityPay AI",
    newChat: "Mazungumzo mapya",
    history: "Historia ya mazungumzo",
    backToChat: "Rudi kwenye mazungumzo",
    noHistory: "Hakuna mazungumzo ya awali kwenye kichupo hiki.",
    historyNote: "Huhifadhiwa kwenye kichupo hiki tu, na husahaulika kikifungwa.",
    deleteConversation: "Futa mazungumzo",
    languageLabel: "Lugha ya majibu",
    languageAuto: "Otomatiki (kulingana na swali langu)",
    suggested: "Maswali yanayopendekezwa",
    youAsked: "Uliuliza: ",
    aiSaid: "Jibu la InfinityPay AI: ",
    sourcesPrefix: "Chanzo: ",
    checking: "Inakagua kumbukumbu za InfinityPay…",
    inputLabel: "Swali lako",
    placeholder: "Uliza InfinityPay AI chochote…",
    send: "Tuma swali",
    error: "InfinityPay AI haikuweza kujibu kwa sasa. Tafadhali jaribu tena baada ya muda mfupi.",
    rateLimited: "Umeuliza maswali mengi kwa muda mfupi. Tafadhali subiri dakika moja kisha ujaribu tena.",
    dailyLimit: "Umetumia maswali yote ya InfinityPay AI ya leo. Idadi huanza upya saa sita usiku.",
    disclaimer:
      "InfinityPay AI inaweza kukosea. Haihamishi pesa wala kubadilisha mipangilio. Hali iliyothibitishwa ya malipo ni ile iliyo kwenye kumbukumbu za InfinityPay.",
    usage: (used, limit) => `Ujumbe ${used} kati ya ${limit} leo`,
    greeting: (timeOfDay, name) => {
      const base = { morning: "Habari za asubuhi", afternoon: "Habari za mchana", evening: "Habari za jioni" }[timeOfDay];
      return name ? `${base}, ${name}` : base;
    },
    allClear: "Hakuna kinachohitaji uangalizi leo.",
    needsAttention: "Inahitaji uangalizi",
    attention: {
      failed_payments_today: (n) => `Malipo ${n} yaliyoshindikana leo`,
      pending_payments_today: (n) => `Malipo ${n} bado yanasubiri`,
      networks_with_failures: (n) =>
        plural(n, "Mtandao 1 una hitilafu nyingi kuliko kawaida", "Mitandao {n} ina hitilafu nyingi kuliko kawaida"),
      stale_pending_payments: (n) => `Malipo ${n} yamesubiri zaidi ya dakika 30`,
      stale_workers: (n) =>
        plural(n, "Mchakato 1 wa nyuma (worker) umesimama", "Michakato {n} ya nyuma (workers) imesimama"),
      failed_webhooks: (n) =>
        plural(n, "Webhook 1 imeshindikana baada ya majaribio yote", "Webhooks {n} zimeshindikana baada ya majaribio yote"),
      delayed_webhooks: (n) => plural(n, "Webhook 1 imechelewa", "Webhooks {n} zimechelewa"),
      unresolved_reconciliation: (n) => `Malipo ${n} yanasubiri ulinganisho wa kumbukumbu`,
    },
    cards: {
      revenue_today: "Mapato ya Leo",
      collections_today: "Makusanyo ya Leo",
      successful_payments_today: "Yaliyofanikiwa Leo",
      failed_payments_today: "Malipo Yaliyoshindikana",
      pending_payments_today: "Malipo Yanayosubiri",
      network_status: "Mitandao ya Malipo",
      platform_health: "Hali ya Mfumo",
    },
    networkWords: {
      operating_normally: "Inafanya kazi kawaida",
      some_failures: "Hitilafu kadhaa",
      partly_unknown: "Haijulikani kwa sehemu",
      unknown: "Haijulikani",
    },
    healthWords: { operational: "Inafanya kazi", attention: "Inahitaji uangalizi", partly_unknown: "Haijulikani kwa sehemu" },
    networkInferred:
      "Hali ya mitandao inakisiwa kutokana na malipo ya hivi karibuni ya InfinityPay. Taarifa rasmi za mitandao hazijaunganishwa.",
    truncated: "Siku yenye shughuli nyingi: takwimu hizi zinahusu malipo 5,000 ya kwanza, kwa hiyo ni kiwango cha chini.",
    briefingUnavailable: "Takwimu za leo hazikuweza kupakiwa.",
    aiOff:
      "Majibu ya InfinityPay AI bado hayajawashwa. Takwimu za leo hapo juu zinatoka moja kwa moja kwenye kumbukumbu za InfinityPay.",
  },
};

/** What differs between the merchant and Super Admin panels. */
export interface AiPanelCopy {
  suggestions: Record<AiLanguage, string[]>;
}

export const MERCHANT_AI_COPY: AiPanelCopy = {
  suggestions: {
    en: [
      "Show today's successful payments",
      "Why did today's failed payments fail?",
      "Which payments are still pending?",
      "Give me a summary of today's activity",
      "Are payment networks working normally?",
    ],
    sw: [
      "Nionyeshe malipo yaliyofanikiwa leo",
      "Kwa nini malipo ya leo yalishindikana?",
      "Ni malipo gani bado yanasubiri?",
      "Nipe muhtasari wa shughuli za leo",
      "Je, mitandao ya malipo inafanya kazi kawaida?",
    ],
  },
};

export const ADMIN_AI_COPY: AiPanelCopy = {
  suggestions: {
    en: [
      "Summarize platform health today",
      "How did payments go across the platform today?",
      "Are any mobile networks seeing more provider failures than usual?",
      "Is webhook delivery keeping up?",
      "How many payments are waiting on reconciliation?",
    ],
    sw: [
      "Nipe muhtasari wa hali ya mfumo leo",
      "Malipo yameendaje kwenye mfumo mzima leo?",
      "Je, kuna mtandao wa simu wenye hitilafu nyingi za mtoa huduma kuliko kawaida?",
      "Je, utumaji wa webhooks unaenda vizuri?",
      "Malipo mangapi yanasubiri ulinganisho wa kumbukumbu (reconciliation)?",
    ],
  },
};

/** Money as the briefing shows it: "TZS 20,000.00". Amounts arrive as
 * decimal strings and are never rounded beyond two places. */
export function formatMoney(amounts: { currency: string; amount: string }[]): string {
  if (amounts.length === 0) return "TZS 0.00";
  const format = new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return amounts.map((a) => `${a.currency} ${format.format(Number(a.amount))}`).join(" · ");
}

// Tanzanian mobile numbers, as in the API's security.py. Used only to
// mask a number in a conversation's title in the history list.
const PHONE = /(?<![\w\d])(?:\+?255|0)?[\s-]?[67]\d{2}[\s-]?\d{3}[\s-]?\d{3}(?![\w\d])/g;

export function conversationTitle(question: string): string {
  const masked = question.replace(PHONE, (m) => ` ••• ••• ${m.replace(/\D/g, "").slice(-3)}`).replace(/\s+/g, " ").trim();
  return masked.length > 60 ? `${masked.slice(0, 57)}…` : masked;
}
