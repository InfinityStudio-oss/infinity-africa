import { describe, expect, it } from "vitest";

import { formatDateTime } from "./format";

describe("formatDateTime", () => {
  it("shows East Africa Time whatever zone renders the page", () => {
    // 10:18 UTC is 13:18 in Dar es Salaam (UTC+3, no daylight saving).
    expect(formatDateTime("2026-12-12T10:18:00Z")).toBe("12 Dec 2026, 13:18");
  });

  it("rolls over to the next day in EAT, not UTC", () => {
    expect(formatDateTime("2026-12-11T22:30:00Z")).toBe("12 Dec 2026, 01:30");
  });
});
