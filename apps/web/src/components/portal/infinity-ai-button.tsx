"use client";

import { useEffect, useRef, useState } from "react";

import { InfinityAiPanel } from "@/components/ai/infinity-ai-panel";
import type { MerchantPlatformStatus } from "@/lib/ai/types";
import { askInfinityAi, getMerchantPlatformStatus } from "@/lib/portal/api";

import { Icon } from "./icon";

const SUGGESTIONS = [
  "Was the payment from 0755 123 456 today successful?",
  "Check transaction reference TXN-…",
  "Find my failed collection from yesterday for 15,000 TZS",
  "Show the ledger entries for this transaction",
];

const OVERALL_LABEL: Record<MerchantPlatformStatus["overall"], string> = {
  operating_normally: "Payment networks: operating normally",
  some_failures: "Payment networks: some networks are seeing more failures than usual",
  partly_unknown: "Payment networks: mostly normal, some without enough recent data",
  unknown: "Payment networks: status unknown (not enough recent data)",
};

/** One line, general status only. No figures or infrastructure: the API
 * returns none, and this shows a word per network at most. */
function NetworkStatusLine() {
  const [status, setStatus] = useState<MerchantPlatformStatus | null | undefined>(undefined);

  useEffect(() => {
    let live = true;
    getMerchantPlatformStatus().then((value) => {
      if (live) setStatus(value);
    });
    return () => {
      live = false;
    };
  }, []);

  if (status === undefined) return null;
  const label = status ? OVERALL_LABEL[status.overall] : "Payment networks: status unavailable";
  return (
    <div className="border-b border-surface-container-highest bg-surface-container-low px-5 py-2 text-xs text-on-surface-variant">
      <p className="flex items-center gap-1.5">
        <Icon name="monitor_heart" className="text-[16px]" />
        {label}
      </p>
      {status && status.overall !== "operating_normally" && status.networks.length > 0 && (
        <p className="mt-0.5 pl-6">
          {status.networks
            .filter((n) => n.status !== "operating_normally")
            .map((n) => `${n.name}: ${n.status === "some_failures" ? "more failures than usual" : "unknown"}`)
            .join(" · ")}
        </p>
      )}
      <p className="mt-0.5 pl-6 text-[11px]">Inferred from InfinityPay&apos;s recent payments; not an official network statement.</p>
    </div>
  );
}

/** The merchant portal header's "Ask InfinityPay AI" button and its panel.
 * Replaces the header's old Pay by Link shortcut; Pay by Link itself is
 * unchanged and stays in the sidebar. */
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
        returnFocusRef={buttonRef}
        intro="Ask about your own payments: whether one succeeded, why one failed, or its ledger entries. Use a reference, the customer's phone number, or the exact amount and date."
        suggestions={SUGGESTIONS}
        statusSlot={open ? <NetworkStatusLine /> : null}
      />
    </>
  );
}
