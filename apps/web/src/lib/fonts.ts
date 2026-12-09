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
 *
 * display: "block", not "swap". The signed-in pages are rendered on demand,
 * and on those Next sends these fonts' preload only inside the streamed
 * page data, never as a <link> in <head> (checked in the built HTML), so
 * the browser fetches them only once it lays out the first text. With
 * "swap" every hard refresh painted the whole sidebar and header in the
 * fallback face first and then re-set it in Plus Jakarta Sans, 1.5-2s later
 * on a throttled connection, with lines re-wrapping ("PAYMENTS &
 * SETTLEMENTS" took two lines in the fallback). "block" holds the text
 * back until the font arrives instead. The page frame, colours and
 * loading skeletons still paint at once, and the browser caps the wait at
 * about 3 seconds, after which the metric-matched fallback is used, so
 * text is never hidden for long. After the first visit the files come
 * from the browser cache (they are immutable), so ordinary reloads wait
 * for nothing.
 */
const platformSans = Plus_Jakarta_Sans({
  subsets: ["latin"],
  variable: "--font-platform-sans",
  display: "block",
});

const platformMono = JetBrains_Mono({
  subsets: ["latin"],
  variable: "--font-platform-mono",
  display: "block",
});

export const PLATFORM_FONT_CLASSES = `${platformSans.variable} ${platformMono.variable}`;
