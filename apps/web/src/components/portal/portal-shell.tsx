"use client";

import { usePathname, useRouter } from "next/navigation";
import { useState } from "react";

import { PLATFORM_FONT_CLASSES } from "@/lib/fonts";
import { isPathAllowedForRole, USER_ROLE_LABELS, UserRole } from "@/lib/portal/roles";

import { EmptyState } from "./empty-state";
import { RoleProvider, useRole } from "./role-context";
import { Sidebar } from "./sidebar";
import { Topbar } from "./topbar";

function RoleGuard({ children }: { children: React.ReactNode }) {
  const { role } = useRole();
  const pathname = usePathname();
  const router = useRouter();

  if (!isPathAllowedForRole(role, pathname)) {
    return (
      <EmptyState
        icon="lock"
        heading="Access restricted"
        body={`Your role (${USER_ROLE_LABELS[role]}) doesn't have access to this page. Switch roles from the topbar or head back to Overview.`}
        actionLabel="Go to Overview"
        onAction={() => router.push("/dashboard/overview")}
      />
    );
  }

  return <>{children}</>;
}

// Pages that need the full available dashboard width instead of the default
// 1280px-capped, centered column — e.g. API Credentials' side-by-side
// vertical-menu-plus-content layout. Decided here (by pathname) rather than
// via a prop threaded from each page, since every /portal/* page is already
// wrapped in exactly one PortalShell by app/portal/layout.tsx — a page
// rendering its own second PortalShell (as this one briefly did) double-
// nests the whole shell, sidebar, topbar, and auth checks included.
const FULL_WIDTH_PATHS = ["/portal/api-credentials"];

export function PortalShell({
  children,
  banner,
  verified = true,
  initialRole,
}: {
  children: React.ReactNode;
  /** The remembered "view as" role from its cookie, read on the server by
   * storedPortalRole(). Lets the server render the right navigation, so a
   * hard refresh never shows the default menu first. */
  initialRole?: UserRole;
  banner?: React.ReactNode;
  /** Whether this merchant has been approved. Defaults to true so a
   * caller that does not know (and therefore shows no pending banner
   * either) behaves exactly as before. */
  verified?: boolean;
}) {
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const pathname = usePathname();
  const fullWidth = FULL_WIDTH_PATHS.some((path) => pathname.startsWith(path));

  // Two complete, separately-written class strings rather than splicing one
  // conflicting token (e.g. mx-auto vs. a fixed margin) into a shared
  // template — that ordering depends on how the CSS build happens to sort
  // utilities, which is exactly the kind of thing that silently breaks.
  const mainClassName = fullWidth
    ? "on-gradient pt-20 md:pt-24 pb-16 px-4 md:px-8 md:ml-64 space-y-8"
    : "on-gradient pt-20 md:pt-24 pb-16 px-4 md:px-8 md:ml-64 max-w-[1280px] mx-auto space-y-8";

  return (
    <RoleProvider initialRole={initialRole}>
      {/* app-gradient-surface paints the slate-blue wash; bg-background
          stays as the opaque fallback underneath it. */}
      <div
        className={`portal-shell-scope ${PLATFORM_FONT_CLASSES} app-gradient-surface min-h-screen bg-background text-on-background`}
      >
        <Sidebar open={sidebarOpen} onClose={() => setSidebarOpen(false)} verified={verified} />
        <Topbar onOpenSidebar={() => setSidebarOpen(true)} />
        <main className={mainClassName}>
          {banner}
          <RoleGuard>{children}</RoleGuard>
        </main>
      </div>
    </RoleProvider>
  );
}
