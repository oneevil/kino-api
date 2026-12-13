import { redirect } from "next/navigation";
import type { ReactNode } from "react";
import { getCurrentUser, isAdminUser } from "@/lib/auth";
import { SiteHeader } from "@/components/SiteHeader";
import { AccountSidebar } from "@/components/AccountSidebar";
import "@/app/panel.css";

/** The panel's frame: only for admins (Telegram, telegram.admin_* in kino.yml); the others go to their account. */
export async function PanelShell({ active, title, intro, children }: { active: string; title: string; intro?: ReactNode; children: ReactNode }) {
  const user = await getCurrentUser();
  if (!user) redirect("/auth/login");
  if (!isAdminUser(user)) redirect("/account");
  return (
    <div className="account-page">
      <SiteHeader authenticated />
      <div className="account-layout">
        <AccountSidebar user={user} active={active} />
        <main className="panel-main">
          <div className="panel-head">
            <h1>{title}</h1>
            {intro && <p>{intro}</p>}
          </div>
          {children}
        </main>
      </div>
    </div>
  );
}
