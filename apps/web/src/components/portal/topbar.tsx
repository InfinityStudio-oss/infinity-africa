"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { AccountMenu } from "@/components/account/account-menu";
import { merchantLogout } from "@/lib/supabase/logout";
import { getMyMembership, getMyMerchant } from "@/lib/portal/api";
import { MERCHANT_ROLES, USER_ROLE_LABELS } from "@/lib/portal/roles";
import type { MerchantUser } from "@/lib/portal/types";

import { Icon } from "./icon";
import { InfinityAiButton } from "./infinity-ai-button";
import { useRole } from "./role-context";

const SUPPORT_EMAIL = "info@infinitypay.me";

export function Topbar({ onOpenSidebar }: { onOpenSidebar: () => void }) {
  const router = useRouter();
  const [search, setSearch] = useState("");
  const [profile, setProfile] = useState<MerchantUser | null>(null);
  const [businessName, setBusinessName] = useState<string | null>(null);
  const { role, setRole } = useRole();

  useEffect(() => {
    getMyMembership().then(setProfile);
    getMyMerchant().then((merchant) => setBusinessName(merchant?.business_name ?? null));
  }, []);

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
        <form
          onSubmit={(event) => {
            event.preventDefault();
            const term = search.trim();
            // Empty submit clears the filter rather than searching for
            // nothing, which would read as "no transactions".
            router.push(term ? `/portal/transactions?search=${encodeURIComponent(term)}` : "/portal/transactions");
          }}
          className="relative w-full max-w-md hidden sm:block"
          role="search"
        >
          <Icon name="search" className="absolute left-3 top-1/2 -translate-y-1/2 text-outline" />
          <input
            className="w-full pl-10 pr-4 py-2 bg-surface-container-low border border-surface-container-highest rounded-lg focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary text-sm text-on-surface placeholder-outline transition-all"
            // Names only what it actually searches. It previously
            // promised invoices and payment links too, and searched
            // nothing at all — the input had no handler. It now takes a
            // customer phone number as well, so it says so: a promise
            // this box does not keep is the whole reason for this note.
            placeholder="Search by customer phone or reference..."
            type="search"
            aria-label="Search transactions by customer phone or reference"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
          />
        </form>
      </div>
      <div className="flex items-center gap-2 md:gap-4">
        <label className="hidden md:flex items-center gap-2 text-xs font-semibold text-on-surface-variant">
          Role
          <select
            value={role}
            onChange={(event) => setRole(event.target.value as typeof role)}
            className="bg-surface-container-low border border-surface-container-highest rounded-lg text-xs font-semibold text-on-surface px-2.5 py-1.5 focus:outline-none focus:border-primary focus:ring-1 focus:ring-primary"
            aria-label="Switch role"
          >
            {MERCHANT_ROLES.map((option) => (
              <option key={option} value={option}>
                {USER_ROLE_LABELS[option]}
              </option>
            ))}
          </select>
        </label>
        {/* Was a "New Pay by Link" shortcut. Pay by Link itself is
            unchanged and stays in the sidebar; the header slot now opens
            the read-only InfinityPay AI panel. */}
        <InfinityAiButton />
        {/* The help icon moved into the account menu, as in Infinity Billing. */}
        <AccountMenu
          name={profile?.full_name ?? null}
          email={profile?.email ?? null}
          roleLine={
            profile
              ? [USER_ROLE_LABELS[profile.role], businessName].filter(Boolean).join(" · ")
              : null
          }
          logoutAction={merchantLogout}
          items={[{ label: "Settings", href: "/dashboard/profile", icon: "settings" }]}
          supportEmail={SUPPORT_EMAIL}
        />
      </div>
    </header>
  );
}
