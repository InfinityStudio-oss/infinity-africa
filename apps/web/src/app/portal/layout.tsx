import { redirect } from "next/navigation";

import { requireUser } from "@/lib/supabase/protected-route";
import { getOnboardingStatus } from "@/lib/onboarding/api";
import { redirectIfSuspended } from "@/lib/onboarding/guard";
import { PortalShell } from "@/components/portal/portal-shell";
import { storedPortalRole } from "@/lib/portal/role-preference-server";
import { PendingVerificationBanner } from "@/components/portal/pending-verification-banner";
import { AccountStatus } from "@infinity/shared";
import { uiPreviewEnabled } from "@/lib/auth/ui-preview";

export const metadata = {
  title: "Merchant Portal | InfinityPay",
  robots: { index: false, follow: false },
};

export default async function PortalLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  if (!uiPreviewEnabled()) {
    await requireUser("/dashboard/login");
    const onboarding = await getOnboardingStatus();
    redirectIfSuspended(onboarding);
    if (!onboarding || onboarding.next_path === "/onboarding") redirect("/onboarding");

    return (
      <PortalShell initialRole={await storedPortalRole()}
        banner={onboarding.account_status === AccountStatus.PENDING_VERIFICATION ? <PendingVerificationBanner /> : null}
        verified={onboarding.account_status === AccountStatus.VERIFIED}
      >
        {children}
      </PortalShell>
    );
  }

  return <PortalShell initialRole={await storedPortalRole()}>{children}</PortalShell>;
}
