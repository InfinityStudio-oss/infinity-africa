"use client";

import { useEffect, useId, useRef, useState, type RefObject } from "react";
import { createPortal } from "react-dom";

import { Icon } from "@/components/portal/icon";
import { PLATFORM_FONT_CLASSES } from "@/lib/fonts";
import {
  AI_PANEL_STRINGS,
  conversationTitle,
  formatMoney,
  guessLanguage,
  initialLanguageChoice,
  isLanguageChoice,
  storeLanguageChoice,
  type AiAttentionCode,
  type AiLanguage,
  type AiLanguageChoice,
  type AiPanelCopy,
  type AiPanelStrings,
} from "@/lib/ai/i18n";
import {
  AI_MAX_MESSAGE_CHARS,
  AI_MAX_MESSAGES,
  type AiBriefing,
  type AiChatMessage,
  type AiUsage,
  type AskInfinityAi,
  type LoadAiBriefing,
} from "@/lib/ai/types";

/**
 * The InfinityPay AI drawer, shared by the merchant portal and Super Admin.
 * Modelled on Infinity Billing's: a greeting with today's figures and what
 * needs attention, suggested questions, conversation history, a new-chat
 * button and the day's message count.
 *
 * It is a view onto a read-only API. Every limit that matters (which
 * business, which tools, no money movement, masked phone numbers, the
 * daily allowance) is enforced by the server, not here, and the same way
 * in English and Kiswahili. This component only:
 *
 * - renders answers as plain text (React escapes; nothing is parsed as
 *   HTML or markdown), because the answer is model output built from
 *   database text and is treated as untrusted;
 * - keeps conversations, including the history list, in memory for this
 *   tab only, so a phone number typed here does not outlive the tab. The
 *   one thing stored is the language choice, which is not personal data;
 * - sends nothing to analytics: no capture call, and `ph-no-capture` on
 *   the root in case autocapture is ever switched on;
 * - always shows that the AI can be wrong and where verified status lives.
 *
 * Portalled to <body>: the top bar has a backdrop-filter, which makes it
 * the containing block for `position: fixed` descendants, so rendered
 * inside it the drawer was squeezed into the header. Being outside the
 * shells, it carries the platform font classes itself.
 */

interface Conversation {
  id: string;
  messages: AiChatMessage[];
  sources: Record<number, string[]>;
  replyLanguages: Record<number, AiLanguage>;
}

let conversationSeq = 0;
const newConversation = (): Conversation => ({
  id: `c${++conversationSeq}`,
  messages: [],
  sources: {},
  replyLanguages: {},
});

type PanelError = { kind: "error" | "rate_limited" | "daily_limit"; detail: string | null };

