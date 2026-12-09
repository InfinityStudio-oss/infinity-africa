import { readFileSync } from "node:fs";
import path from "node:path";

import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  ADMIN_AI_COPY,
  AI_LANGUAGE_STORAGE_KEY,
  AI_PANEL_STRINGS,
  MERCHANT_AI_COPY,
  conversationTitle,
  formatMoney,
  guessLanguage,
  type AiLanguageChoice,
} from "@/lib/ai/i18n";
import type { AiBriefing, AiChatMessage, AiChatReply } from "@/lib/ai/types";
import { PLATFORM_FONT_CLASSES } from "@/lib/fonts";

import { InfinityAiPanel } from "./infinity-ai-panel";

type Ask = (m: AiChatMessage[], language: AiLanguageChoice) => Promise<AiChatReply>;

const EN = AI_PANEL_STRINGS.en;
const SW = AI_PANEL_STRINGS.sw;

function reply(overrides: Partial<AiChatReply> = {}): AiChatReply {
  return {
    reply: "ok",
    status: "answered",
    language: "en",
    sources: [],
    disclaimer: "",
    usage: { used: 1, limit: 100 },
    ...overrides,
  };
}

function merchantBriefing(overrides: Partial<AiBriefing> = {}): AiBriefing {
  return {
    scope: "merchant",
    time_of_day: "afternoon",
    first_name: "Neema",
    cards: {
      revenue_today: [{ currency: "TZS", amount: "20000.00" }],
      successful_payments_today: 2,
      failed_payments_today: 1,
      pending_payments_today: 3,
      network_status: "operating_normally",
    },
    attention: [
      { code: "failed_payments_today", count: 1 },
      { code: "pending_payments_today", count: 3 },
    ],
    truncated: false,
    official_network_status_connected: false,
    usage: { used: 4, limit: 100 },
    ai_enabled: true,
    ...overrides,
  };
}

function renderPanel(ask = vi.fn<Ask>(), loadBriefing?: () => Promise<AiBriefing | null>) {
  const onClose = vi.fn();
  render(<InfinityAiPanel open onClose={onClose} ask={ask} loadBriefing={loadBriefing} copy={MERCHANT_AI_COPY} />);
  return { ask, onClose, dialog: screen.getByRole("dialog") };
}

function type(dialog: HTMLElement, text: string, labels = EN) {
  fireEvent.change(within(dialog).getByLabelText(labels.inputLabel), { target: { value: text } });
  fireEvent.click(within(dialog).getByRole("button", { name: labels.send }));
}

function chooseLanguage(dialog: HTMLElement, value: AiLanguageChoice) {
  fireEvent.change(within(dialog).getByRole("combobox"), { target: { value } });
}

beforeEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = "en";
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("InfinityAiPanel", () => {
  it("renders as a solid drawer on <body>, outside the top bar", () => {
    const host = document.createElement("header");
    host.style.backdropFilter = "blur(4px)";
    document.body.appendChild(host);
    render(<InfinityAiPanel open onClose={vi.fn()} ask={vi.fn<Ask>()} copy={MERCHANT_AI_COPY} />, { container: host });
    const dialog = screen.getByRole("dialog");
    expect(host.contains(dialog)).toBe(false);
    expect(dialog.parentElement).toBe(document.body);
    expect(dialog).toHaveClass("ai-drawer", "fixed", "inset-y-0", "right-0");
    expect(dialog.className).not.toMatch(/\bbg-surface\b/);
    // Outside the shells, so it carries the platform typeface itself.
    for (const fontClass of PLATFORM_FONT_CLASSES.split(" ")) expect(dialog).toHaveClass(fontClass);
    host.remove();
  });

  it("sends the conversation and the language choice, and shows the answer with its sources", async () => {
    const { ask, dialog } = renderPanel(
      vi.fn<Ask>().mockResolvedValue(reply({ reply: "Payment TXN-1 is successful.", sources: ["InfinityPay payment records"] })),
    );
    type(dialog, "Was TXN-1 paid?");

    await waitFor(() => expect(within(dialog).getByText("Payment TXN-1 is successful.")).toBeInTheDocument());
    expect(ask).toHaveBeenCalledWith([{ role: "user", content: "Was TXN-1 paid?" }], "auto");
    expect(within(dialog).getByText("From: InfinityPay payment records")).toBeInTheDocument();
  });

  it("renders the answer as plain text, never as HTML", async () => {
    const { dialog } = renderPanel(vi.fn<Ask>().mockResolvedValue(reply({ reply: '<img src=x onerror="alert(1)"><b>bold</b>' })));
    type(dialog, "hi");
    await waitFor(() => expect(within(dialog).getByText(/<img src=x/)).toBeInTheDocument());
    expect(dialog.querySelector("img")).toBeNull();
    expect(dialog.querySelector("b")).toBeNull();
  });

  it("says plainly that it can be wrong, cannot act, and where verified status lives", () => {
    const { dialog } = renderPanel();
    const note = within(dialog).getByText(/can make mistakes/i);
    expect(note).toHaveTextContent(/never moves money or changes settings/);
    expect(note).toHaveTextContent(/InfinityPay's records/);
  });

  it("shows an error instead of a fake answer when the request fails", async () => {
    const { dialog } = renderPanel(vi.fn<Ask>().mockRejectedValue(new Error("Too many questions in a short time.")));
    type(dialog, "hi");
    await waitFor(() => expect(within(dialog).getByRole("alert")).toHaveTextContent(EN.rateLimited));
  });

  it("says when today's allowance is used up", async () => {
    const { dialog } = renderPanel(
      vi
        .fn<Ask>()
        .mockRejectedValue(
          new Error("You've used today's 100 InfinityPay AI questions. The allowance resets at midnight, Dar es Salaam time."),
        ),
    );
    type(dialog, "hi");
    await waitFor(() => expect(within(dialog).getByRole("alert")).toHaveTextContent(EN.dailyLimit));
  });

  it("closes on Escape and keeps Tab inside the dialog", () => {
    const { onClose, dialog } = renderPanel();
    const close = within(dialog).getByRole("button", { name: EN.close });
    close.focus();
    fireEvent.keyDown(dialog, { key: "Tab", shiftKey: true });
    expect(dialog.contains(document.activeElement)).toBe(true);
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(onClose).toHaveBeenCalled();
  });

  it("keeps conversations out of storage and analytics", async () => {
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    const { dialog } = renderPanel(vi.fn<Ask>().mockResolvedValue(reply()));
    type(dialog, "Was 0755 123 456 paid?");
    await waitFor(() => expect(within(dialog).getByText("ok")).toBeInTheDocument());
    fireEvent.click(within(dialog).getByRole("button", { name: EN.newChat }));
    expect(setItem).not.toHaveBeenCalled();
    expect(dialog).toHaveClass("ph-no-capture");

    // Choosing a language stores that word and nothing else.
    chooseLanguage(dialog, "sw");
    expect(setItem.mock.calls).toEqual([[AI_LANGUAGE_STORAGE_KEY, "sw"]]);

    for (const file of ["infinity-ai-panel.tsx", "../portal/infinity-ai-button.tsx", "../admin/infinity-ai-button.tsx", "../../lib/ai/i18n.ts"]) {
      const source = readFileSync(path.resolve(__dirname, file), "utf8");
      expect(source).not.toMatch(/from\s+["'][^"']*(posthog|analytics)[^"']*["']/i);
      expect(source).not.toMatch(/\.capture\(/);
      expect(source).not.toMatch(/sessionStorage/);
    }
  });
});

describe("InfinityAiPanel briefing", () => {
  it("greets the user and shows today's figures and what needs attention", async () => {
    const { dialog } = renderPanel(vi.fn<Ask>(), vi.fn().mockResolvedValue(merchantBriefing()));
    await waitFor(() => expect(within(dialog).getByText("Good afternoon, Neema")).toBeInTheDocument());
    expect(within(dialog).getByText(/Needs attention/)).toBeInTheDocument();
    expect(within(dialog).getByText("1 failed payment today · 3 payments still pending")).toBeInTheDocument();
    expect(within(dialog).getByText(EN.cards.revenue_today).nextSibling).toHaveTextContent("TZS 20,000.00");
    expect(within(dialog).getByText(EN.cards.successful_payments_today).nextSibling).toHaveTextContent("2");
    expect(within(dialog).getByText(EN.cards.failed_payments_today).nextSibling).toHaveTextContent("1");
    expect(within(dialog).getByText(EN.cards.network_status).nextSibling).toHaveTextContent("Operating normally");
    expect(within(dialog).getByText(EN.networkInferred)).toBeInTheDocument();
    expect(within(dialog).getByText("4 of 100 messages today")).toBeInTheDocument();
  });

  it("says when nothing needs attention, and when the AI itself is off", async () => {
    const { dialog } = renderPanel(
      vi.fn<Ask>(),
      vi.fn().mockResolvedValue(merchantBriefing({ attention: [], ai_enabled: false, first_name: null, time_of_day: "morning" })),
    );
    await waitFor(() => expect(within(dialog).getByText(EN.allClear)).toBeInTheDocument());
    expect(within(dialog).getByText("Good morning")).toBeInTheDocument();
    expect(within(dialog).getByText(EN.aiOff)).toBeInTheDocument();
  });

  it("says when today's figures could not be loaded", async () => {
    const { dialog } = renderPanel(vi.fn<Ask>(), vi.fn().mockResolvedValue(null));
    await waitFor(() => expect(within(dialog).getByText(EN.briefingUnavailable)).toBeInTheDocument());
  });

  it("shows the Super Admin cards", async () => {
    render(
      <InfinityAiPanel
        open
        onClose={vi.fn()}
        ask={vi.fn<Ask>()}
        copy={ADMIN_AI_COPY}
        loadBriefing={vi.fn().mockResolvedValue(
          merchantBriefing({
            scope: "super_admin",
            cards: {
              collections_today: [{ currency: "TZS", amount: "1500000.00" }],
              successful_payments_today: 120,
              failed_payments_today: 9,
              pending_payments_today: 4,
              platform_health: "attention",
            },
            attention: [{ code: "stale_workers", count: 1 }],
          }),
        )}
      />,
    );
    const dialog = screen.getByRole("dialog");
    await waitFor(() => expect(within(dialog).getByText(EN.cards.collections_today)).toBeInTheDocument());
    expect(within(dialog).getByText("TZS 1,500,000.00")).toBeInTheDocument();
    expect(within(dialog).getByText(EN.cards.platform_health).nextSibling).toHaveTextContent("Needs attention");
    expect(within(dialog).getByText(/1 background worker is stale/)).toBeInTheDocument();
    for (const suggestion of ADMIN_AI_COPY.suggestions.en) {
      expect(within(dialog).getByRole("button", { name: suggestion })).toBeInTheDocument();
    }
  });

  it("asks a suggested question straight away and updates the message count", async () => {
    const ask = vi.fn<Ask>().mockResolvedValue(reply({ reply: "Two payments succeeded.", usage: { used: 5, limit: 100 } }));
    const { dialog } = renderPanel(ask, vi.fn().mockResolvedValue(merchantBriefing()));
    await waitFor(() => expect(within(dialog).getByText("4 of 100 messages today")).toBeInTheDocument());
    fireEvent.click(within(dialog).getByRole("button", { name: MERCHANT_AI_COPY.suggestions.en[0] }));
    await waitFor(() => expect(within(dialog).getByText("Two payments succeeded.")).toBeInTheDocument());
    expect(ask).toHaveBeenCalledWith([{ role: "user", content: MERCHANT_AI_COPY.suggestions.en[0] }], "auto");
    expect(within(dialog).getByText("5 of 100 messages today")).toBeInTheDocument();
  });
});

describe("InfinityAiPanel history and new chat", () => {
  it("starts a new chat and keeps the old one in this tab's history, with phones masked in its title", async () => {
    const ask = vi
      .fn<Ask>()
      .mockResolvedValueOnce(reply({ reply: "First answer" }))
      .mockResolvedValueOnce(reply({ reply: "Second answer" }));
    const { dialog } = renderPanel(ask);

    type(dialog, "Was the payment from 0755 123 456 paid?");
    await waitFor(() => expect(within(dialog).getByText("First answer")).toBeInTheDocument());
    fireEvent.click(within(dialog).getByRole("button", { name: EN.newChat }));
    expect(within(dialog).queryByText("First answer")).not.toBeInTheDocument();
    expect(within(dialog).getByText(EN.suggested)).toBeInTheDocument();

    type(dialog, "Anything pending?");
    await waitFor(() => expect(within(dialog).getByText("Second answer")).toBeInTheDocument());
    // A new chat sends only its own messages.
    expect(ask).toHaveBeenLastCalledWith([{ role: "user", content: "Anything pending?" }], "auto");

    fireEvent.click(within(dialog).getByRole("button", { name: EN.history }));
    expect(within(dialog).getByRole("heading", { name: EN.history })).toBeInTheDocument();
    expect(within(dialog).getByText(EN.historyNote)).toBeInTheDocument();
    const entry = within(dialog).getByRole("button", { name: /Was the payment from/ });
    expect(entry).toHaveTextContent("••• ••• 456");
    expect(entry).not.toHaveTextContent("0755 123 456");

    fireEvent.click(entry);
    expect(within(dialog).getByText("First answer")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: EN.history }));
    // The chat we left is now in history instead.
    expect(within(dialog).getByRole("button", { name: "Anything pending?" })).toBeInTheDocument();
  });

  it("deletes a conversation from history, and says when there is none", async () => {
    const { dialog } = renderPanel(vi.fn<Ask>().mockResolvedValue(reply()));
    fireEvent.click(within(dialog).getByRole("button", { name: EN.history }));
    expect(within(dialog).getByText(EN.noHistory)).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: EN.backToChat }));

    type(dialog, "Was TXN-9 paid?");
    await waitFor(() => expect(within(dialog).getByText("ok")).toBeInTheDocument());
    fireEvent.click(within(dialog).getByRole("button", { name: EN.newChat }));
    fireEvent.click(within(dialog).getByRole("button", { name: EN.history }));
    fireEvent.click(within(dialog).getByRole("button", { name: EN.deleteConversation }));
    expect(within(dialog).getByText(EN.noHistory)).toBeInTheDocument();
  });
});

