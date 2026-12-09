import "server-only";

import { cookies } from "next/headers";

import { UserRole } from "@/lib/portal/roles";

import { parsePortalRole, PORTAL_ROLE_KEY } from "./role-preference";

/**
 * The remembered portal role for server rendering, or undefined when none
 * is stored (the provider then shows the default navigation). Callers pass
 * it to PortalShell as `initialRole`. A display preference only; see
 * role-preference.ts.
 */
export async function storedPortalRole(): Promise<UserRole | undefined> {
  const store = await cookies();
  return parsePortalRole(store.get(PORTAL_ROLE_KEY)?.value) ?? undefined;
}
