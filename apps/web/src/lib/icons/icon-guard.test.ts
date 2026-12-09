import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ICON_GUARD_SCRIPT, ICON_GUARD_TIMEOUT_MS } from "./icon-guard";

/**
 * Runs the real inline script against a stand-in for document.fonts that
 * behaves as the CSS Font Loading spec says it does: check() is true when
 * no face for the family is declared at all. That rule is why the guard
 * used to release itself on its first poll, before the icon stylesheet
 * had even arrived, letting icon names show as words on a slow hard refresh.
 */

type Face = { family: string; status: "unloaded" | "loading" | "loaded" };

function fakeFonts() {
  const faces: Face[] = [];
  return {
    faces,
    check: () =>
      faces.filter((f) => f.family.includes("Material Symbols Outlined")).every((f) => f.status === "loaded"),
    load: vi.fn(),
    forEach: (cb: (face: Face) => void) => faces.forEach(cb),
  };
}

function runGuard(fonts: ReturnType<typeof fakeFonts>) {
  const classes = new Set<string>();
  const documentStub = {
    documentElement: {
      classList: { add: (c: string) => classes.add(c), remove: (c: string) => classes.delete(c) },
    },
    fonts,
  };
  new Function("document", ICON_GUARD_SCRIPT)(documentStub);
  return () => classes.has("icons-pending");
}

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

describe("icon font guard", () => {
  it("stays pending while no icon face has been declared yet, although check() already says true", () => {
    const fonts = fakeFonts();
    expect(fonts.check()).toBe(true);

    const pending = runGuard(fonts);
    vi.advanceTimersByTime(1000);

    expect(pending()).toBe(true);
  });

  it("stays pending while the declared face is still downloading", () => {
    const fonts = fakeFonts();
    const pending = runGuard(fonts);
    fonts.faces.push({ family: '"Material Symbols Outlined"', status: "loading" });
    vi.advanceTimersByTime(2000);

    expect(pending()).toBe(true);
    expect(fonts.load).toHaveBeenCalledTimes(1);
  });

  it("shows the icons as soon as the face has loaded", () => {
    const fonts = fakeFonts();
    const pending = runGuard(fonts);
    const face: Face = { family: '"Material Symbols Outlined"', status: "loading" };
    fonts.faces.push(face);
    vi.advanceTimersByTime(300);
    face.status = "loaded";
    vi.advanceTimersByTime(150);

    expect(pending()).toBe(false);
  });

  it("is not satisfied by some other font finishing", () => {
    const fonts = fakeFonts();
    const pending = runGuard(fonts);
    fonts.faces.push({ family: "Plus Jakarta Sans", status: "loaded" });
    vi.advanceTimersByTime(1000);

    expect(pending()).toBe(true);
  });

  it("still releases after the timeout if the icon font never arrives", () => {
    const fonts = fakeFonts();
    const pending = runGuard(fonts);
    vi.advanceTimersByTime(ICON_GUARD_TIMEOUT_MS + 200);

    expect(pending()).toBe(false);
  });
});
