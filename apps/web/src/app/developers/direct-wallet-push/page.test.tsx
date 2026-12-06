import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import DirectWalletPushPage from "./page";

const EN = "You do not have enough balance to complete this payment. Please top up your mobile-money wallet and try again.";
const SW = "Huna salio la kutosha kukamilisha malipo. Tafadhali ongeza salio, kisha jaribu tena.";

describe("DirectWalletPushPage insufficient balance section", () => {
  it("has a linkable section other pages point to", () => {
    const { container } = render(<DirectWalletPushPage />);

    expect(screen.getByRole("heading", { name: "Insufficient customer balance" })).toBeInTheDocument();
    expect(container.querySelector("section#insufficient-balance")).not.toBeNull();
    expect(container.querySelector('a[href="#insufficient-balance"]')).not.toBeNull();
  });

  it("documents both customer messages with the exact wording the API sends", () => {
    const { container } = render(<DirectWalletPushPage />);

    // Once in the fields table, then in each of the three JSON examples.
    const text = container.textContent ?? "";
    expect(text.split(EN).length - 1).toBeGreaterThanOrEqual(4);
    expect(text.split(SW).length - 1).toBeGreaterThanOrEqual(4);
  });

  it("says plainly that an immediate refusal sends no webhook", () => {
    const { container } = render(<DirectWalletPushPage />);

    expect(container.textContent).toContain("webhook is sent for a push refused here");
  });

  it("lists the seven captive portal rules", () => {
    const { container } = render(<DirectWalletPushPage />);
    const section = container.querySelector("section#insufficient-balance");

    expect(section?.querySelectorAll("ol > li")).toHaveLength(7);
  });
});

// Field names exactly as the API schema declares them
// (apps/api/app/schemas/collections_api.py): CollectionPushCreateResponse,
// CollectionStatusResponse and ManualUssdNextAction.
const PUSH_CREATE_FIELDS = [
  "collection_id",
  "reference",
  "recovery_reference",
  "status",
  "message",
  "failure_reason_code",
  "failure_reason_message",
  "failure_customer_message_en",
  "failure_customer_message_sw",
  "amount",
  "currency",
  "next_action",
];
const STATUS_FIELDS = [
  "collection_id",
  "reference",
  "recovery_reference",
  "status",
  "amount",
  "currency",
  "method",
  "provider_payment_status",
  "failure_reason",
  "failure_reason_code",
  "failure_reason_message",
  "failure_customer_message_en",
  "failure_customer_message_sw",
  "failed_at",
  "cancelled_at",
  "created_at",
  "updated_at",
  "next_action",
];
const NEXT_ACTION_FIELDS = [
  "type",
  "reason",
  "network",
  "shortcode",
  "payment_token",
  "expires_at",
  "instructions_sw",
  "instructions_en",
];

function mixxSection(): HTMLElement {
  const { container } = render(<DirectWalletPushPage />);
  const section = container.querySelector<HTMLElement>("section#mixx-below-1000");
  if (!section) throw new Error("section#mixx-below-1000 missing");
  return section;
}

function jsonExamples(section: HTMLElement): Array<Record<string, unknown>> {
  return Array.from(section.querySelectorAll("pre code"))
    .map((node) => node.textContent ?? "")
    .filter((text) => text.trimStart().startsWith("{"))
    .map((text) => JSON.parse(text) as Record<string, unknown>);
}

describe("DirectWalletPushPage Mixx by Yas below TZS 1,000 section", () => {
  it("is linkable, and the minimum amounts section points to it", () => {
    const { container } = render(<DirectWalletPushPage />);

    expect(
      screen.getByRole("heading", { name: "Mixx by Yas: Payments Below TZS 1,000" }),
    ).toBeInTheDocument();
    expect(container.querySelectorAll('a[href="#mixx-below-1000"]').length).toBeGreaterThanOrEqual(2);
  });

  it("shows a request that opts in, with placeholder credentials", () => {
    const section = mixxSection();
    const curl = Array.from(section.querySelectorAll("pre code")).find((node) =>
      (node.textContent ?? "").startsWith("curl"),
    )?.textContent;

    expect(curl).toContain("POST https://api.infinitypay.me/v1/collections/wallet-push");
    expect(curl).toContain("Idempotency-Key:");
    expect(curl).toContain("sk_live_YOUR_SECRET_KEY_HERE");
    expect(curl).toContain('"accepts_next_actions": ["manual_ussd"]');
  });

  it("uses only field names the API schema has", () => {
    const [created, noToken, status, webhook] = jsonExamples(mixxSection());

    for (const body of [created, noToken]) {
      expect(Object.keys(body.data as object).sort()).toEqual([...PUSH_CREATE_FIELDS].sort());
    }
    expect(Object.keys(status.data as object).sort()).toEqual([...STATUS_FIELDS].sort());
    const action = (created.data as { next_action: Record<string, unknown> }).next_action;
    expect(Object.keys(action).sort()).toEqual([...NEXT_ACTION_FIELDS].sort());
    expect(webhook.event).toBe("collection.success");
  });

  it("returns the token as a string, the shortcode as given, and no invented expiry", () => {
    const [created] = jsonExamples(mixxSection());
    const data = created.data as { status: string; next_action: Record<string, unknown> };

    expect(data.status).toBe("processing");
    expect(data.next_action.type).toBe("manual_ussd");
    expect(typeof data.next_action.payment_token).toBe("string");
    expect(data.next_action.shortcode).toBe("*150*50*1#");
    expect(data.next_action.expires_at).toBeNull();
  });

  it("lists the ten captive portal rules and never calls the route a push", () => {
    const section = mixxSection();

    expect(section.querySelectorAll("ol > li")).toHaveLength(10);
    expect(section.textContent).toContain("InfinityPay does not send a push for this route.");
    expect(section.textContent).not.toContain("Payment prompt sent");
  });

  it("says the route is open to every business, behind the request opt-in", () => {
    const text = mixxSection().textContent ?? "";

    expect(text).toContain("Available to every business");
    expect(text).not.toMatch(/enabled businesses|enabled for the business|help@infinitypay\.me/);
  });
});
