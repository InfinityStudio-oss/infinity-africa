import { act } from "@testing-library/react";
import { hydrateRoot, type Root } from "react-dom/client";
import { renderToString } from "react-dom/server";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { ADMIN_NAV_SECTIONS } from "./nav-items";

/**
 * A hard refresh of Super Admin, as the browser receives it: the server's
 * HTML first, then React hydrating that same HTML. The navigation must be
 * complete and final in the first HTML (no client-only state decides it),
 * hydration must not change a single character of it, and the header
 * must show the signed-in admin from the server-provided email, with no
 * "?" placeholder.
 */

vi.mock("next/navigation", () => ({
  usePathname: () => "/super-admin",
  useRouter: () => ({ push: vi.fn() }),
}));

vi.mock("@/lib/admin/live-actions", () => ({
  askAdminInfinityAiAction: vi.fn(),
  getAdminAiBriefingAction: vi.fn(() => new Promise(() => {})),
}));

vi.mock("@/lib/supabase/logout", () => ({
  adminLogout: vi.fn(),
}));

beforeAll(async () => {
  await import("./admin-shell");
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
  vi.restoreAllMocks();
});

async function hardRefresh() {
  const { AdminShell } = await import("./admin-shell");
  const tree = (
    <AdminShell adminEmail="asha@infinitypay.me" adminFullName="Asha Mushi">
      <p>page content</p>
    </AdminShell>
  );
  container.innerHTML = renderToString(tree);
  const serverNav = container.querySelector("aside nav")?.textContent ?? "";
  const serverHeader = container.querySelector("header")?.textContent ?? "";

  const errors = vi.spyOn(console, "error").mockImplementation(() => {});
  const recoverable: unknown[] = [];
  await act(async () => {
    root = hydrateRoot(container, tree, { onRecoverableError: (error) => recoverable.push(error) });
  });
  return { serverNav, serverHeader, errors, recoverable };
}

describe("Super Admin on a hard refresh", () => {
  it("server-renders every navigation section and link in its final wording", async () => {
    const { serverNav } = await hardRefresh();

    for (const section of ADMIN_NAV_SECTIONS) {
      expect(serverNav.toLowerCase()).toContain(section.heading.toLowerCase());
      for (const item of section.items) expect(serverNav).toContain(item.label);
    }
  });

  it("hydrates without a mismatch and leaves the navigation text unchanged", async () => {
    const { serverNav, errors, recoverable } = await hardRefresh();

    expect(recoverable).toEqual([]);
    expect(errors).not.toHaveBeenCalled();
    expect(container.querySelector("aside nav")?.textContent).toBe(serverNav);
  });

  it("shows the admin's initials from the first HTML, never a '?' placeholder", async () => {
    const { serverHeader } = await hardRefresh();

    expect(serverHeader).toContain("AM");
    expect(serverHeader).not.toContain("?");
  });
});
