import type { Metadata } from "next";
import { PanelShell } from "@/components/panel/PanelShell";
import { TrackersSection } from "@/components/panel/Sections";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "Трекеры — Kino API", robots: { index: false, follow: false } };

export default async function Page() {
  return (
    <PanelShell active="/admin/trackers" title="Трекеры"
      intro="Обход каталогов трекеров: какие обходятся, где стоит обход, последние шаги и ошибки. Обновляется каждые 30 секунд.">
      <TrackersSection />
    </PanelShell>
  );
}
