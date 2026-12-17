import { isIP } from "node:net";
import { NextRequest } from "next/server";
import { hashToken } from "./auth";
import { query } from "./db";
import { KEY_CACHE_MS, clearApiKeyCache, isMasterApiKey } from "./http";


export interface IpRateLimitResult {
  allowed: boolean;
  limit: number;
  remaining: number;
  retryAfter: number;
  banned: boolean;
  banReason: string | null;
  ip: string;
}

interface IpRateLimitRow {
  requests: number;
  blocked_until: Date | string | null;
  banned_until: Date | string | null;
  ban_reason: string | null;
  total_requests: string | number;
  blocked_requests: string | number;
}

const customKeyLimits = new Map<string, { limit: number; expiresAt: number }>();

/**
 * After a key changes: forget its limit and its checks (this replica; the others within KEY_CACHE_MS). The KinoGo
 * servers' key cache is cleared by the caller (lib/kinogo/auth.ts clearKinogoKeyCache).
 */
export function invalidateKeyRateLimitCache() {
  customKeyLimits.clear();
  clearApiKeyCache();
}

function boundedInteger(value: string | undefined, min: number, max: number) {
  const parsed = Number(value);
  if (!Number.isInteger(parsed)) throw new Error(`Expected an integer environment value, got ${value ?? "undefined"}`);
  return Math.min(max, Math.max(min, parsed));
}

export function ipRateLimitPerSecond() {
  return boundedInteger(process.env.API_RATE_LIMIT_PER_SECOND, 1, 1_000);
}

export function ipRateLimitBurst() {
  return boundedInteger(process.env.IP_RATE_LIMIT_BURST, 0, 100);
}

export function ipAutoBanAfter() {
  return boundedInteger(process.env.IP_AUTO_BAN_AFTER, 1, 100_000);
}

export function ipAutoBanWindowMinutes() {
  return boundedInteger(process.env.IP_AUTO_BAN_WINDOW_MINUTES, 1, 1_440);
}

export function ipAutoBanMinutes() {
  return boundedInteger(process.env.IP_AUTO_BAN_MINUTES, 1, 43_200);
}

function asDate(value: Date | string | null | undefined): Date | null {
  if (!value) return null;
  return value instanceof Date ? value : new Date(value);
}

function canonicalizeIpv6(value: string): string {
  try {
    return new URL(`http://[${value}]/`).hostname.slice(1, -1);
  } catch {
    return value;
  }
}

export function normalizeClientIp(raw: string): string {
  const bracketed = raw.trim().replace(/^\[/, "").replace(/\]$/, "");
  const withoutZone = bracketed.split("%")[0].toLowerCase();
  if (withoutZone.startsWith("::ffff:")) {
    const ipv4 = withoutZone.slice("::ffff:".length);
    if (isIP(ipv4) === 4) return ipv4;
  }
  return isIP(withoutZone) === 6 ? canonicalizeIpv6(withoutZone) : withoutZone;
}

export function extractClientIp(headers: { get(name: string): string | null }): string {
  const candidates = [
    headers.get("x-real-ip"),
    headers.get("x-forwarded-for")?.split(",")[0],
  ];
  for (const raw of candidates) {
    if (!raw) continue;
    const ip = normalizeClientIp(raw);
    if (isIP(ip)) {
      return ip;
    }
  }
  return "127.0.0.1";
}

async function resolveKeyLimit(token: string | null, fallbackLimit: number): Promise<number> {
  if (!token || !token.startsWith("kino_live_")) return fallbackLimit;
  const tokenHash = hashToken(token);
  const now = Date.now();
  const cached = customKeyLimits.get(tokenHash);
  if (cached && cached.expiresAt > now) return cached.limit;

  try {
    const result = await query<{ rate_limit: number | null }>(
      "SELECT rate_limit FROM user_api_keys WHERE key_hash = $1 AND revoked_at IS NULL LIMIT 1",
      [tokenHash],
    );
    const custom = result.rows[0]?.rate_limit;
    // 0: a trusted key with no limit (our KinoGo servers); NULL: the default
    const limit = custom === 0
      ? 0
      : typeof custom === "number" && custom > 0
        ? Math.min(30, Math.max(1, Math.round(custom)))
        : fallbackLimit;
    if (customKeyLimits.size > 2_000) {
      for (const [key, value] of customKeyLimits) {
        if (value.expiresAt <= now) customKeyLimits.delete(key);
      }
      if (customKeyLimits.size > 2_000) customKeyLimits.clear();
    }
    customKeyLimits.set(tokenHash, { limit, expiresAt: now + KEY_CACHE_MS });
    return limit;
  } catch {
    return fallbackLimit;
  }
}

