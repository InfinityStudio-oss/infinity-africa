import type { Metadata } from "next";
import { Inter } from "next/font/google";
import "./globals.css";

import { AnalyticsProvider } from "@/components/providers/analytics-provider";
import { ICON_GUARD_SCRIPT } from "@/lib/icons/icon-guard";
import { ICON_FONT_STYLESHEET } from "@/lib/icons/used-icons";
import { ACCENT_BOOT_SCRIPT } from "@/lib/accent";

const inter = Inter({
  variable: "--font-inter",
  subsets: ["latin"],
});

// "Tanzanian" leads both of these. Searching "InfinityPay" returns several
// unrelated companies of the same name, so the country is the thing that
// tells a reader — and a ranking algorithm — which one this is.
const SITE_DESCRIPTION =
  "InfinityPay is a Tanzanian payment gateway for merchants, ecommerce websites, apps, and WiFi/ISP billing systems. Accept mobile money payments, create payment links, issue invoices, track your wallet ledger, and integrate with our APIs.";
const OG_DESCRIPTION =
  "Tanzanian payment gateway for merchants, ecommerce, apps and WiFi/ISP billing. Mobile money collections, payment links, invoices, wallet ledger and developer APIs.";

// NO og:image / twitter:image on purpose. Link previews deliberately
// carry no card image: WhatsApp, Discord, X and Slack all render the title
// and description on their own, and the generated card was showing the
// tagline a second time directly above the copy that already said it.
// Without an image key Next emits no og:image at all, which is what makes
// these surfaces fall back to their compact text-only preview.
//
// Re-enabling means adding `images` back to BOTH blocks below AND bumping
// to a filename nothing has served before (v3, not v2 — v2 is still in
// public/og/). Preview caches are keyed by image URL, so reusing a retired
// name serves whatever those crawlers cached against it, which for v2 is
// the card this change removed.
// The card generator is apps/web/scripts/generate-og-image.mjs.

export const metadata: Metadata = {
  title: {
    // Child pages supply their own title and get the brand suffix for
    // free. "Tanzania" is in the suffix deliberately: the bare name
    // "InfinityPay" is used by several unrelated companies, so every
    // indexed page carries the country that distinguishes this one.
    template: "%s | InfinityPay Tanzania",
    default: "InfinityPay Tanzania | Payment Gateway for Merchants, Apps & WiFi Billing",
  },
  description: SITE_DESCRIPTION,
  metadataBase: new URL("https://infinitypay.me"),
  // NO canonical here on purpose. Next merges metadata down the tree, so a
  // canonical set on the root layout is inherited by every page that does
  // not override it — which shipped `<link rel="canonical"
  // href="https://infinitypay.me">` on /solutions, /contact and all 14
  // developer docs pages, telling Google they were duplicates of the
  // homepage and should not be indexed separately. Each public page now
  // declares its own; the homepage's lives in app/page.tsx.
  openGraph: {
    title: "InfinityPay Tanzania",
    description: OG_DESCRIPTION,
    url: "https://infinitypay.me/",
    siteName: "InfinityPay",
    locale: "en_US",
    type: "website",
  },
  // Google Search Console verification. Read from the environment so the
  // token is set per deployment rather than committed — it is a public
  // value (it ships in the HTML), but it identifies an account, so it does
  // not belong in the repo. Omitted entirely when unset, which is what
  // Next does with an undefined verification block.
  verification: process.env.NEXT_PUBLIC_GOOGLE_SITE_VERIFICATION
    ? { google: process.env.NEXT_PUBLIC_GOOGLE_SITE_VERIFICATION }
    : undefined,
  twitter: {
    // "summary", not "summary_large_image": the large-image card reserves a
    // 1200x630 frame and renders it empty when no image is supplied.
    card: "summary",
    title: "InfinityPay Tanzania",
    description: "Tanzanian payment gateway for merchants, ecommerce, apps and WiFi/ISP billing.",
  },
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    // suppressHydrationWarning: the accent script below may set
    // data-accent on <html> before React hydrates. It covers this element's
    // own attributes only, not its children.
    <html lang="en" className={`${inter.variable} h-full antialiased`} suppressHydrationWarning>
      <head>
        {/* The saved accent colour (lib/accent.ts), applied before first
            paint so a chosen colour never flashes the default first. */}
        <script dangerouslySetInnerHTML={{ __html: ACCENT_BOOT_SCRIPT }} />
        {/* Sets .icons-pending before the body paints, so an icon is
            never shown as its own name while the icon font loads. Inline
            and synchronous on purpose: anything deferred runs after first
            paint, which is exactly the frame it must cover. How it decides
            the font is ready, and why, is in lib/icons/icon-guard.ts. */}
        <script dangerouslySetInnerHTML={{ __html: ICON_GUARD_SCRIPT }} />
        <link rel="preconnect" href="https://fonts.googleapis.com" />
        <link rel="preconnect" href="https://fonts.gstatic.com" crossOrigin="" />
        {/* Material Symbols icon font. display=block on purpose: for an
            *icon* font the fallback is not a blank, it is the ligature's
            name as readable words over the UI, which is what Google's own
            Material Symbols guidance avoids with display=block.
            Subset to the icons the app uses (lib/icons/used-icons.ts):
            47 KB instead of 1.1 MB, so it arrives well inside the 5s guard
            above instead of after it. The href is a constant, so the
            next/next font lint rules (which only read literal hrefs) no
            longer apply here. */}
        <link href={ICON_FONT_STYLESHEET} rel="stylesheet" />
      </head>
      <body className="min-h-full flex flex-col">
        {children}
        {/* Renders nothing. Mounted here so a pageview is recorded on
            every route, and no-ops entirely when NEXT_PUBLIC_POSTHOG_KEY
            is unset. */}
        <AnalyticsProvider />
      </body>
    </html>
  );
}
