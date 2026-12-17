import type { NextRequest } from "next/server";
import { error } from "@/lib/http";
import { extractKeyPrefix } from "@/lib/metrics";
import { checkIpRateLimit } from "@/lib/rate-limit";

/**
 * The per-IP limit of the public API on /api/v1/kinogo/*: a stranger's key (or none) is counted and banned like
 * anywhere else; a KinoGo server's key with no limit (rate_limit 0) and the master key pass uncounted.
 * null: go on; otherwise the answer to give.
 */
export async function kinogoRateLimited(request: NextRequest, endpoint: string): Promise<Response | null> {
  const candidate = request.headers.get("authorization")?.replace(/^Bearer\s+/i, "") || request.headers.get("x-api-key");
  const rate = await checkIpRateLimit(request, { endpoint, keyPrefix: extractKeyPrefix(candidate) });
  if (rate.allowed) return null;
  const response = rate.banned
    ? error(403, "IP_BANNED", "This IP is temporarily blocked", { retryAfter: rate.retryAfter, reason: rate.banReason })
    : error(429, "RATE_LIMITED", "Too many requests. Wait before retrying.");
  response.headers.set("Retry-After", String(rate.retryAfter));
  response.headers.set("X-RateLimit-Limit", String(rate.limit));
  response.headers.set("X-RateLimit-Remaining", "0");
  response.headers.set("X-RateLimit-Scope", "ip");
  return response;
}
