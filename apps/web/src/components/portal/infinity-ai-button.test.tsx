import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const getMerchantAiBriefing = vi.fn();
vi.mock("@/lib/portal/api", () => ({
  askInfinityAi: vi.fn(),
  getMerchantAiBriefing: () => getMerchantAiBriefing(),
}));

beforeEach(() => {
  window.localStorage.clear();
  getMerchantAiBriefing.mockReset();
});

describe("InfinityAiButton", () => {
  it("loads today's figures only when the drawer opens, and again on each open", async () => {
    getMerchantAiBriefing.mockResolvedValue({
      scope: "merchant",
      time_of_day: "evening",
      first_name: "Neema",
      cards: {
        revenue_today: [{ currency: "TZS", amount: "0.00" }],
        successful_payments_today: 0,
        failed_payments_today: 0,
        pending_payments_today: 0,
        network_status: "some_failures",
      },
      attention: [{ code: "networks_with_failures", count: 1 }],
      truncated: false,
      official_network_status_connected: false,
      usage: { used: 0, limit: 100 },
      ai_enabled: true,
    });
    const { InfinityAiButton } = await import("./infinity-ai-button");
    render(<InfinityAiButton />);
    expect(getMerchantAiBriefing).not.toHaveBeenCalled();

    const trigger = screen.getByRole("button", { name: "Ask InfinityPay AI" });
    fireEvent.click(trigger);
    const dialog = screen.getByRole("dialog");
    await waitFor(() => expect(within(dialog).getByText("Good evening, Neema")).toBeInTheDocument());
    expect(within(dialog).getByText("1 network seeing more failures than usual")).toBeInTheDocument();
    expect(within(dialog).getByText("Payment Networks").nextSibling).toHaveTextContent("Some failures");
    expect(getMerchantAiBriefing).toHaveBeenCalledTimes(1);

    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(trigger).toHaveFocus();
    fireEvent.click(trigger);
    await waitFor(() => expect(getMerchantAiBriefing).toHaveBeenCalledTimes(2));
  });
});
