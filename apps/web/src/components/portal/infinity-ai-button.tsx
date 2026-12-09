"use client";

import { useRef, useState } from "react";

import { InfinityAiPanel } from "@/components/ai/infinity-ai-panel";
import { MERCHANT_AI_COPY } from "@/lib/ai/i18n";
import { askInfinityAi, getMerchantAiBriefing } from "@/lib/portal/api";

import { Icon } from "./icon";

/** The merchant portal header's "Ask InfinityPay AI" button and its drawer.
 * Replaces the header's old Pay by Link shortcut; Pay by Link itself is
 * unchanged and stays in the sidebar. The drawer opens on today's figures
 * for this business (no AI call), including a one-word payment network
 * status inferred from InfinityPay's own payments. */
export function InfinityAiButton() {
  const [open, setOpen] = useState(false);
  const buttonRef = useRef<HTMLButtonElement>(null);

  return (
    <>
      <button
        ref={buttonRef}
        type="button"
        onClick={() => setOpen(true)}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label="Ask InfinityPay AI"
        className="flex items-center gap-2 bg-primary-container text-on-primary px-3 lg:px-4 py-2 rounded-lg text-sm font-medium hover:opacity-90 transition-opacity focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
      >
        <Icon name="auto_awesome" className="text-[20px]" />
        <span className="hidden lg:inline">Ask InfinityPay AI</span>
      </button>
      <InfinityAiPanel
        open={open}
        onClose={() => setOpen(false)}
        ask={askInfinityAi}
        loadBriefing={getMerchantAiBriefing}
        returnFocusRef={buttonRef}
        copy={MERCHANT_AI_COPY}
      />
    </>
  );
}
