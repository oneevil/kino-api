import { createHash, timingSafeEqual } from "node:crypto";
import { NextRequest, NextResponse } from "next/server";
import { query, withClient } from "@/lib/db";
import {
  SESSION_COOKIE, activeApiKeys, consumeRateLimit, getCurrentUser, hashToken,
  issueApiKey, randomToken, requestMeta, revokeCurrentSession, sessionCookie,
  apiKeyKind, isAdminUser, issueAdminApiKey, allAdminApiKeys, updateApiKey, revokeApiKey, deleteApiKey,
} from "@/lib/auth";
import { clearKinogoKeyCache } from "@/lib/kinogo/auth";
import { invalidateKeyRateLimitCache as forgetKeyLimits } from "@/lib/rate-limit";

/** A key changed: forget its cached checks and limits on this replica (the others forget within KEY_CACHE_MS). */
function invalidateKeyRateLimitCache() {
  forgetKeyLimits();
  clearKinogoKeyCache();
}
import { isAllowedMutationOrigin } from "@/lib/request-security";

export const dynamic = "force-dynamic";

const CHALLENGE_MINUTES = 10;
const MAX_CODE_ATTEMPTS = 5;

function result(data: unknown, status = 200) {
  return NextResponse.json(data, { status, headers: { "Cache-Control": "no-store" } });
}

function failure(message: string, status = 400, code = "INVALID_REQUEST") {
  return result({ error: { code, message } }, status);
}

async function body(request: NextRequest) {
  try { return await request.json() as Record<string, unknown>; } catch { return {}; }
}

function codeHash(challenge: string, code: string) {
  return hashToken(`${challenge}:${code}`);
}

function equalHash(left: string, right: string) {
  const a = Buffer.from(left, "hex");
  const b = Buffer.from(right, "hex");
  return a.length === b.length && timingSafeEqual(a, b);
}

async function telegramStart(request: NextRequest) {
  const meta = await requestMeta();
  const bucket = meta.ip ?? createHash("sha256").update(meta.userAgent ?? "unknown").digest("hex");
  if (!(await consumeRateLimit(`telegram-start:${bucket}`, 12, 15))) {
    return failure("Слишком много попыток входа. Попробуйте через 15 минут.", 429, "RATE_LIMITED");
  }

  const challenge = randomToken(24);
  await query(
    `INSERT INTO telegram_login_challenges (challenge_hash, expires_at)
     VALUES ($1, NOW() + ($2 || ' minutes')::interval)`,
    [hashToken(challenge), CHALLENGE_MINUTES],
  );
  const botUsername = process.env.TELEGRAM_BOT_USERNAME!.replace(/^@/, "");
  return result({
    data: {
      challenge,
      botUrl: `https://t.me/${encodeURIComponent(botUsername)}?start=${encodeURIComponent(challenge)}`,
      expiresIn: CHALLENGE_MINUTES * 60,
    },
  }, 201);
}

async function telegramStatus(request: NextRequest) {
  const challenge = request.nextUrl.searchParams.get("challenge") ?? "";
  if (!/^[A-Za-z0-9_-]{20,64}$/.test(challenge)) return failure("Заявка на вход недействительна.");
  const found = await query<{ ready: boolean }>(
    `SELECT code_hash IS NOT NULL AND bot_started_at IS NOT NULL AS ready
       FROM telegram_login_challenges
      WHERE challenge_hash=$1 AND used_at IS NULL AND expires_at > NOW()`,
    [hashToken(challenge)],
  );
  if (!found.rows[0]) return failure("Заявка на вход истекла. Начните заново.", 410, "CHALLENGE_EXPIRED");
  return result({ data: { ready: found.rows[0].ready } });
}

function telegramDisplayName(row: {
  telegram_id: string;
  telegram_username: string | null;
  telegram_first_name: string | null;
  telegram_last_name: string | null;
}) {
  const name = [row.telegram_first_name, row.telegram_last_name].filter(Boolean).join(" ").trim();
  const candidate = row.telegram_username ? `@${row.telegram_username}` : name;
  return candidate.length >= 2 && candidate.length <= 40 ? candidate : `tg_${row.telegram_id}`;
}

