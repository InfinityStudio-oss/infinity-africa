import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { NETWORK_STATUS_STRINGS } from "@/lib/ai/i18n";

const getMerchantPlatformStatus = vi.fn();
vi.mock("@/lib/portal/api", () => ({
  askInfinityAi: vi.fn(),
  getMerchantPlatformStatus: () => getMerchantPlatformStatus(),
}));

beforeEach(() => {
  window.localStorage.clear();
  getMerchantPlatformStatus.mockReset();
});

describe("InfinityAiButton network status", () => {
  it("shows the general network status in English and Kiswahili, keeping operator names", async () => {
    getMerchantPlatformStatus.mockResolvedValue({
      overall: "some_failures",
      networks: [
        { name: "M-Pesa", status: "some_failures" },
        { name: "Airtel Money", status: "unknown" },
        { name: "Mixx by Yas", status: "operating_normally" },
      ],
      checked_at: "2026-12-09T10:00:00Z",
      window_minutes: 60,
      basis: "inferred_from_infinitypay_telemetry",
      note: "",
    });
    const { InfinityAiButton } = await import("./infinity-ai-button");
    render(<InfinityAiButton />);
    expect(getMerchantPlatformStatus).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Ask InfinityPay AI" }));
    const dialog = screen.getByRole("dialog");
    const en = NETWORK_STATUS_STRINGS.en;
    await waitFor(() => expect(within(dialog).getByText(en.overall.some_failures)).toBeInTheDocument());
    expect(within(dialog).getByText("M-Pesa: more failures than usual · Airtel Money: unknown")).toBeInTheDocument();
    expect(within(dialog).getByText(en.note)).toBeInTheDocument();

    fireEvent.change(within(dialog).getByRole("combobox"), { target: { value: "sw" } });
    const sw = NETWORK_STATUS_STRINGS.sw;
    expect(within(dialog).getByText(sw.overall.some_failures)).toBeInTheDocument();
    expect(within(dialog).getByText("M-Pesa: hitilafu nyingi kuliko kawaida · Airtel Money: haijulikani")).toBeInTheDocument();
    expect(within(dialog).getByText(sw.note)).toBeInTheDocument();
  });

  it("says the status is unavailable, in Kiswahili too, when it cannot be loaded", async () => {
    window.localStorage.setItem("infinitypay.ai.language", "sw");
    getMerchantPlatformStatus.mockResolvedValue(null);
    const { InfinityAiButton } = await import("./infinity-ai-button");
    render(<InfinityAiButton />);
    fireEvent.click(screen.getByRole("button", { name: "Ask InfinityPay AI" }));
    await waitFor(() => expect(screen.getByText(NETWORK_STATUS_STRINGS.sw.unavailable)).toBeInTheDocument());
  });
});
