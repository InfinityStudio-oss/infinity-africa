import { readFileSync } from "node:fs";
import path from "node:path";

import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { AiChatMessage, AiChatReply } from "@/lib/ai/types";

import { InfinityAiPanel } from "./infinity-ai-panel";

function renderPanel(ask = vi.fn<(m: AiChatMessage[]) => Promise<AiChatReply>>()) {
  const onClose = vi.fn();
  render(
    <InfinityAiPanel open onClose={onClose} ask={ask} intro="Ask about your payments." suggestions={["Was it paid?"]} />,
  );
  return { ask, onClose, dialog: screen.getByRole("dialog", { name: /Ask InfinityPay AI/i }) };
}

function type(dialog: HTMLElement, text: string) {
  fireEvent.change(within(dialog).getByLabelText("Your question"), { target: { value: text } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Send question" }));
}

describe("InfinityAiPanel", () => {
  it("sends the conversation and shows the answer with its sources", async () => {
    const { ask, dialog } = renderPanel(
      vi.fn().mockResolvedValue({
        reply: "Payment TXN-1 is successful.",
        status: "answered",
        sources: ["InfinityPay payment records"],
        disclaimer: "",
      }),
    );
    type(dialog, "Was TXN-1 paid?");

    await waitFor(() => expect(within(dialog).getByText("Payment TXN-1 is successful.")).toBeInTheDocument());
    expect(ask).toHaveBeenCalledWith([{ role: "user", content: "Was TXN-1 paid?" }]);
    expect(within(dialog).getByText("From: InfinityPay payment records")).toBeInTheDocument();
  });

  it("renders the answer as plain text, never as HTML", async () => {
    const { dialog } = renderPanel(
      vi.fn().mockResolvedValue({ reply: '<img src=x onerror="alert(1)"><b>bold</b>', status: "answered", sources: [], disclaimer: "" }),
    );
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
    const { dialog } = renderPanel(vi.fn().mockRejectedValue(new Error("Too many questions in a short time.")));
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
    const { dialog } = renderPanel(vi.fn().mockResolvedValue({ reply: "ok", status: "answered", sources: [], disclaimer: "" }));
    type(dialog, "Was 0755 123 456 paid?");
    await waitFor(() => expect(within(dialog).getByText("ok")).toBeInTheDocument());
    expect(setItem).not.toHaveBeenCalled();
    expect(dialog).toHaveClass("ph-no-capture");

    // No analytics module is reachable from the panel or the portal button.
    for (const file of ["infinity-ai-panel.tsx", "../portal/infinity-ai-button.tsx"]) {
      const source = readFileSync(path.resolve(__dirname, file), "utf8");
      expect(source).not.toMatch(/from\s+["'][^"']*(posthog|analytics)[^"']*["']/i);
      expect(source).not.toMatch(/\.capture\(/);
    }
  });
});
