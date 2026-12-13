import { NextRequest, NextResponse } from "next/server";
import { getCurrentUser, isAdminUser } from "@/lib/auth";
import { query } from "@/lib/db";
import { isMasterApiKey } from "@/lib/http";
import { isAllowedMutationOrigin } from "@/lib/request-security";

/** Who may use the panel's API: a signed-in admin (Telegram), or a request with a master API key. */
export type PanelActor = { actor: string; session: boolean };

export function panelJson(data: unknown, status = 200) {
  return NextResponse.json(data, { status, headers: { "Cache-Control": "private, no-store" } });
}

export function panelFailure(message: string, status = 400, code = "INVALID_REQUEST") {
  return panelJson({ error: { code, message } }, status);
}

export async function panelActor(request: NextRequest, mutation = false): Promise<PanelActor | NextResponse> {
  let actor: PanelActor;
  if (isMasterApiKey(request)) {
    actor = { actor: "master-key", session: false };
  } else {
    const user = await getCurrentUser();
    if (!user) return panelFailure("Необходимо войти в аккаунт.", 401, "UNAUTHORIZED");
    if (!isAdminUser(user)) return panelFailure("Доступ запрещён.", 403, "FORBIDDEN");
    const name = user.telegram_username ? `@${user.telegram_username}` : user.username;
    actor = { actor: `user:${user.id}:${name}`, session: true };
  }
  if (mutation && actor.session && !isAllowedMutationOrigin(request)) {
    return panelFailure("Cross-site запрос отклонён.", 403, "FORBIDDEN");
  }
  return actor;
}

/** Note a change made in the panel (values of secrets come masked). */
export async function audit(actor: string, action: string, target: string, before: string, after: string) {
  await query(
    `INSERT INTO kg_panel_audit (actor, action, target, before, after) VALUES ($1, $2, $3, $4, $5)`,
    [actor, action, target, before, after],
  );
}
