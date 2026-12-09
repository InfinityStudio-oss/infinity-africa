import { requireCurrentUser } from "@/lib/auth/current-user";
import { requireVerifiedMerchant } from "@/lib/onboarding/guard";
import { WithdrawalsView } from "@/components/merchant/withdrawals-view";
import { PortalShell } from "@/components/portal/portal-shell";
import { storedPortalRole } from "@/lib/portal/role-preference-server";

export const metadata = {
  title: "Withdrawals | InfinityPay",
};

export default async function WithdrawalsPage() {
  await requireCurrentUser("/dashboard/login");
  await requireVerifiedMerchant();

  return (
    <PortalShell initialRole={await storedPortalRole()}>
      <WithdrawalsView />
    </PortalShell>
  );
}
