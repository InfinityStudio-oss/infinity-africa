import { readFileSync } from "node:fs";
import path from "node:path";

import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  ADMIN_AI_COPY,
  AI_LANGUAGE_STORAGE_KEY,
  AI_PANEL_STRINGS,
  MERCHANT_AI_COPY,
  NETWORK_STATUS_STRINGS,
  guessLanguage,
  type AiLanguageChoice,
} from "@/lib/ai/i18n";
import type { AiChatMessage, AiChatReply } from "@/lib/ai/types";

import { InfinityAiPanel } from "./infinity-ai-panel";

type Ask = (m: AiChatMessage[], language: AiLanguageChoice) => Promise<AiChatReply>;

function reply(overrides: Partial<AiChatReply> = {}): AiChatReply {
  return { reply: "ok", status: "answered", language: "en", sources: [], disclaimer: "", ...overrides };
}

function renderPanel(ask = vi.fn<Ask>()) {
  const onClose = vi.fn();
  render(<InfinityAiPanel open onClose={onClose} ask={ask} copy={MERCHANT_AI_COPY} />);
  return { ask, onClose, dialog: screen.getByRole("dialog") };
}

function type(dialog: HTMLElement, text: string, labels = AI_PANEL_STRINGS.en) {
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

  it("says plainly that it can be wrong and where verified status lives", () => {
    const { dialog } = renderPanel();
    expect(within(dialog).getByText(/can make mistakes/i)).toHaveTextContent(/InfinityPay's records/);
    expect(within(dialog).getByText(/Read-only/)).toBeInTheDocument();
  });

  it("shows an error instead of a fake answer when the request fails", async () => {
    const { dialog } = renderPanel(vi.fn<Ask>().mockRejectedValue(new Error("Too many questions in a short time.")));
    type(dialog, "hi");
    await waitFor(() => expect(within(dialog).getByRole("alert")).toHaveTextContent("Too many questions"));
  });

  it("closes on Escape and keeps Tab inside the dialog", () => {
    const { onClose, dialog } = renderPanel();
    const close = within(dialog).getByRole("button", { name: "Close InfinityPay AI" });
    close.focus();
    fireEvent.keyDown(dialog, { key: "Tab", shiftKey: true });
    expect(dialog.contains(document.activeElement)).toBe(true);
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(onClose).toHaveBeenCalled();
  });

  it("keeps the conversation out of storage and analytics", async () => {
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    const { dialog } = renderPanel(vi.fn<Ask>().mockResolvedValue(reply()));
    type(dialog, "Was 0755 123 456 paid?");
    await waitFor(() => expect(within(dialog).getByText("ok")).toBeInTheDocument());
    expect(setItem).not.toHaveBeenCalled();
    expect(dialog).toHaveClass("ph-no-capture");

    // Choosing a language stores that word and nothing else.
    chooseLanguage(dialog, "sw");
    expect(setItem.mock.calls).toEqual([[AI_LANGUAGE_STORAGE_KEY, "sw"]]);

    // No analytics module is reachable from the panel or the portal button.
    for (const file of ["infinity-ai-panel.tsx", "../portal/infinity-ai-button.tsx", "../../lib/ai/i18n.ts"]) {
      const source = readFileSync(path.resolve(__dirname, file), "utf8");
      expect(source).not.toMatch(/from\s+["'][^"']*(posthog|analytics)[^"']*["']/i);
      expect(source).not.toMatch(/\.capture\(/);
    }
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

  it("switches every panel label, suggestion and notice to Kiswahili", () => {
    const { dialog } = renderPanel();
    chooseLanguage(dialog, "sw");
    const sw = AI_PANEL_STRINGS.sw;

    expect(dialog).toHaveAttribute("lang", "sw");
    expect(screen.getByRole("dialog", { name: /Uliza InfinityPay AI/ })).toBe(dialog);
    expect(within(dialog).getByText(sw.subtitle)).toBeInTheDocument();
    expect(within(dialog).getByRole("combobox", { name: /Lugha ya majibu/ })).toHaveValue("sw");
    expect(within(dialog).getByText(MERCHANT_AI_COPY.intro.sw)).toBeInTheDocument();
    for (const suggestion of MERCHANT_AI_COPY.suggestions.sw) {
      expect(within(dialog).getByRole("button", { name: suggestion })).toBeInTheDocument();
    }
    expect(within(dialog).getByRole("list", { name: sw.examples })).toBeInTheDocument();
    expect(within(dialog).getByLabelText(sw.inputLabel)).toHaveAttribute("placeholder", MERCHANT_AI_COPY.placeholder.sw);
    expect(within(dialog).getByRole("button", { name: sw.send })).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: sw.close })).toBeInTheDocument();
    expect(within(dialog).getByText(sw.disclaimer)).toBeInTheDocument();
    expect(within(dialog).queryByText(/can make mistakes/)).not.toBeInTheDocument();
  });

  it("sends the explicit choice to the API", async () => {
    const { ask, dialog } = renderPanel(vi.fn<Ask>().mockResolvedValue(reply({ language: "sw", reply: "Sawa" })));
    chooseLanguage(dialog, "sw");
    type(dialog, "Was TXN-1 paid?", AI_PANEL_STRINGS.sw);
    await waitFor(() => expect(within(dialog).getByText("Sawa")).toBeInTheDocument());
    expect(ask).toHaveBeenCalledWith([{ role: "user", content: "Was TXN-1 paid?" }], "sw");
  });

  it("remembers the choice for next time", async () => {
    window.localStorage.setItem(AI_LANGUAGE_STORAGE_KEY, "sw");
    const { dialog } = renderPanel();
    await waitFor(() => expect(dialog).toHaveAttribute("lang", "sw"));
    expect(within(dialog).getByRole("combobox")).toHaveValue("sw");
  });

  it("defaults to Kiswahili when the page language is Kiswahili", async () => {
    document.documentElement.lang = "sw";
    const { dialog } = renderPanel();
    await waitFor(() => expect(within(dialog).getByRole("combobox")).toHaveValue("sw"));
  });

  it("ignores a stored value that is not a language", async () => {
    window.localStorage.setItem(AI_LANGUAGE_STORAGE_KEY, "fr");
    const { dialog } = renderPanel();
    await waitFor(() => expect(within(dialog).getByRole("combobox")).toHaveValue("auto"));
  });

  it("on Auto, follows a Kiswahili question while waiting and the reply's language after", async () => {
    let resolve: (value: AiChatReply) => void = () => {};
    const ask = vi.fn<Ask>().mockReturnValue(new Promise((r) => (resolve = r)));
    const { dialog } = renderPanel(ask);

    type(dialog, "Je, malipo ya jana yamefanikiwa?");
    expect(within(dialog).getByText(AI_PANEL_STRINGS.sw.checking)).toBeInTheDocument();
    expect(ask).toHaveBeenCalledWith(expect.any(Array), "auto");

    await act(async () => resolve(reply({ language: "sw", reply: "Malipo hayo yamefanikiwa." })));
    const answer = within(dialog).getByText("Malipo hayo yamefanikiwa.");
    expect(answer.closest("[lang]")).toHaveAttribute("lang", "sw");
    expect(dialog).toHaveAttribute("lang", "sw");
    expect(within(dialog).getByText(AI_PANEL_STRINGS.sw.disclaimer)).toBeInTheDocument();
  });

  it("shows errors in Kiswahili rather than the API's English", async () => {
    const ask = vi
      .fn<Ask>()
      .mockRejectedValueOnce(new Error("Upstream exploded"))
      .mockRejectedValueOnce(new Error("Too many questions in a short time. Please wait a minute and try again."));
    const { dialog } = renderPanel(ask);
    chooseLanguage(dialog, "sw");

    type(dialog, "Je, malipo yamefika?", AI_PANEL_STRINGS.sw);
    await waitFor(() => expect(within(dialog).getByRole("alert")).toHaveTextContent(AI_PANEL_STRINGS.sw.error));
    expect(within(dialog).getByRole("alert")).not.toHaveTextContent("Upstream");

    type(dialog, "Je, malipo yamefika?", AI_PANEL_STRINGS.sw);
    await waitFor(() => expect(within(dialog).getByRole("alert")).toHaveTextContent(AI_PANEL_STRINGS.sw.rateLimited));
  });

  it("uses the admin copy in both languages", () => {
    render(<InfinityAiPanel open onClose={vi.fn()} ask={vi.fn<Ask>()} copy={ADMIN_AI_COPY} />);
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText(ADMIN_AI_COPY.intro.en)).toBeInTheDocument();
    chooseLanguage(dialog, "sw");
    expect(within(dialog).getByText(ADMIN_AI_COPY.intro.sw)).toBeInTheDocument();
    expect(within(dialog).getByText(/ushauri tu/)).toBeInTheDocument();
  });
});

describe("InfinityPay AI translations", () => {
  it("has a Kiswahili version of every panel string", () => {
    const en = AI_PANEL_STRINGS.en;
    const sw = AI_PANEL_STRINGS.sw;
    expect(Object.keys(sw).sort()).toEqual(Object.keys(en).sort());
    for (const key of Object.keys(en) as (keyof typeof en)[]) {
      expect(sw[key].trim(), key).not.toBe("");
      // The product name is the only string that is the same in both.
      if (key !== "aiSaid") expect(sw[key], key).not.toBe(en[key]);
    }
  });

  it("has the same number of suggestions in both languages, and keeps identifiers as they are", () => {
    for (const copy of [MERCHANT_AI_COPY, ADMIN_AI_COPY]) {
      expect(copy.suggestions.sw).toHaveLength(copy.suggestions.en.length);
      expect(copy.intro.sw).not.toBe(copy.intro.en);
    }
    // A reference, a phone number and an amount appear unchanged.
    expect(MERCHANT_AI_COPY.suggestions.sw.join(" ")).toContain("TXN-");
    expect(MERCHANT_AI_COPY.suggestions.sw.join(" ")).toContain("0755 123 456");
    expect(MERCHANT_AI_COPY.suggestions.sw.join(" ")).toContain("15,000");
  });

  it("never words an uncertain network state as normal", () => {
    const sw = NETWORK_STATUS_STRINGS.sw;
    expect(sw.overall.unknown).toMatch(/haijulikani/);
    expect(sw.overall.some_failures).toMatch(/hitilafu/);
    expect(sw.note).toMatch(/si taarifa rasmi/);
  });

  it("guesses the question's language like the API does", () => {
    expect(guessLanguage("Je, malipo kutoka 0755 123 456 leo yamefanikiwa?")).toBe("sw");
    expect(guessLanguage("Was the payment from yesterday successful?")).toBe("en");
    expect(guessLanguage("TXN-1234")).toBeNull();
  });
});
