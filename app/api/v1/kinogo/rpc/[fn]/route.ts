import { NextRequest } from "next/server";
import { readCapped } from "@/lib/body-limit";
import { query } from "@/lib/db";
import { error, json } from "@/lib/http";
import { kinogoServer } from "@/lib/kinogo/auth";
import { kinogoRateLimited } from "@/lib/kinogo/rate";
import { videoOnly } from "@/lib/kinogo/releases";

export const dynamic = "force-dynamic";

/**
 * KinoGo servers' calls, as kino-db's Supabase answered them at /rest/v1/rpc/<name>: the same arguments (a JSON
 * object), the same answers. The work is in SQL (migrations/kg_*.sql); a server goes with its API key.
 *
 *   POST /api/v1/kinogo/rpc/rel_search      {p_tracker, p_q, p_limit}        a tracker's releases by words
 *   POST /api/v1/kinogo/rpc/rel_counts      {}                               each tracker's releases
 *   POST /api/v1/kinogo/rpc/rel_unprobed    {p_trackers, p_seeders, p_hash, p_limit}  releases nobody read the tracks of
 *   POST /api/v1/kinogo/rpc/probes_get      {p_hashes, p_refs}               tracks by info hash and by ref
 *   POST /api/v1/kinogo/rpc/probes_counts   {}                               the tracks kept
 *   POST /api/v1/kinogo/rpc/submit_probe    {p_body}                         tracks a server read (the inbox)
 *   POST /api/v1/kinogo/rpc/submit_seeds    {p_rows}                         live seeders a server saw
 *   POST /api/v1/kinogo/rpc/submit_releases {p_rows}                         releases a server's live search found
 */

type Args = Record<string, unknown>;
type Call = (args: Args, server: number) => Promise<unknown>;

const text = (v: unknown) => (typeof v === "string" ? v : "");
const int = (v: unknown, fallback: number) => (typeof v === "number" && Number.isFinite(v) ? Math.trunc(v) : fallback);
const texts = (v: unknown) => (Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : []);
const jsonArg = (v: unknown) => JSON.stringify(v ?? null);

async function scalar(sql: string, params: unknown[]): Promise<unknown> {
  const result = await query<{ v: unknown }>(sql, params);
  return result.rows[0]?.v ?? null;
}

async function rows(sql: string, params: unknown[]): Promise<unknown[]> {
  return (await query(sql, params)).rows;
}

const CALLS: Record<string, Call> = {
  rel_search: (a) => rows(`SELECT * FROM kg.rel_search($1, $2, $3)`, [text(a.p_tracker), text(a.p_q), int(a.p_limit, 300)]),
  rel_counts: () => scalar(`SELECT kg.rel_counts() AS v`, []),
  rel_unprobed: (a) =>
    rows(`SELECT * FROM kg.rel_unprobed($1::text[], $2, $3, $4)`, [texts(a.p_trackers), int(a.p_seeders, 2147483647), text(a.p_hash), int(a.p_limit, 100)]),
  probes_get: (a) => scalar(`SELECT kg.probes_get($1::text[], $2::text[]) AS v`, [texts(a.p_hashes), texts(a.p_refs)]),
  probes_counts: () => scalar(`SELECT kg.probes_counts() AS v`, []),
  submit_probe: (a, server) => scalar(`SELECT kg.submit_probe($1, $2::jsonb) AS v`, [server, jsonArg(a.p_body)]),
  submit_seeds: (a, server) => scalar(`SELECT kg.submit_seeds($1, $2::jsonb) AS v`, [server, jsonArg(a.p_rows)]),
  submit_releases: (a, server) => scalar(`SELECT kg.submit_releases($1, $2::jsonb) AS v`, [server, jsonArg(videoOnly(a.p_rows))]),
};

const MAX_BODY = 5_000_000;

export async function POST(request: NextRequest, context: { params: Promise<{ fn: string }> }) {
  const limited = await kinogoRateLimited(request, "kinogo/rpc");
  if (limited) return limited;
  const server = await kinogoServer(request);
  if (server === null) return error(401, "UNAUTHORIZED", "Нужен API-ключ сервера KinoGo.");
  const { fn } = await context.params;
  const call = CALLS[fn];
  if (!call) return error(404, "NOT_FOUND", `Нет такого вызова: ${fn}.`);
  const length = Number(request.headers.get("content-length") ?? 0);
  if (length > MAX_BODY) return error(413, "INVALID_REQUEST", "Слишком большое тело запроса.");
  // the size is checked on the stream too: a chunked body has no Content-Length
  const raw = await readCapped(request.body, MAX_BODY).catch(() => new Uint8Array(0));
  if (raw === null) return error(413, "INVALID_REQUEST", "Слишком большое тело запроса.");
  let args: Args | null = {};
  try {
    args = raw.byteLength ? (JSON.parse(new TextDecoder().decode(raw)) as Args | null) : {};
  } catch {
    args = {};
  }
  try {
    return json(await call(args && typeof args === "object" ? args : {}, server));
  } catch (cause) {
    console.error(`kinogo rpc ${fn}`, cause);
    return error(500, "INTERNAL_ERROR", "Вызов не удался.");
  }
}
