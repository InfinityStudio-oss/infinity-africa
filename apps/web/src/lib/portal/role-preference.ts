import { UserRole } from "@/lib/portal/roles";

/**
 * The merchant portal's remembered "view as" role: which navigation the
 * sidebar shows. It is a display preference only. Every permission is
 * enforced by apps/api, and the topbar already lets anyone pick any role,
 * so nothing here grants or removes access.
 *
 * It used to live only in localStorage, which the server cannot read. The
 * server therefore rendered the default (Admin) navigation, and a merchant
 * who had chosen Staff or Developer saw the Admin menu on every hard
 * refresh until the page's JavaScript ran and swapped it - several seconds
 * on a slow connection. The same name is now also kept in a cookie, so the
 * server renders the chosen navigation from the first byte.
 */
export const PORTAL_ROLE_KEY = "infinity_portal_role";

/** A stored value, or null when it is missing or not a real role. */
export function parsePortalRole(value: string | null | undefined): UserRole | null {
  return value && (Object.values(UserRole) as string[]).includes(value) ? (value as UserRole) : null;
}

/** Remembers the role for server rendering. Never throws: a browser that
 * refuses the cookie keeps the switch for this page view only. */
export function writePortalRoleCookie(role: UserRole): void {
  try {
    const secure = window.location.protocol === "https:" ? "; Secure" : "";
    document.cookie = `${PORTAL_ROLE_KEY}=${encodeURIComponent(role)}; Path=/; Max-Age=31536000; SameSite=Lax${secure}`;
  } catch {
    // Cookies blocked: the next hard refresh shows the default navigation
    // first, exactly as before this cookie existed.
  }
}
