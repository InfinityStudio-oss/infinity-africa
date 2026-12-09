"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { Icon } from "@/components/portal/icon";
import { AccountMenu } from "@/components/account/account-menu";
import { adminLogout } from "@/lib/supabase/logout";

import { AdminInfinityAiButton } from "./infinity-ai-button";

export function AdminTopbar({
  onOpenSidebar,
  adminEmail = "",
  adminFullName = null,
}: {
  onOpenSidebar: () => void;
  adminEmail?: string;
  adminFullName?: string | null;
}) {
  const router = useRouter();
  const [search, setSearch] = useState("");

  return (
    <header className="fixed top-0 right-0 w-full md:w-[calc(100%-16rem)] z-30 bg-surface/80 text-on-surface backdrop-blur-md shadow-sm flex justify-between items-center h-16 px-4 md:px-8 border-b border-surface-container-highest">
      <div className="flex items-center gap-4 flex-1">
        <button
          onClick={onOpenSidebar}
          className="md:hidden text-on-surface-variant p-2 -ml-2 rounded-lg hover:bg-surface-container-highest"
          aria-label="Open menu"
        >
          <Icon name="menu" />
        </button>
        {/* This was a decorative input: no value, no onChange, no form,
            no handler. Typing in it did nothing and pressing Enter did
            nothing, while the placeholder promised three different
            searches. It now submits, and the placeholder names only what
            it actually searches — the same correction already made to the
            merchant topbar. */}
        <form
          onSubmit={(event) => {
            event.preventDefault();
            const term = search.trim();
            // An empty submit clears the filter rather than searching for
            // nothing, which would read as "there are no businesses".
            router.push(
              term ? `/super-admin/merchants?search=${encodeURIComponent(term)}` : "/super-admin/merchants",
            );
          }}
          className="flex-1 max-w-xl hidden sm:flex items-center bg-surface-container-low rounded-full px-4 py-2 border border-outline-variant focus-within:border-primary transition-colors"
          role="search"
        >
          <Icon name="search" className="text-on-surface-variant mr-2 text-[20px]" />
          <input
            className="bg-transparent border-none outline-none w-full text-sm text-on-surface focus:ring-0 placeholder:text-on-surface-variant p-0"
            placeholder="Search businesses by name, ID, email, or phone..."
            aria-label="Search businesses by name, ID, email, or phone"
            type="search"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </form>
      </div>
      <div className="flex items-center gap-2 md:gap-4">
        <AdminInfinityAiButton />
        {/* The notification bell and help icon were removed: the bell had no
            action and its page is in the sidebar, and help now lives in the
            account menu, as in Infinity Billing. */}
        <div className="pl-2 md:pl-4 md:border-l border-outline-variant">
          <AccountMenu
            name={adminFullName}
            email={adminEmail || null}
            roleLine="Super Admin"
            showNameInHeader
            logoutAction={adminLogout}
            items={[
              { label: "Profile", href: "/super-admin/profile", icon: "person" },
              { label: "Settings", href: "/super-admin/settings", icon: "settings" },
              { label: "Help", href: "/developers", icon: "help_outline" },
            ]}
          />
        </div>
      </div>
    </header>
  );
}
