import { Card } from "@/components/portal/card";
import { PageHeader } from "@/components/portal/page-header";
import { WebhookEndpointsTable } from "@/components/super-admin/webhook-endpoints-table";
import { listAdminWebhookEndpoints } from "@/lib/admin/live-api";
import type { WebhookReviewState } from "@/lib/admin/types";

export const metadata = {
  title: "Webhook Endpoint Review | InfinityPay Super Admin",
};

const REVIEW_STATES: readonly WebhookReviewState[] = [
  "unreviewed",
  "legitimate_confirmed",
  "needs_more_information",
  "escalated",
];

interface WebhookEndpointsPageProps {
  searchParams: Promise<{ q?: string; review_state?: string; configured?: string; page?: string }>;
}

/** Access is enforced twice, independently: the super-admin layout's
 * requireSuperAdmin() for the page, and require_super_admin (role + MFA)
 * on the API for the data and for every review change. Hiding the nav
 * link is not the control. */
export default async function SuperAdminWebhookEndpointsPage({ searchParams }: WebhookEndpointsPageProps) {
  const params = await searchParams;
  const search = typeof params.q === "string" ? params.q.slice(0, 100) : "";
  const reviewState = REVIEW_STATES.includes(params.review_state as WebhookReviewState)
    ? (params.review_state as WebhookReviewState)
    : "";
  const configured =
    params.configured === "configured" || params.configured === "unconfigured" ? params.configured : "";
  const page = Math.max(1, Number(params.page) || 1);

  const result = await listAdminWebhookEndpoints({
    search: search || undefined,
    reviewState: reviewState || undefined,
    configured: configured || undefined,
    page,
  });

  return (
    <div className="space-y-6">
      <PageHeader
        title="Webhook Endpoint Review"
        description="Which businesses have configured a webhook, for legitimacy reviews and abuse reports."
      />

      <Card>
        <p className="text-sm text-on-surface-variant">
          Endpoints are shown as <strong>scheme, host and a redacted path</strong> only — credentials,
          query strings, fragments and token-like path segments are never sent to this page. Nothing
          here contacts the business&apos;s server. A webhook address alone does not show that a
          business is legitimate or not; record your decision only on the evidence you checked. A
          review state changes nothing about the business, its webhook or its payments.
        </p>
      </Card>

      <WebhookEndpointsTable
        rows={result.rows}
        search={search}
        reviewState={reviewState}
        configured={configured}
        page={page}
        totalPages={result.totalPages}
        total={result.total}
        failure={result.failure}
      />
    </div>
  );
}
