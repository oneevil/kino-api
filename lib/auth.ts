import { createHash, randomBytes } from "node:crypto";
import { isIP } from "node:net";
import { cookies, headers } from "next/headers";
import { query, withClient } from "./db";

export const SESSION_COOKIE = "kino_session";
export const API_KEY_PREFIX = "kino_live_";
const SESSION_DAYS = 30;

export interface AccountUser {
  id: number;
  username: string;
  telegram_id: string;
  telegram_username: string | null;
  telegram_first_name: string | null;
  telegram_last_name: string | null;
  created_at: string;
  is_admin: boolean;
}

/**
 * Admin rights come only from ADMIN_TELEGRAM_IDS: the numeric Telegram id is the one thing a person cannot pick.
 * Names are not trusted: a Telegram account without @username gets its display name as `username`, so anybody
 * could call themselves like an admin, and a released @username can be taken by someone else.
 * ADMIN_USERNAMES is still read from the config but ignored (one warning in the log).
 * There is no database flag for authorization.
 */
export function isAdminUser(user: { id?: number; username?: string | null; telegram_id?: string; telegram_username?: string | null } | null | undefined): boolean {
  if (!user) return false;
  warnIgnoredAdminUsernames();
  const adminTelegramIds = (process.env.ADMIN_TELEGRAM_IDS ?? "").split(",").map(s => s.trim()).filter(Boolean);
  return Boolean(user.telegram_id && adminTelegramIds.includes(String(user.telegram_id)));
}

let warnedAdminUsernames = false;
function warnIgnoredAdminUsernames() {
  if (warnedAdminUsernames || !(process.env.ADMIN_USERNAMES ?? "").trim()) return;
  warnedAdminUsernames = true;
  console.warn("[auth] ADMIN_USERNAMES is ignored: admins are set only by ADMIN_TELEGRAM_IDS (numeric Telegram ids).");
}

export function hashToken(token: string) {
  return createHash("sha256").update(token).digest("hex");
}

export function randomToken(bytes = 32) {
  return randomBytes(bytes).toString("base64url");
}

export function generateApiKey() {
  return `${API_KEY_PREFIX}${randomToken(32)}`;
}

export async function createSession(userId: number, meta?: { userAgent?: string | null; ip?: string | null }) {
  const token = randomToken();
  await query(
    `INSERT INTO user_sessions (user_id, token_hash, expires_at, user_agent, ip_address)
     VALUES ($1, $2, NOW() + ($3 || ' days')::interval, $4, NULLIF($5, '')::inet)`,
    [userId, hashToken(token), SESSION_DAYS, meta?.userAgent ?? null, meta?.ip ?? null],
  );
  return token;
}

export async function getCurrentUser(): Promise<AccountUser | null> {
  const token = (await cookies()).get(SESSION_COOKIE)?.value;
  if (!token) return null;
  const result = await query<Omit<AccountUser, "is_admin">>(
    `SELECT u.id, u.username, u.telegram_id, u.telegram_username,
            u.telegram_first_name, u.telegram_last_name, u.created_at
     FROM user_sessions s JOIN users u ON u.id=s.user_id
     WHERE s.token_hash=$1 AND s.expires_at > NOW() AND u.telegram_id IS NOT NULL`, [hashToken(token)],
  );
  const user = result.rows[0];
  if (!user) return null;
  return { ...user, is_admin: isAdminUser(user) };
}

export async function revokeCurrentSession() {
  const token = (await cookies()).get(SESSION_COOKIE)?.value;
  if (token) await query("DELETE FROM user_sessions WHERE token_hash=$1", [hashToken(token)]);
}

/** how long a session lives: an admin's a week (a stolen cookie manages every key), anybody else's SESSION_DAYS */
export const ADMIN_SESSION_DAYS = 7;
export function sessionDaysFor(user: { telegram_id?: string }): number {
  return isAdminUser(user) ? ADMIN_SESSION_DAYS : SESSION_DAYS;
}

export function sessionCookie(token: string, days = SESSION_DAYS) {
  return {
    name: SESSION_COOKIE,
    value: token,
    httpOnly: true,
    secure: process.env.COOKIE_SECURE === "true",
    sameSite: "lax" as const,
    path: "/",
    maxAge: days * 24 * 60 * 60,
  };
}

export async function requestMeta() {
  const requestHeaders = await headers();
  const rawIp = requestHeaders.get("x-real-ip")?.trim()
    ?? requestHeaders.get("x-forwarded-for")?.split(",")[0]?.trim()
    ?? null;
  return {
    userAgent: requestHeaders.get("user-agent")?.slice(0, 500) ?? null,
    ip: rawIp && isIP(rawIp) ? rawIp : null,
  };
}

export async function consumeRateLimit(bucket: string, limit: number, windowMinutes: number) {
  const result = await query<{ attempts: number }>(
    `INSERT INTO auth_rate_limits (bucket) VALUES ($1)
     ON CONFLICT (bucket) DO UPDATE SET
       attempts = CASE WHEN auth_rate_limits.window_started_at < NOW() - ($2 || ' minutes')::interval THEN 1 ELSE auth_rate_limits.attempts + 1 END,
       window_started_at = CASE WHEN auth_rate_limits.window_started_at < NOW() - ($2 || ' minutes')::interval THEN NOW() ELSE auth_rate_limits.window_started_at END
     RETURNING attempts`, [hashToken(bucket), windowMinutes],
  );
  return (result.rows[0]?.attempts ?? limit + 1) <= limit;
}

