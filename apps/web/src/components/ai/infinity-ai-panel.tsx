"use client";

import { useEffect, useId, useRef, useState, type ReactNode, type RefObject } from "react";

import { Icon } from "@/components/portal/icon";
import {
  AI_MAX_MESSAGE_CHARS,
  AI_MAX_MESSAGES,
  type AiChatMessage,
  type AskInfinityAi,
} from "@/lib/ai/types";

/**
 * The InfinityPay AI side panel, shared by the merchant portal and Super Admin.
 *
 * It is a view onto a read-only API. Every limit that matters (which
 * business, which tools, no money movement, masked phone numbers) is
 * enforced by the server, not here. This component only:
 *
 * - renders answers as plain text (React escapes; nothing is parsed as
 *   HTML or markdown), because the answer is model output built from
 *   database text and is treated as untrusted;
 * - keeps the conversation in memory only (no localStorage), so a phone
 *   number typed here does not outlive the tab;
 * - sends nothing to analytics: no capture call, and `ph-no-capture` on
 *   the root in case autocapture is ever switched on;
 * - always shows that the AI can be wrong and where verified status lives.
 */
export function InfinityAiPanel({
  open,
  onClose,
  ask,
  title = "Ask InfinityPay AI",
  intro,
  suggestions,
  returnFocusRef,
  statusSlot,
}: {
  open: boolean;
  onClose: () => void;
  ask: AskInfinityAi;
  title?: string;
  intro: string;
  suggestions: string[];
  returnFocusRef?: RefObject<HTMLElement | null>;
  statusSlot?: ReactNode;
}) {
  const [messages, setMessages] = useState<AiChatMessage[]>([]);
  const [sources, setSources] = useState<Record<number, string[]>>({});
  const [draft, setDraft] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const titleId = useId();

  // Focus the input on open; hand focus back to the trigger on close.
  // Only on a real close: on first render the panel was never open, and
  // moving focus then would steal it from wherever the page put it.
  const wasOpen = useRef(false);
  useEffect(() => {
    if (open) {
      wasOpen.current = true;
      inputRef.current?.focus();
    } else if (wasOpen.current) {
      wasOpen.current = false;
      returnFocusRef?.current?.focus();
    }
  }, [open, returnFocusRef]);

  useEffect(() => {
    endRef.current?.scrollIntoView?.({ block: "end" });
  }, [messages, pending]);

  if (!open) return null;

  function onKeyDown(event: React.KeyboardEvent<HTMLDivElement>) {
    if (event.key === "Escape") {
      event.stopPropagation();
      onClose();
      return;
    }
    if (event.key !== "Tab" || !panelRef.current) return;
    // Keep Tab inside the dialog while it is open.
    const focusable = panelRef.current.querySelectorAll<HTMLElement>(
      'button:not([disabled]), textarea:not([disabled]), [href], [tabindex]:not([tabindex="-1"])',
    );
    if (focusable.length === 0) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  async function send(text: string) {
    const question = text.trim().slice(0, AI_MAX_MESSAGE_CHARS);
    if (!question || pending) return;
    const next: AiChatMessage[] = [...messages, { role: "user", content: question }];
    setMessages(next);
    setDraft("");
    setError(null);
    setPending(true);
    try {
      const reply = await ask(next.slice(-AI_MAX_MESSAGES));
      // Sending is disabled while pending, so `next` is still the whole
      // conversation and the answer lands at index next.length.
      setSources((current) => ({ ...current, [next.length]: reply.sources }));
      setMessages([...next, { role: "assistant", content: reply.reply }]);
    } catch (err) {
      setError(err instanceof Error && err.message ? err.message : "InfinityPay AI couldn't answer just now.");
    } finally {
      setPending(false);
      inputRef.current?.focus();
    }
  }

  return (
    <>
      <div className="fixed inset-0 z-40 bg-black/30" onClick={onClose} aria-hidden />
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        onKeyDown={onKeyDown}
        className="ph-no-capture fixed inset-y-0 right-0 z-50 flex w-full max-w-md flex-col bg-surface text-on-surface shadow-ambient-lg border-l border-surface-container-highest"
      >
        <div className="flex items-start justify-between gap-3 border-b border-surface-container-highest px-5 py-4">
          <div className="min-w-0">
            <h2 id={titleId} className="flex items-center gap-2 text-base font-semibold text-on-background">
              <Icon name="auto_awesome" className="text-primary" />
              {title}
            </h2>
            <p className="mt-0.5 text-xs text-on-surface-variant">Read-only. It can look things up; it cannot change anything.</p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-full p-1.5 text-on-surface-variant hover:bg-surface-container-high"
            aria-label="Close InfinityPay AI"
          >
            <Icon name="close" />
          </button>
        </div>

        {statusSlot}

        <div className="flex-1 space-y-3 overflow-y-auto px-5 py-4" aria-live="polite" aria-busy={pending}>
          {messages.length === 0 && (
            <div className="space-y-3">
              <p className="text-sm text-on-surface-variant">{intro}</p>
              <ul className="space-y-2" aria-label="Example questions">
                {suggestions.map((suggestion) => (
                  <li key={suggestion}>
                    <button
                      type="button"
                      onClick={() => setDraft(suggestion)}
                      className="w-full rounded-lg border border-surface-container-highest bg-surface-container-low px-3 py-2 text-left text-sm text-on-surface hover:border-primary/50"
                    >
                      {suggestion}
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {messages.map((message, index) => (
            <div
              key={index}
              className={
                message.role === "user"
                  ? "ml-8 rounded-lg bg-primary-container/10 px-3 py-2 text-sm text-on-surface"
                  : "mr-4 rounded-lg border border-surface-container-highest bg-surface-container-low px-3 py-2 text-sm text-on-surface"
              }
            >
              <span className="sr-only">{message.role === "user" ? "You asked: " : "InfinityPay AI: "}</span>
              <p className="whitespace-pre-wrap break-words">{message.content}</p>
              {message.role === "assistant" && (sources[index]?.length ?? 0) > 0 && (
                <p className="mt-1.5 text-[11px] text-on-surface-variant">From: {sources[index].join(", ")}</p>
              )}
            </div>
          ))}
          {pending && <p className="text-sm text-on-surface-variant">Checking InfinityPay records…</p>}
          {error && (
            <p className="text-sm text-error" role="alert">
              {error}
            </p>
          )}
          <div ref={endRef} />
        </div>

        <form
          className="border-t border-surface-container-highest px-5 py-3"
          onSubmit={(event) => {
            event.preventDefault();
            void send(draft);
          }}
        >
          <label htmlFor={`${titleId}-input`} className="sr-only">
            Your question
          </label>
          <div className="flex items-end gap-2">
            <textarea
              id={`${titleId}-input`}
              ref={inputRef}
              rows={2}
              maxLength={AI_MAX_MESSAGE_CHARS}
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  void send(draft);
                }
              }}
              placeholder="Ask about a payment…"
              className="min-h-[44px] flex-1 resize-none rounded-lg border border-surface-container-highest bg-surface-container-low px-3 py-2 text-sm text-on-surface placeholder-outline focus:border-primary focus:outline-none focus:ring-1 focus:ring-primary"
            />
            <button
              type="submit"
              disabled={pending || !draft.trim()}
              className="flex h-11 w-11 shrink-0 items-center justify-center rounded-lg bg-primary-container text-on-primary hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
              aria-label="Send question"
            >
              <Icon name="send" />
            </button>
          </div>
          <p className="mt-2 text-[11px] leading-4 text-on-surface-variant">
            InfinityPay AI can make mistakes. The verified status of a payment is the one in InfinityPay&apos;s records;
            check the transaction before acting on it.
          </p>
        </form>
      </div>
    </>
  );
}
