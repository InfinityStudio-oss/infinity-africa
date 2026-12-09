import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { AiKnowledgeEntry, AiKnowledgeList } from "@/lib/ai/types";

const entry: AiKnowledgeEntry = {
  id: "e1",
  entry_type: "operating_hours",
  title: "Opening hours",
  content: "Mon-Sat 08:00-20:00",
  customer_visible: true,
  created_at: "2026-12-09T10:00:00Z",
  updated_at: "2026-12-09T10:00:00Z",
};

const getAiKnowledge = vi.fn<() => Promise<AiKnowledgeList | null>>();
const addAiKnowledge = vi.fn();
const deleteAiKnowledge = vi.fn();
vi.mock("@/lib/portal/api", () => ({
  getAiKnowledge: () => getAiKnowledge(),
  addAiKnowledge: (...args: unknown[]) => addAiKnowledge(...args),
  deleteAiKnowledge: (...args: unknown[]) => deleteAiKnowledge(...args),
}));

async function renderSettings() {
  const { AiKnowledgeSettings } = await import("./ai-knowledge-settings");
  render(<AiKnowledgeSettings />);
}

describe("AiKnowledgeSettings", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("shows the empty state and adds an entry for an Admin", async () => {
    getAiKnowledge.mockResolvedValue({ entries: [], limit: 50, can_edit: true });
    addAiKnowledge.mockResolvedValue({ ...entry, entry_type: "support_contact", title: "Support", content: "Email us", customer_visible: false });
    await renderSettings();

    await waitFor(() => expect(screen.getByText("No entries yet")).toBeInTheDocument());
    fireEvent.change(screen.getByLabelText("Type"), { target: { value: "support_contact" } });
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "  Support " } });
    fireEvent.change(screen.getByLabelText("Content"), { target: { value: "Email us" } });
    fireEvent.click(screen.getByLabelText("Customers may see this"));
    fireEvent.click(screen.getByRole("button", { name: /Add entry/ }));

    await waitFor(() =>
      expect(addAiKnowledge).toHaveBeenCalledWith({
        entry_type: "support_contact",
        title: "Support",
        content: "Email us",
        customer_visible: false,
      }),
    );
    const list = await screen.findByRole("list", { name: "Knowledge entries" });
    expect(within(list).getByText("Support")).toBeInTheDocument();
    expect(within(list).getByText(/Team only/)).toBeInTheDocument();
    expect(screen.getByLabelText("Title")).toHaveValue("");
  });

  it("asks for a title and content before sending anything", async () => {
    getAiKnowledge.mockResolvedValue({ entries: [], limit: 50, can_edit: true });
    await renderSettings();
    await screen.findByText("No entries yet");
    fireEvent.click(screen.getByRole("button", { name: /Add entry/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Add a title");
    expect(addAiKnowledge).not.toHaveBeenCalled();
  });

  it("deletes an entry after confirming", async () => {
    getAiKnowledge.mockResolvedValue({ entries: [entry], limit: 50, can_edit: true });
    deleteAiKnowledge.mockResolvedValue(undefined);
    vi.spyOn(window, "confirm").mockReturnValue(true);
    await renderSettings();

    fireEvent.click(await screen.findByRole("button", { name: "Delete Opening hours" }));
    await waitFor(() => expect(deleteAiKnowledge).toHaveBeenCalledWith("e1"));
    await waitFor(() => expect(screen.getByText("No entries yet")).toBeInTheDocument());
  });

  it("shows staff the entries without add or delete controls", async () => {
    getAiKnowledge.mockResolvedValue({ entries: [entry], limit: 50, can_edit: false });
    await renderSettings();

    expect(await screen.findByText("Opening hours")).toBeInTheDocument();
    expect(screen.getByText("Only an Admin can add or delete entries.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Add entry/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Delete/ })).not.toBeInTheDocument();
  });

  it("shows the server's message when the add fails", async () => {
    getAiKnowledge.mockResolvedValue({ entries: [], limit: 50, can_edit: true });
    addAiKnowledge.mockRejectedValue(new Error("You can keep up to 50 entries. Delete one to add another."));
    await renderSettings();
    await screen.findByText("No entries yet");
    fireEvent.change(screen.getByLabelText("Title"), { target: { value: "x" } });
    fireEvent.change(screen.getByLabelText("Content"), { target: { value: "y" } });
    fireEvent.click(screen.getByRole("button", { name: /Add entry/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("up to 50 entries");
  });
});
