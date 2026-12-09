import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { UserRole } from "@infinity/shared";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { MerchantUser } from "@/lib/portal/types";

const membership: MerchantUser = {
  id: "row-1",
  user_id: "user-1",
  merchant_id: "merchant-1",
  full_name: "Amina Admin",
  email: "amina@merchant.co.tz",
  role: UserRole.MERCHANT_ADMIN,
  status: "active",
  created_at: "2026-08-01T10:00:00Z",
  updated_at: "2026-08-01T10:00:00Z",
};

const push = vi.fn();
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push }),
}));

const askInfinityAi = vi.fn();
vi.mock("@/lib/portal/api", () => ({
  getMyMembership: vi.fn().mockResolvedValue(membership),
  getMyMerchant: vi.fn().mockResolvedValue({ business_name: "Acme Ltd" }),
  askInfinityAi: (...args: unknown[]) => askInfinityAi(...args),
  getMerchantPlatformStatus: vi.fn().mockResolvedValue(null),
  getMerchantAiBriefing: vi.fn().mockResolvedValue(null),
}));

vi.mock("@/lib/supabase/logout", () => ({
  merchantLogout: vi.fn(),
}));

describe("Topbar", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("shows the signed-in user's real name, email, and role in the account menu", async () => {
    const { Topbar } = await import("./topbar");
    render(<Topbar onOpenSidebar={() => {}} />);

    fireEvent.click(screen.getByLabelText("Account menu"));

    // Generous timeout: two mocked fetches resolve after render, and under a
    // full parallel test run the default 1s was occasionally not enough.
    await waitFor(() => expect(screen.getByText("Amina Admin")).toBeInTheDocument(), { timeout: 5000 });
    const menu = screen.getByRole("menu", { name: "Account" });
    expect(within(menu).getByText("amina@merchant.co.tz")).toBeInTheDocument();
    // Role and business, as in Infinity Billing ("Owner · Infinity").
    await waitFor(() => expect(within(menu).getByText("Admin · Acme Ltd")).toBeInTheDocument(), { timeout: 5000 });
    expect(within(menu).getByRole("button", { name: "Sign out" })).toBeInTheDocument();
    expect(within(menu).getByRole("menuitem", { name: "Settings" })).toHaveAttribute("href", "/dashboard/profile");
    expect(within(menu).queryByText("Theme")).not.toBeInTheDocument();
    expect(within(menu).queryByText("Language")).not.toBeInTheDocument();
  });

  it("does not show a notifications bell", async () => {
    const { Topbar } = await import("./topbar");
    render(<Topbar onOpenSidebar={() => {}} />);

    expect(screen.queryByLabelText("Notifications")).not.toBeInTheDocument();
  });

  it("replaces the header's Pay by Link shortcut with Ask InfinityPay AI", async () => {
    const { Topbar } = await import("./topbar");
    render(<Topbar onOpenSidebar={() => {}} />);

    expect(screen.queryByRole("link", { name: /Pay by Link/i })).not.toBeInTheDocument();
    expect(screen.queryByText(/Quick Pay by Link|New Pay by Link/i)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Ask InfinityPay AI" })).toHaveAttribute("aria-haspopup", "dialog");
  });

  it("opens the InfinityPay AI panel from the header and returns focus when it closes", async () => {
    const { Topbar } = await import("./topbar");
    render(<Topbar onOpenSidebar={() => {}} />);

    const trigger = screen.getByRole("button", { name: "Ask InfinityPay AI" });
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(trigger);

    const dialog = screen.getByRole("dialog", { name: "InfinityPay AI" });
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    expect(within(dialog).getByLabelText("Your question")).toHaveFocus();
    expect(within(dialog).getByText(/can make mistakes/i)).toBeInTheDocument();

    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(trigger).toHaveFocus();
  });

  it("keeps Pay by Link available in the sidebar", async () => {
    const { PORTAL_NAV_GROUPS } = await import("./nav-items");
    const hrefs = PORTAL_NAV_GROUPS.flatMap((group) => group.items.map((item) => item.href));
    expect(hrefs).toContain("/dashboard/pay-by-link");
  });

  it("has no separate help icon; Help in the account menu shows the real support email, not a silent mailto link", async () => {
    const { Topbar } = await import("./topbar");
    render(<Topbar onOpenSidebar={() => {}} />);

    expect(screen.queryByLabelText("Help")).not.toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Account menu"));
    fireEvent.click(screen.getByRole("menuitem", { name: "Help" }));

    expect(screen.getByText("info@infinitypay.me")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open in email app" })).toHaveAttribute(
      "href",
      "mailto:info@infinitypay.me",
    );
  });
});
