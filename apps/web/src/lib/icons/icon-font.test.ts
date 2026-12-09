import { readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

import { ICON_FONT_STYLESHEET, USED_ICON_NAMES } from "./used-icons";

/**
 * The icon font is subset to USED_ICON_NAMES. An icon used in code but
 * missing from that list does not fail anywhere else - it silently renders
 * as its own name in words. This scans the source for every way a name
 * reaches <Icon> and requires each one to be in the list.
 */

const SRC = path.resolve(__dirname, "../..");

function sourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const entry of readdirSync(dir)) {
    const full = path.join(dir, entry);
    if (statSync(full).isDirectory()) {
      if (entry === "node_modules") continue;
      out.push(...sourceFiles(full));
    } else if (/\.(ts|tsx)$/.test(entry) && !/\.test\.(ts|tsx)$/.test(entry)) {
      out.push(full);
    }
  }
  return out;
}

// A string literal in a *result* position: the whole expression, or right
// after `?` / `:` of a conditional. `copied === "secret" ? "check" : ...`
// yields "check", not "secret".
const RESULT_LITERAL = /(?:^|[?:(])\s*"([a-z][a-z0-9_]*)"/g;

function resultLiterals(expression: string): string[] {
  return [...expression.matchAll(RESULT_LITERAL)].map((m) => m[1]);
}

function iconNamesUsedInSource(): Map<string, string> {
  const used = new Map<string, string>();
  const add = (name: string, file: string) => {
    if (!used.has(name)) used.set(name, path.relative(SRC, file));
  };
  for (const file of sourceFiles(SRC)) {
    const text = readFileSync(file, "utf8");
    // <Icon name="x" />
    for (const m of text.matchAll(/<Icon\b[^>]*?\bname="([a-z][a-z0-9_]*)"/g)) add(m[1], file);
    // <Icon name={cond ? "a" : "b"} />
    for (const m of text.matchAll(/<Icon\b[^>]*?\bname=\{([^}]*)\}/g)) {
      for (const name of resultLiterals(m[1])) add(name, file);
    }
    // icon="x" props passed through to <Icon>
    for (const m of text.matchAll(/\bicon="([a-z][a-z0-9_]*)"/g)) add(m[1], file);
    // icon: "x" in data (nav items, badges), and icon/iconName/trendIcon
    // variables and props assigned a literal or a conditional of literals.
    for (const m of text.matchAll(/\b(?:icon|iconName|trendIcon)\??\s*[:=]\s*\{?([^,;\n}]*)/g)) {
      for (const name of resultLiterals(m[1])) add(name, file);
    }
  }
  return used;
}

describe("Material Symbols subset", () => {
  it("covers every icon the source can render", () => {
    const allowed = new Set<string>(USED_ICON_NAMES);
    const used = iconNamesUsedInSource();
    // Guards the scan itself: a regex that matched nothing would pass.
    expect(used.size).toBeGreaterThan(80);

    const missing = [...used].filter(([name]) => !allowed.has(name)).map(([name, file]) => `${name} (${file})`);
    expect(missing, "add these to USED_ICON_NAMES in src/lib/icons/used-icons.ts").toEqual([]);
  });

  it("keeps the list sorted and unique, as Google requires", () => {
    const list = [...USED_ICON_NAMES];
    expect(list).toEqual([...new Set(list)].sort());
  });

  it("requests the subset, with display=block", () => {
    expect(ICON_FONT_STYLESHEET).toContain(`icon_names=${USED_ICON_NAMES.join(",")}`);
    expect(ICON_FONT_STYLESHEET).toContain("display=block");
    expect(ICON_FONT_STYLESHEET).toContain("wght,FILL@100..700,0..1");
  });

  it("is what the root layout links", () => {
    const layout = readFileSync(path.join(SRC, "app/layout.tsx"), "utf8");
    expect(layout).toContain("href={ICON_FONT_STYLESHEET}");
    expect(layout).not.toContain("family=Material+Symbols+Outlined");
  });
});
