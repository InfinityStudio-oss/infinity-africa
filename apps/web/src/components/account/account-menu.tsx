"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { LogOutButton } from "@/components/auth/log-out-button";
import { Icon } from "@/components/portal/icon";

export type AccountMenuItem = {
  label: string;
  href: string;
  icon: string;
};

function initials(name: string | null, email: string | null): string {
  if (name) {
    const parts = name.split(" ").filter(Boolean);
    return parts
      .slice(0, 2)
      .map((part) => part[0])
      .join("")
      .toUpperCase();
  }
  // Nothing rather than "?" while the profile is still loading: the
  // merchant header fetches it after the page has painted, so a "?" was
  // the first thing shown on every hard refresh before the real initials
  // replaced it. The empty circle keeps the same size, so nothing moves.
  return email ? email[0].toUpperCase() : "";
}

/** The header account menu for both portals, laid out like Infinity
 * Billing's: who you are (name, email, role), the account links with icons,
 * then a red Sign out. Theme and language switches are deliberately not
 * here. It replaces the header's separate notification and help icons. */
export function AccountMenu({
  name,
  email,
  roleLine,
  items,
  logoutAction,
  showNameInHeader = false,
  supportEmail,
}: {
  name: string | null;
  email: string | null;
  roleLine: string | null;
  items: AccountMenuItem[];
  logoutAction: () => void | Promise<void>;
  /** Show the name (or email) beside the avatar on wide screens. */
  showNameInHeader?: boolean;
  /** When set, a Help row opens the support address inside the menu, with
   * copy and open-in-email actions. A bare mailto link does nothing on a
   * computer with no email app, so the address is always shown. */
  supportEmail?: string;
}) {
  const [open, setOpen] = useState(false);
  const [helpOpen, setHelpOpen] = useState(false);
  const [copied, setCopied] = useState(false);
  const buttonRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") {
        setOpen(false);
        buttonRef.current?.focus();
      }
    }
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open]);

  const close = () => {
    setOpen(false);
    setHelpOpen(false);
  };

  async function copySupportEmail() {
    if (!supportEmail) return;
    try {
      await navigator.clipboard.writeText(supportEmail);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      // Clipboard unavailable (insecure context): the address is still shown.
    }
  }
  const itemClass =
    "flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-[15px] text-[var(--ai-ink)] transition-colors hover:bg-white/5";

  return (
    <div className="relative flex items-center">
      <button
        ref={buttonRef}
        type="button"
        onClick={() => setOpen((value) => !value)}
        className="flex items-center gap-2 rounded-full"
        aria-label="Account menu"
        aria-haspopup="menu"
        aria-expanded={open}
      >
        <span className="w-9 h-9 rounded-full bg-primary-container/15 text-primary flex items-center justify-center font-bold text-sm border border-outline-variant shrink-0">
          {initials(name, email)}
        </span>
        {showNameInHeader && (
          <span className="text-sm font-medium text-on-surface hidden lg:block truncate max-w-[160px]">
            {name ?? email}
          </span>
        )}
      </button>
      {open && (
        <>
          <div className="fixed inset-0 z-40" onClick={close} aria-hidden />
          <div
            role="menu"
            aria-label="Account"
            className="account-menu absolute right-0 top-12 z-50 w-72 overflow-hidden rounded-2xl border shadow-2xl"
          >
            <div className="px-5 pb-4 pt-4">
              {name && <p className="truncate text-[15px] font-semibold text-[var(--ai-ink)]">{name}</p>}
              {email && <p className="truncate text-sm text-[var(--ai-muted)]">{email}</p>}
              {roleLine && <p className="mt-0.5 truncate text-sm text-[var(--ai-muted)]">{roleLine}</p>}
            </div>
            <div className="border-t border-[var(--ai-card-border)] p-2">
              {items.map((item) => (
                <Link key={item.label} href={item.href} role="menuitem" onClick={close} className={itemClass}>
                  <Icon name={item.icon} className="text-[20px] text-[var(--ai-muted)]" />
                  {item.label}
                </Link>
              ))}
              {supportEmail && (
                <>
                  <button
                    type="button"
                    role="menuitem"
                    aria-expanded={helpOpen}
                    onClick={() => setHelpOpen((value) => !value)}
                    className={itemClass}
                  >
                    <Icon name="help_outline" className="text-[20px] text-[var(--ai-muted)]" />
                    Help
                  </button>
                  {helpOpen && (
                    <div className="mx-1 mb-1 mt-1 space-y-2 rounded-xl border border-[var(--ai-card-border)] bg-[var(--ai-card)] p-3">
                      <p className="text-xs text-[var(--ai-muted)]">Reach the InfinityPay team directly.</p>
                      <div className="flex items-center justify-between gap-2">
                        <span className="truncate text-sm text-[var(--ai-ink)]">{supportEmail}</span>
                        <button
                          type="button"
                          onClick={copySupportEmail}
                          className="shrink-0 rounded-md p-1.5 text-[var(--ai-accent)] hover:bg-white/5"
                          title="Copy email"
                          aria-label="Copy email"
                        >
                          <Icon name={copied ? "check" : "content_copy"} className="text-[18px]" />
                        </button>
                      </div>
                      {copied && <p className="text-xs font-medium text-[var(--ai-accent)]">Copied!</p>}
                      <a
                        href={`mailto:${supportEmail}`}
                        className="block rounded-lg bg-[var(--ai-accent-strong)] py-2 text-center text-sm font-medium text-white hover:opacity-90"
                      >
                        Open in email app
                      </a>
                    </div>
                  )}
                </>
              )}
            </div>
            <form action={logoutAction} className="border-t border-[var(--ai-card-border)] p-2">
              <LogOutButton
                label="Sign out"
                pendingLabel="Signing out…"
                icon={<Icon name="logout" className="text-[20px]" />}
                className="flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left text-[15px] text-[var(--ai-danger)] transition-colors hover:bg-white/5 disabled:cursor-not-allowed disabled:opacity-60"
              />
            </form>
          </div>
        </>
      )}
    </div>
  );
}
