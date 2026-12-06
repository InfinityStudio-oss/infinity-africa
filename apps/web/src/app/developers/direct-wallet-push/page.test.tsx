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
