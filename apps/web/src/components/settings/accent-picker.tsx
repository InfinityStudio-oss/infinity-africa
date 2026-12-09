"use client";

import { useSyncExternalStore } from "react";

import { Card } from "@/components/portal/card";
import { Icon } from "@/components/portal/icon";
import { ACCENTS, currentAccent, setAccent, subscribeAccent, type AccentId } from "@/lib/accent";

const serverAccent = (): AccentId => "infinity-blue";

/** Accent colour for this browser: primary buttons, active navigation,
 * focus rings. Status colours never change. */
export function AccentPicker() {
  const selected = useSyncExternalStore(subscribeAccent, currentAccent, serverAccent);

  return (
    <Card id="appearance" className="scroll-mt-24">
      <h3 className="text-2xl font-semibold text-on-background">Accent colour</h3>
      <p className="mt-1 text-sm text-on-surface-variant">
        Used for primary buttons, active navigation and focus rings. Status colours never change. Saved in this
        browser.
      </p>
      <div role="radiogroup" aria-label="Accent colour" className="mt-5 flex flex-wrap gap-3">
        {ACCENTS.map((accent) => {
          const active = accent.id === selected;
          return (
            <button
              key={accent.id}
              type="button"
              role="radio"
              aria-checked={active}
              onClick={() => setAccent(accent.id)}
              className={`inline-flex items-center gap-2 rounded-full border px-4 py-2 text-sm font-medium transition-colors ${
                active
                  ? "border-primary-container bg-primary-container/10 text-on-background"
                  : "border-outline-variant text-on-surface hover:bg-surface-container-high"
              }`}
            >
              <span
                aria-hidden
                className="flex h-5 w-5 items-center justify-center rounded-full text-white"
                style={{ backgroundColor: accent.swatch }}
              >
                {active && <Icon name="check" className="text-[14px]" />}
              </span>
              {accent.label}
            </button>
          );
        })}
      </div>
      {/* A live preview drawn from the same tokens the portal uses, so the
          choice shows here even on a page with no primary button or
          highlighted sidebar item of its own (Super Admin's own Settings
          page has neither, which made the picker look broken). */}
      <div className="mt-5 rounded-xl border border-outline-variant p-4" data-testid="accent-preview">
        <p className="text-xs font-semibold uppercase tracking-wide text-on-surface-variant">Preview</p>
        <div className="mt-3 flex flex-wrap items-center gap-4">
          <div className="flex items-center rounded-lg bg-sidebar p-1.5">
            <span className="flex items-center gap-2 rounded-lg bg-sidebar-active-bg px-3 py-1.5 text-sm font-medium text-sidebar-active-text">
              <Icon name="dashboard" filled className="text-[18px]" />
              Active menu item
            </span>
          </div>
          <span className="rounded-lg bg-primary-container px-4 py-2 text-sm font-medium text-on-primary">
            Primary button
          </span>
          <span className="text-sm font-semibold text-primary">Link text</span>
        </div>
        <p className="mt-3 text-xs text-on-surface-variant">
          Applies across the portal straight away. Gradient brand buttons and status colours stay the same.
        </p>
      </div>
    </Card>
  );
}
