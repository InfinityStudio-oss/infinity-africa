import { redirect } from "next/navigation";

import { requireCurrentUser } from "@/lib/auth/current-user";
import { getOnboardingStatus } from "@/lib/onboarding/api";
import { redirectIfSuspended } from "@/lib/onboarding/guard";
import { PageHeader } from "@/components/portal/page-header";
import { AccountStatus } from "@infinity/shared";
import { PortalShell } from "@/components/portal/portal-shell";
import { storedPortalRole } from "@/lib/portal/role-preference-server";
import { UpdatePasswordForm } from "@/components/auth/update-password-form";
import { NotificationSettingsCard } from "@/components/merchant/notification-settings-card";

export const metadata = {
  title: "Settings | InfinityPay",
};

export default async function MerchantSettingsPage() {
  const user = await requireCurrentUser("/dashboard/login");

  const onboarding = await getOnboardingStatus();
  redirectIfSuspended(onboarding);
  if (!onboarding || onboarding.next_path === "/onboarding") {
    redirect("/onboarding");
  }

  return (
    <PortalShell initialRole={await storedPortalRole()} verified={onboarding.account_status === AccountStatus.VERIFIED}>
      <div className="space-y-8">
        <PageHeader title="Settings" description="Manage your account security and notifications." />
        <NotificationSettingsCard />
        <UpdatePasswordForm email={user.email} source={user.source} />
      </div>
    </PortalShell>
  );
}