describe("InfinityAiPanel languages", () => {
  it("offers Auto, English and Kiswahili, starting on Auto in English", () => {
    const { dialog } = renderPanel();
    const select = within(dialog).getByRole("combobox", { name: /Reply language/ });
    expect(select).toHaveValue("auto");
    expect(within(select).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "Auto (match my question)",
      "English",
      "Kiswahili",
    ]);
    expect(dialog).toHaveAttribute("lang", "en");
  });

  it("switches every label, the briefing and the suggestions to Kiswahili", async () => {
    const { dialog } = renderPanel(vi.fn<Ask>(), vi.fn().mockResolvedValue(merchantBriefing()));
    await waitFor(() => expect(within(dialog).getByText("Good afternoon, Neema")).toBeInTheDocument());
    chooseLanguage(dialog, "sw");

    expect(dialog).toHaveAttribute("lang", "sw");
    expect(within(dialog).getByText("Habari za mchana, Neema")).toBeInTheDocument();
    expect(within(dialog).getByText(/Inahitaji uangalizi/)).toBeInTheDocument();
    expect(within(dialog).getByText("Malipo 1 yaliyoshindikana leo · Malipo 3 bado yanasubiri")).toBeInTheDocument();
    expect(within(dialog).getByText(SW.cards.revenue_today).nextSibling).toHaveTextContent("TZS 20,000.00");
    expect(within(dialog).getByText(SW.cards.network_status).nextSibling).toHaveTextContent("Inafanya kazi kawaida");
    expect(within(dialog).getByText(SW.networkInferred)).toBeInTheDocument();
    expect(within(dialog).getByText("Ujumbe 4 kati ya 100 leo")).toBeInTheDocument();
    for (const suggestion of MERCHANT_AI_COPY.suggestions.sw) {
      expect(within(dialog).getByRole("button", { name: suggestion })).toBeInTheDocument();
    }
    expect(within(dialog).getByRole("combobox", { name: /Lugha ya majibu/ })).toHaveValue("sw");
    expect(within(dialog).getByLabelText(SW.inputLabel)).toHaveAttribute("placeholder", SW.placeholder);
    for (const name of [SW.send, SW.close, SW.newChat, SW.history]) {
      expect(within(dialog).getByRole("button", { name })).toBeInTheDocument();
    }
    expect(within(dialog).getByText(SW.disclaimer)).toBeInTheDocument();
    expect(within(dialog).queryByText(/can make mistakes/)).not.toBeInTheDocument();
    // Many role lookups over a large tree: slow under a loaded test run.
  }, 20_000);

  it("sends the explicit choice to the API", async () => {
    const { ask, dialog } = renderPanel(vi.fn<Ask>().mockResolvedValue(reply({ language: "sw", reply: "Sawa" })));
    chooseLanguage(dialog, "sw");
    type(dialog, "Was TXN-1 paid?", SW);
    await waitFor(() => expect(within(dialog).getByText("Sawa")).toBeInTheDocument());
    expect(ask).toHaveBeenCalledWith([{ role: "user", content: "Was TXN-1 paid?" }], "sw");
  });

  it("remembers the choice for next time", () => {
    window.localStorage.setItem(AI_LANGUAGE_STORAGE_KEY, "sw");
    const { dialog } = renderPanel();
    expect(dialog).toHaveAttribute("lang", "sw");
    expect(within(dialog).getByRole("combobox")).toHaveValue("sw");
  });

  it("defaults to Kiswahili when the page language is Kiswahili", () => {
    document.documentElement.lang = "sw";
    const { dialog } = renderPanel();
    expect(within(dialog).getByRole("combobox")).toHaveValue("sw");
  });

  it("ignores a stored value that is not a language", () => {
    window.localStorage.setItem(AI_LANGUAGE_STORAGE_KEY, "fr");
    const { dialog } = renderPanel();
    expect(within(dialog).getByRole("combobox")).toHaveValue("auto");
  });

  it("on Auto, follows a Kiswahili question while waiting and the reply's language after", async () => {
    let resolve: (value: AiChatReply) => void = () => {};
    const ask = vi.fn<Ask>().mockReturnValue(new Promise((r) => (resolve = r)));
    const { dialog } = renderPanel(ask);

    type(dialog, "Je, malipo ya jana yamefanikiwa?");
    expect(within(dialog).getByText(SW.checking)).toBeInTheDocument();
    expect(ask).toHaveBeenCalledWith(expect.any(Array), "auto");

    await act(async () => resolve(reply({ language: "sw", reply: "Malipo hayo yamefanikiwa." })));
    const answer = within(dialog).getByText("Malipo hayo yamefanikiwa.");
    expect(answer.closest("[lang]")).toHaveAttribute("lang", "sw");
    expect(dialog).toHaveAttribute("lang", "sw");
    expect(within(dialog).getByText(SW.disclaimer)).toBeInTheDocument();
  });

  it("shows errors in Kiswahili rather than the API's English", async () => {
    const ask = vi
      .fn<Ask>()
      .mockRejectedValueOnce(new Error("Upstream exploded"))
      .mockRejectedValueOnce(new Error("Too many questions in a short time. Please wait a minute and try again."))
      .mockRejectedValueOnce(new Error("You've used today's 100 InfinityPay AI questions. The allowance resets at midnight."));
    const { dialog } = renderPanel(ask);
    chooseLanguage(dialog, "sw");

    type(dialog, "Je, malipo yamefika?", SW);
    await waitFor(() => expect(within(dialog).getByRole("alert")).toHaveTextContent(SW.error));
    expect(within(dialog).getByRole("alert")).not.toHaveTextContent("Upstream");
    type(dialog, "Je, malipo yamefika?", SW);
    await waitFor(() => expect(within(dialog).getByRole("alert")).toHaveTextContent(SW.rateLimited));
    type(dialog, "Je, malipo yamefika?", SW);
    await waitFor(() => expect(within(dialog).getByRole("alert")).toHaveTextContent(SW.dailyLimit));
  });
});

