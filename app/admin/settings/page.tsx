import type { Metadata } from "next";
import { PanelShell } from "@/components/panel/PanelShell";
import { SettingsSection } from "@/components/panel/Sections";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "Настройки — Kino API", robots: { index: false, follow: false } };

export default async function Page() {
  return (
    <PanelShell active="/admin/settings" title="Все настройки"
      intro="Остальное из kino.yml: API, Telegram и админы, обслуживание, публичный дамп. Настройки базы данных меняются только в файле: неверное значение остановит сайт.">
      <SettingsSection />
    </PanelShell>
  );
}
