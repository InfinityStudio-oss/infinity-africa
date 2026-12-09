import { readFileSync } from "node:fs";
import path from "node:path";

import { render } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

// Sidebar/Topbar fetch session and notification data that is not what
// this file tests; only the shell's own scope element matters here.
vi.mock("./sidebar", () => ({ AdminSidebar: () => null }));
vi.mock("./topbar", () => ({ AdminTopbar: () => null }));

describe("AdminShell typography", () => {
  it("sets the platform typefaces (Plus Jakarta Sans, JetBrains Mono) on its scope", async () => {
    const { AdminShell } = await import("./admin-shell");
    const { container } = render(<AdminShell>content</AdminShell>);

    const scope = container.querySelector(".admin-shell-scope");
    expect(scope).toHaveClass("--font-platform-sans", "--font-platform-mono");
  });

  it("uses those variables for both shells in globals.css, ahead of Inter", () => {
    const css = readFileSync(path.resolve(__dirname, "../../app/globals.css"), "utf8");
    const scopeRule = css.match(/\.portal-shell-scope,\s*\.admin-shell-scope\s*\{([^}]*)\}/);
    expect(scopeRule?.[1]).toMatch(/font-family:\s*var\(--font-platform-sans\),\s*var\(--font-inter\)/);
    const monoRule = css.match(/\.portal-shell-scope \.font-mono,\s*\.admin-shell-scope \.font-mono\s*\{([^}]*)\}/);
    expect(monoRule?.[1]).toMatch(/font-family:\s*var\(--font-platform-mono\)/);
  });
});