async function telegramVerify(request: NextRequest) {
  const data = await body(request);
  const challenge = String(data.challenge ?? "");
  const code = String(data.code ?? "").replace(/\s/g, "");
  if (!/^[A-Za-z0-9_-]{20,64}$/.test(challenge) || !/^\d{6}$/.test(code)) {
    return failure("Введите шестизначный код из Telegram.");
  }

  const meta = await requestMeta();
  const ipBucket = meta.ip ?? "unknown";
  if (!(await consumeRateLimit(`telegram-verify:${ipBucket}`, 20, 15))) {
    return failure("Слишком много попыток. Попробуйте через 15 минут.", 429, "RATE_LIMITED");
  }

  const sessionToken = randomToken();
  const verified = await withClient(async (client) => {
    await client.query("BEGIN");
    try {
      const found = await client.query<{
        id: number;
        code_hash: string | null;
        telegram_id: string | null;
        telegram_username: string | null;
        telegram_first_name: string | null;
        telegram_last_name: string | null;
        attempts: number;
      }>(
        `SELECT id,code_hash,telegram_id,telegram_username,telegram_first_name,
                telegram_last_name,attempts
           FROM telegram_login_challenges
          WHERE challenge_hash=$1 AND used_at IS NULL AND expires_at > NOW()
          FOR UPDATE`,
        [hashToken(challenge)],
      );
      const login = found.rows[0];
      if (!login || !login.code_hash || !login.telegram_id || login.attempts >= MAX_CODE_ATTEMPTS) {
        await client.query("ROLLBACK");
        return "expired" as const;
      }
      if (!equalHash(login.code_hash, codeHash(challenge, code))) {
        await client.query(
          "UPDATE telegram_login_challenges SET attempts=LEAST(attempts+1,$2) WHERE id=$1",
          [login.id, MAX_CODE_ATTEMPTS],
        );
        await client.query("COMMIT");
        return "invalid" as const;
      }

      // An account without telegram_id is never linked by a matching name: a @username can be taken by
      // someone else, so the login gets its own account (keyed by the numeric Telegram id) instead.

      let username = telegramDisplayName({
        telegram_id: login.telegram_id,
        telegram_username: login.telegram_username,
        telegram_first_name: login.telegram_first_name,
        telegram_last_name: login.telegram_last_name,
      });
      const collision = await client.query(
        "SELECT 1 FROM users WHERE lower(username)=lower($1) AND telegram_id IS DISTINCT FROM $2 LIMIT 1",
        [username, login.telegram_id],
      );
      if (collision.rows[0]) username = `${username.slice(0, 27)}_${login.telegram_id.slice(-10)}`;

      const user = await client.query<{ id: number }>(
        `INSERT INTO users
           (username,telegram_id,telegram_username,telegram_first_name,telegram_last_name)
         VALUES ($1,$2,$3,$4,$5)
         ON CONFLICT (telegram_id) WHERE telegram_id IS NOT NULL DO UPDATE SET
           username=EXCLUDED.username,
           telegram_username=EXCLUDED.telegram_username,
           telegram_first_name=EXCLUDED.telegram_first_name,
           telegram_last_name=EXCLUDED.telegram_last_name,
           updated_at=NOW()
         RETURNING id`,
        [
          username, login.telegram_id, login.telegram_username,
          login.telegram_first_name, login.telegram_last_name,
        ],
      );
      await client.query("UPDATE telegram_login_challenges SET used_at=NOW() WHERE id=$1", [login.id]);
      await client.query(
        `INSERT INTO user_sessions (user_id,token_hash,expires_at,user_agent,ip_address)
         VALUES ($1,$2,NOW() + INTERVAL '30 days',$3,NULLIF($4,'')::inet)`,
        [user.rows[0].id, hashToken(sessionToken), meta.userAgent, meta.ip],
      );
      await client.query("COMMIT");
      return "ok" as const;
    } catch (cause) {
      await client.query("ROLLBACK");
      throw cause;
    }
  });

  if (verified === "expired") return failure("Код ещё не создан, истёк или исчерпал число попыток. Начните заново.", 410, "CHALLENGE_EXPIRED");
  if (verified === "invalid") return failure("Неверный код. Проверьте сообщение от бота.", 401, "INVALID_CODE");
  const response = result({ data: { authenticated: true } });
  response.cookies.set(sessionCookie(sessionToken));
  return response;
}

async function logout() {
  await revokeCurrentSession();
  const response = result({ data: { authenticated: false } });
  response.cookies.set({ name: SESSION_COOKIE, value: "", path: "/", maxAge: 0 });
  return response;
}

export async function GET(request: NextRequest, context: { params: Promise<{ action: string }> }) {
  try {
    const { action } = await context.params;
    if (action === "telegram-status") return telegramStatus(request);
    if (action === "me") {
      const user = await getCurrentUser();
      return user ? result({ data: { user, apiKeys: await activeApiKeys(user.id) } }) : failure("Необходимо войти в аккаунт.", 401, "UNAUTHORIZED");
    }
    if (action === "admin-keys") {
      const user = await getCurrentUser();
      if (!user || !isAdminUser(user)) return failure("Доступ запрещён.", 403, "FORBIDDEN");
      return result({ data: { keys: await allAdminApiKeys() } });
    }
    return failure("Маршрут не найден.", 404, "NOT_FOUND");
  } catch (cause) {
    console.error(cause);
    return failure("Не удалось выполнить запрос. Попробуйте позже.", 500, "INTERNAL_ERROR");
  }
}

