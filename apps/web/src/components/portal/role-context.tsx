"use client";

import { createContext, useContext, useEffect, useState } from "react";

import { parsePortalRole, PORTAL_ROLE_KEY, writePortalRoleCookie } from "@/lib/portal/role-preference";
import { UserRole } from "@/lib/portal/roles";

const STORAGE_KEY = PORTAL_ROLE_KEY;
const DEFAULT_ROLE = UserRole.MERCHANT_ADMIN;

interface RoleContextValue {
  role: UserRole;
  setRole: (role: UserRole) => void;
}

const RoleContext = createContext<RoleContextValue>({
  role: DEFAULT_ROLE,
  setRole: () => {},
});

/**
 * Reading localStorage can throw, and did.
 *
 * `SecurityError: Access is denied for this document` was reported from
 * production on 2026-10-19. The browser refuses the property entirely
 * when site data is blocked, in some private-browsing modes, and inside
 * an iframe without third-party storage access - the access throws
 * rather than returning null.
 *
 * That mattered here more than it looks. RoleProvider wraps portal-shell,
 * so it is mounted on every merchant portal page, and the throw happened
 * in a useEffect with no route-level error boundary above it. React
 * escalated it to app/global-error.tsx, which replaces the whole page -
 * so a merchant with strict privacy settings got an error screen instead
 * of their portal, over a remembered nav preference.
 *
 * Failing soft costs nothing here: the fallback is DEFAULT_ROLE, which
 * is exactly what a first-time visitor gets. The role only decides which
 * navigation is shown; every actual permission is enforced by the
 * backend, so a browser that cannot remember this preference loses a
 * convenience and nothing else.
 */
function readStoredRole(): UserRole | null {
  try {
    return parsePortalRole(window.localStorage.getItem(STORAGE_KEY));
  } catch {
    return null;
  }
}

function writeStoredRole(role: UserRole): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, role);
  } catch {
    // The switch still works for this session; it just will not be
    // remembered. Silent on purpose - a merchant who has deliberately
    // blocked site data does not need telling about it every time they
    // change a view.
  }
}

export function RoleProvider({
  children,
  initialRole,
}: {
  children: React.ReactNode;
  /** The remembered role, read from its cookie by the server
   * (lib/portal/role-preference-server.ts). Server and browser then render
   * the same navigation from the first frame. Undefined when no cookie is
   * stored. */
  initialRole?: UserRole;
}) {
  const [role, setRoleState] = useState<UserRole>(initialRole ?? DEFAULT_ROLE);

  useEffect(() => {
    // A role the server already rendered needs nothing more here.
    if (initialRole) return;
    // Only a browser that chose a role before the cookie existed lands
    // here: its choice is still in localStorage alone. Adopt it once and
    // copy it into the cookie, so every later hard refresh is rendered
    // with it by the server and never shows the default menu first.
    //
    // A post-mount sync, not a lazy useState initializer: the server has
    // no localStorage, so reading it during render would desync from the
    // server HTML and produce a hydration mismatch in role-gated UI below.
    const stored = readStoredRole();
    if (stored) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setRoleState(stored);
      writePortalRoleCookie(stored);
    }
  }, [initialRole]);

  const setRole = (next: UserRole) => {
    setRoleState(next);
    writeStoredRole(next);
    writePortalRoleCookie(next);
  };

  return <RoleContext.Provider value={{ role, setRole }}>{children}</RoleContext.Provider>;
}

export function useRole() {
  return useContext(RoleContext);
}
