import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { AdminWebhookEndpointRow } from "@/lib/admin/types";

const push = vi.fn();

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push }),
  useSearchParams: () => new URLSearchParams("page=3"),
}));

vi.mock("@/lib/admin/live-actions", () => ({
  saveWebhookEndpointReviewAction: vi.fn(async () => ({ error: null, ok: true })),
}));

function row(overrides: Partial<AdminWebhookEndpointRow> = {}): AdminWebhookEndpointRow {
  return {
    merchant_id: "11111111-1111-1111-1111-111111111111",
    merchant_code: "27000004",
    business_name: "UHURU NET",
    account_status: "active",
    kyc_status: "verified",
    endpoint: {
      configured: true,
      endpoint_display: "https://api.uhuru.example/webhooks/[redacted]",
      scheme: "https",
      host: "api.uhuru.example",
      path: "/webhooks/[redacted]",
      had_credentials: true,
      had_query: true,
      had_fragment: false,
      redacted_segments: 1,
      unparseable: false,
      has_signing_secret: true,
      updated_at: "2026-12-01T10:00:00Z",
    },
    last_delivery: { status: "failed", response_code: 500, at: "2026-12-08T09:00:00Z" },
    review_state: "unreviewed",
    review_note: null,
    reviewed_by: null,
    reviewed_by_name: null,
    reviewed_at: null,
    ...overrides,
  };
}

const base = {
  search: "",
  reviewState: "" as const,
  configured: "" as const,
  page: 1,
  totalPages: 1,
  total: 1,
  failure: null,
};

