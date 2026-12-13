import type { Metadata } from "next";
import { PanelShell } from "@/components/panel/PanelShell";
import { ProvidersSection } from "@/components/panel/Sections";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "Провайдеры — Kino API", robots: { index: false, follow: false } };

export default async function Page() {
  return (
    <PanelShell active="/admin/providers" title="Провайдеры и ключи"
      intro="Источники данных, их ключи и лимиты. Ключ, сохранённый здесь, записывается в kino.yml и заменяет значение из .env. Ключи не показываются целиком.">
      <ProvidersSection />
    </PanelShell>
  );
}
