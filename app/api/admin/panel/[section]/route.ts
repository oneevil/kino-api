import { NextRequest, NextResponse } from "next/server";
import { audit, panelActor, panelFailure, panelJson } from "@/lib/panel/admin";
import { PanelConfigError, setValue, type Path } from "@/lib/panel/config-file";
import { auditLog, overview, providers, releasesCounts, releasesPage, settings, sync, trackers, workers } from "@/lib/panel/sections";

export const dynamic = "force-dynamic";

const READERS: Record<string, (params: URLSearchParams) => unknown> = {
  overview,
  workers,
  providers,
  sync,
  trackers,
  settings,
  audit: auditLog,
  releases: releasesCounts,
  "new-releases": releasesPage,
};

export async function GET(request: NextRequest, context: { params: Promise<{ section: string }> }) {
  const actor = await panelActor(request);
  if (actor instanceof NextResponse) return actor;
  const { section } = await context.params;
  const read = READERS[section];
  if (!read) return panelFailure("Неизвестный раздел.", 404, "NOT_FOUND");
  try {
    return panelJson({ data: await read(request.nextUrl.searchParams) });
  } catch (cause) {
    if (cause instanceof PanelConfigError) return panelFailure(cause.message, 500, "CONFIG_ERROR");
    console.error(cause);
    return panelFailure("Не удалось загрузить раздел.", 500, "INTERNAL_ERROR");
  }
}

/** PATCH /api/admin/panel/config  {path: ["workers", "daily-updater", "enabled"], value: true} */
export async function PATCH(request: NextRequest, context: { params: Promise<{ section: string }> }) {
  const actor = await panelActor(request, true);
  if (actor instanceof NextResponse) return actor;
  const { section } = await context.params;
  if (section !== "config") return panelFailure("Неизвестный раздел.", 404, "NOT_FOUND");
  const body = (await request.json().catch(() => null)) as { path?: unknown; value?: unknown } | null;
  const path = body?.path;
  if (!Array.isArray(path) || !path.length || !path.every((p) => typeof p === "string" && /^[A-Za-z0-9_-]+$/.test(p))) {
    return panelFailure("path: ожидается список ключей.");
  }
  if (!body || !("value" in body)) return panelFailure("value: не задано.");
  try {
    const change = setValue(path as Path, body.value);
    await audit(actor.actor, "config", path.join("."), change.before, change.after);
    return panelJson({ data: change });
  } catch (cause) {
    if (cause instanceof PanelConfigError) return panelFailure(cause.message);
    if (cause instanceof Error && "code" in cause && (cause as NodeJS.ErrnoException).code === "EACCES") {
      return panelFailure("Нет права записи в config/kino.yml: смонтируйте config/ на запись для app.", 500, "CONFIG_READONLY");
    }
    console.error(cause);
    return panelFailure("Не удалось сохранить.", 500, "INTERNAL_ERROR");
  }
}
