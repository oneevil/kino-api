import { NextRequest, NextResponse } from "next/server";
import { readCapped } from "@/lib/body-limit";
import { error } from "@/lib/http";
import { kinogoServer } from "@/lib/kinogo/auth";
import { kinogoRateLimited } from "@/lib/kinogo/rate";

export const dynamic = "force-dynamic";

/**
 * TMDB's API for KinoGo servers (they hold no TMDB key): GET /api/v1/kinogo/tmdb/<path>?<query> is
 * https://api.themoviedb.org/3/<path> with kinoapi's key put in. A server goes with its API key and keeps the answers
 * itself (hours); a children's profile's request carries include_adult=false already. Only the API, only GET.
 */

const MAX_BODY = 20 << 20;

export async function GET(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
  const limited = await kinogoRateLimited(request, "kinogo/tmdb");
  if (limited) return limited;
  if ((await kinogoServer(request)) === null) return error(401, "UNAUTHORIZED", "Нужен API-ключ сервера KinoGo.");
  const key = process.env.TMDB_API_KEY?.trim();
  if (!key) return error(503, "UPSTREAM_UNAVAILABLE", "Ключ TMDB не задан.");
  const { path } = await context.params;
  if (!path.length || path.some((part) => !/^[A-Za-z0-9_.,-]+$/.test(part) || part === "." || part === "..")) {
    return error(400, "INVALID_REQUEST", "Неверный путь.");
  }
  const query = new URLSearchParams(request.nextUrl.searchParams);
  query.delete("api_key");
  query.set("api_key", key);
  let upstream: Response;
  try {
    upstream = await fetch(`https://api.themoviedb.org/3/${path.join("/")}?${query}`, {
      headers: { Accept: "application/json" },
      signal: AbortSignal.timeout(15_000),
      cache: "no-store",
    });
  } catch {
    return error(502, "UPSTREAM_UNAVAILABLE", "TMDB не ответил.");
  }
  // read with the cap on the stream: a huge answer is cut off, not held whole first
  const body = await readCapped(upstream.body, MAX_BODY).catch(() => null);
  if (body === null) return error(502, "UPSTREAM_UNAVAILABLE", "Ответ TMDB слишком большой.");
  return new NextResponse(Buffer.from(body), {
    status: upstream.status,
    headers: { "Content-Type": upstream.headers.get("content-type") ?? "application/json", "Cache-Control": "no-store" },
  });
}