describe("WebhookEndpointsTable", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("renders the redacted endpoint as plain text, never as a link to the merchant", async () => {
    const { WebhookEndpointsTable } = await import("./webhook-endpoints-table");
    const { container } = render(<WebhookEndpointsTable {...base} rows={[row()]} />);

    expect(screen.getByText("https://api.uhuru.example/webhooks/[redacted]")).toBeInTheDocument();
    expect(screen.getByText(/Hidden: credentials, query string, 1 path segment/)).toBeInTheDocument();
    // The only link is to our own merchant page.
    const hrefs = [...container.querySelectorAll("a")].map((a) => a.getAttribute("href"));
    expect(hrefs).toEqual(["/super-admin/merchants/11111111-1111-1111-1111-111111111111"]);
    expect(container.innerHTML).not.toContain("api.uhuru.example\"");
  });

  it("says so when no webhook is configured or the stored value is unusable", async () => {
    const { WebhookEndpointsTable } = await import("./webhook-endpoints-table");
    render(
      <WebhookEndpointsTable
        {...base}
        total={2}
        rows={[
          row({ merchant_id: "a", endpoint: { ...row().endpoint, configured: false, endpoint_display: null } }),
          row({ merchant_id: "b", endpoint: { ...row().endpoint, unparseable: true, endpoint_display: null } }),
        ]}
      />,
    );
    expect(screen.getByText("Not configured")).toBeInTheDocument();
    expect(screen.getByText(/not a valid http\(s\) URL — not shown/)).toBeInTheDocument();
  });

  it("shows an error state instead of an empty list when loading failed", async () => {
    const { WebhookEndpointsTable } = await import("./webhook-endpoints-table");
    render(<WebhookEndpointsTable {...base} rows={[]} total={0} totalPages={0} failure="HTTP 503" />);
    expect(screen.getByRole("alert")).toHaveTextContent("could not be loaded");
    expect(screen.queryByText("No businesses yet.")).not.toBeInTheDocument();
  });

  it("distinguishes an empty platform from filters that match nothing", async () => {
    const { WebhookEndpointsTable } = await import("./webhook-endpoints-table");
    const { rerender } = render(<WebhookEndpointsTable {...base} rows={[]} total={0} totalPages={0} />);
    expect(screen.getByText("No businesses yet.")).toBeInTheDocument();
    rerender(<WebhookEndpointsTable {...base} reviewState="escalated" rows={[]} total={0} totalPages={0} />);
    expect(screen.getByText("No business matches these filters.")).toBeInTheDocument();
  });

  it("applies search and filters as URL parameters and resets to page one", async () => {
    const { WebhookEndpointsTable } = await import("./webhook-endpoints-table");
    render(<WebhookEndpointsTable {...base} rows={[row()]} />);

    fireEvent.change(screen.getByLabelText("Search businesses"), { target: { value: " uhuru " } });
    fireEvent.change(screen.getByLabelText("Review state"), { target: { value: "escalated" } });
    fireEvent.change(screen.getByLabelText("Webhook configured"), { target: { value: "configured" } });
    fireEvent.click(screen.getByRole("button", { name: "Apply" }));

    expect(push).toHaveBeenCalledWith(
      "/super-admin/webhook-endpoints?q=uhuru&review_state=escalated&configured=configured",
    );
  });

  it("draws the search box on the same light panel as the filters beside it", async () => {
    // The form sits on the dark admin gradient. A transparent input there
    // left typed text at 1.2:1 against the background.
    const { WebhookEndpointsTable } = await import("./webhook-endpoints-table");
    render(<WebhookEndpointsTable {...base} rows={[row()]} />);

    const search = screen.getByLabelText("Search businesses");
    expect(search.className).toContain("bg-surface-container-low");
    expect(search.className).not.toContain("bg-transparent");
    expect(search.className).toContain("placeholder:text-on-surface-variant");
  });

  it("applies a filter as soon as it is picked, without pressing Apply", async () => {
    const { WebhookEndpointsTable } = await import("./webhook-endpoints-table");
    render(<WebhookEndpointsTable {...base} rows={[row()]} />);

    fireEvent.change(screen.getByLabelText("Review state"), { target: { value: "escalated" } });
    expect(push).toHaveBeenLastCalledWith("/super-admin/webhook-endpoints?review_state=escalated");

    fireEvent.change(screen.getByLabelText("Webhook configured"), { target: { value: "unconfigured" } });
    expect(push).toHaveBeenLastCalledWith(
      "/super-admin/webhook-endpoints?review_state=escalated&configured=unconfigured",
    );
  });

  it("draws text that sits on the dark gradient in light ink", async () => {
    // Clear, the page count and Previous/Next are not on a panel. In panel
    // ink they were dark-on-dark and effectively invisible.
    const { WebhookEndpointsTable } = await import("./webhook-endpoints-table");
    render(<WebhookEndpointsTable {...base} search="uhuru" rows={[row()]} total={45} totalPages={3} />);

    expect(screen.getByRole("button", { name: "Clear" }).className).toContain("on-gradient");
    expect(screen.getByText(/Page 1 of 3/).className).toContain("on-gradient-muted");
    for (const name of ["Previous", "Next"]) {
      const button = screen.getByRole("button", { name });
      expect(button.className).toContain("on-gradient");
      expect(button.className).not.toContain("text-on-surface-variant");
    }
  });

  it("keeps the review form's Close button in panel ink", async () => {
    const { WebhookEndpointsTable } = await import("./webhook-endpoints-table");
    render(<WebhookEndpointsTable {...base} rows={[row()]} />);
    fireEvent.click(screen.getByRole("button", { name: "Review" }));
    expect(screen.getByRole("button", { name: "Close" }).className).toContain("text-on-surface-variant");
  });

  it("opens the review form with the four states and a private note field", async () => {
    const { WebhookEndpointsTable } = await import("./webhook-endpoints-table");
    render(<WebhookEndpointsTable {...base} rows={[row({ review_note: "Checked BRELA" })]} />);

    fireEvent.click(screen.getByRole("button", { name: "Review" }));
    const select = screen.getAllByRole("combobox").find((el) => el.getAttribute("name") === "review_state");
    expect([...(select as HTMLSelectElement).options].map((o) => o.textContent)).toEqual([
      "Unreviewed",
      "Legitimate business confirmed",
      "Needs more information",
      "Escalated",
    ]);
    expect(screen.getByDisplayValue("Checked BRELA")).toBeInTheDocument();
    expect(screen.getByText(/does not suspend the business/)).toBeInTheDocument();
  });
});