function rawToken(request: NextRequest): string | null {
  return (request.headers.get("authorization")?.replace(/^Bearer\s+/i, "") || request.headers.get("x-api-key"))?.trim() || null;
}

/**
 * Per-key + per-IP limiter shared by all API replicas.
 *
 * The bucket is identified by the client IP. A key can only lower/raise the
 * limit for requests made with that key (for example, a partner key can have
 * 3 rps while all its users still get separate buckets per IP).
 *
 * The base limit is 8 rps with a short burst of 2 extra requests. Every
 * request above the base limit is counted; after 200 such requests within
 * 10 minutes the IP is auto-banned for 30 minutes.
 */
export async function checkIpRateLimit(
  request: NextRequest,
  options: { endpoint?: string; keyPrefix?: string } = {},
): Promise<IpRateLimitResult> {
  const fallbackLimit = ipRateLimitPerSecond();
  const defaultBurst = ipRateLimitBurst();
  const ip = extractClientIp(request.headers);
  if (isMasterApiKey(request)) {
    return {
      allowed: true,
      limit: fallbackLimit,
      remaining: fallbackLimit,
      retryAfter: 0,
      banned: false,
      banReason: null,
      ip,
    };
  }

  const token = rawToken(request);
  const baseLimit = await resolveKeyLimit(token, fallbackLimit);
  if (baseLimit === 0) {
    // a key with no limit: neither counted nor banned, as a master key
    return {
      allowed: true,
      limit: 0,
      remaining: 0,
      retryAfter: 0,
      banned: false,
      banReason: null,
      ip,
    };
  }
  // The short burst is a system allowance for the default 8 rps. An explicit
  // per-key limit (for example 3 rps) is enforced exactly as configured.
  const burst = baseLimit === fallbackLimit ? defaultBurst : 0;
  const hardLimit = Math.min(1_000, baseLimit + burst);
  const endpoint = options.endpoint?.slice(0, 200) ?? null;
  const keyPrefix = options.keyPrefix?.slice(0, 80) ?? null;
  const userAgent = request.headers.get("user-agent")?.slice(0, 500) ?? null;

  const result = await query<IpRateLimitRow>(
    `INSERT INTO ip_rate_limits
       (ip, requests, window_started_at, total_requests, first_seen_at, last_seen_at,
        last_endpoint, last_user_agent, last_key_prefix, last_limit)
     VALUES ($1, 1, NOW(), 1, NOW(), NOW(), $2, $3, $5, $6)
     ON CONFLICT (ip) DO UPDATE SET
       requests = CASE
         WHEN ip_rate_limits.banned_until IS NOT NULL AND ip_rate_limits.banned_until > NOW()
           THEN ip_rate_limits.requests
         WHEN ip_rate_limits.window_started_at < NOW() - INTERVAL '1 second' THEN 1
         ELSE ip_rate_limits.requests + 1
       END,
       window_started_at = CASE
         WHEN ip_rate_limits.banned_until IS NOT NULL AND ip_rate_limits.banned_until > NOW()
           THEN ip_rate_limits.window_started_at
         WHEN ip_rate_limits.window_started_at < NOW() - INTERVAL '1 second' THEN NOW()
         ELSE ip_rate_limits.window_started_at
       END,
       blocked_until = CASE
         WHEN ip_rate_limits.banned_until IS NOT NULL AND ip_rate_limits.banned_until > NOW()
           THEN NULL
         WHEN ip_rate_limits.window_started_at >= NOW() - INTERVAL '1 second'
              AND ip_rate_limits.requests + 1 > $4
           THEN ip_rate_limits.window_started_at + INTERVAL '1 second'
         ELSE NULL
       END,
       total_requests = ip_rate_limits.total_requests + 1,
       blocked_requests = ip_rate_limits.blocked_requests + CASE
         WHEN ip_rate_limits.banned_until IS NOT NULL AND ip_rate_limits.banned_until > NOW()
           THEN 1
         WHEN ip_rate_limits.window_started_at >= NOW() - INTERVAL '1 second'
              AND ip_rate_limits.requests + 1 > $4
           THEN 1
         WHEN ip_rate_limits.blocked_until IS NOT NULL AND ip_rate_limits.blocked_until > NOW()
           THEN 1
         ELSE 0
       END,
       last_seen_at = NOW(),
       last_endpoint = $2,
       last_user_agent = $3,
       last_key_prefix = $5,
       last_limit = $6
     RETURNING requests, blocked_until, banned_until, ban_reason, total_requests, blocked_requests`,
    [ip, endpoint, userAgent, hardLimit, keyPrefix, baseLimit],
  );

  const row = result.rows[0];
  const now = Date.now();
  let bannedUntil = asDate(row?.banned_until);
  let banned = Boolean(bannedUntil && bannedUntil.getTime() > now);
  let banReason = row?.ban_reason ?? null;

  // A small overage (9-10 rps by default) is allowed, but sustained overage
  // is counted and eventually turns into a temporary IP ban.
  if (!banned && (row?.requests ?? 0) > baseLimit) {
    const over = await recordOverLimit(
      ip,
      ipAutoBanAfter(),
      ipAutoBanWindowMinutes(),
      ipAutoBanMinutes(),
    );
    if (over) {
      bannedUntil = asDate(over.banned_until);
      banned = Boolean(bannedUntil && bannedUntil.getTime() > now);
      banReason = over.ban_reason ?? banReason;
    }
  }

  const blockedUntil = asDate(row?.blocked_until);
  const blocked = Boolean(blockedUntil && blockedUntil.getTime() > now);
  const retryUntil = banned ? bannedUntil : blocked ? blockedUntil : null;

  return {
    allowed: !banned && !blocked,
    limit: baseLimit,
    remaining: banned ? 0 : Math.max(0, baseLimit - (row?.requests ?? 1)),
    retryAfter: retryUntil ? Math.max(1, Math.ceil((retryUntil.getTime() - now) / 1000)) : 0,
    banned,
    banReason: banned ? (banReason ?? null) : null,
    ip,
  };
}

