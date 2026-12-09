import { act } from "@testing-library/react";
import { UserRole } from "@infinity/shared";
import { hydrateRoot, type Root } from "react-dom/client";
import { renderToString } from "react-dom/server";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

/**
 * A hard refresh of the merchant portal, as the browser receives it: the
 * server's HTML first, then React hydrating that same HTML.
 *
 * The remembered "view as" role used to exist only in localStorage, so the
 * server always rendered the Admin navigation and a Staff or Developer
 * view swapped to its own menu only once the JavaScript had run. The role
 * now reaches the server through its cookie (initialRole), and these tests
 * pin that the first HTML already carries the right navigation, that
 * hydration keeps it without a mismatch, and that no placeholder text
 * ("?") is painted in the header while the profile loads.
 */

const pathname = vi.hoisted(() => ({ current: "/portal/transactions" }));

vi.mock("next/navigation", () => ({
  usePathname: () => pathname.current,
  useRouter: () => ({ push: vi.fn() }),
}));

vi.mock("@/lib/portal/api", () => ({
  getMyMembership: vi.fn(() => new Promise(() => {})),
  getMyMerchant: vi.fn(() => new Promise(() => {})),
  askInfinityAi: vi.fn(),
  getMerchantPlatformStatus: vi.fn().mockResolvedValue(null),
  getMerchantAiBriefing: vi.fn().mockResolvedValue(null),
}));

vi.mock("@/lib/supabase/logout", () => ({
  merchantLogout: vi.fn(),
}));

// The shell pulls in a large module graph; import it once up front so the
// first test is not timed on a cold import.
beforeAll(async () => {
  await import("./portal-shell");
}, 60_000);

let root: Root | null = null;
let container: HTMLDivElement;

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
});

afterEach(() => {
  act(() => root?.unmount());
  root = null;
  container.remove();
  document.cookie = "infinity_portal_role=; Path=/; Max-Age=0";
  window.localStorage.clear();
  pathname.current = "/portal/transactions";
  vi.restoreAllMocks();
});

async function hardRefresh(initialRole?: UserRole) {
  const { PortalShell } = await import("./portal-shell");
  const tree = (
    <PortalShell initialRole={initialRole}>
      <p>page content</p>
    </PortalShell>
  );
  const serverHtml = renderToString(tree);
  container.innerHTML = serverHtml;
  const serverText = container.textContent ?? "";
  const serverNav = container.querySelector("aside nav")?.textContent ?? "";

  const errors = vi.spyOn(console, "error").mockImplementation(() => {});
  const recoverable: unknown[] = [];
  await act(async () => {
    root = hydrateRoot(container, tree, { onRecoverableError: (error) => recoverable.push(error) });
  });
  return { serverText, serverNav, errors, recoverable, nav: () => container.querySelector("aside nav")?.textContent ?? "" };
}

const ADMIN_ONLY = ["Wallet", "Withdrawals", "Payouts", "Pay by Link"];

describe("merchant portal on a hard refresh", () => {
  it("server-renders the remembered Staff navigation, not the Admin one", async () => {
    const { serverText, nav } = await hardRefresh(UserRole.MERCHANT_STAFF);

    for (const label of ["Overview", "Collections", "Invoices", "Transactions", "Settings"]) {
      expect(serverText).toContain(label);
    }
    for (const label of ADMIN_ONLY) {
      expect(serverText).not.toContain(label);
      expect(nav()).not.toContain(label);
    }
  });

  it("server-renders the Developer navigation for a remembered Developer view", async () => {
    pathname.current = "/portal/api-credentials";
    const { serverText } = await hardRefresh(UserRole.DEVELOPER);

    expect(serverText).toContain("API Credentials");
    for (const label of [...ADMIN_ONLY, "Collections", "Invoices"]) {
      expect(serverText).not.toContain(label);
    }
  });

  it("hydrates the server HTML without a mismatch and keeps the same navigation", async () => {
    const { serverNav, errors, recoverable, nav } = await hardRefresh(UserRole.MERCHANT_STAFF);

    expect(recoverable).toEqual([]);
    expect(errors).not.toHaveBeenCalled();
    expect(serverNav).not.toBe("");
    expect(nav()).toBe(serverNav);
  });

  it("does not paint the access-restricted page for an allowed route", async () => {
    const { serverText } = await hardRefresh(UserRole.MERCHANT_STAFF);

    expect(serverText).toContain("page content");
    expect(serverText).not.toContain("Access restricted");
  });

  it("still restricts a page the remembered role may not open, from the first HTML", async () => {
    pathname.current = "/portal/wallet";
    const { serverText } = await hardRefresh(UserRole.MERCHANT_STAFF);

    expect(serverText).toContain("Access restricted");
    expect(serverText).not.toContain("page content");
  });

  it("shows the full navigation by default when no role is remembered", async () => {
    const { serverText, recoverable } = await hardRefresh();

    for (const label of ADMIN_ONLY) expect(serverText).toContain(label);
    expect(recoverable).toEqual([]);
  });

  it("shows no '?' placeholder in the account button while the profile loads", async () => {
    const { serverText } = await hardRefresh(UserRole.MERCHANT_STAFF);

    const avatar = container.querySelector('button[aria-label="Account menu"]');
    expect(avatar).not.toBeNull();
    expect(avatar?.textContent).toBe("");
    expect(serverText).not.toContain("?");
  });

  it("moves a role remembered only in localStorage into the cookie, once", async () => {
    window.localStorage.setItem("infinity_portal_role", UserRole.MERCHANT_STAFF);
    const { nav } = await hardRefresh();

    expect(nav()).not.toContain("Wallet");
    expect(document.cookie).toContain(`infinity_portal_role=${UserRole.MERCHANT_STAFF}`);
  });
});
