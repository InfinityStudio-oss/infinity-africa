import { redirect } from "next/navigation";

import { requireCurrentUser } from "@/lib/auth/current-user";
import { getOnboardingStatus } from "@/lib/onboarding/api";
import { redirectIfSuspended } from "@/lib/onboarding/guard";
import { AccountStatus } from "@infinity/shared";
import { PortalShell } from "@/components/portal/portal-shell";
import { storedPortalRole } from "@/lib/portal/role-preference-server";
import { UsersView } from "@/components/merchant/users-view";

export const metadata = {
  title: "Team | InfinityPay",
};

export default async function MerchantUsersPage() {
  await requireCurrentUser("/dashboard/login");

  const onboarding = await getOnboardingStatus();
  redirectIfSuspended(onboarding);
  if (!onboarding || onboarding.next_path === "/onboarding") {
    redirect("/onboarding");
  }

  return (
    <PortalShell initialRole={await storedPortalRole()} verified={onboarding.account_status === AccountStatus.VERIFIED}>
      <UsersView />
    </PortalShell>
  );
}
