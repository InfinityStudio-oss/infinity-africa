import { requireSuperAdmin } from "@/lib/supabase/protected-route";
import { AdminShell } from "@/components/admin/admin-shell";
import { uiPreviewEnabled } from "@/lib/auth/ui-preview";

export const metadata = {
  title: "Super Admin | InfinityPay",
  robots: { index: false, follow: false },
};

export default async function AdminLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  const user = uiPreviewEnabled() ? null : await requireSuperAdmin();

  const meta = (user?.user_metadata ?? {}) as Record<string, unknown>;
  return (
    <AdminShell
      adminEmail={user?.email ?? ""}
      adminFullName={typeof meta.full_name === "string" ? meta.full_name : null}
    >
      {children}
    </AdminShell>
  );
}