describe("InfinityPay AI strings", () => {
  it("has a Kiswahili version of every panel string", () => {
    expect(Object.keys(SW).sort()).toEqual(Object.keys(EN).sort());
    for (const key of Object.keys(EN) as (keyof typeof EN)[]) {
      if (typeof EN[key] !== "string") continue;
      expect((SW[key] as string).trim(), key).not.toBe("");
      // The product name is the only string that is the same in both.
      if (key !== "title") expect(SW[key], key).not.toBe(EN[key]);
    }
    expect(Object.keys(SW.attention).sort()).toEqual(Object.keys(EN.attention).sort());
    expect(Object.keys(SW.cards).sort()).toEqual(Object.keys(EN.cards).sort());
    for (const code of Object.keys(EN.attention) as (keyof typeof EN.attention)[]) {
      expect(SW.attention[code](2)).toContain("2");
      expect(EN.attention[code](2)).toContain("2");
      expect(SW.attention[code](2)).not.toBe(EN.attention[code](2));
    }
  });

  it("has the same number of suggestions in both languages", () => {
    for (const copy of [MERCHANT_AI_COPY, ADMIN_AI_COPY]) {
      expect(copy.suggestions.sw).toHaveLength(copy.suggestions.en.length);
    }
  });

  it("never words an uncertain state as normal", () => {
    expect(SW.networkWords.unknown).toMatch(/Haijulikani/);
    expect(SW.networkWords.some_failures).toMatch(/Hitilafu/);
    expect(SW.healthWords.partly_unknown).toMatch(/Haijulikani/);
    expect(SW.networkInferred).toMatch(/inakisiwa/);
  });

  it("formats money exactly and masks phones in history titles", () => {
    expect(formatMoney([{ currency: "TZS", amount: "20000.5" }])).toBe("TZS 20,000.50");
    expect(formatMoney([])).toBe("TZS 0.00");
    expect(conversationTitle("Did +255 755 123 456 pay?")).not.toMatch(/755 123/);
    expect(conversationTitle("x".repeat(100))).toHaveLength(58);
  });

  it("guesses the question's language like the API does", () => {
    expect(guessLanguage("Je, malipo kutoka 0755 123 456 leo yamefanikiwa?")).toBe("sw");
    expect(guessLanguage("Was the payment from yesterday successful?")).toBe("en");
    expect(guessLanguage("TXN-1234")).toBeNull();
  });
});
