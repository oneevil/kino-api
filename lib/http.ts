import { createHash, timingSafeEqual } from "node:crypto";
import { NextRequest, NextResponse } from "next/server";
import { query } from "./db";
import { hashToken } from "./auth";
import { isPlaceholderSecret } from "./secret-validation";

export type ApiErrorCode =
  | "UNAUTHORIZED"
  | "FORBIDDEN"
  | "NOT_FOUND"
  | "INVALID_REQUEST"
  | "DATABASE_UNAVAILABLE"
  | "UPSTREAM_UNAVAILABLE"
  | "RATE_LIMITED"
  | "IP_BANNED"
  | "INTERNAL_ERROR";

export function json(data: unknown, init: ResponseInit = {}) {
  return NextResponse.json(data, {
    ...init,
    headers: {
      "Cache-Control": "private, no-store",
      "Access-Control-Allow-Origin": "*",
      "Access-Control-Expose-Headers": "X-Request-Id, X-RateLimit-Limit, X-RateLimit-Remaining, X-RateLimit-Scope, Retry-After",
      "Vary": "Accept-Language",
      ...init.headers,
    },
  });
}

export function error(status: number, code: ApiErrorCode, message: string, details?: unknown) {
  return NextResponse.json(
    { error: { code, message, ...(details === undefined ? {} : { details }) } },
    { status, headers: {
      "Cache-Control": "no-store",
      "Access-Control-Allow-Origin": "*",
      "Access-Control-Expose-Headers": "X-Request-Id, X-RateLimit-Limit, X-RateLimit-Remaining, X-RateLimit-Scope, Retry-After",
      "Vary": "Accept-Language",
    } },
  );
}

export function isMasterApiKey(request: NextRequest): boolean {
  if (process.env.DISABLE_API_AUTH === "true") return true;
  const keys = (process.env.API_KEYS ?? "")
    .split(",")
    .map((key) => key.trim())
    .filter((key) => key && !isPlaceholderSecret(key));
  const token = request.headers.get("authorization")?.replace(/^Bearer\s+/i, "");
  const apiKey = request.headers.get("x-api-key");
  const candidate = token || apiKey;
  if (!candidate) return false;
  // compared as digests of one length, in constant time: the answer's timing says nothing about a key's prefix
  const digest = createHash("sha256").update(candidate).digest();
  let found = false;
  for (const key of keys) {
    if (timingSafeEqual(digest, createHash("sha256").update(key).digest())) found = true;
  }
  return found;
}

/**
 * How long a key's check is kept in memory. A revoked key stops working on this replica at once (the caches are
 * cleared) and on the others within this time.
 */
export const KEY_CACHE_MS = 10_000;

const authCache = new Map<string, { ok: boolean; expiresAt: number }>();

/** Forget the cached key checks (after a key is changed, revoked or deleted). */
export function clearApiKeyCache() {
  authCache.clear();
}

export async function authorize(request: NextRequest) {
  if (isMasterApiKey(request)) return true;
  const candidate = request.headers.get("authorization")?.replace(/^Bearer\s+/i, "") || request.headers.get("x-api-key");
  if (!candidate) return false;
  if (!candidate.startsWith("kino_live_")) return false;
  const tokenHash = hashToken(candidate);
  const cached = authCache.get(tokenHash);
  if (cached && cached.expiresAt > Date.now()) return cached.ok;
  const result = await query<{ id: number }>(
    `WITH candidate AS MATERIALIZED (
       SELECT k.id,k.last_used_at FROM user_api_keys k JOIN users u ON k.user_id=u.id
       WHERE k.key_hash=$1 AND k.revoked_at IS NULL AND u.telegram_id IS NOT NULL
     ), touched AS (
       UPDATE user_api_keys k SET last_used_at=NOW() FROM candidate c
       WHERE k.id=c.id AND (c.last_used_at IS NULL OR c.last_used_at < NOW()-INTERVAL '5 minutes')
       RETURNING k.id
     ) SELECT id FROM candidate LIMIT 1`, [tokenHash],
  );
  const ok = Boolean(result.rows[0]);
  authCache.set(tokenHash, { ok, expiresAt: Date.now() + KEY_CACHE_MS });
  if (authCache.size > 2_000) {
    const now = Date.now();
    for (const [key, value] of authCache) {
      if (value.expiresAt <= now) authCache.delete(key);
    }
    if (authCache.size > 2_000) authCache.clear();
  }
  return ok;
}

export function integer(value: string | null, fallback: number, min: number, max: number) {
  if (value === null || value.trim() === "") return fallback;
  const parsed = Number(value);
  if (!Number.isInteger(parsed)) return fallback;
  return Math.min(max, Math.max(min, parsed));
}

export function splitList(value: string | null) {
  return value?.split(",").map((part) => part.trim()).filter(Boolean) ?? [];
}

export function finiteNumber(value: string | null, options: { min?: number; max?: number } = {}) {
  if (value === null || value.trim() === "") return null;
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return null;
  if (options.min !== undefined && parsed < options.min) return null;
  if (options.max !== undefined && parsed > options.max) return null;
  return parsed;
}
