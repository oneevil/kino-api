import type { NextRequest } from "next/server";
import { hashToken } from "@/lib/auth";
import { query } from "@/lib/db";
import { KEY_CACHE_MS, isMasterApiKey } from "@/lib/http";

/**
 * A KinoGo server: its API key (a kinoapi key an admin made for it and marked «сервер KinoGo» in «Управление
 * ключами», kind='kinogo'), as the id its queues and caps count by. The master key counts as 0. null: no key, not a
 * live one, or a person's key — those may not write what every KinoGo server reads.
 */
export async function kinogoServer(request: NextRequest): Promise<number | null> {
  if (isMasterApiKey(request)) return 0;
  const candidate = request.headers.get("authorization")?.replace(/^Bearer\s+/i, "") || request.headers.get("x-api-key");
  if (!candidate?.startsWith("kino_live_")) return null;
  const hash = hashToken(candidate);
  const cached = keys.get(hash);
  if (cached && cached.until > Date.now()) return cached.id;
  const result = await query<{ id: number }>(
    `SELECT k.id FROM user_api_keys k JOIN users u ON k.user_id = u.id
      WHERE k.key_hash = $1 AND k.revoked_at IS NULL AND k.kind = 'kinogo' AND u.telegram_id IS NOT NULL LIMIT 1`,
    [hash],
  );
  const id = result.rows[0] ? Number(result.rows[0].id) : null;
  if (keys.size > 1000) keys.clear();
  keys.set(hash, { id, until: Date.now() + KEY_CACHE_MS });
  return id;
}

const keys = new Map<string, { id: number | null; until: number }>();

/** Forget the cached keys (after a key changes; other replicas forget theirs within KEY_CACHE_MS). */
export function clearKinogoKeyCache() {
  keys.clear();
}
