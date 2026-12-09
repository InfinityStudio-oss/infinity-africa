"use client";

import { useEffect, useRef, useState } from "react";

import { InfinityAiPanel } from "@/components/ai/infinity-ai-panel";
import { MERCHANT_AI_COPY, NETWORK_STATUS_STRINGS, type AiLanguage } from "@/lib/ai/i18n";
import type { MerchantPlatformStatus } from "@/lib/ai/types";
import { askInfinityAi, getMerchantPlatformStatus } from "@/lib/portal/api";

import { Icon } from "./icon";

/** One line, general status only. No figures or infrastructure: the API
 * returns none, and this shows a word per network at most. Operator names
 * are shown as they are, in either language. */
function NetworkStatusLine({ language }: { language: AiLanguage }) {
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
  const t = NETWORK_STATUS_STRINGS[language];
  const label = status ? t.overall[status.overall] : t.unavailable;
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
            .map((n) => `${n.name}: ${n.status === "some_failures" ? t.someFailures : t.unknown}`)
            .join(" · ")}
        </p>
      )}
      <p className="mt-0.5 pl-6 text-[11px]">{t.note}</p>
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
        copy={MERCHANT_AI_COPY}
        statusSlot={(language) => <NetworkStatusLine language={language} />}
      />
    </>
  );
}
