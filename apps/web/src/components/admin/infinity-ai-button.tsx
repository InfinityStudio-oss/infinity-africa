"use client";

import { useRef, useState } from "react";

import { InfinityAiPanel } from "@/components/ai/infinity-ai-panel";
import { Icon } from "@/components/portal/icon";
import { askAdminInfinityAiAction } from "@/lib/admin/live-actions";

const SUGGESTIONS = [
  "How healthy is the platform right now?",
  "Are any mobile networks seeing more provider failures than usual?",
  "Is webhook delivery keeping up?",
  "How many payments are waiting on reconciliation, and how confident are you?",
];

/** Super Admin header entry point for InfinityPay AI. Advisory only: it reads
 * aggregate health and cannot change routing, payments, merchants or
 * configuration. Those stay on their own pages, behind MFA and audit. */
export function AdminInfinityAiButton() {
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
        className="flex items-center gap-2 rounded-lg bg-primary-container px-3 py-2 text-sm font-medium text-on-primary transition-opacity hover:opacity-90 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
      >
        <Icon name="auto_awesome" className="text-[20px]" />
        <span className="hidden xl:inline">Ask InfinityPay AI</span>
      </button>
      <InfinityAiPanel
        open={open}
        onClose={() => setOpen(false)}
        ask={askAdminInfinityAiAction}
        returnFocusRef={buttonRef}
        intro="Ask about platform and provider health. Answers are advisory, come from aggregate InfinityPay telemetry, and state their evidence window and confidence. Nothing here changes routing, payments or merchants."
        suggestions={SUGGESTIONS}
      />
    </>
  );
}
