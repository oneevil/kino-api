import type { Metadata } from "next";
import { PanelShell } from "@/components/panel/PanelShell";
import { WorkersSection } from "@/components/panel/Sections";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "Воркеры — Kino API", robots: { index: false, follow: false } };

export default async function Page() {
  return (
    <PanelShell active="/admin/workers" title="Воркеры"
      intro="Фоновые задачи пополнения каталога. Включение и расписание применяются без перезапуска: воркеры перечитывают kino.yml каждые 10–15 секунд. Задача, которой не хватает ключа провайдера, ждёт его.">
      <WorkersSection />
    </PanelShell>
  );
}
