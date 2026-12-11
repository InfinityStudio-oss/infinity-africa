/**
 * Browser network noise that is not a bug in this app.
 *
 * `NetworkError: A network error occurred.` is a DOMException the browser
 * raises when a request made by a service worker, the Cache API, a
 * synchronous XMLHttpRequest or `sendBeacon` fails. This frontend uses
 * none of those. Its own requests use `fetch`, which fails with a
 * `TypeError` instead, and every portal call in `src/lib/portal/api.ts`
 * catches that and shows "Couldn't reach InfinityPay…" on screen rather
 * than throwing.
 *
 * So when this exception reaches Sentry it comes from something else in
 * the page: an analytics or monitoring script's background request, a
 * browser extension, or a request cut off by a dropped connection or by
 * leaving the page. The first one seen (INFINITYPAY-WEB-H, 2026-12-10,
 * /portal/transactions) paged on exactly that and there was nothing to
 * fix.
 *
 * **Deliberately narrow.** The pattern is anchored to the exception's
 * full "Type: message" string, so it drops only this one DOMException
 * with this one message. A `TypeError: Failed to fetch`, a `ChunkLoadError`,
 * or any error of ours that mentions "network" still reports.
 *
 * **When to revisit:** if this app ever adds a service worker, offline
 * caching or `sendBeacon`, this error could become ours. Remove the filter
 * then, rather than lose real failures to it. A real API outage is still
 * visible without it, through the API's own monitoring and the merchant
 * portal's on-screen error.
 */

/** For Sentry `ignoreErrors`, which matches against "Type: message". */
export const BROWSER_NETWORK_NOISE_PATTERNS: RegExp[] = [/^NetworkError: A network error occurred\.?$/];

/** True when an error is the browser network noise described above. */
export function isBrowserNetworkNoise(value: unknown): boolean {
  const text =
    value instanceof Error || (typeof DOMException !== "undefined" && value instanceof DOMException)
      ? `${(value as Error).name}: ${(value as Error).message}`
      : typeof value === "string"
        ? value
        : "";
  if (!text) return false;
  return BROWSER_NETWORK_NOISE_PATTERNS.some((pattern) => pattern.test(text));
}
