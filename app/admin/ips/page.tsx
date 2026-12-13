import type { Metadata } from "next";
import { IpAdminPanel } from "@/components/IpAdminPanel";
import { PanelShell } from "@/components/panel/PanelShell";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "IP-лимиты — Kino API", robots: { index: false, follow: false } };

export default async function Page() {
  return (
    <PanelShell
      active="/admin/ips"
      title="IP-лимиты и блокировки"
      intro="Лимит применяется к IP-адресу, а не к API-ключу. Здесь можно посмотреть нагрузку, найти шумные адреса и временно заблокировать их."
    >
      <IpAdminPanel />
    </PanelShell>
  );
}
