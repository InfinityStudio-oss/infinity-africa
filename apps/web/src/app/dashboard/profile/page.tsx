import { redirect } from "next/navigation";

import { requireCurrentUser } from "@/lib/auth/current-user";
import { getOnboardingStatus } from "@/lib/onboarding/api";
import { redirectIfSuspended } from "@/lib/onboarding/guard";
import { PageHeader } from "@/components/portal/page-header";
import { AccountStatus } from "@infinity/shared";
import { PortalShell } from "@/components/portal/portal-shell";
import { storedPortalRole } from "@/lib/portal/role-preference-server";
import { AiKnowledgeSettings } from "@/components/merchant/ai-knowledge-settings";
import { ProfileView } from "@/components/merchant/profile-view";
import { AccentPicker } from "@/components/settings/accent-picker";

export const metadata = {
  title: "Profile | InfinityPay",
};

export default async function MerchantProfilePage() {
  const user = await requireCurrentUser("/dashboard/login");

  const onboarding = await getOnboardingStatus();
  redirectIfSuspended(onboarding);
  if (!onboarding || onboarding.next_path === "/onboarding") {
    redirect("/onboarding");
  }

  return (
    <PortalShell initialRole={await storedPortalRole()} verified={onboarding.account_status === AccountStatus.VERIFIED}>
      <div className="space-y-8">
        <PageHeader title="Profile" description="Your account, business details, appearance and InfinityPay AI knowledge." />
        <ProfileView email={user.email} />
        <AccentPicker />
        <AiKnowledgeSettings />
      </div>
    </PortalShell>
  );
}