/** A key's kind: a person's key for the public API, or a KinoGo server's (the only one /api/v1/kinogo/* takes). */
export type ApiKeyKind = "user" | "kinogo";

export function apiKeyKind(value: unknown): ApiKeyKind | null {
  return value === "user" || value === "kinogo" ? value : null;
}

export interface ApiKeyInfo {
  id: number;
  kind?: ApiKeyKind;
  name: string;
  key_prefix: string;
  rate_limit: number | null;
  created_at: string;
  last_used_at: string | null;
  revoked_at?: string | null;
  user_id?: number;
  user_display?: string;
}

export async function activeApiKeys(userId: number): Promise<ApiKeyInfo[]> {
  const result = await query<ApiKeyInfo>(
    `SELECT id, name, key_prefix, rate_limit, created_at, last_used_at FROM user_api_keys
     WHERE user_id=$1 AND revoked_at IS NULL ORDER BY created_at DESC`, [userId],
  );
  return result.rows;
}

export async function issueApiKey(userId: number, name = "Default") {
  const token = generateApiKey();
  const normalizedName = name.trim().slice(0, 60) || "Default";
  await withClient(async (client) => {
    await client.query("BEGIN");
    try {
      await client.query("SELECT id FROM users WHERE id=$1 FOR UPDATE", [userId]);
      // a person's new key replaces their own earlier one; keys an admin made (partners', KinoGo servers') stay
      await client.query(
        "UPDATE user_api_keys SET revoked_at=NOW() WHERE user_id=$1 AND revoked_at IS NULL AND kind='user' AND origin='self'",
        [userId],
      );
      await client.query(
        "INSERT INTO user_api_keys (user_id, name, key_prefix, key_hash) VALUES ($1,$2,$3,$4)",
        [userId, normalizedName, token.slice(0, 18), hashToken(token)],
      );
      await client.query("COMMIT");
    } catch (cause) {
      await client.query("ROLLBACK");
      throw cause;
    }
  });
  return token;
}

export async function issueAdminApiKey({
  userId,
  name = "Дополнительный",
  rateLimit,
  kind = "user",
}: {
  userId: number;
  name?: string;
  rateLimit?: number | null;
  kind?: ApiKeyKind;
}) {
  const token = generateApiKey();
  const normalizedName = (name || "Дополнительный").trim().slice(0, 60);
  // 0 = no limit: only for a KinoGo server's key (its batches come in bursts)
  const normalizedLimit = kind === "kinogo" && rateLimit === 0
    ? 0
    : typeof rateLimit === "number" && Number.isFinite(rateLimit) && rateLimit > 0
      ? Math.min(30, Math.max(1, Math.round(rateLimit)))
      : 8;
  const result = await query<ApiKeyInfo>(
    `INSERT INTO user_api_keys (user_id, name, key_prefix, key_hash, rate_limit, kind, origin)
     VALUES ($1, $2, $3, $4, $5, $6, 'admin')
     RETURNING id, kind, name, key_prefix, rate_limit, created_at, last_used_at`,
    [userId, normalizedName, token.slice(0, 18), hashToken(token), normalizedLimit, kind],
  );
  return {
    token,
    key: result.rows[0],
  };
}

export async function allAdminApiKeys(): Promise<ApiKeyInfo[]> {
  const result = await query<ApiKeyInfo>(
    `SELECT k.id, k.kind, k.name, k.key_prefix, k.rate_limit, k.created_at, k.last_used_at, k.revoked_at,
            k.user_id,
            COALESCE(NULLIF(TRIM(COALESCE(u.telegram_first_name, '') || ' ' || COALESCE(u.telegram_last_name, '')), ''), u.username) AS user_display
     FROM user_api_keys k
     JOIN users u ON u.id = k.user_id
     ORDER BY k.created_at DESC`,
  );
  return result.rows;
}

export async function updateApiKey(keyId: number, name: string, rateLimit: number, kind?: ApiKeyKind | null) {
  // 0: no limit
  const normalizedLimit = rateLimit === 0
    ? 0
    : Number.isFinite(rateLimit)
      ? Math.min(30, Math.max(1, Math.round(rateLimit)))
      : 8;
  await query(
    "UPDATE user_api_keys SET name = $1, rate_limit = $2, kind = COALESCE($4, kind) WHERE id = $3",
    [name.trim().slice(0, 60) || "Без названия", normalizedLimit, keyId, kind ?? null],
  );
}

export async function revokeApiKey(keyId: number) {
  await query("UPDATE user_api_keys SET revoked_at = NOW() WHERE id = $1", [keyId]);
}

export async function deleteApiKey(keyId: number) {
  await query("DELETE FROM user_api_keys WHERE id = $1", [keyId]);
}


