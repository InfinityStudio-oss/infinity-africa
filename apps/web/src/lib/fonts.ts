import { JetBrains_Mono, Plus_Jakarta_Sans } from "next/font/google";

/**
 * The typefaces of the signed-in platforms (Super Admin and the merchant
 * portal), matching Infinity Billing: Plus Jakarta Sans for all text,
 * JetBrains Mono for the `font-mono` references, IDs and codes.
 *
 * Self-hosted by next/font, so no request goes to Google at runtime, and
 * loaded only by the two shells that use them (AdminShell, PortalShell),
 * so the public site keeps Inter and does not download these.
 *
 * The variables are applied on each shell's scope element and consumed by
 * the .admin-shell-scope / .portal-shell-scope rules in app/globals.css.
 */
const platformSans = Plus_Jakarta_Sans({
  subsets: ["latin"],
  variable: "--font-platform-sans",
  display: "swap",
});

const platformMono = JetBrains_Mono({
  subsets: ["latin"],
  variable: "--font-platform-mono",
  display: "swap",
});

export const PLATFORM_FONT_CLASSES = `${platformSans.variable} ${platformMono.variable}`;
