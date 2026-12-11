import { describe, expect, it } from "vitest";

import { BROWSER_NETWORK_NOISE_PATTERNS, isBrowserNetworkNoise } from "./network-noise";

/** Filtered out of Sentry, so it has to be right in both directions:
 * miss it and the page comes back for a dropped connection, over-match it
 * and a real failure is silently lost on a platform that moves money. */
describe("isBrowserNetworkNoise", () => {
  it("recognises the event that paged (INFINITYPAY-WEB-H, 2026-12-10)", () => {
    expect(isBrowserNetworkNoise("NetworkError: A network error occurred.")).toBe(true);
  });

  it("recognises it as the DOMException the browser actually throws", () => {
    expect(isBrowserNetworkNoise(new DOMException("A network error occurred.", "NetworkError"))).toBe(true);
  });

  it.each([
    // Our own fetch failures: caught and shown on screen today, and must
    // still report if anything ever lets one escape.
    "TypeError: Failed to fetch",
    "TypeError: Load failed",
    "TypeError: NetworkError when attempting to fetch resource.",
    // Real deploy or bundling faults.
    "ChunkLoadError: Loading chunk 123 failed.",
    // Same message under a different type is not the same thing.
    "TypeError: A network error occurred.",
    "Error: A network error occurred.",
    // The bare message: Sentry also tests this string against ignoreErrors,
    // and the anchored pattern must not match it on its own.
    "A network error occurred.",
    // Anything of ours that merely mentions the network.
    "Error: Couldn't reach InfinityPay. Check your connection and try again.",
    "NetworkError: A network error occurred. Retrying payout 42",
  ])("does not swallow %j", (text) => {
    expect(isBrowserNetworkNoise(text)).toBe(false);
  });

  it("ignores values that carry no text", () => {
    expect(isBrowserNetworkNoise(undefined)).toBe(false);
    expect(isBrowserNetworkNoise({})).toBe(false);
  });

  it("is anchored, so Sentry's own matching cannot widen it", () => {
    for (const pattern of BROWSER_NETWORK_NOISE_PATTERNS) {
      expect(pattern.source.startsWith("^")).toBe(true);
      expect(pattern.source.endsWith("$")).toBe(true);
    }
  });
});