async function recordOverLimit(
  ip: string,
  after: number,
  windowMinutes: number,
  banMinutes: number,
): Promise<{ over_limit_requests: number; banned_until: Date | string | null; ban_reason: string | null } | null> {
  const result = await query<{
    over_limit_requests: number;
    banned_until: Date | string | null;
    ban_reason: string | null;
  }>(
    `WITH current AS (
       SELECT ip, over_limit_requests, over_limit_window_started_at, banned_until
       FROM ip_rate_limits
       WHERE ip = $1
       FOR UPDATE
     ), next AS (
       SELECT ip,
         CASE
           WHEN banned_until IS NOT NULL AND banned_until > NOW() THEN over_limit_requests
           WHEN over_limit_window_started_at < NOW() - make_interval(mins => $3::int) THEN 1
           ELSE over_limit_requests + 1
         END AS next_count,
         CASE
           WHEN banned_until IS NOT NULL AND banned_until > NOW() THEN over_limit_window_started_at
           WHEN over_limit_window_started_at < NOW() - make_interval(mins => $3::int) THEN NOW()
           ELSE over_limit_window_started_at
         END AS next_window
       FROM current
     )
     UPDATE ip_rate_limits r SET
       over_limit_requests = n.next_count,
       over_limit_window_started_at = n.next_window,
       banned_until = CASE WHEN n.next_count >= $2
         THEN NOW() + make_interval(mins => $4::int) ELSE r.banned_until END,
       ban_reason = CASE WHEN n.next_count >= $2
         THEN 'auto: rate limit abuse' ELSE r.ban_reason END,
       banned_at = CASE WHEN n.next_count >= $2 THEN NOW() ELSE r.banned_at END,
       banned_by = CASE WHEN n.next_count >= $2 THEN 'auto' ELSE r.banned_by END,
       blocked_until = CASE WHEN n.next_count >= $2 THEN NULL ELSE r.blocked_until END
     FROM next n
     WHERE r.ip = n.ip
     RETURNING r.over_limit_requests, r.banned_until, r.ban_reason`,
    [ip, after, windowMinutes, banMinutes],
  );
  return result.rows[0] ?? null;
}
