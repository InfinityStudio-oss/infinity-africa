/** The accent colour a person picks for the portals, kept in this browser.
 *
 * Changes primary buttons, the active sidebar item and focus rings inside
 * the merchant portal and Super Admin (globals.css, `html[data-accent]`).
 * Status colours (success, warning, error) and the brand gradient never
 * change. "infinity-blue" is the platform's own palette and sets no
 * attribute at all, so the default look is exactly what it was.
 *
 * The root layout applies a saved choice before first paint with an inline
 * script; it accepts only the ids below, so a tampered storage value can
 * set nothing else. */
export const ACCENT_STORAGE_KEY = "infinitypay-accent";

export type AccentId = "infinity-blue" | "indigo" | "violet" | "teal";

/** `swatch` is the colour the active sidebar item takes. Every set was
 * checked: white on buttons and the active item >= 4.5:1, the active item
 * >= 3:1 against the sidebar, focus rings >= 3:1 against the panels. */
export const ACCENTS: { id: AccentId; label: string; swatch: string }[] = [
  { id: "infinity-blue", label: "Infinity Blue", swatch: "#2c5680" },
  { id: "indigo", label: "Indigo", swatch: "#5b60e8" },
  { id: "violet", label: "Violet", swatch: "#9249e5" },
  { id: "teal", label: "Teal", swatch: "#087e8b" },
];

const NON_DEFAULT = new Set<string>(["indigo", "violet", "teal"]);
const CHANGE_EVENT = "infinitypay-accent-change";

/** For the inline <head> script: same allow-list, no imports. */
export const ACCENT_BOOT_SCRIPT = `(function(){try{var a=localStorage.getItem(${JSON.stringify(
  ACCENT_STORAGE_KEY,
)});if(a==="indigo"||a==="violet"||a==="teal")document.documentElement.setAttribute("data-accent",a)}catch(e){}})();`;

export function currentAccent(): AccentId {
  if (typeof document === "undefined") return "infinity-blue";
  const value = document.documentElement.getAttribute("data-accent");
  return value && NON_DEFAULT.has(value) ? (value as AccentId) : "infinity-blue";
}

export function setAccent(id: AccentId): void {
  const root = document.documentElement;
  if (NON_DEFAULT.has(id)) root.setAttribute("data-accent", id);
  else root.removeAttribute("data-accent");
  try {
    if (NON_DEFAULT.has(id)) localStorage.setItem(ACCENT_STORAGE_KEY, id);
    else localStorage.removeItem(ACCENT_STORAGE_KEY);
  } catch {
    // Private mode or storage blocked: the choice still applies to this page.
  }
  window.dispatchEvent(new Event(CHANGE_EVENT));
}

export function subscribeAccent(onChange: () => void): () => void {
  window.addEventListener(CHANGE_EVENT, onChange);
  return () => window.removeEventListener(CHANGE_EVENT, onChange);
}
