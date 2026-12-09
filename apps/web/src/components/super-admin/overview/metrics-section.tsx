import { AdminKpiCard } from "@/components/admin/kpi-card";
import { Card } from "@/components/portal/card";
import { formatCurrency } from "@/lib/format";
import {
  getAdminActiveMerchantCount,
  getAdminOverview,
  getAdminSuccessfulCollectionsToday,
} from "@/lib/admin/live-api";

/* The Super Admin dashboard's KPI cards, as an async Server Component the
   page renders behind its own Suspense boundary.

   It lives here rather than in app/super-admin/page.tsx because a page
   file may only export the page and Next's route config (metadata and
   so on). Exporting it from the page so a test could render it made the
   production build fail its type check. */

/** A lifetime total, or a dash when the backend could not produce one.
 *
 * Never TZS 0.00 for a missing value. Zero is a real and meaningful
 * answer for a daily card on a quiet morning; for an all-time total it
 * would read as "this platform has never taken a payment", which is the
 * single most alarming and least likely thing this dashboard could say.
 * A dash with "Couldn't load" underneath is honest and unmistakable. */
function lifetime(amount: string | null): string {
  return amount === null ? "—" : formatCurrency(amount, "TZS");
}

export async function MetricsSection() {
  const [overview, activeMerchants, successfulToday] = await Promise.all([
    getAdminOverview(),
    getAdminActiveMerchantCount(),
    getAdminSuccessfulCollectionsToday(),
  ]);

  if (!overview) {
    return (
      <Card>
        <p className="text-sm text-on-surface-variant">
          Couldn&apos;t reach InfinityPay to load platform metrics. Check that apps/api is running and reachable.
        </p>
      </Card>
    );
  }

  return (
    <>
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
      <AdminKpiCard
        variant="brand"
        icon="account_balance_wallet"
        label="Collection Volume"
        value={formatCurrency(overview.collections_today, "TZS")}
        caption="Today"
      />
      <AdminKpiCard
        variant="brand"
        icon="task_alt"
        label="Successful Transactions"
        value={successfulToday === null ? "Data unavailable" : successfulToday.toLocaleString()}
        caption="Today"
      />
      <AdminKpiCard
        variant="brand"
        icon="store"
        label="Active Businesses"
        value={activeMerchants === null ? "Data unavailable" : activeMerchants.toLocaleString()}
        caption="As of now"
      />
      {/* Brand, not tone="warning". The warning treatment is a pale
          yellow card meant for a number that is actually alarming, and it
          fired here unconditionally — so the usual reading, zero
          withdrawals waiting, was dressed up as a problem and broke the
          row it sits in. A queue of nothing is the good outcome. */}
      <AdminKpiCard
        variant="brand"
        icon="hourglass_empty"
        label="Pending Withdrawals"
        value={overview.pending_withdrawals.toLocaleString()}
        caption="Awaiting approval"
      />
      </div>

      {/* The lifetime and month-to-date figures, kept below the four
          headline cards rather than removed with them.

          `lifetime()` is why this row exists as its own thing: a
          lifetime total that failed to load must render as a dash, never
          as TZS 0.00, because "this platform has never taken a payment"
          is the most alarming and least likely sentence this dashboard
          could say. A daily card showing zero is just a quiet morning;
          the two are not interchangeable, and the distinction is
          covered by dashboard-lifetime-cards.test.tsx. */}
      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-3">
        <AdminKpiCard
          variant="brand"
          icon="account_balance"
          label="Collections Total"
          value={lifetime(overview.collections_total)}
          caption={overview.collections_total === null ? "Couldn't load" : "All time"}
        />
        <AdminKpiCard
          variant="brand"
          icon="savings"
          label="Revenue Total"
          value={lifetime(overview.revenue_total)}
          caption={overview.revenue_total === null ? "Couldn't load" : "All time"}
        />
        <AdminKpiCard
          variant="brand"
          icon="payments"
          label="Collections This Month"
          value={formatCurrency(overview.collections_this_month, "TZS")}
          caption="Month to date"
        />
        <AdminKpiCard
          variant="brand"
          icon="monetization_on"
          label="Revenue This Month"
          value={formatCurrency(overview.platform_revenue, "TZS")}
          caption="Month to date"
        />
        <AdminKpiCard
          variant="brand"
          icon="monetization_on"
          label="Revenue Today"
          value={formatCurrency(overview.platform_revenue_today, "TZS")}
          caption="Since midnight"
        />
        <AdminKpiCard
          variant="brand"
          icon="send_money"
          label="Withdrawals Today"
          value={formatCurrency(overview.withdrawals_today, "TZS")}
          caption="Today"
        />
        <AdminKpiCard
          variant="brand"
          icon="assignment_ind"
          label="Pending Onboarding"
          value={overview.pending_onboarding_requests.toLocaleString()}
          caption="Awaiting review"
        />
        <AdminKpiCard
          variant="brand"
          icon="store"
          label="Total Businesses"
          value={overview.total_merchants.toLocaleString()}
          caption="All accounts"
        />
      </div>
    </>
  );
}
