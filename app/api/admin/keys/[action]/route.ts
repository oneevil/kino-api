import { NextRequest, NextResponse } from "next/server";
import {
  apiKeyKind, allAdminApiKeys, deleteApiKey, getCurrentUser, isAdminUser, issueAdminApiKey, revokeApiKey, updateApiKey,
} from "@/lib/auth";
import { clearKinogoKeyCache } from "@/lib/kinogo/auth";
import { invalidateKeyRateLimitCache } from "@/lib/rate-limit";
import { isAllowedMutationOrigin } from "@/lib/request-security";

// The admin's key management (/account → «Управление ключами»). Under /api/admin, so the address allowlist a
// deployment puts on /admin and /api/admin covers it too, not only the admin's session cookie.
//   GET  /api/admin/keys/list
//   POST /api/admin/keys/create | update | revoke | delete

export const dynamic = "force-dynamic";

function result(data: unknown, status = 200) {
  return NextResponse.json(data, { status, headers: { "Cache-Control": "private, no-store" } });
}

function failure(message: string, status = 400, code = "INVALID_REQUEST") {
  return result({ error: { code, message } }, status);
}

async function body(request: NextRequest) {
  try { return await request.json() as Record<string, unknown>; } catch { return {}; }
}

/** A key changed: forget its cached checks and limits on this replica (the others forget within KEY_CACHE_MS). */
function forgetKeys() {
  invalidateKeyRateLimitCache();
  clearKinogoKeyCache();
}

async function admin() {
  const user = await getCurrentUser();
  return user && isAdminUser(user) ? user : null;
}

/** rateLimit from a request: 1–30 per second, or 0 (no limit) where allowed; undefined when invalid */
function rateLimitOf(raw: unknown, fallback: number, zeroAllowed: boolean): number | undefined {
  const n = raw === null || raw === undefined || raw === "" ? fallback : Number(raw);
  if (!Number.isFinite(n)) return undefined;
  if (n === 0) return zeroAllowed ? 0 : undefined;
  return n >= 1 && n <= 30 ? Math.round(n) : undefined;
}

export async function GET(_request: NextRequest, context: { params: Promise<{ action: string }> }) {
  try {
    const { action } = await context.params;
    if (!(await admin())) return failure("Доступ запрещён.", 403, "FORBIDDEN");
    if (action === "list") return result({ data: { keys: await allAdminApiKeys() } });
    return failure("Маршрут не найден.", 404, "NOT_FOUND");
  } catch (cause) {
    console.error(cause);
    return failure("Не удалось выполнить запрос. Попробуйте позже.", 500, "INTERNAL_ERROR");
  }
}

export async function POST(request: NextRequest, context: { params: Promise<{ action: string }> }) {
  if (!isAllowedMutationOrigin(request)) return failure("Cross-site запрос отклонён.", 403, "FORBIDDEN");
  try {
    const { action } = await context.params;
    const user = await admin();
    if (!user) return failure("Доступ запрещён.", 403, "FORBIDDEN");
    const data = await body(request);

    if (action === "create") {
      const name = String(data.name ?? "Дополнительный").trim().slice(0, 60);
      const kind = data.kind === undefined || data.kind === null || data.kind === "" ? "user" : apiKeyKind(data.kind);
      if (!kind) return failure("Тип ключа: user или kinogo.", 400, "INVALID_REQUEST");
      // a KinoGo server's key is made without a limit unless one is given (its batches come in bursts)
      const rateLimit = rateLimitOf(data.rateLimit, kind === "kinogo" ? 0 : 8, kind === "kinogo");
      if (rateLimit === undefined) {
        return failure(
          kind === "kinogo"
            ? "Лимит запросов должен быть от 1 до 30 в секунду или 0 — без лимита."
            : "Лимит запросов должен быть от 1 до 30 в секунду.",
          400, "INVALID_RATE_LIMIT",
        );
      }
      const targetUserId = typeof data.userId === "number" && Number.isSafeInteger(data.userId) && data.userId > 0 ? data.userId : user.id;
      const created = await issueAdminApiKey({ userId: targetUserId, name, rateLimit, kind });
      forgetKeys();
      return result({ data: created }, 201);
    }

    const keyId = Number(data.keyId);
    if (!Number.isSafeInteger(keyId) || keyId <= 0) return failure("Не указан ID ключа.");

    if (action === "update") {
      if (typeof data.name !== "string") return failure("Не указано название ключа.");
      const rateLimit = rateLimitOf(data.rateLimit, 8, true);
      if (rateLimit === undefined) {
        return failure("Лимит запросов должен быть от 1 до 30 в секунду или 0 — без лимита.", 400, "INVALID_RATE_LIMIT");
      }
      const kind = data.kind === undefined || data.kind === null || data.kind === "" ? null : apiKeyKind(data.kind);
      if (data.kind !== undefined && data.kind !== null && data.kind !== "" && !kind) {
        return failure("Тип ключа: user или kinogo.", 400, "INVALID_REQUEST");
      }
      await updateApiKey(keyId, data.name, rateLimit, kind);
      forgetKeys();
      return result({ data: { updated: true } });
    }
    if (action === "revoke") {
      await revokeApiKey(keyId);
      forgetKeys();
      return result({ data: { revoked: true } });
    }
    if (action === "delete") {
      await deleteApiKey(keyId);
      forgetKeys();
      return result({ data: { deleted: true } });
    }
    return failure("Маршрут не найден.", 404, "NOT_FOUND");
  } catch (cause) {
    console.error(cause);
    return failure("Не удалось выполнить запрос. Попробуйте позже.", 500, "INTERNAL_ERROR");
  }
}
