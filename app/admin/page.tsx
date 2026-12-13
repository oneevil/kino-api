import type { Metadata } from "next";
import { PanelShell } from "@/components/panel/PanelShell";
import { OverviewSection } from "@/components/panel/Sections";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "Панель управления — Kino API", robots: { index: false, follow: false } };

export default async function Page() {
  return (
    <PanelShell active="/admin" title="Обзор" intro="Каталог, наши данные, последние запуски задач и расход провайдеров. Обновляется каждые 30 секунд.">
      <OverviewSection />
    </PanelShell>
  );
}
