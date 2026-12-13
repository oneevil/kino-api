import type { Metadata } from "next";
import { PanelShell } from "@/components/panel/PanelShell";
import { AuditSection } from "@/components/panel/Sections";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "Журнал изменений — Kino API", robots: { index: false, follow: false } };

export default async function Page() {
  return (
    <PanelShell active="/admin/journal" title="Журнал изменений" intro="Что меняли в панели и кто, и что происходило в обходе трекеров: входы, паузы, ошибки, пройденные разделы. Секреты замаскированы. Обновляется каждые 30 секунд.">
      <AuditSection />
    </PanelShell>
  );
}
