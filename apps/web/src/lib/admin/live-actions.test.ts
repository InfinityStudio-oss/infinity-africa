import { beforeEach, describe, expect, it, vi } from "vitest";

// live-actions.ts is a "use server" module importing live-api.ts, which
// is `import "server-only"`. Neither resolves outside a real RSC build.
vi.mock("server-only", () => ({}));
vi.mock("next/cache", () => ({ revalidatePath: () => {} }));

const confirmMerchantEmail = vi.fn();
vi.mock("./live-api", () => ({ confirmMerchantEmail: (id: string) => confirmMerchantEmail(id) }));

const { confirmMerchantEmailAction } = await import("./live-actions");

/** The API's reply to POST /confirm-email. */
function state(overrides: Record<string, unknown> = {}) {
  return {
    email: "owner@business.co.tz",
    email_confirmed_at: "2026-11-25T21:09:38Z",
    last_sign_in_at: null,
    can_sign_in: true,
    already_confirmed: false,
    ...overrides,
  };
}

describe("confirming a merchant's email", () => {
  // Braces, not a concise arrow. `() => mock.mockReset()` returns the
  // mock, and Vitest treats a function returned from a hook as a
  // teardown callback - so it CALLS the mock after the test, which runs
  // whatever implementation the test installed. For the rejection case
  // below that threw into nothing and failed the test with the very
  // error it was asserting on.
  beforeEach(() => {
    confirmMerchantEmail.mockReset();
  });

  it("reports the override when it actually confirmed the address", async () => {
    confirmMerchantEmail.mockResolvedValue(state({ already_confirmed: false }));

    const result = await confirmMerchantEmailAction("m-1");

    expect(result.ok).toBe(true);
    expect(result.message).toBe("Email marked verified. They can sign in now.");
  });

  /** The bug this file exists for. A Super Admin pressed Confirm on an
   * account verified a week earlier, was told "they can sign in now",
   * and spent the next hour on verification - while the merchant was
   * locked out by a forgotten password. `can_sign_in` is true in both
   * cases, so the message had to come from `already_confirmed`. */
  it("does not claim a fix when the address was already verified", async () => {
    confirmMerchantEmail.mockResolvedValue(
      state({ already_confirmed: true, email_confirmed_at: "2026-11-25T21:09:38Z" }),
    );

    const result = await confirmMerchantEmailAction("m-1");

    expect(result.ok).toBe(true);
    expect(result.message).not.toContain("They can sign in now");
    expect(result.message).toContain("Already verified");
    expect(result.message).toContain("nothing changed");
    // The date is what tells the operator this was not their doing, and
    // it is a Tanzanian day. 21:09 UTC on the 25th is 00:09 on the 26th
    // in Dar es Salaam, so "26 Nov" is the correct answer and "25 Nov"
    // would mean the formatter had silently fallen back to the server's
    // own zone.
    expect(result.message).toContain("26 Nov 2026");
    // And where to actually look instead.
    expect(result.message).toContain("password");
  });

  it("still says something useful when the timestamp is missing", async () => {
    confirmMerchantEmail.mockResolvedValue(
      state({ already_confirmed: true, email_confirmed_at: null }),
    );

    const result = await confirmMerchantEmailAction("m-1");

    expect(result.ok).toBe(true);
    expect(result.message).toContain("Already verified —");
    expect(result.message).not.toContain("Invalid Date");
  });

  it("surfaces a refusal rather than reporting success", async () => {
    confirmMerchantEmail.mockImplementation(async () => {
      throw new Error("This account has no usable email address. Correct the address first.");
    });

    const result = await confirmMerchantEmailAction("m-1");

    expect(result.ok).toBe(false);
    expect(result.message).toBeNull();
    expect(result.error).toContain("no usable email address");
  });
});
