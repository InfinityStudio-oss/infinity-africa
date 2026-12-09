import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { AdminPlatformHealth } from "@/lib/admin/types";

import { PlatformHealthView } from "./platform-health-view";

const NOW = "2026-12-09T10:00:00+00:00";

function health(overrides: Partial<AdminPlatformHealth> = {}): AdminPlatformHealth {
  return {
    generated_at: NOW,
    window_minutes: 60,
    api: { status: "operational", evidence: "This API instance answered the request.", checked_at: NOW },
    database: { status: "operational", evidence: "One indexed read succeeded.", latency_ms: 42, checked_at: NOW },
    workers: [
      { name: "Webhook delivery", status: "stale", evidence: "Last sweep start recorded 7200s ago.", checked_at: NOW },
      { name: "SMS dispatch", status: "not_configured", evidence: "This sweep is not scheduled on this deployment.", checked_at: NOW },
    ],
    webhook_delivery: { status: "unknown", evidence: "No webhook events in the window.", sample_size: 0, checked_at: NOW },
    reconciliation: { status: "operational", unresolved_payments: 0, reconciliation_scheduled: false, evidence: "…", checked_at: NOW },
    providers: {
      status: "unknown",
      basis: "inferred_from_infinitypay_telemetry",
      official_status: "not_configured",
      official_status_note: "No official status feed from Selcom or the mobile networks is integrated.",
      minimum_sample: 20,
      sample_size: 0,
      latest_payment_at: null,
      operators: [],
      evidence: "No payments were started in the window.",
      checked_at: NOW,
    },
    route_controls: { available: false, note: "InfinityPay has no provider routing switch." },
    ...overrides,
  };
}

describe("PlatformHealthView", () => {
  it("shows missing and stale telemetry as Unknown, Stale and Not configured, never as healthy", () => {
    render(<PlatformHealthView health={health()} />);
    expect(screen.getAllByText("Unknown").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("Stale")).toBeInTheDocument();
    expect(screen.getByText("Not configured")).toBeInTheDocument();
    expect(screen.getByText(/No payments in the window, so nothing can be inferred/)).toBeInTheDocument();
    expect(screen.getByText(/Reconciliation sweep is NOT scheduled/)).toBeInTheDocument();
  });

  it("labels network status as inferred, shows the sample, and never says down", () => {
    const { container } = render(
      <PlatformHealthView
        health={health({
          providers: {
            ...health().providers,
            status: "reported",
            sample_size: 40,
            latest_payment_at: NOW,
            operators: [
              {
                name: "M-Pesa",
                status: "elevated_failures",
                attempts: 22,
                finished: 22,
                successful: 12,
                failed_provider_side: 10,
                failed_customer_side: 0,
                failed_other: 0,
                pending: 0,
                provider_failure_rate: 0.455,
              },
              {
                name: "Airtel Money",
                status: "insufficient_data",
                attempts: 5,
                finished: 5,
                successful: 5,
                failed_provider_side: 0,
                failed_customer_side: 0,
                failed_other: 0,
                pending: 0,
                provider_failure_rate: 0,
              },
            ],
          },
        })}
      />,
    );
    expect(screen.getByText("Elevated provider failures (inferred)")).toBeInTheDocument();
    expect(screen.getByText("Insufficient data")).toBeInTheDocument();
    expect(screen.getByText("45.5%")).toBeInTheDocument();
    expect(screen.getByText(/not an official provider statement/)).toBeInTheDocument();
    expect(container.textContent?.toLowerCase()).not.toMatch(/\bdown\b/);
  });

  it("states that routing controls do not exist", () => {
    render(<PlatformHealthView health={health()} />);
    expect(screen.getByText("InfinityPay has no provider routing switch.")).toBeInTheDocument();
  });
});
