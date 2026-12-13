import type { Metadata } from "next";
import { PanelShell } from "@/components/panel/PanelShell";
import { ReleasesSection } from "@/components/panel/Sections";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "Новые раздачи — Kino API", robots: { index: false, follow: false } };

export default async function Page() {
  return (
    <PanelShell active="/admin/releases" title="Новые раздачи"
      intro="Раздачи, впервые найденные обходом трекеров: сколько пришло за час и сутки по каждому трекеру и сами раздачи, новые сверху. Обновляется каждые 30 секунд.">
      <ReleasesSection />
    </PanelShell>
  );
}
