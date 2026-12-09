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

export interface AiPanelStrings {
  title: string;
  subtitle: string;
  close: string;
  languageLabel: string;
  languageAuto: string;
  examples: string;
  youAsked: string;
  aiSaid: string;
  sourcesPrefix: string;
  checking: string;
  inputLabel: string;
  send: string;
  error: string;
  rateLimited: string;
  disclaimer: string;
}

export const AI_PANEL_STRINGS: Record<AiLanguage, AiPanelStrings> = {
  en: {
    title: "Ask InfinityPay AI",
    subtitle: "Read-only. It can look things up; it cannot change anything.",
    close: "Close InfinityPay AI",
    languageLabel: "Reply language",
    languageAuto: "Auto (match my question)",
    examples: "Example questions",
    youAsked: "You asked: ",
    aiSaid: "InfinityPay AI: ",
    sourcesPrefix: "From: ",
    checking: "Checking InfinityPay records…",
    inputLabel: "Your question",
    send: "Send question",
    error: "InfinityPay AI couldn't answer just now. Please try again in a moment.",
    rateLimited: "Too many questions in a short time. Please wait a minute and try again.",
    disclaimer:
      "InfinityPay AI can make mistakes. The verified status of a payment is the one in InfinityPay's records; check the transaction before acting on it.",
  },
  sw: {
    title: "Uliza InfinityPay AI",
    subtitle: "Inasoma tu. Inaweza kutafuta taarifa; haiwezi kubadilisha chochote.",
    close: "Funga InfinityPay AI",
    languageLabel: "Lugha ya majibu",
    languageAuto: "Otomatiki (kulingana na swali langu)",
    examples: "Mifano ya maswali",
    youAsked: "Uliuliza: ",
    aiSaid: "InfinityPay AI: ",
    sourcesPrefix: "Chanzo: ",
    checking: "Inakagua kumbukumbu za InfinityPay…",
    inputLabel: "Swali lako",
    send: "Tuma swali",
    error: "InfinityPay AI haikuweza kujibu kwa sasa. Tafadhali jaribu tena baada ya muda mfupi.",
    rateLimited: "Umeuliza maswali mengi kwa muda mfupi. Tafadhali subiri dakika moja kisha ujaribu tena.",
    disclaimer:
      "InfinityPay AI inaweza kukosea. Hali iliyothibitishwa ya malipo ni ile iliyo kwenye kumbukumbu za InfinityPay; kagua muamala kabla ya kuchukua hatua.",
  },
};

/** What differs between the merchant and Super Admin panels. */
export interface AiPanelCopy {
  intro: Record<AiLanguage, string>;
  placeholder: Record<AiLanguage, string>;
  suggestions: Record<AiLanguage, string[]>;
}

export const MERCHANT_AI_COPY: AiPanelCopy = {
  intro: {
    en: "Ask about your own payments: whether one succeeded, why one failed, or its ledger entries. Use a reference, the customer's phone number, or the exact amount and date.",
    sw: "Uliza kuhusu malipo ya biashara yako: kama malipo yamefanikiwa, kwa nini yameshindikana, au maingizo yake ya leja (ledger). Tumia kumbukumbu (reference), namba ya simu ya mteja, au kiasi kamili na tarehe.",
  },
  placeholder: { en: "Ask about a payment…", sw: "Uliza kuhusu malipo…" },
  suggestions: {
    en: [
      "Was the payment from 0755 123 456 today successful?",
      "Check transaction reference TXN-…",
      "Find my failed collection from yesterday for 15,000 TZS",
      "Show the ledger entries for this transaction",
    ],
    sw: [
      "Je, malipo kutoka 0755 123 456 leo yamefanikiwa?",
      "Angalia muamala wenye kumbukumbu TXN-…",
      "Tafuta malipo yangu ya jana ya TZS 15,000 yaliyoshindikana",
      "Nionyeshe maingizo ya leja ya muamala huu",
    ],
  },
};

export const ADMIN_AI_COPY: AiPanelCopy = {
  intro: {
    en: "Ask about platform and provider health. Answers are advisory, come from aggregate InfinityPay telemetry, and state their evidence window and confidence. Nothing here changes routing, payments or merchants.",
    sw: "Uliza kuhusu hali ya mfumo na ya watoa huduma. Majibu ni ushauri tu, yanatokana na takwimu za jumla za InfinityPay, na yanaeleza kipindi cha ushahidi na kiwango cha uhakika. Hakuna kitu hapa kinachobadilisha njia za malipo (routing), malipo au wafanyabiashara.",
  },
  placeholder: { en: "Ask about platform health…", sw: "Uliza kuhusu hali ya mfumo…" },
  suggestions: {
    en: [
      "How healthy is the platform right now?",
      "Are any mobile networks seeing more provider failures than usual?",
      "Is webhook delivery keeping up?",
      "How many payments are waiting on reconciliation, and how confident are you?",
    ],
    sw: [
      "Mfumo uko katika hali gani sasa hivi?",
      "Je, kuna mtandao wa simu wenye hitilafu nyingi za upande wa mtoa huduma kuliko kawaida?",
      "Je, utumaji wa webhooks unaenda vizuri?",
      "Malipo mangapi yanasubiri ulinganisho wa kumbukumbu (reconciliation), na una uhakika kiasi gani?",
    ],
  },
};

/** The merchant panel's network line. Operator names are never translated. */
export const NETWORK_STATUS_STRINGS: Record<
  AiLanguage,
  {
    overall: Record<"operating_normally" | "some_failures" | "partly_unknown" | "unknown", string>;
    unavailable: string;
    someFailures: string;
    unknown: string;
    note: string;
  }
> = {
  en: {
    overall: {
      operating_normally: "Payment networks: operating normally",
      some_failures: "Payment networks: some networks are seeing more failures than usual",
      partly_unknown: "Payment networks: mostly normal, some without enough recent data",
      unknown: "Payment networks: status unknown (not enough recent data)",
    },
    unavailable: "Payment networks: status unavailable",
    someFailures: "more failures than usual",
    unknown: "unknown",
    note: "Inferred from InfinityPay's recent payments; not an official network statement.",
  },
  sw: {
    overall: {
      operating_normally: "Mitandao ya malipo: inafanya kazi kama kawaida",
      some_failures: "Mitandao ya malipo: baadhi ya mitandao ina hitilafu nyingi kuliko kawaida",
      partly_unknown: "Mitandao ya malipo: mingi iko sawa, mingine haina taarifa za kutosha za hivi karibuni",
      unknown: "Mitandao ya malipo: hali haijulikani (hakuna taarifa za kutosha za hivi karibuni)",
    },
    unavailable: "Mitandao ya malipo: hali haipatikani kwa sasa",
    someFailures: "hitilafu nyingi kuliko kawaida",
    unknown: "haijulikani",
    note: "Inakisiwa kutokana na malipo ya hivi karibuni ya InfinityPay; si taarifa rasmi ya mtandao.",
  },
};
