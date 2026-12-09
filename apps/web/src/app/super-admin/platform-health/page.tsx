import { Card } from "@/components/portal/card";
import { PageHeader } from "@/components/portal/page-header";
import { PlatformHealthView } from "@/components/super-admin/platform-health-view";
import { getAdminPlatformHealth } from "@/lib/admin/live-api";

export const metadata = {
  title: "Platform Health | InfinityPay Super Admin",
};

/** Real telemetry, aggregate only. Access is enforced by the super-admin
 * layout (requireSuperAdmin) and again by the API (role + MFA). Status
 * only: InfinityPay has no provider routing controls. */
export default async function PlatformHealthPage() {
  const health = await getAdminPlatformHealth();

  return (
    <div className="space-y-6">
      <PageHeader
        title="Platform Health"
        description="API, workers, webhook delivery, reconciliation and payment networks, from InfinityPay's own telemetry. Each figure shows its evidence and when it was checked."
      />
      {health ? (
        <PlatformHealthView health={health} />
      ) : (
        <Card>
          <p className="text-sm text-on-surface-variant" role="alert">
            Platform health couldn&apos;t be loaded. That is not the same as the platform being healthy or unhealthy:
            check that apps/api is reachable and try again.
          </p>
        </Card>
      )}
    </div>
  );
}