export function InfinityAiPanel({
  open,
  onClose,
  ask,
  loadBriefing,
  copy,
  returnFocusRef,
}: {
  open: boolean;
  onClose: () => void;
  ask: AskInfinityAi;
  loadBriefing?: LoadAiBriefing;
  copy: AiPanelCopy;
  returnFocusRef?: RefObject<HTMLElement | null>;
}) {
  const [current, setCurrent] = useState<Conversation>(newConversation);
  const [history, setHistory] = useState<Conversation[]>([]);
  const [view, setView] = useState<"chat" | "history">("chat");
  // Read once when the panel mounts. The server has no storage and renders
  // "auto", but a closed panel renders nothing, so the two cannot differ
  // in output; the panel only opens after a click in the browser.
  const [choice, setChoice] = useState<AiLanguageChoice>(initialLanguageChoice);
  // In Auto, the panel's own wording follows the latest exchange: first a
  // guess from the question, then the language the API says it replied in.
  const [autoLanguage, setAutoLanguage] = useState<AiLanguage | null>(null);
  const [briefing, setBriefing] = useState<AiBriefing | null | undefined>(undefined);
  const [usage, setUsage] = useState<AiUsage | null>(null);
  const [draft, setDraft] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<PanelError | null>(null);
  const panelRef = useRef<HTMLElement>(null);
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

  // Fresh figures each time the panel opens.
  useEffect(() => {
    if (!open || !loadBriefing) return;
    let live = true;
    loadBriefing()
      .then((value) => {
        if (!live) return;
        setBriefing(value);
        if (value) setUsage(value.usage);
      })
      .catch(() => {
        if (live) setBriefing(null);
      });
    return () => {
      live = false;
    };
  }, [open, loadBriefing]);

  useEffect(() => {
    endRef.current?.scrollIntoView?.({ block: "end" });
  }, [current.messages, pending]);

  if (!open || typeof document === "undefined") return null;

  const language: AiLanguage = choice === "auto" ? (autoLanguage ?? "en") : choice;
  const t = AI_PANEL_STRINGS[language];
  const { messages, sources, replyLanguages } = current;

  function onKeyDown(event: React.KeyboardEvent<HTMLElement>) {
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

  function startNewChat() {
    if (pending) return;
    if (current.messages.length > 0) setHistory((list) => [current, ...list.filter((c) => c.id !== current.id)]);
    setCurrent(newConversation());
    setError(null);
    setDraft("");
    setView("chat");
    inputRef.current?.focus();
  }

  function openConversation(conversation: Conversation) {
    if (pending) return;
    setHistory((list) => {
      const rest = list.filter((c) => c.id !== conversation.id);
      return current.messages.length > 0 ? [current, ...rest] : rest;
    });
    setCurrent(conversation);
    setError(null);
    setView("chat");
  }

  function deleteConversation(id: string) {
    setHistory((list) => list.filter((c) => c.id !== id));
  }

  async function send(text: string) {
    const question = text.trim().slice(0, AI_MAX_MESSAGE_CHARS);
    if (!question || pending) return;
    const conversationId = current.id;
    const next: AiChatMessage[] = [...messages, { role: "user", content: question }];
    setCurrent((c) => ({ ...c, messages: next }));
    setDraft("");
    setError(null);
    setPending(true);
    if (choice === "auto") setAutoLanguage((value) => guessLanguage(question) ?? value);
    try {
      const reply = await ask(next.slice(-AI_MAX_MESSAGES), choice);
      const replyLanguage: AiLanguage = reply.language === "sw" ? "sw" : "en";
      // Sending is disabled while pending, so `next` is still the whole
      // conversation and the answer lands at index next.length.
      setCurrent((c) =>
        c.id !== conversationId
          ? c
          : {
              ...c,
              messages: [...next, { role: "assistant", content: reply.reply }],
              sources: { ...c.sources, [next.length]: reply.sources },
              replyLanguages: { ...c.replyLanguages, [next.length]: replyLanguage },
            },
      );
      setAutoLanguage(replyLanguage);
      if (reply.usage) setUsage(reply.usage);
    } catch (err) {
      const detail = err instanceof Error && err.message ? err.message : null;
      const kind: PanelError["kind"] =
        detail && /allowance resets/i.test(detail) ? "daily_limit" : detail && /too many/i.test(detail) ? "rate_limited" : "error";
      setError({ kind, detail });
    } finally {
      setPending(false);
      inputRef.current?.focus();
    }
  }

  // The API's own error text is English. In English show it (it can be
  // more specific); in Kiswahili show our translation instead of mixing.
  const errorText = error
    ? error.kind === "daily_limit"
      ? t.dailyLimit
      : error.kind === "rate_limited"
        ? t.rateLimited
        : language === "en" && error.detail
          ? error.detail
          : t.error
    : null;

  const iconButton =
    "flex h-9 w-9 items-center justify-center rounded-lg text-[var(--ai-muted)] hover:bg-white/10 hover:text-[var(--ai-ink)]";

  const drawer = (
    <>
      <div className="fixed inset-0 z-[60] bg-black/50" onClick={onClose} aria-hidden />
      <section
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        lang={language}
        onKeyDown={onKeyDown}
        className={`ai-drawer ${PLATFORM_FONT_CLASSES} ph-no-capture fixed inset-y-0 right-0 z-[61] flex w-full flex-col border-l shadow-2xl sm:w-[440px]`}
      >
        <header className="flex h-14 shrink-0 items-center gap-1 border-b border-[var(--ai-card-border)] px-3">
          {view === "history" ? (
            <button type="button" onClick={() => setView("chat")} aria-label={t.backToChat} className={iconButton}>
              <Icon name="arrow_back" className="text-[20px]" />
            </button>
          ) : (
            <Icon name="auto_awesome" className="mx-2 text-[20px] text-[var(--ai-accent)]" />
          )}
          <h2 id={titleId} className="min-w-0 flex-1 truncate text-base font-semibold">
            {view === "history" ? t.history : t.title}
          </h2>
          <button type="button" onClick={() => setView("history")} aria-label={t.history} title={t.history} className={iconButton}>
            <Icon name="history" className="text-[20px]" />
          </button>
          <button
            type="button"
            onClick={startNewChat}
            disabled={pending}
            aria-label={t.newChat}
            title={t.newChat}
            className={`${iconButton} disabled:opacity-40`}
          >
            <Icon name="add" className="text-[20px]" />
          </button>
          <button type="button" onClick={onClose} aria-label={t.close} title={t.close} className={iconButton}>
            <Icon name="close" className="text-[20px]" />
          </button>
        </header>

        <div className="flex items-center gap-2 border-b border-[var(--ai-card-border)] px-4 py-2 text-xs text-[var(--ai-muted)]">
          <Icon name="translate" className="text-[16px]" />
          <label htmlFor={`${titleId}-language`}>{t.languageLabel}</label>
          <select
            id={`${titleId}-language`}
            value={choice}
            onChange={(event) => chooseLanguage(event.target.value)}
            className="rounded-md border border-[var(--ai-card-border)] bg-[var(--ai-card)] px-2 py-1 text-xs text-[var(--ai-ink)]"
          >
            <option value="auto">{t.languageAuto}</option>
            <option value="en" lang="en">
              English
            </option>
            <option value="sw" lang="sw">
              Kiswahili
            </option>
          </select>
        </div>

        {view === "history" ? (
          <div className="flex-1 overflow-y-auto p-3">
            <p className="px-2 pb-2 text-xs text-[var(--ai-muted)]">{t.historyNote}</p>
            {history.length === 0 ? (
              <p className="p-4 text-center text-sm text-[var(--ai-muted)]">{t.noHistory}</p>
            ) : (
              <ul className="flex flex-col gap-1">
                {history.map((conversation) => (
                  <li key={conversation.id} className="flex items-center gap-1 rounded-lg hover:bg-white/5">
                    <button
                      type="button"
                      onClick={() => openConversation(conversation)}
                      className="min-w-0 flex-1 truncate px-3 py-2 text-left text-sm"
                    >
                      {conversationTitle(conversation.messages[0]?.content ?? "")}
                    </button>
                    <button
                      type="button"
                      onClick={() => deleteConversation(conversation.id)}
                      aria-label={t.deleteConversation}
                      className="p-2 text-[var(--ai-muted)] hover:text-[var(--ai-danger)]"
                    >
                      <Icon name="delete" className="text-[18px]" />
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        ) : (
          <div className="flex-1 overflow-y-auto px-4 py-4" aria-live="polite" aria-busy={pending}>
            {messages.length === 0 ? (
              <div className="flex flex-col gap-4">
                <div>
                  <p className="text-lg font-semibold">
                    {t.greeting(briefing?.time_of_day ?? greetingTime(), briefing?.first_name ?? null)}
                  </p>
                  {loadBriefing && <Briefing briefing={briefing} t={t} />}
                </div>
                <div>
                  <p className="mb-2 text-xs font-semibold uppercase tracking-wide text-[var(--ai-muted)]">{t.suggested}</p>
                  <ul className="flex flex-col gap-1.5" aria-label={t.suggested}>
                    {copy.suggestions[language].map((suggestion) => (
                      <li key={suggestion}>
                        <button
                          type="button"
                          onClick={() => void send(suggestion)}
                          disabled={pending}
                          className="w-full rounded-full border border-[var(--ai-card-border)] px-4 py-2 text-left text-sm hover:border-[var(--ai-accent)] hover:bg-white/5 disabled:opacity-50"
                        >
                          {suggestion}
                        </button>
                      </li>
                    ))}
                  </ul>
                </div>
              </div>
            ) : (
              <div className="flex flex-col gap-3">
                {messages.map((message, index) => (
                  <div
                    key={index}
                    // A question can be in either language whatever the
                    // panel's setting; an answer is in the language the
                    // API reports.
                    lang={message.role === "assistant" ? replyLanguages[index] : undefined}
                    className={
                      message.role === "user"
                        ? "ml-8 rounded-2xl bg-[var(--ai-accent-strong)] px-3 py-2 text-sm text-white"
                        : "mr-4 rounded-2xl border border-[var(--ai-card-border)] bg-[var(--ai-card)] px-3 py-2 text-sm"
                    }
                  >
                    <span className="sr-only">{message.role === "user" ? t.youAsked : t.aiSaid}</span>
                    <p className="whitespace-pre-wrap break-words">{message.content}</p>
                    {message.role === "assistant" && (sources[index]?.length ?? 0) > 0 && (
                      <p className="mt-1.5 text-[11px] text-[var(--ai-muted)]">
                        {t.sourcesPrefix}
                        {sources[index].join(", ")}
                      </p>
                    )}
                  </div>
                ))}
              </div>
            )}
            {pending && <p className="mt-3 text-sm text-[var(--ai-muted)]">{t.checking}</p>}
            {errorText && (
              <p className="mt-3 text-sm text-[var(--ai-danger)]" role="alert">
                {errorText}
              </p>
            )}
            <div ref={endRef} />
          </div>
        )}

        <form
          className="shrink-0 border-t border-[var(--ai-card-border)] p-3"
          onSubmit={(event) => {
            event.preventDefault();
            void send(draft);
          }}
        >
          <label htmlFor={`${titleId}-input`} className="sr-only">
            {t.inputLabel}
          </label>
          <div className="flex items-end gap-2 rounded-2xl border border-[var(--ai-card-border)] bg-[var(--ai-card)] p-2 transition-[border-color,box-shadow] focus-within:border-[var(--ai-accent)] focus-within:shadow-[0_0_0_3px_color-mix(in_srgb,var(--ai-accent)_25%,transparent)]">
            <textarea
              id={`${titleId}-input`}
              ref={inputRef}
              rows={1}
              maxLength={AI_MAX_MESSAGE_CHARS}
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  void send(draft);
                }
              }}
              placeholder={t.placeholder}
              className="max-h-32 min-h-[36px] flex-1 resize-none bg-transparent px-1 py-1.5 text-sm text-[var(--ai-ink)] outline-none placeholder:text-[var(--ai-muted)]"
            />
            <button
              type="submit"
              disabled={pending || !draft.trim()}
              className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-[var(--ai-accent-strong)] text-white hover:opacity-90 disabled:opacity-40"
              aria-label={t.send}
            >
              <Icon name="arrow_upward" className="text-[18px]" />
            </button>
          </div>
          <div className="mt-1.5 flex items-start justify-between gap-3 px-1 text-[11px] leading-4 text-[var(--ai-muted)]">
            <span>{t.disclaimer}</span>
            {usage && <span className="shrink-0 whitespace-nowrap">{t.usage(usage.used, usage.limit)}</span>}
          </div>
        </form>
      </section>
    </>
  );

  return createPortal(drawer, document.body);
}

function greetingTime(): "morning" | "afternoon" | "evening" {
  // Before the briefing arrives: Dar es Salaam time (UTC+3, no DST).
  const hour = (new Date().getUTCHours() + 3) % 24;
  return hour < 12 ? "morning" : hour < 17 ? "afternoon" : "evening";
}

function Card({ label, value, warning }: { label: string; value: string; warning?: boolean }) {
  return (
    <div className="rounded-xl border border-[var(--ai-card-border)] bg-[var(--ai-card)] px-3 py-2.5">
      <p className="text-xs text-[var(--ai-muted)]">{label}</p>
      <p className={`mt-0.5 text-base font-semibold ${warning ? "text-[var(--ai-warning)]" : ""}`}>{value}</p>
    </div>
  );
}

function Briefing({ briefing, t }: { briefing: AiBriefing | null | undefined; t: AiPanelStrings }) {
  if (briefing === undefined) return null;
  if (briefing === null) return <p className="mt-2 text-sm text-[var(--ai-muted)]">{t.briefingUnavailable}</p>;
  const { cards } = briefing;
  const attention = briefing.attention
    .map((a) => (a.code in t.attention ? t.attention[a.code as AiAttentionCode](a.count) : null))
    .filter((line): line is string => Boolean(line));
  const money = cards.revenue_today ?? cards.collections_today;
  const count = (n: number | undefined) => String(n ?? 0);

  return (
    <div className="mt-2 flex flex-col gap-3">
      <p className="text-sm">
        {attention.length === 0 ? (
          <span className="text-[var(--ai-muted)]">{t.allClear}</span>
        ) : (
          <>
            <span className="font-semibold">{t.needsAttention}: </span>
            {attention.join(" · ")}
          </>
        )}
      </p>
      <div className="grid grid-cols-2 gap-2">
        {money && (
          <Card label={cards.revenue_today ? t.cards.revenue_today : t.cards.collections_today} value={formatMoney(money)} />
        )}
        <Card label={t.cards.successful_payments_today} value={count(cards.successful_payments_today)} />
        <Card
          label={t.cards.failed_payments_today}
          value={count(cards.failed_payments_today)}
          warning={(cards.failed_payments_today ?? 0) > 0}
        />
        <Card
          label={t.cards.pending_payments_today}
          value={count(cards.pending_payments_today)}
          warning={(cards.pending_payments_today ?? 0) > 0}
        />
        {cards.network_status && (
          <Card
            label={t.cards.network_status}
            value={t.networkWords[cards.network_status]}
            warning={cards.network_status !== "operating_normally"}
          />
        )}
        {cards.platform_health && (
          <Card
            label={t.cards.platform_health}
            value={t.healthWords[cards.platform_health]}
            warning={cards.platform_health !== "operational"}
          />
        )}
      </div>
      {briefing.truncated && <p className="text-xs text-[var(--ai-muted)]">{t.truncated}</p>}
      {!briefing.official_network_status_connected && <p className="text-xs text-[var(--ai-muted)]">{t.networkInferred}</p>}
      {!briefing.ai_enabled && <p className="text-xs text-[var(--ai-muted)]">{t.aiOff}</p>}
    </div>
  );
}
