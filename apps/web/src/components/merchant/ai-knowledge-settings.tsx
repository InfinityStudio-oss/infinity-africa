"use client";

import { useEffect, useState } from "react";

import { Card } from "@/components/portal/card";
import { Icon } from "@/components/portal/icon";
import type { AiKnowledgeEntry, AiKnowledgeList, AiKnowledgeType } from "@/lib/ai/types";
import { addAiKnowledge, deleteAiKnowledge, getAiKnowledge } from "@/lib/portal/api";

export const KNOWLEDGE_TYPE_LABELS: Record<AiKnowledgeType, string> = {
  operating_hours: "Operating hours",
  support_contact: "Support contact",
  payment_instructions: "Payment instructions",
  faq: "FAQ",
  policy: "Policy",
  other: "Other",
};

const TITLE_MAX = 120;
const CONTENT_MAX = 2000;

const fieldClass =
  "w-full px-3.5 py-2.5 bg-surface-container-low border border-surface-container-highest rounded-lg text-sm text-on-surface focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary";

/** Facts the business gives InfinityPay AI (opening hours, support
 * contacts, payment instructions, FAQs). The assistant reads them with a
 * read-only tool; only an Admin can add or delete, and the server enforces
 * that whatever this screen shows. */
export function AiKnowledgeSettings() {
  const [data, setData] = useState<AiKnowledgeList | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [entryType, setEntryType] = useState<AiKnowledgeType>("operating_hours");
  const [title, setTitle] = useState("");
  const [content, setContent] = useState("");
  const [customerVisible, setCustomerVisible] = useState(true);
  const [saving, setSaving] = useState(false);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    getAiKnowledge().then((result) => {
      setData(result);
      setLoaded(true);
    });
  }, []);

  const entries = data?.entries ?? [];
  const canEdit = data?.can_edit ?? false;
  const atLimit = data ? entries.length >= data.limit : false;

  async function handleAdd(event: React.FormEvent) {
    event.preventDefault();
    if (!title.trim() || !content.trim()) {
      setError("Add a title and the information you want InfinityPay AI to use.");
      return;
    }
    setSaving(true);
    setError(null);
    try {
      const entry = await addAiKnowledge({
        entry_type: entryType,
        title: title.trim(),
        content: content.trim(),
        customer_visible: customerVisible,
      });
      setData((current) => (current ? { ...current, entries: [entry, ...current.entries] } : current));
      setTitle("");
      setContent("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't add the entry. Try again.");
    } finally {
      setSaving(false);
    }
  }

  async function handleDelete(entry: AiKnowledgeEntry) {
    if (!window.confirm(`Delete "${entry.title}"? InfinityPay AI will stop using it.`)) return;
    setDeletingId(entry.id);
    setError(null);
    try {
      await deleteAiKnowledge(entry.id);
      setData((current) =>
        current ? { ...current, entries: current.entries.filter((e) => e.id !== entry.id) } : current,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Couldn't delete the entry. Try again.");
    } finally {
      setDeletingId(null);
    }
  }

  return (
    <Card id="ai-knowledge" className="scroll-mt-24">
      <h3 className="text-2xl font-semibold text-on-background">Infinity AI Knowledge</h3>
      <p className="mt-1 text-sm text-on-surface-variant">
        Information InfinityPay AI can use when answering your team and, later, your customers: opening hours,
        support contacts, payment instructions, FAQs.
      </p>

      {!loaded ? (
        <p className="mt-5 text-sm text-on-surface-variant">Loading…</p>
      ) : !data ? (
        <p className="mt-5 text-sm text-on-surface-variant">
          We couldn&apos;t load your AI knowledge right now. Try again shortly.
        </p>
      ) : (
        <>
          {canEdit ? (
            <form onSubmit={handleAdd} className="mt-5 space-y-4">
              <div className="grid gap-4 sm:grid-cols-2">
                <div>
                  <label htmlFor="ai-knowledge-type" className="mb-1.5 block text-sm font-medium text-on-surface-variant">
                    Type
                  </label>
                  <select
                    id="ai-knowledge-type"
                    value={entryType}
                    onChange={(event) => setEntryType(event.target.value as AiKnowledgeType)}
                    className={fieldClass}
                  >
                    {(Object.keys(KNOWLEDGE_TYPE_LABELS) as AiKnowledgeType[]).map((type) => (
                      <option key={type} value={type}>
                        {KNOWLEDGE_TYPE_LABELS[type]}
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label htmlFor="ai-knowledge-title" className="mb-1.5 block text-sm font-medium text-on-surface-variant">
                    Title
                  </label>
                  <input
                    id="ai-knowledge-title"
                    type="text"
                    value={title}
                    maxLength={TITLE_MAX}
                    onChange={(event) => setTitle(event.target.value)}
                    className={fieldClass}
                  />
                </div>
              </div>
              <div>
                <label htmlFor="ai-knowledge-content" className="mb-1.5 block text-sm font-medium text-on-surface-variant">
                  Content
                </label>
                <textarea
                  id="ai-knowledge-content"
                  rows={3}
                  value={content}
                  maxLength={CONTENT_MAX}
                  onChange={(event) => setContent(event.target.value)}
                  className={`${fieldClass} resize-y`}
                />
                <p className="mt-1 text-right text-xs text-on-surface-variant">
                  {content.length} / {CONTENT_MAX}
                </p>
              </div>
              {error && (
                <p role="alert" className="text-sm font-medium text-error">
                  {error}
                </p>
              )}
              <div className="flex flex-wrap items-center justify-between gap-3">
                <label className="flex items-center gap-2 text-sm text-on-surface">
                  <input
                    type="checkbox"
                    checked={customerVisible}
                    onChange={(event) => setCustomerVisible(event.target.checked)}
                    className="h-4 w-4 accent-[var(--color-primary-container)]"
                  />
                  Customers may see this
                </label>
                <button
                  type="submit"
                  disabled={saving || atLimit}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-primary-container px-5 py-2.5 text-sm font-semibold text-on-primary transition-opacity hover:opacity-90 disabled:opacity-60"
                >
                  <Icon name="add" className="text-[18px]" />
                  {saving ? "Adding…" : "Add entry"}
                </button>
              </div>
              {atLimit && (
                <p className="text-xs text-on-surface-variant">
                  You have {data.limit} entries, the most you can keep. Delete one to add another.
                </p>
              )}
            </form>
          ) : (
            <p className="mt-5 text-xs text-on-surface-variant">Only an Admin can add or delete entries.</p>
          )}

          <p className="mt-4 text-xs text-on-surface-variant">
            For privacy, InfinityPay AI shows phone numbers partly hidden and leaves out web links in its answers.
          </p>

          {entries.length === 0 ? (
            <div className="mt-5 rounded-xl border border-dashed border-outline-variant px-4 py-6 text-center">
              <p className="text-sm font-semibold text-on-background">No entries yet</p>
              <p className="mt-1 text-sm text-on-surface-variant">
                Add your opening hours, support contacts or payment instructions so InfinityPay AI can answer
                accurately.
              </p>
            </div>
          ) : (
            <ul className="mt-5 space-y-3" aria-label="Knowledge entries">
              {entries.map((entry) => (
                <li
                  key={entry.id}
                  className="rounded-xl border border-surface-container-highest bg-surface-container-low px-4 py-3"
                >
                  <div className="flex items-start justify-between gap-3">
                    <div className="min-w-0">
                      <p className="text-xs font-semibold uppercase tracking-wide text-on-surface-variant">
                        {KNOWLEDGE_TYPE_LABELS[entry.entry_type]}
                        <span className="ml-2 normal-case tracking-normal font-medium">
                          · {entry.customer_visible ? "Customers may see this" : "Team only"}
                        </span>
                      </p>
                      <p className="mt-1 text-sm font-semibold text-on-background">{entry.title}</p>
                      <p className="mt-1 whitespace-pre-line break-words text-sm text-on-surface">{entry.content}</p>
                    </div>
                    {canEdit && (
                      <button
                        type="button"
                        onClick={() => handleDelete(entry)}
                        disabled={deletingId === entry.id}
                        className="shrink-0 rounded-lg p-2 text-on-surface-variant transition-colors hover:bg-surface-container-high hover:text-error disabled:opacity-60"
                        aria-label={`Delete ${entry.title}`}
                        title="Delete"
                      >
                        <Icon name="delete" className="text-[20px]" />
                      </button>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
          {entries.length > 0 && (
            <p className="mt-3 text-xs text-on-surface-variant">
              {entries.length} of {data.limit} entries
            </p>
          )}
        </>
      )}
    </Card>
  );
}
