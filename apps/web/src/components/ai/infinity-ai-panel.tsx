"use client";

import { useEffect, useId, useRef, useState, type ReactNode, type RefObject } from "react";

import { Icon } from "@/components/portal/icon";
import {
  AI_PANEL_STRINGS,
  guessLanguage,
  initialLanguageChoice,
  isLanguageChoice,
  storeLanguageChoice,
  type AiLanguage,
  type AiLanguageChoice,
  type AiPanelCopy,
} from "@/lib/ai/i18n";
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
 * enforced by the server, not here, and the same way in English and
 * Kiswahili. This component only:
 *
 * - renders answers as plain text (React escapes; nothing is parsed as
 *   HTML or markdown), because the answer is model output built from
 *   database text and is treated as untrusted;
 * - keeps the conversation in memory only, so a phone number typed here
 *   does not outlive the tab. The one thing stored is the language
 *   choice (lib/ai/i18n.ts), which is not personal data;
 * - sends nothing to analytics: no capture call, and `ph-no-capture` on
 *   the root in case autocapture is ever switched on;
 * - always shows that the AI can be wrong and where verified status lives.
 */
export function InfinityAiPanel({
  open,
  onClose,
  ask,
  copy,
  returnFocusRef,
  statusSlot,
}: {
  open: boolean;
  onClose: () => void;
  ask: AskInfinityAi;
  copy: AiPanelCopy;
  returnFocusRef?: RefObject<HTMLElement | null>;
  /** Rendered under the header, in the panel's current language. */
  statusSlot?: (language: AiLanguage) => ReactNode;
}) {
  const [messages, setMessages] = useState<AiChatMessage[]>([]);
  const [sources, setSources] = useState<Record<number, string[]>>({});
  const [replyLanguages, setReplyLanguages] = useState<Record<number, AiLanguage>>({});
  // Read once when the panel mounts. The server has no storage and renders
  // "auto", but a closed panel renders nothing, so the two cannot differ
  // in output; the panel only opens after a click in the browser.
  const [choice, setChoice] = useState<AiLanguageChoice>(initialLanguageChoice);
  // In Auto, the panel's own wording follows the latest exchange: first a
  // guess from the question, then the language the API says it replied in.
  const [autoLanguage, setAutoLanguage] = useState<AiLanguage | null>(null);
  const [draft, setDraft] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<{ kind: "error" | "rate_limited"; detail: string | null } | null>(null);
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

  const language: AiLanguage = choice === "auto" ? (autoLanguage ?? "en") : choice;
  const t = AI_PANEL_STRINGS[language];

  function onKeyDown(event: React.KeyboardEvent<HTMLDivElement>) {
    if (event.key === "Escape") {
      event.stopPropagation();
      onClose();
      return;
    }
    if (event.key !== "Tab" || !panelRef.current) return;
    // Keep Tab inside the dialog while it is open.
    const focusable = panelRef.current.querySelectorAll<HTMLElement>(
      'button:not([disabled]), textarea:not([disabled]), select:not([disabled]), [href], [tabindex]:not([tabindex="-1"])',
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

  function chooseLanguage(value: string) {
    if (!isLanguageChoice(value)) return;
    setChoice(value);
    storeLanguageChoice(value);
  }

  async function send(text: string) {
    const question = text.trim().slice(0, AI_MAX_MESSAGE_CHARS);
    if (!question || pending) return;
    const next: AiChatMessage[] = [...messages, { role: "user", content: question }];
    setMessages(next);
    setDraft("");
    setError(null);
    setPending(true);
    if (choice === "auto") setAutoLanguage((current) => guessLanguage(question) ?? current);
    try {
      const reply = await ask(next.slice(-AI_MAX_MESSAGES), choice);
      // Sending is disabled while pending, so `next` is still the whole
      // conversation and the answer lands at index next.length.
      setSources((current) => ({ ...current, [next.length]: reply.sources }));
      const replyLanguage: AiLanguage = reply.language === "sw" ? "sw" : "en";
      setReplyLanguages((current) => ({ ...current, [next.length]: replyLanguage }));
      setAutoLanguage(replyLanguage);
      setMessages([...next, { role: "assistant", content: reply.reply }]);
    } catch (err) {
      const detail = err instanceof Error && err.message ? err.message : null;
      setError({ kind: detail && /too many/i.test(detail) ? "rate_limited" : "error", detail });
    } finally {
      setPending(false);
      inputRef.current?.focus();
    }
  }

  // The API's own error text is English. In English show it (it can be
  // more specific); in Kiswahili show our translation instead of mixing.
  const errorText = error
    ? error.kind === "rate_limited"
      ? t.rateLimited
      : language === "en" && error.detail
        ? error.detail
        : t.error
    : null;

  return (
    <>
      <div className="fixed inset-0 z-40 bg-black/30" onClick={onClose} aria-hidden />
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        lang={language}
        onKeyDown={onKeyDown}
        className="ph-no-capture fixed inset-y-0 right-0 z-50 flex w-full max-w-md flex-col bg-surface text-on-surface shadow-ambient-lg border-l border-surface-container-highest"
      >
        <div className="flex items-start justify-between gap-3 border-b border-surface-container-highest px-5 py-4">
          <div className="min-w-0">
            <h2 id={titleId} className="flex items-center gap-2 text-base font-semibold text-on-background">
              <Icon name="auto_awesome" className="text-primary" />
              {t.title}
            </h2>
            <p className="mt-0.5 text-xs text-on-surface-variant">{t.subtitle}</p>
            <label className="mt-2 flex items-center gap-2 text-xs text-on-surface-variant">
              <Icon name="translate" className="text-[16px]" />
              <span>{t.languageLabel}</span>
              <select
                value={choice}
                onChange={(event) => chooseLanguage(event.target.value)}
                className="rounded-md border border-surface-container-highest bg-surface-container-low px-2 py-1 text-xs text-on-surface focus:border-primary focus:outline-none focus:ring-1 focus:ring-primary"
              >
                <option value="auto">{t.languageAuto}</option>
                <option value="en" lang="en">
                  English
                </option>
                <option value="sw" lang="sw">
                  Kiswahili
                </option>
              </select>
            </label>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-full p-1.5 text-on-surface-variant hover:bg-surface-container-high"
            aria-label={t.close}
          >
            <Icon name="close" />
          </button>
        </div>

        {statusSlot?.(language)}

        <div className="flex-1 space-y-3 overflow-y-auto px-5 py-4" aria-live="polite" aria-busy={pending}>
          {messages.length === 0 && (
            <div className="space-y-3">
              <p className="text-sm text-on-surface-variant">{copy.intro[language]}</p>
              <ul className="space-y-2" aria-label={t.examples}>
                {copy.suggestions[language].map((suggestion) => (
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
              // A question can be in either language whatever the panel's
              // setting; an answer is in the language the API reports.
              lang={message.role === "assistant" ? replyLanguages[index] : undefined}
              className={
                message.role === "user"
                  ? "ml-8 rounded-lg bg-primary-container/10 px-3 py-2 text-sm text-on-surface"
                  : "mr-4 rounded-lg border border-surface-container-highest bg-surface-container-low px-3 py-2 text-sm text-on-surface"
              }
            >
              <span className="sr-only">{message.role === "user" ? t.youAsked : t.aiSaid}</span>
              <p className="whitespace-pre-wrap break-words">{message.content}</p>
              {message.role === "assistant" && (sources[index]?.length ?? 0) > 0 && (
                <p className="mt-1.5 text-[11px] text-on-surface-variant">
                  {t.sourcesPrefix}
                  {sources[index].join(", ")}
                </p>
              )}
            </div>
          ))}
          {pending && <p className="text-sm text-on-surface-variant">{t.checking}</p>}
          {errorText && (
            <p className="text-sm text-error" role="alert">
              {errorText}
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
            {t.inputLabel}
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
              placeholder={copy.placeholder[language]}
              className="min-h-[44px] flex-1 resize-none rounded-lg border border-surface-container-highest bg-surface-container-low px-3 py-2 text-sm text-on-surface placeholder-outline focus:border-primary focus:outline-none focus:ring-1 focus:ring-primary"
            />
            <button
              type="submit"
              disabled={pending || !draft.trim()}
              className="flex h-11 w-11 shrink-0 items-center justify-center rounded-lg bg-primary-container text-on-primary hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
              aria-label={t.send}
            >
              <Icon name="send" />
            </button>
          </div>
          <p className="mt-2 text-[11px] leading-4 text-on-surface-variant">{t.disclaimer}</p>
        </form>
      </div>
    </>
  );
}
