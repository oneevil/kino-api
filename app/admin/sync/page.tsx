import type { Metadata } from "next";
import { PanelShell } from "@/components/panel/PanelShell";
import { SyncSection } from "@/components/panel/Sections";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "Синхронизация — Kino API", robots: { index: false, follow: false } };

export default async function Page() {
  return (
    <PanelShell active="/admin/sync" title="Синхронизация каталога"
      intro="Обмен изменениями каталога с другими узлами kinoapi: настройки, воркеры и применённые файлы.">
      <SyncSection />
    </PanelShell>
  );
}
