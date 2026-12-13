import type { Metadata } from "next";
import { redirect } from "next/navigation";
import { getCurrentUser, activeApiKeys, allAdminApiKeys } from "@/lib/auth";
import { SiteHeader } from "@/components/SiteHeader";
import { AccountPanel } from "@/components/AccountPanel";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "Личный кабинет — Kino API", robots: { index: false, follow: false } };
export default async function Page({ searchParams }: { searchParams: Promise<{ tab?: string }> }) {
  const user = await getCurrentUser();
  if (!user) redirect("/auth/login");
  const { tab } = await searchParams;
  const initialKeys = await activeApiKeys(user.id);
  const initialAdminKeys = user.is_admin ? await allAdminApiKeys() : [];
  const parsedRps = Number(process.env.API_RATE_LIMIT_PER_SECOND);
  const defaultRps = Number.isInteger(parsedRps) && parsedRps > 0 ? parsedRps : 8;
  return (
    <div className="account-page">
      <SiteHeader authenticated />
      <AccountPanel
        user={user}
        initialKeys={initialKeys}
        initialAdminKeys={initialAdminKeys}
        defaultRps={defaultRps}
        initialTab={tab === "admin" ? "admin" : "key"}
      />
    </div>
  );
}