export async function POST(request: NextRequest, context: { params: Promise<{ action: string }> }) {
  const { action } = await context.params;
  if (!isAllowedMutationOrigin(request)) return failure("Cross-site запрос отклонён.", 403, "FORBIDDEN");
  try {
    if (action === "telegram-start") return telegramStart(request);
    if (action === "telegram-verify") return telegramVerify(request);
    if (action === "logout") return logout();
    if (action === "api-key") {
      const user = await getCurrentUser();
      if (!user) return failure("Необходимо войти в аккаунт.", 401, "UNAUTHORIZED");
      const data = await body(request);
      const token = await issueApiKey(user.id, String(data.name ?? "Default"));
      invalidateKeyRateLimitCache(); // the old key is revoked: forget it now
      return result({ data: { token, shownOnce: true } }, 201);
    }
    if (action === "admin-key-create") {
      const user = await getCurrentUser();
      if (!user || !isAdminUser(user)) return failure("Доступ запрещён.", 403, "FORBIDDEN");
      const data = await body(request);
      const name = String(data.name ?? "Дополнительный").trim().slice(0, 60);
      const rawRps = data.rateLimit === null || data.rateLimit === undefined || data.rateLimit === "" ? 8 : Number(data.rateLimit);
      if (!Number.isFinite(rawRps) || rawRps < 1 || rawRps > 30) {
        return failure("Лимит запросов должен быть от 1 до 30 в секунду.", 400, "INVALID_RATE_LIMIT");
      }
      const kind = data.kind === undefined || data.kind === null || data.kind === "" ? "user" : apiKeyKind(data.kind);
      if (!kind) return failure("Тип ключа: user или kinogo.", 400, "INVALID_REQUEST");
      const targetUserId = typeof data.userId === "number" && Number.isSafeInteger(data.userId) && data.userId > 0 ? data.userId : user.id;
      const created = await issueAdminApiKey({ userId: targetUserId, name, rateLimit: Math.round(rawRps), kind });
      invalidateKeyRateLimitCache();
      return result({ data: created }, 201);
    }
    if (action === "admin-key-update") {
      const user = await getCurrentUser();
      if (!user || !isAdminUser(user)) return failure("Доступ запрещён.", 403, "FORBIDDEN");
      const data = await body(request);
      const keyId = Number(data.keyId);
      if (!Number.isSafeInteger(keyId) || keyId <= 0) return failure("Не указан ID ключа.");
      if (typeof data.name !== "string") return failure("Не указано название ключа.");
      const rawRps = data.rateLimit === null || data.rateLimit === undefined || data.rateLimit === "" ? 8 : Number(data.rateLimit);
      if (!Number.isFinite(rawRps) || (rawRps !== 0 && (rawRps < 1 || rawRps > 30))) {
        return failure("Лимит запросов должен быть от 1 до 30 в секунду или 0 — без лимита.", 400, "INVALID_RATE_LIMIT");
      }
      const kind = data.kind === undefined || data.kind === null || data.kind === "" ? null : apiKeyKind(data.kind);
      if (data.kind !== undefined && data.kind !== null && data.kind !== "" && !kind) {
        return failure("Тип ключа: user или kinogo.", 400, "INVALID_REQUEST");
      }
      await updateApiKey(keyId, data.name, Math.round(rawRps), kind);
      invalidateKeyRateLimitCache();
      return result({ data: { updated: true } });
    }
    if (action === "admin-key-revoke") {
      const user = await getCurrentUser();
      if (!user || !isAdminUser(user)) return failure("Доступ запрещён.", 403, "FORBIDDEN");
      const data = await body(request);
      const keyId = Number(data.keyId);
      if (!Number.isSafeInteger(keyId) || keyId <= 0) return failure("Не указан ID ключа.");
      await revokeApiKey(keyId);
      invalidateKeyRateLimitCache();
      return result({ data: { revoked: true } });
    }
    if (action === "admin-key-delete") {
      const user = await getCurrentUser();
      if (!user || !isAdminUser(user)) return failure("Доступ запрещён.", 403, "FORBIDDEN");
      const data = await body(request);
      const keyId = Number(data.keyId);
      if (!Number.isSafeInteger(keyId) || keyId <= 0) return failure("Не указан ID ключа.");
      await deleteApiKey(keyId);
      invalidateKeyRateLimitCache();
      return result({ data: { deleted: true } });
    }
    return failure("Маршрут не найден.", 404, "NOT_FOUND");
  } catch (cause) {
    console.error(cause);
    return failure("Не удалось выполнить запрос. Попробуйте позже.", 500, "INTERNAL_ERROR");
  }
}
