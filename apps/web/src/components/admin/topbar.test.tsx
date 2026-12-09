import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const push = vi.fn();
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push }),
}));

const askAdminInfinityAiAction = vi.fn();
vi.mock("@/lib/admin/live-actions", () => ({
  askAdminInfinityAiAction: (...args: unknown[]) => askAdminInfinityAiAction(...args),
  getAdminAiBriefingAction: vi.fn().mockResolvedValue({
    scope: "super_admin",
    time_of_day: "morning",
    first_name: "Asha",
    cards: {
      collections_today: [{ currency: "TZS", amount: "0.00" }],
      successful_payments_today: 0,
      failed_payments_today: 0,
      pending_payments_today: 0,
      platform_health: "operational",
    },
    attention: [],
    truncated: false,
    official_network_status_connected: false,
    usage: { used: 0, limit: 100 },
    ai_enabled: true,
  }),
}));

vi.mock("@/lib/supabase/logout", () => ({
  adminLogout: vi.fn(),
}));

describe("AdminTopbar", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("has no notification bell or separate help icon in the header", async () => {
    const { AdminTopbar } = await import("./topbar");
    render(<AdminTopbar onOpenSidebar={() => {}} adminEmail="ceo@infinitypay.me" adminFullName={null} />);

    expect(screen.queryByLabelText("Notifications")).not.toBeInTheDocument();
    expect(screen.queryByText("help_outline")).not.toBeInTheDocument();
    expect(screen.queryByText("notifications")).not.toBeInTheDocument();
  });

  it("shows the signed-in admin's real name, email, and role in the account menu", async () => {
    const { AdminTopbar } = await import("./topbar");
    render(<AdminTopbar onOpenSidebar={() => {}} adminEmail="ceo@infinitypay.me" adminFullName="Amina CEO" />);

    fireEvent.click(screen.getByLabelText("Account menu"));

    // "Amina CEO" appears twice once the menu is open: once as the
    // always-visible topbar label next to the avatar, and once inside the
    // dropdown's identity header — the dropdown copy renders last in the DOM.
    await waitFor(() => expect(screen.getAllByText("Amina CEO").length).toBeGreaterThan(1));
    const menu = screen.getByRole("menu", { name: "Account" });
    expect(within(menu).getByText("Amina CEO")).toBeInTheDocument();
    expect(within(menu).getByText("ceo@infinitypay.me")).toBeInTheDocument();
    expect(within(menu).getByText("Super Admin")).toBeInTheDocument();
    expect(within(menu).getByRole("button", { name: "Sign out" })).toBeInTheDocument();
    expect(within(menu).getByRole("menuitem", { name: "Profile" })).toHaveAttribute("href", "/super-admin/profile");
    expect(within(menu).getByRole("menuitem", { name: "Settings" })).toHaveAttribute("href", "/super-admin/settings");
    expect(within(menu).getByRole("menuitem", { name: "Help" })).toHaveAttribute("href", "/developers");
    // Like Infinity Billing's menu, minus theme and language switches.
    expect(within(menu).queryByText("Theme")).not.toBeInTheDocument();
    expect(within(menu).queryByText("Language")).not.toBeInTheDocument();
  });

  it("falls back to an email-derived initial when no full name is set yet", async () => {
    const { AdminTopbar } = await import("./topbar");
    render(<AdminTopbar onOpenSidebar={() => {}} adminEmail="ceo@infinitypay.me" adminFullName={null} />);

    expect(screen.getByLabelText("Account menu")).toHaveTextContent("C");
  });

  /**
   * The search box used to be decoration: no value, no onChange, no
   * form, no handler. An admin could type into it and press Enter and
   * nothing whatsoever happened, while the placeholder advertised a
   * search across businesses, transactions and invoices.
   *
   * These assert the two halves of the repair — that it navigates, and
   * that it only claims what it does.
   */
  describe("the search box", () => {
    it("searches businesses on submit", async () => {
      const { AdminTopbar } = await import("./topbar");
      render(<AdminTopbar onOpenSidebar={() => {}} adminEmail="ceo@infinitypay.me" />);

      const input = screen.getByRole("searchbox", { name: /search businesses/i });
      fireEvent.change(input, { target: { value: "Hotspot" } });
      fireEvent.submit(input.closest("form")!);

      expect(push).toHaveBeenCalledWith("/super-admin/merchants?search=Hotspot");
    });

    it("escapes the term rather than pasting it into the URL raw", async () => {
      const { AdminTopbar } = await import("./topbar");
      render(<AdminTopbar onOpenSidebar={() => {}} adminEmail="ceo@infinitypay.me" />);

      const input = screen.getByRole("searchbox", { name: /search businesses/i });
      fireEvent.change(input, { target: { value: "Benny & Co" } });
      fireEvent.submit(input.closest("form")!);

      expect(push).toHaveBeenCalledWith("/super-admin/merchants?search=Benny%20%26%20Co");
    });

    it("clears the filter on an empty submit instead of searching for nothing", async () => {
      const { AdminTopbar } = await import("./topbar");
      render(<AdminTopbar onOpenSidebar={() => {}} adminEmail="ceo@infinitypay.me" />);

      const input = screen.getByRole("searchbox", { name: /search businesses/i });
      fireEvent.change(input, { target: { value: "   " } });
      fireEvent.submit(input.closest("form")!);

      expect(push).toHaveBeenCalledWith("/super-admin/merchants");
    });

    it("does not promise searches it cannot perform", async () => {
      const { AdminTopbar } = await import("./topbar");
      render(<AdminTopbar onOpenSidebar={() => {}} adminEmail="ceo@infinitypay.me" />);

      const input = screen.getByRole("searchbox", { name: /search businesses/i });
      expect(input.getAttribute("placeholder")).not.toMatch(/transactions|invoices/i);
    });
  });

  it("opens the advisory InfinityPay AI panel from the header", async () => {
    const { AdminTopbar } = await import("./topbar");
    render(<AdminTopbar onOpenSidebar={() => {}} />);
    const trigger = screen.getByRole("button", { name: "Ask InfinityPay AI" });
    fireEvent.click(trigger);
    const dialog = screen.getByRole("dialog", { name: "InfinityPay AI" });
    expect(await within(dialog).findByText("Good morning, Asha")).toBeInTheDocument();
    expect(within(dialog).getByText("Platform Health").nextSibling).toHaveTextContent("Operational");
    expect(within(dialog).getByText(/never moves money or changes settings/)).toBeInTheDocument();
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(trigger).toHaveFocus();
  });
});
