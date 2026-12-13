import type { PoolClient } from "pg";
import { query, withClient } from "./db";
import { readAniSkipDump } from "./aniskip-dump";
import { introDbDumpLoaded, readIntroDbDump } from "./introdb-dump";
import { resolveImdbId } from "./imdb";
import { fetchSkipdbApiEntry, readSkipdbSegments, recordSkipdbDemand, recordSkipdbExactHit, type SkipdbIdentity } from "./skipdb";
import {
  acquireProviderToken,
  clearProviderKeyCooldown,
  getAvailableProviderKey,
  INTRODB_BACKGROUND_LIMIT,
  INTRODB_BUCKET_CAPACITY,
  INTRODB_DAILY_LIMIT,
  INTRODB_REFILL_PER_SEC,
  markProviderKeyCooldown,
  providerMediaAvailable,
  recordProviderMediaResponse,
  recordProviderResponse,
  reserveProviderRequest,
  retryAfterFromHeaders,
  secondsUntilUtcMidnight,
} from "./provider-quota";
import type { MediaType, TitleRow } from "./types";
import {
  DEFAULT_SKIP_PROVIDERS,
  attributeSkipMarkerSources,
  canonicalSkipProvider,
  completedProviderMarkers,
  emptySkipFlags,
  emptySkipMarkers,
  entryAtDuration,
  exactSegmentsByProvider,
  hasAnyMarker,
  isRecentRelease,
  legacyProviderEntries,
  mergeSkipFlags,
  mergeSkipMarkers,
  normalizeProviderStatus,
  normalizeSkipMarkers,
  parseAniSkipPayload,
  parseIntroDbAppPayload,
  parseIntroDbPayload,
  parseSkipProviders,
  providerHasCutForDuration,
  providerOrderForSegment,
  providerStatuses,
  resolveIntroDbDuration,
  resolveSkipStatus,
  selectSkipCut,
  sanitizeSkipMarkers,
  SKIP_PROVIDER_NAMES,
  SKIP_PROVIDER_URLS,
  shouldFetchSkipProvider,
  sourcesForProvider,
  type NormalizedSkipMarkers,
  type SkipCut,
  type SkipFlags,
  type SkipMarkers,
  type SkipProvider,
  type SkipProviderData,
  type SkipProviderEntry,
  type SkipProviderStatus,
  type SkipProvidersMode,
  type SkipResultStatus,
  type SkipSegment,
  type SkipVariant,
} from "./skip-markers";

export { isRecentRelease, parseSkipProviders };
export type { SkipMarkers, SkipProvider, SkipProviderStatus, SkipProvidersMode };

const enabled = process.env.LAZY_CACHE_ENABLED === "true";
const skipdbEnabled = process.env.ENABLE_SKIPDB === "true";
const aniskipDumpEnabled = process.env.ENABLE_ANISKIP_DUMP === "true";
const imdbResolverEnabled = process.env.ENABLE_IMDB_RESOLVER === "true";
const timeoutMs = boundedNumber(process.env.LAZY_CACHE_TIMEOUT_MS, 500, 60_000);
const enrichTimeoutMs = boundedNumber(process.env.LAZY_ENRICH_TIMEOUT_MS, 500, 15_000);
const omdbRateLimitCooldownMs = boundedNumber(process.env.OMDB_RATE_LIMIT_COOLDOWN_HOURS, 1, 168) * 3_600_000;
// The free OMDb key allows 1,000 requests per day.  The daily updater owns
// 800 of them; the API's lazy enrichment must stay within the remaining 200.
const omdbLazyDailyLimit = boundedNumber(process.env.OMDB_LAZY_DAILY_LIMIT, 1, 1000);
const omdbKeyCooldownSec = boundedNumber(process.env.OMDB_COOLDOWN_MINUTES, 1, 1440) * 60;
let omdbLazyBudgetExhaustedUntil = 0;
let omdbLazyBudgetWarnedAt = 0;

class TokenBucketLimiter {
  private tokens: number;
  private lastUpdate = performance.now();
  private queue = Promise.resolve();

  constructor(private readonly rate: number) {
    this.tokens = rate;
  }

  acquire() {
    const task = this.queue.then(async () => {
      while (true) {
        const now = performance.now();
        this.tokens = Math.min(this.rate, this.tokens + ((now - this.lastUpdate) / 1000) * this.rate);
        this.lastUpdate = now;
        if (this.tokens >= 1) {
          this.tokens -= 1;
          return;
        }
        await new Promise((resolve) => setTimeout(resolve, ((1 - this.tokens) / this.rate) * 1000));
      }
    });
    this.queue = task.catch(() => undefined);
    return task;
  }
}

const kinopoiskLimiter = new TokenBucketLimiter(15);
const introDbAppLimiter = new TokenBucketLimiter(5);

async function acquireDistributedQuota(provider: string, limit: number) {
  while (true) {
    const result = await query<{ requests: number; window_started_at: string }>(
      `INSERT INTO provider_rate_limits (provider,window_started_at,requests,updated_at)
       VALUES ($1,NOW(),1,NOW())
       ON CONFLICT (provider) DO UPDATE SET
         requests=CASE
           WHEN provider_rate_limits.window_started_at < NOW()-INTERVAL '1 second' THEN 1
           WHEN provider_rate_limits.requests < $2 THEN provider_rate_limits.requests+1
           ELSE provider_rate_limits.requests
         END,
         window_started_at=CASE
           WHEN provider_rate_limits.window_started_at < NOW()-INTERVAL '1 second' THEN NOW()
           ELSE provider_rate_limits.window_started_at
         END,
         updated_at=NOW()
       RETURNING requests,window_started_at`, [provider, limit],
    );
    const row = result.rows[0];
    if (!row || row.requests <= limit) return;
    const elapsed = Date.now() - new Date(row.window_started_at).getTime();
    await new Promise((resolve) => setTimeout(resolve, Math.max(25, Math.min(1_000, 1_000 - elapsed))));
  }
}

function boundedNumber(value: string | undefined, min: number, max: number) {
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) throw new Error(`Expected a numeric environment value, got ${value ?? "undefined"}`);
  return Math.min(max, Math.max(min, parsed));
}

function apiBase(value: string | undefined) {
  if (!value?.trim()) throw new Error("Required API base URL is not configured");
  const base = value.trim().replace(/\/+$/, "");
  return base.replace(/\/v3$/, "");
}

function timeoutSignal() {
  return AbortSignal.timeout(timeoutMs);
}

function enrichTimeoutSignal() {
  return AbortSignal.timeout(enrichTimeoutMs);
}

function lockId(key: string) {
  let hash = 2166136261;
  for (let index = 0; index < key.length; index += 1) {
    hash ^= key.charCodeAt(index);
    hash = Math.imul(hash, 16777619);
  }
  return hash | 0;
}

async function runLocked<T>(key: string, handler: (client: PoolClient) => Promise<T | null>) {
  return withClient(async (client) => {
    const lock = await client.query<{ locked: boolean }>("SELECT pg_try_advisory_lock($1) AS locked", [lockId(key)]);
    if (!lock.rows[0]?.locked) return null;
    try {
      return await handler(client);
    } finally {
      await client.query("SELECT pg_advisory_unlock($1)", [lockId(key)]);
    }
  });
}

interface KinopoiskDetails {
  ratingKinopoisk?: number | null;
  ratingKinopoiskVoteCount?: number | null;
  ratingImdb?: number | null;
  ratingImdbVoteCount?: number | null;
  ratingFilmCritics?: number | null;
  ratingFilmCriticsVoteCount?: number | null;
  posterUrl?: string | null;
  posterUrlPreview?: string | null;
  coverUrl?: string | null;
  logoUrl?: string | null;
  shortDescription?: string | null;
  slogan?: string | null;
  description?: string | null;
  ratingAgeLimits?: string | null;
}

const IMAGE_PLACEHOLDER_RE = /(no[-_]?poster|placeholder|not[-_]?available|\/null(?:\.|\/|$)|\/undefined(?:\.|\/|$))/i;

function validImageUrl(value: string | null | undefined): string | null {
  if (typeof value !== "string") return null;
  const text = value.trim();
  if (!text || text.length > 2048 || /\s/.test(text) || IMAGE_PLACEHOLDER_RE.test(text)) return null;
  try {
    const url = new URL(text);
    if ((url.protocol !== "http:" && url.protocol !== "https:") || !url.hostname || url.pathname === "/") return null;
    return text;
  } catch {
    return null;
  }
}

export function kinopoiskImages(details: KinopoiskDetails) {
  return {
    poster: validImageUrl(details.posterUrl),
    poster_preview: validImageUrl(details.posterUrlPreview),
    cover: validImageUrl(details.coverUrl),
    logo: validImageUrl(details.logoUrl),
  };
}

function ageRating(value: string | null | undefined) {
  return value?.startsWith("age") ? `${value.slice(3)}+` : null;
}

async function updateKinopoiskDetails(client: PoolClient, row: Pick<TitleRow, "id" | "media_type">, details: KinopoiskDetails | null) {
  const images = details
    ? Object.fromEntries(Object.entries(kinopoiskImages(details)).filter(([, value]) => value))
    : {};
  await client.query(
    `UPDATE titles SET
       rating_kp=COALESCE($1, rating_kp), votes_kp=COALESCE($2, votes_kp),
       rating_imdb=COALESCE($3, rating_imdb), votes_imdb=COALESCE($4, votes_imdb),
       cover_url=CASE WHEN $5::text IS NOT NULL THEN $5::text ELSE cover_url END,
       logo_url=CASE WHEN $6::text IS NOT NULL THEN $6::text ELSE logo_url END,
       short_description_ru=COALESCE($7, short_description_ru), tagline_ru=COALESCE($8, tagline_ru),
       age_rating=COALESCE($9, age_rating),
       kp_images=CASE WHEN $10::jsonb <> '{}'::jsonb THEN $10::jsonb ELSE kp_images END,
       rating_critics=COALESCE($11, rating_critics), votes_critics=COALESCE($12, votes_critics),
       overview_ru=COALESCE(NULLIF(overview_ru, ''), $13), kp_status='done',
       kp_details_checked_at=NOW(),
       is_fully_scanned=(tmdb_status IN ('done','ignored','failed')
         AND apbugall_status IN ('done','not_found','ignored','failed')
         AND introdb_status IN ('done','not_found','ignored','failed')
         AND shikimori_status IN ('done','ignored','failed')
         AND myanimelist_status IN ('done','ignored','failed'))
     WHERE id=$14 AND media_type=$15`,
    [
      details?.ratingKinopoisk ?? null, details?.ratingKinopoiskVoteCount ?? null,
      details?.ratingImdb ?? null, details?.ratingImdbVoteCount ?? null,
      validImageUrl(details?.coverUrl), validImageUrl(details?.logoUrl), details?.shortDescription ?? null,
      details?.slogan ?? null, ageRating(details?.ratingAgeLimits), JSON.stringify(images),
      details?.ratingFilmCritics ?? null, details?.ratingFilmCriticsVoteCount ?? null,
      details?.description ?? null, row.id, row.media_type,
    ],
  );
  return images;
}

async function updateKinopoiskStatus(client: PoolClient, row: Pick<TitleRow, "id" | "media_type">, status: "not_found" | "pending") {
  await client.query(
    `UPDATE titles SET kp_status=$1,
       is_fully_scanned=(tmdb_status IN ('done','ignored','failed')
         AND apbugall_status IN ('done','not_found','ignored','failed')
         AND introdb_status IN ('done','not_found','ignored','failed')
         AND shikimori_status IN ('done','ignored','failed')
         AND myanimelist_status IN ('done','ignored','failed'))
     WHERE id=$2 AND media_type=$3`,
    [status, row.id, row.media_type],
  );
}

async function fetchKinopoiskImages(row: Pick<TitleRow, "id" | "media_type" | "kp_id" | "kp_status">) {
  const key = process.env.KP_API_KEY?.trim();
  if (!row.kp_id || !key) return null;
  const lockKey = `kinopoisk:details:${row.kp_id}`;
  return runLocked<Record<string, unknown>>(lockKey, async (client) => {
    try {
      const current = await client.query<{ kp_images: Record<string, unknown> | null; kp_status: string | null }>(
        "SELECT kp_images,kp_status FROM titles WHERE id=$1 AND media_type=$2",
        [row.id, row.media_type],
      );
      const stored = current.rows[0];
      if (stored?.kp_images && Object.keys(stored.kp_images).length > 0) return stored.kp_images;
      if (["not_found", "ignored", "processing"].includes(stored?.kp_status ?? "")) return null;
      await kinopoiskLimiter.acquire();
      await acquireDistributedQuota("kinopoisk", 15);
      const response = await fetch(`${apiBase(process.env.KP_API_BASE)}/api/v2.2/films/${row.kp_id}`, {
        headers: { "X-API-KEY": key, "Content-Type": "application/json" },
        signal: enrichTimeoutSignal(),
      });
      if (response.status === 404) {
        await updateKinopoiskStatus(client, row, "not_found");
        return null;
      }
      if ([401, 402, 403, 429].includes(response.status)) throw new Error(`Kinopoisk key unavailable: HTTP ${response.status}`);
      if (response.status !== 200) throw new Error(`Kinopoisk HTTP ${response.status}`);
      const details = await response.json() as KinopoiskDetails;
      return await updateKinopoiskDetails(client, row, details);
    } catch (cause) {
      console.warn("[lazy-enrichment] Kinopoisk request failed", cause);
      await updateKinopoiskStatus(client, row, "pending");
      return null;
    }
  });
}

const KP_IMAGES_RECHECK_MS = 90 * 86_400_000;

export function kinopoiskDetailsAreRecent(
  value: string | Date | null | undefined,
  now = Date.now(),
): boolean {
  if (!value) return false;
  const timestamp = value instanceof Date ? value.getTime() : Date.parse(value);
  return Number.isFinite(timestamp) && now - timestamp < KP_IMAGES_RECHECK_MS;
}

export async function enrichTitleImages(row: TitleRow) {
  if (row.mapping_status !== null && row.mapping_status !== "verified") return row;
  if (!enabled || (row.kp_images && Object.keys(row.kp_images).length > 0)
    || ["not_found", "ignored", "processing"].includes(row.kp_status ?? "")) return row;
  // A card whose Kinopoisk details were fetched recently is already known to
  // have no usable images. Retrying it on every request costs a ~2 s upstream
  // call and cannot change the result until the details are re-checked.
  if (row.kp_status === "done" && kinopoiskDetailsAreRecent(row.kp_details_checked_at)) return row;
  const images = await fetchKinopoiskImages(row);
  return images ? { ...row, kp_images: images } : row;
}

export function parseIntroDbSegment(data: unknown, name: string): [number | null, number | null] {
  if (!data || typeof data !== "object") return [null, null];
  const segments = (data as Record<string, unknown>)[name];
  if (!Array.isArray(segments) || !segments[0] || typeof segments[0] !== "object") return [null, null];
  const first = segments[0] as Record<string, unknown>;
  if (!Object.prototype.hasOwnProperty.call(first, "start_ms")) return [null, null];
  const startMs = first.start_ms;
  const endMs = first.end_ms;
  const start = startMs === null ? 0 : typeof startMs === "number" && Number.isFinite(startMs) ? startMs / 1000 : null;
  const end = endMs === null || endMs === undefined ? null : typeof endMs === "number" && Number.isFinite(endMs) ? endMs / 1000 : null;
  return [start, end];
}

type IntroDbInput = {
  tmdbId: number;
  type: MediaType;
  season?: number;
  episode?: number;
  imdbId?: string | null;
  malId?: number | null;
  malEpisode?: number | null;
  durationMs?: number | null;
};

function introDbSearch(input: IntroDbInput, source: "tmdb" | "imdb") {
  const search = new URLSearchParams(source === "tmdb"
    ? { tmdb_id: String(input.tmdbId) }
    : { imdb_id: input.imdbId ?? "" });
  if (input.season !== undefined) search.set("season", String(input.season));
  if (input.episode !== undefined) search.set("episode", String(input.episode));
  if (typeof input.durationMs === "number" && Number.isFinite(input.durationMs) && input.durationMs > 0) {
    search.set("duration_ms", String(Math.round(input.durationMs)));
  }
  // `details=true` adds confidence/submission_count and group_duration_ms to
  // the same response; it does not cost an extra request.
  search.set("details", "true");
  return search;
}

export function getIntroDbKeys(): string[] {
  const raw = process.env.INTRODB_API_KEYS!.trim();
  if (!raw) return [];
  return raw
    .split(/[,;\s]+/)
    .map((k) => k.trim())
    .filter(Boolean);
}

const introDbKeyCooldowns = new Map<string, number>();
let introDbKeyIndex = 0;

export async function getAvailableIntroDbKey(): Promise<string | null> {
  const keys = getIntroDbKeys();
  if (keys.length === 0) return null;
  try {
    return await getAvailableProviderKey("introdb", keys);
  } catch {
    // Fall through to the in-process cooldowns when the quota table is unavailable.
  }
  const now = Date.now();
  for (let i = 0; i < keys.length; i++) {
    const key = keys[(introDbKeyIndex + i) % keys.length];
    const cooldown = introDbKeyCooldowns.get(key) ?? 0;
    if (now >= cooldown) {
      introDbKeyIndex = (introDbKeyIndex + i + 1) % keys.length;
      return key;
    }
  }
  return null;
}

export async function markIntroDbKeyExhausted(key: string, retryAfterSec?: number) {
  const durationSec = typeof retryAfterSec === "number" && retryAfterSec > 0 ? retryAfterSec : 3600;
  introDbKeyCooldowns.set(key, Date.now() + durationSec * 1000);
  try {
    await markProviderKeyCooldown("introdb", key, durationSec);
  } catch {
    // The in-process cooldown still protects this instance.
  }
}

export function resetIntroDbKeyCooldowns() {
  introDbKeyCooldowns.clear();
  introDbKeyIndex = 0;
  void query("DELETE FROM provider_key_state WHERE provider='introdb'").catch(() => undefined);
}

export type IntroDbResult =
  | { found: true; data: unknown }
  | { found: false; retryAfter?: number }
  | { rateLimited: true; retryAfter?: number };

interface IntroDbRequestOptions {
  background?: boolean;
}

type IntroDbAttempt =
  | { kind: "response"; response: Response }
  | { kind: "rate_limited"; retryAfter: number };

async function performIntroDbRequest(
  url: string,
  params: URLSearchParams,
  token: string,
  media: { tmdbId: number; season?: number | null; episode?: number | null },
  background: boolean,
): Promise<IntroDbAttempt> {
  if (!(await providerMediaAvailable("introdb", media))) {
    return { kind: "rate_limited", retryAfter: secondsUntilUtcMidnight() };
  }

  const reservation = await reserveProviderRequest("introdb", {
    background,
    dailyLimit: INTRODB_DAILY_LIMIT,
    backgroundLimit: INTRODB_BACKGROUND_LIMIT,
  });
  if (reservation !== "ok") {
    return { kind: "rate_limited", retryAfter: secondsUntilUtcMidnight() };
  }

  await acquireProviderToken("introdb", INTRODB_BUCKET_CAPACITY, INTRODB_REFILL_PER_SEC);
  const response = await fetch(`${url}?${params}`, {
    headers: { "api-key": token, Authorization: `Bearer ${token}`, Accept: "application/json" },
    signal: timeoutSignal(),
  });
  await recordProviderResponse("introdb", response.headers);
  await recordProviderMediaResponse("introdb", media, response.headers);
  return { kind: "response", response };
}

async function requestIntroDb(
  input: IntroDbInput,
  options: IntroDbRequestOptions = {},
): Promise<IntroDbResult> {
  const url = `${apiBase(process.env.INTRODB_API_BASE)}/v3/media`;
  const keys = getIntroDbKeys();
  if (keys.length === 0) return { found: false };
  const background = options.background === true;
  const media = { tmdbId: input.tmdbId, season: input.season ?? 0, episode: input.episode ?? 0 };

  for (let attempt = 0; attempt < keys.length; attempt++) {
    const token = await getAvailableIntroDbKey();
    if (!token) break;

    const primary = await performIntroDbRequest(url, introDbSearch(input, "tmdb"), token, media, background);
    if (primary.kind === "rate_limited") {
      return { rateLimited: true, retryAfter: primary.retryAfter };
    }

    if (primary.response.status === 200) {
      await clearProviderKeyCooldown("introdb", token).catch(() => undefined);
      return { found: true as const, data: await primary.response.json() };
    }

    if (primary.response.status === 429) {
      await markIntroDbKeyExhausted(token, retryAfterFromHeaders(primary.response.headers));
      continue;
    }

    if (primary.response.status === 404) {
      if (!input.imdbId) return { found: false as const };
      const fallback = await performIntroDbRequest(url, introDbSearch(input, "imdb"), token, media, background);
      if (fallback.kind === "rate_limited") {
        return { rateLimited: true, retryAfter: fallback.retryAfter };
      }
      if (fallback.response.status === 200) {
        await clearProviderKeyCooldown("introdb", token).catch(() => undefined);
        return { found: true as const, data: await fallback.response.json() };
      }
      if (fallback.response.status === 429) {
        await markIntroDbKeyExhausted(token, retryAfterFromHeaders(fallback.response.headers));
        continue;
      }
      return { found: false as const };
    }

    throw new Error(`IntroDB HTTP ${primary.response.status}`);
  }

  return { rateLimited: true as const, retryAfter: secondsUntilUtcMidnight() };
}

export interface IntroDbMeta {
  status: string | null;
  updatedAt: Date | null;
  releaseDate?: string | null;
  year?: number | null;
}

export function shouldSkipIntroDb(meta: IntroDbMeta | null): boolean {
  if (!meta || !meta.status) return false;
  if (meta.status === "ignored" || meta.status === "processing") return true;
  if (meta.status === "done") return false;
  if (meta.status === "not_found") {
    const ageMs = meta.updatedAt ? Date.now() - new Date(meta.updatedAt).getTime() : Infinity;
    const isRecent = isRecentRelease(meta.releaseDate, meta.year);
    // Recent releases (last 60 days): retry after 2 days (48h).
    // Older releases: retry after 30 days.
    const ttlMs = isRecent ? 2 * 86_400_000 : 30 * 86_400_000;
    return ageMs < ttlMs;
  }
  return false;
}

async function updateIntroDbStatus(client: PoolClient, input: IntroDbInput, status: "done" | "not_found" | "pending") {
  if (input.type === "movie") {
    await client.query(
      `UPDATE titles SET introdb_status=$1, introdb_updated_at=NOW(),
       is_fully_scanned=(tmdb_status IN ('done','ignored','failed')
         AND apbugall_status IN ('done','not_found','ignored','failed')
         AND kp_status IN ('done','not_found','ignored','failed')
         AND shikimori_status IN ('done','ignored','failed')
         AND myanimelist_status IN ('done','ignored','failed'))
       WHERE id=$2 AND media_type='movie'`,
      [status, input.tmdbId],
    );
    return;
  }
  if (input.season === undefined || input.episode === undefined) return;
  await client.query(
    `UPDATE episodes e SET introdb_status=$1, introdb_updated_at=NOW() FROM seasons s
     WHERE e.season_id=s.id AND s.tmdb_id=$2 AND s.media_type='tv'
       AND s.season_number=$3 AND e.episode_number=$4`,
    [status, input.tmdbId, input.season, input.episode],
  );
}

interface SkipTimestampRow extends SkipMarkers {
  source: string | null;
  updatedAt: Date | string | null;
  durationMs: number | null;
  runtime: number | null;
  variants: SkipVariant[] | null;
  noIntro: boolean | null;
  noRecap: boolean | null;
  noCredits: boolean | null;
  noPreview: boolean | null;
}

interface SkipProviderRow extends SkipMarkers {
  provider: string;
  status: string;
  updatedAt: Date | string | null;
  durationMs: number | null;
  runtime: number | null;
  variants: SkipVariant[] | null;
  noIntro: boolean | null;
  noRecap: boolean | null;
  noCredits: boolean | null;
  noPreview: boolean | null;
  exact: boolean | null;
}

interface SkipCutRow extends SkipMarkers {
  provider: string;
  durationMs: number | null;
  variants: SkipVariant[] | null;
  noIntro: boolean | null;
  noRecap: boolean | null;
  noCredits: boolean | null;
  noPreview: boolean | null;
  confidence: number | null;
  sourceUpdatedAt: Date | string | null;
  updatedAt: Date | string | null;
  exact: boolean | null;
}

interface SkipState {
  row: SkipTimestampRow | null;
  entries: Partial<Record<SkipProvider, SkipProviderEntry>>;
  meta: IntroDbMeta | null;
}

export interface SkipMarkersResult {
  markers: NormalizedSkipMarkers | null;
  providers: Partial<Record<SkipProvider, SkipProviderStatus>>;
  sources: Record<SkipSegment, SkipProvider | null> | null;
  partial: boolean;
  flags: SkipFlags;
  variants: SkipVariant[];
  updatedAt: Date | null;
  stale: boolean;
  providerData: SkipProviderData[];
  status: SkipResultStatus;
  retryAfter: number | null;
}

function minRetryAfter(
  entries: Partial<Record<SkipProvider, SkipProviderEntry>>,
  providers?: readonly SkipProvider[],
): number | null {
  const keys = providers ?? (Object.keys(entries) as SkipProvider[]);
  const values = keys
    .map((provider) => entries[provider]?.retryAfter)
    .filter((value): value is number => typeof value === "number" && Number.isFinite(value) && value > 0);
  return values.length > 0 ? Math.min(...values) : null;
}

function dateOrNull(value: Date | string | null | undefined): Date | null {
  if (!value) return null;
  const date = value instanceof Date ? value : new Date(value);
  return Number.isFinite(date.getTime()) ? date : null;
}

function maxDate(values: Array<Date | null | undefined>): Date | null {
  let result: Date | null = null;
  for (const value of values) {
    if (value && (!result || value.getTime() > result.getTime())) result = value;
  }
  return result;
}

function numberOrNull(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function positiveNumberOrNull(value: unknown): number | null {
  const parsed = numberOrNull(value);
  return parsed !== null && parsed > 0 ? parsed : null;
}

const DURATION_MATCH_TOLERANCE_MS = 2_000;

function providerDurationMatches(entry: SkipProviderEntry | null | undefined, durationMs: number | null | undefined): boolean {
  if (typeof durationMs !== "number" || !Number.isFinite(durationMs) || durationMs <= 0) return true;
  if (!entry) return false;
  if (providerHasCutForDuration(entry, durationMs)) return true;
  if (entry.durationMs === null || entry.durationMs === undefined) return false;
  return Math.abs(entry.durationMs - durationMs) <= DURATION_MATCH_TOLERANCE_MS;
}

function parseVariants(value: unknown): SkipVariant[] {
  let parsed = value;
  if (typeof parsed === "string") {
    try {
      parsed = JSON.parse(parsed);
    } catch {
      return [];
    }
  }
  if (!Array.isArray(parsed)) return [];
  const result: SkipVariant[] = [];
  for (const item of parsed) {
    if (!item || typeof item !== "object") continue;
    const row = item as Record<string, unknown>;
    const segment = row.segment;
    if (segment !== "intro" && segment !== "recap" && segment !== "credits" && segment !== "preview") continue;
    const start = numberOrNull(row.start);
    if (start === null) continue;
    const end = row.end === null || row.end === undefined ? null : numberOrNull(row.end);
    const source = canonicalSkipProvider(row.source) ?? (row.source === "user" || row.source === "merged" ? row.source : null);
    if (!source) continue;
    result.push({
      segment,
      start,
      end,
      source,
      durationMs: positiveNumberOrNull(row.durationMs),
      confidence: typeof row.confidence === "number" && Number.isFinite(row.confidence) ? row.confidence : null,
      rejected: typeof row.rejected === "string" ? row.rejected : null,
      selected: row.selected === true,
      exact: typeof row.exact === "boolean" ? row.exact : undefined,
    });
  }
  return result;
}

function flagsFromRow(row: {
  noIntro?: boolean | null;
  noRecap?: boolean | null;
  noCredits?: boolean | null;
  noPreview?: boolean | null;
}): SkipFlags {
  return {
    noIntro: row.noIntro === true,
    noRecap: row.noRecap === true,
    noCredits: row.noCredits === true,
    noPreview: row.noPreview === true,
  };
}

function providerFromSource(value: string | null | undefined): SkipProvider | null {
  return canonicalSkipProvider(value?.toLowerCase());
}

async function readSkipTimestamp(client: PoolClient, input: IntroDbInput): Promise<SkipTimestampRow | null> {
  const result = await client.query<SkipTimestampRow>(
    `SELECT st.intro_start AS "introStart", st.intro_end AS "introEnd",
      st.recap_start AS "recapStart", st.recap_end AS "recapEnd",
      st.credits_start AS "creditsStart", st.credits_end AS "creditsEnd",
      st.preview_start AS "previewStart", st.preview_end AS "previewEnd",
      st.source, st.updated_at AS "updatedAt", st.duration_ms AS "durationMs",
      COALESCE(
        (SELECT e.runtime FROM seasons s JOIN episodes e ON e.season_id=s.id
         WHERE s.tmdb_id=st.tmdb_id AND s.media_type='tv'
           AND s.season_number=st.season_number AND e.episode_number=st.episode_number),
        (SELECT i.runtime FROM titles i WHERE i.id=st.tmdb_id AND i.media_type='movie')
      ) AS runtime,
      st.variants,
      st.no_intro AS "noIntro", st.no_recap AS "noRecap",
      st.no_credits AS "noCredits", st.no_preview AS "noPreview"
     FROM skip_timestamps st WHERE st.tmdb_id=$1 AND st.media_type=$2
       AND st.season_number IS NOT DISTINCT FROM $3 AND st.episode_number IS NOT DISTINCT FROM $4`,
    [input.tmdbId, input.type, input.season ?? null, input.episode ?? null],
  );
  const row = result.rows[0];
  if (!row) return null;
  const markers = normalizeSkipMarkers(row);
  if (!markers) return null;
  return {
    ...markers,
    source: row.source,
    updatedAt: dateOrNull(row.updatedAt),
    durationMs: positiveNumberOrNull(row.durationMs)
      ?? (typeof row.runtime === "number" && row.runtime > 0 ? row.runtime * 60_000 : null),
    runtime: typeof row.runtime === "number" ? row.runtime : null,
    variants: parseVariants(row.variants),
    noIntro: row.noIntro,
    noRecap: row.noRecap,
    noCredits: row.noCredits,
    noPreview: row.noPreview,
  };
}

async function readSkipCuts(
  client: PoolClient,
  input: IntroDbInput,
): Promise<Partial<Record<SkipProvider, SkipCut[]>>> {
  const result = await client.query<SkipCutRow>(
    `SELECT provider, duration_ms AS "durationMs", variants, confidence, exact,
      source_updated_at AS "sourceUpdatedAt", updated_at AS "updatedAt",
      no_intro AS "noIntro", no_recap AS "noRecap", no_credits AS "noCredits", no_preview AS "noPreview",
      intro_start AS "introStart", intro_end AS "introEnd",
      recap_start AS "recapStart", recap_end AS "recapEnd",
      credits_start AS "creditsStart", credits_end AS "creditsEnd",
      preview_start AS "previewStart", preview_end AS "previewEnd"
     FROM skip_timestamp_cuts
     WHERE tmdb_id=$1 AND media_type=$2
       AND season_number IS NOT DISTINCT FROM $3 AND episode_number IS NOT DISTINCT FROM $4
     ORDER BY updated_at DESC`,
    [input.tmdbId, input.type, input.season ?? null, input.episode ?? null],
  );
  const cuts: Partial<Record<SkipProvider, SkipCut[]>> = {};
  for (const row of result.rows) {
    const provider = canonicalSkipProvider(row.provider);
    if (!provider) continue;
    const flags = flagsFromRow(row);
    const markers = sanitizeSkipMarkers(row, positiveNumberOrNull(row.durationMs)) ?? emptySkipMarkers();
    if (!hasAnyMarker(markers) && !flags.noIntro && !flags.noRecap && !flags.noCredits && !flags.noPreview) continue;
    const list = cuts[provider] ?? [];
    list.push({
      durationMs: positiveNumberOrNull(row.durationMs),
      markers,
      variants: parseVariants(row.variants),
      flags,
      confidence: typeof row.confidence === "number" && Number.isFinite(row.confidence) ? row.confidence : null,
      sourceUpdatedAt: dateOrNull(row.sourceUpdatedAt),
      updatedAt: dateOrNull(row.updatedAt),
      exact: row.exact === true ? true : undefined,
    });
    cuts[provider] = list;
  }
  return cuts;
}

function flagsFromStateJson(value: unknown): SkipFlags {
  const flags = emptySkipFlags();
  if (!value || typeof value !== "object") return flags;
  const raw = value as Record<string, unknown>;
  flags.noIntro = raw.no_intro === true || raw.noIntro === true;
  flags.noRecap = raw.no_recap === true || raw.noRecap === true;
  flags.noCredits = raw.no_outro === true || raw.noCredits === true;
  flags.noPreview = raw.no_preview === true || raw.noPreview === true;
  return flags;
}

async function readSkipProviderEntries(
  client: PoolClient,
  input: IntroDbInput,
): Promise<Partial<Record<SkipProvider, SkipProviderEntry>>> {
  const result = await client.query<SkipProviderRow>(
    `SELECT p.provider, p.status, p.updated_at AS "updatedAt", p.duration_ms AS "durationMs", p.exact,
      COALESCE(
        (SELECT e.runtime FROM seasons s JOIN episodes e ON e.season_id=s.id
         WHERE s.tmdb_id=p.tmdb_id AND s.media_type='tv'
           AND s.season_number=p.season_number AND e.episode_number=p.episode_number),
        (SELECT i.runtime FROM titles i WHERE i.id=p.tmdb_id AND i.media_type='movie')
      ) AS runtime,
      p.variants,
      p.no_intro AS "noIntro", p.no_recap AS "noRecap", p.no_credits AS "noCredits", p.no_preview AS "noPreview",
      p.intro_start AS "introStart", p.intro_end AS "introEnd",
      p.recap_start AS "recapStart", p.recap_end AS "recapEnd",
      p.credits_start AS "creditsStart", p.credits_end AS "creditsEnd",
      p.preview_start AS "previewStart", p.preview_end AS "previewEnd"
     FROM skip_timestamp_providers p WHERE p.tmdb_id=$1 AND p.media_type=$2
       AND p.season_number IS NOT DISTINCT FROM $3 AND p.episode_number IS NOT DISTINCT FROM $4`,
    [input.tmdbId, input.type, input.season ?? null, input.episode ?? null],
  );

  const entries: Partial<Record<SkipProvider, SkipProviderEntry>> = {};
  for (const row of result.rows) {
    const provider = canonicalSkipProvider(row.provider);
    if (!provider) continue;
    const status = normalizeProviderStatus(row.status);
    if (!status) continue;
    const markers = normalizeSkipMarkers(row);
    entries[provider] = {
      status,
      markers: markers && hasAnyMarker(markers) ? markers : null,
      updatedAt: dateOrNull(row.updatedAt),
      durationMs: positiveNumberOrNull(row.durationMs)
        ?? (typeof row.runtime === "number" && row.runtime > 0 ? row.runtime * 60_000 : null),
      variants: parseVariants(row.variants),
      flags: flagsFromRow(row),
      exact: row.exact === true ? true : undefined,
    };
  }

  const cuts = await readSkipCuts(client, input);
  for (const [provider, list] of Object.entries(cuts)) {
    const canonical = canonicalSkipProvider(provider);
    if (!canonical || !list || list.length === 0) continue;
    const existing = entries[canonical];
    const updatedAt = maxDate(list.map((cut) => cut.updatedAt));
    const sourceUpdatedAt = maxDate(list.map((cut) => cut.sourceUpdatedAt));
    const latest = list[0];
    entries[canonical] = existing
      ? { ...existing, cuts: list, sourceUpdatedAt: sourceUpdatedAt ?? existing.sourceUpdatedAt ?? null }
      : {
          status: "done",
          markers: latest.markers,
          updatedAt,
          durationMs: latest.durationMs,
          variants: latest.variants,
          flags: latest.flags,
          cuts: list,
          sourceUpdatedAt,
        };
  }
  if (skipdbEnabled && input.imdbId) {
    const mediaType = input.type === "tv" ? "series" : "movie";
    const season = input.type === "tv" ? input.season ?? 0 : 0;
    const episode = input.type === "tv" ? input.episode ?? 0 : 0;
    const stateResult = await client.query<{
      status: string;
      flags: unknown;
      fetched_at: Date | null;
      next_refresh_at: Date | null;
    }>(
      `SELECT status, flags, fetched_at, next_refresh_at
       FROM skipdb_sync_state
       WHERE imdb_id=$1 AND media_type=$2 AND season_number=$3 AND episode_number=$4
         AND duration_ms IS NOT DISTINCT FROM $5
       LIMIT 1`,
      [input.imdbId, mediaType, season, episode, input.durationMs ?? null],
    );
    const state = stateResult.rows[0];
    if (state?.fetched_at) {
      const existing = entries.skipdb;
      const stateTime = state.fetched_at.getTime();
      const existingTime = existing?.updatedAt?.getTime() ?? 0;
      // The provider row is persisted milliseconds after skipdb_sync_state's
      // fetched_at, so an exact timestamp comparison would discard the state
      // written by the same live request. A small tolerance keeps that state
      // (and its partial flag) authoritative without overriding a later success.
      const stateIsCurrent = stateTime >= existingTime - 5_000;
      const stateFlags = flagsFromStateJson(state.flags);
      const nextRefreshAt = state.next_refresh_at ?? null;
      const retryAfter = state.next_refresh_at
        ? Math.max(1, Math.ceil((state.next_refresh_at.getTime() - Date.now()) / 1000))
        : null;
      if (!existing) {
        if (state.status === "not_found" || state.status === "error" || state.status === "rate_limited") {
          entries.skipdb = {
            status: state.status === "not_found" ? "not_found" : state.status === "error" ? "error" : "rate_limited",
            markers: null,
            updatedAt: state.fetched_at,
            variants: [],
            flags: stateFlags,
            durationMs: input.durationMs ?? null,
            retryAfter,
            nextRefreshAt,
            fromApi: true,
          };
        }
      } else if (stateIsCurrent) {
        existing.fromApi = true;
        existing.nextRefreshAt = nextRefreshAt;
        if (state.status === "not_found") {
          existing.status = "not_found";
          existing.markers = null;
          existing.cuts = [];
          existing.variants = [];
          existing.flags = stateFlags;
          existing.updatedAt = state.fetched_at;
          existing.retryAfter = retryAfter;
        } else if (state.status === "error" || state.status === "rate_limited") {
          existing.updatedAt = state.fetched_at;
          existing.retryAfter = retryAfter;
          existing.partial = true;
          if (!existing.markers) {
            existing.status = state.status === "error" ? "error" : "rate_limited";
          }
        }
      }
    }
  }
  return entries;
}

async function readSkipState(client: PoolClient, input: IntroDbInput): Promise<SkipState> {
  const row = await readSkipTimestamp(client, input);
  const entries = await readSkipProviderEntries(client, input);
  const meta = await readIntroDbStatus(client, input);
  return { row, entries, meta };
}

function legacyEntries(state: SkipState): Partial<Record<SkipProvider, SkipProviderEntry>> {
  const entries = { ...state.entries };
  const provider = providerFromSource(state.row?.source);
  const rowMarkers = state.row ? sanitizeSkipMarkers(state.row, state.row.durationMs) : null;
  if (state.row && provider && rowMarkers && hasAnyMarker(rowMarkers)) {
    // skip_timestamps is the canonical merged cache and can be refreshed by the
    // crawler without touching the provider table. Prefer the provider cuts
    // table when it already has data, otherwise fall back to the flat row.
    const existing = entries[provider];
    if (!existing?.cuts?.length) {
      entries[provider] = {
        ...existing,
        status: "done",
        markers: rowMarkers,
        updatedAt: dateOrNull(state.row.updatedAt),
        durationMs: state.row.durationMs,
        variants: state.row.variants ?? [],
        flags: flagsFromRow(state.row),
      };
    }
  }
  for (const [providerKey, entry] of Object.entries(legacyProviderEntries(state.row, state.row?.source))) {
    const canonical = canonicalSkipProvider(providerKey);
    if (!canonical) continue;
    if (!entries[canonical] && entry) {
      entries[canonical] = {
        ...entry,
        updatedAt: dateOrNull(state.row?.updatedAt),
        durationMs: state.row?.durationMs ?? null,
        variants: state.row?.variants ?? [],
        flags: flagsFromRow(state.row ?? {}),
      };
    }
  }
  return entries;
}

function resultFromStoredRow(
  row: SkipTimestampRow,
  entries?: Partial<Record<SkipProvider, SkipProviderEntry>>,
  stale = false,
): SkipMarkersResult {
  const markers = sanitizeSkipMarkers(row, row.durationMs);
  const flags = flagsFromRow(row);
  const variants = row.variants ?? [];
  const updatedAt = dateOrNull(row.updatedAt);
  if (!markers || !hasAnyMarker(markers)) {
    return {
      markers: null,
      providers: entries ? providerStatuses(entries) : {},
      sources: null,
      partial: false,
      flags,
      variants,
      updatedAt,
      stale,
      providerData: providerDataFromEntries(entries ?? {}, DEFAULT_SKIP_PROVIDERS, row.durationMs),
      status: resolveSkipStatus(entries ? providerStatuses(entries) : {}, false),
      retryAfter: minRetryAfter(entries ?? {}),
    };
  }
  const provider = providerFromSource(row.source);
  if (entries && (row.source === "merged" || row.source === "user")) {
    return {
      markers,
      providers: providerStatuses(entries),
      sources: attributeSkipMarkerSources(markers, completedProviderMarkers(entries), mergePriority(entries, DEFAULT_SKIP_PROVIDERS)),
      partial: false,
      flags,
      variants,
      updatedAt,
      stale,
      providerData: providerDataFromEntries(entries ?? {}, DEFAULT_SKIP_PROVIDERS, row.durationMs),
      status: resolveSkipStatus(providerStatuses(entries), true),
      retryAfter: minRetryAfter(entries ?? {}),
    };
  }
  return {
    markers,
    providers: provider ? { [provider]: "done" } : entries ? providerStatuses(entries) : {},
    sources: provider ? sourcesForProvider(markers, provider) : null,
    partial: false,
    flags,
    variants,
    updatedAt,
    stale,
    providerData: providerDataFromEntries(entries ?? {}, DEFAULT_SKIP_PROVIDERS, row.durationMs),
    status: "found",
    retryAfter: minRetryAfter(entries ?? {}),
  };
}

function providerFetchIsImpossible(provider: SkipProvider, input: IntroDbInput): boolean {
  if (provider === "theintrodb") return !enabled || getIntroDbKeys().length === 0;
  if (provider === "introdb_app") return !enabled || !input.imdbId;
  if (provider === "skipdb") return !enabled || !skipdbEnabled || !input.imdbId;
  return explicitProvidersUnavailable(input);
}

function providerNeedsRefresh(
  provider: SkipProvider,
  entries: Partial<Record<SkipProvider, SkipProviderEntry>>,
  input: IntroDbInput,
  meta: IntroDbMeta | null,
): boolean {
  if (providerFetchIsImpossible(provider, input)) return false;
  const entry = entries[provider];
  if (provider === "skipdb") {
    // API-backed entries carry their own next_refresh_at. A dump-only cut
    // still needs an exact-duration pass before it can win over TIDB.
    if (entry?.fromApi) {
      return shouldFetchSkipProvider(entry, meta) || !providerDurationMatches(entry, input.durationMs);
    }
    return entry?.exact !== true
      || !providerDurationMatches(entry, input.durationMs)
      || shouldFetchSkipProvider(entry, meta);
  }
  return !providerDurationMatches(entry, input.durationMs)
    || shouldFetchSkipProvider(entry, meta);
}

/**
 * An explicit IMDb-backed provider cannot be refreshed while the title has no
 * IMDb id locally, so `providerFetchIsImpossible` would otherwise hide it. Probe
 * the same freshness rules with a placeholder id and report whether resolving
 * the real one is required before the fetch path.
 */
function explicitProvidersNeedImdbId(
  requested: readonly SkipProvider[],
  entries: Partial<Record<SkipProvider, SkipProviderEntry>>,
  input: IntroDbInput,
  meta: IntroDbMeta | null,
): boolean {
  if (input.imdbId || !imdbResolverEnabled) return false;
  const probe = { ...input, imdbId: "tt0000000" };
  return requested.some((provider) => {
    if (provider === "introdb_app") return enabled && providerNeedsRefresh("introdb_app", entries, probe, meta);
    if (provider === "skipdb") return enabled && skipdbEnabled && providerNeedsRefresh("skipdb", entries, probe, meta);
    return false;
  });
}

function cachedExplicitResult(
  requested: readonly SkipProvider[],
  state: SkipState,
  input: IntroDbInput,
): SkipMarkersResult | null {
  if (input.malId && requested.includes("aniskip")) return null;
  const entries = legacyEntries(state);
  const needsFetch = requested.some((provider) => {
    if (providerFetchIsImpossible(provider, input)) return false;
    const entry = entries[provider];
    if (provider === "skipdb") {
      // Explicit skipdb may use the live API once per cut. An exact dump cut
      // is already the best answer; a non-exact dump-only entry must be
      // upgraded through the API, while an API-cached non-exact/negative
      // entry obeys the normal TTL.
      const exact = entry?.exact === true;
      return (!exact && (!entry || entry.fromApi !== true))
        || shouldFetchSkipProvider(entry, state.meta)
        || !providerDurationMatches(entry, input.durationMs);
    }
    return !providerDurationMatches(entry, input.durationMs)
      || shouldFetchSkipProvider(entry, state.meta);
  });
  return needsFetch ? null : buildExplicitResult(requested, entries, input.durationMs);
}

const SEGMENT_FIELDS_LOCAL: Record<SkipSegment, [keyof NormalizedSkipMarkers, keyof NormalizedSkipMarkers]> = {
  intro: ["introStart", "introEnd"],
  recap: ["recapStart", "recapEnd"],
  credits: ["creditsStart", "creditsEnd"],
  preview: ["previewStart", "previewEnd"],
};

const FLAG_FIELDS: Record<SkipSegment, keyof SkipFlags> = {
  intro: "noIntro",
  recap: "noRecap",
  credits: "noCredits",
  preview: "noPreview",
};

function mergePriority(
  entries: Partial<Record<SkipProvider, SkipProviderEntry>>,
  requested: readonly SkipProvider[],
): SkipProvider[] {
  const withoutSkipdb = requested.filter((provider) => provider !== "skipdb");
  if (!requested.includes("skipdb")) return withoutSkipdb;
  return entries.skipdb?.exact === true
    ? ["skipdb" as SkipProvider, ...withoutSkipdb]
    : [...withoutSkipdb, "skipdb" as SkipProvider];
}

function mergeFlagsByWinner(
  entries: Partial<Record<SkipProvider, SkipProviderEntry>>,
  priority: readonly SkipProvider[],
  markers: NormalizedSkipMarkers,
): SkipFlags {
  const flags = emptySkipFlags();
  const exact = exactSegmentsByProvider(entries);
  for (const segment of ["intro", "recap", "credits", "preview"] as const) {
    const [startField] = SEGMENT_FIELDS_LOCAL[segment];
    if (markers[startField] !== null) continue;
    for (const provider of providerOrderForSegment(segment, priority, exact)) {
      const entry = entries[provider];
      if (!entry) continue;
      if (entry.flags?.[FLAG_FIELDS[segment]] === true) {
        flags[FLAG_FIELDS[segment]] = true;
        break;
      }
      if (entry.markers && entry.markers[startField] !== null) break;
    }
  }
  return flags;
}

function buildMergedResult(
  requested: readonly SkipProvider[],
  entries: Partial<Record<SkipProvider, SkipProviderEntry>>,
  durationMs?: number | null,
): SkipMarkersResult {
  const priority = mergePriority(entries, requested);
  const selectedEntries: Partial<Record<SkipProvider, SkipProviderEntry>> = {};
  for (const provider of requested) {
    const entry = entries[provider];
    if (entry) selectedEntries[provider] = entryAtDuration(entry, durationMs);
  }
  const completed = completedProviderMarkers(selectedEntries)
    .filter((entry) => requested.includes(entry.provider));
  const merged = mergeSkipMarkers(completed, priority);
  const found = hasAnyMarker(merged.markers);
  const providers: Partial<Record<SkipProvider, SkipProviderStatus>> = {};
  for (const provider of requested) {
    providers[provider] = entries[provider]?.status ?? "skipped";
  }
  const partial = (requested.length > 1 && requested.some((provider) => {
    const status = providers[provider];
    return status === "rate_limited" || status === "error" || status === "pending";
  })) || Object.values(selectedEntries).some((entry) => entry?.partial === true);
  const values = requested
    .map((provider) => selectedEntries[provider])
    .filter((entry): entry is SkipProviderEntry => Boolean(entry));
  return {
    markers: found ? merged.markers : null,
    providers,
    sources: found ? merged.sources : null,
    partial,
    flags: mergeFlagsByWinner(selectedEntries, priority, merged.markers),
    variants: values.flatMap((entry) => entry.variants ?? []),
    updatedAt: maxDate(values.map((entry) => entry.updatedAt)),
    stale: false,
    providerData: providerDataFromEntries(entries, requested, durationMs),
    status: resolveSkipStatus(providers, found),
    retryAfter: minRetryAfter(entries, requested),
  };
}

function buildExplicitResult(
  requested: readonly SkipProvider[],
  entries: Partial<Record<SkipProvider, SkipProviderEntry>>,
  durationMs?: number | null,
): SkipMarkersResult {
  return buildMergedResult(requested, entries, durationMs);
}

function sleep(ms: number) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function readIntroDbStatus(client: PoolClient, input: IntroDbInput): Promise<IntroDbMeta | null> {
  if (input.type === "movie") {
    const result = await client.query<{ introdb_status: string | null; introdb_updated_at: Date | null; release_date: string | null; year: number | null }>(
      "SELECT introdb_status, introdb_updated_at, release_date, year FROM titles WHERE id=$1 AND media_type='movie'",
      [input.tmdbId],
    );
    const row = result.rows[0];
    return row ? { status: row.introdb_status, updatedAt: row.introdb_updated_at, releaseDate: row.release_date, year: row.year } : null;
  }
  if (input.season === undefined || input.episode === undefined) return null;
  const result = await client.query<{ introdb_status: string | null; introdb_updated_at: Date | null; air_date: string | null; year: number | null }>(
    `SELECT e.introdb_status, e.introdb_updated_at, e.air_date, im.year FROM episodes e
     JOIN seasons s ON s.id=e.season_id
     JOIN titles im ON im.id=s.tmdb_id AND im.media_type='tv'
     WHERE s.tmdb_id=$1 AND s.media_type='tv' AND s.season_number=$2 AND e.episode_number=$3`,
    [input.tmdbId, input.season, input.episode],
  );
  const row = result.rows[0];
  return row ? { status: row.introdb_status, updatedAt: row.introdb_updated_at, releaseDate: row.air_date, year: row.year } : null;
}

interface AniSkipTarget {
  malId: number;
  episode: number;
}

interface AniSkipFetch {
  status: SkipProviderStatus;
  markers: NormalizedSkipMarkers | null;
  variants: SkipVariant[];
  flags: SkipFlags;
  retryAfter?: number | null;
}

interface AniSkipMapping {
  mal_id: number;
  season_number: number;
  episode_offset: number;
  absolute_start: number;
  mal_season_count: number;
}

export interface ResolvedSkipEpisode {
  season: number;
  episode: number;
  virtual: boolean;
}

async function resolveSkipEpisodeWithClient(
  client: PoolClient,
  tmdbId: number,
  season: number,
  episode: number,
): Promise<ResolvedSkipEpisode> {
  const exact = await client.query(
    `SELECT 1 FROM episodes e JOIN seasons s ON s.id=e.season_id
     WHERE s.tmdb_id=$1 AND s.media_type='tv' AND s.season_number=$2 AND e.episode_number=$3 LIMIT 1`,
    [tmdbId, season, episode],
  );
  if (exact.rowCount) return { season, episode, virtual: false };

  const seasonsResult = await client.query<{ season_number: number; episode_count: number | null }>(
    `SELECT season_number, episode_count FROM seasons
     WHERE tmdb_id=$1 AND media_type='tv' ORDER BY season_number`,
    [tmdbId],
  );
  const seasons = seasonsResult.rows;

  const tvdbResult = await client.query<{ tvdb_id: number }>(
    `SELECT tvdb_id FROM anime_mappings
     WHERE tmdb_id=$1 AND media_type='tv' AND tvdb_id IS NOT NULL
     ORDER BY season_number NULLS LAST LIMIT 1`,
    [tmdbId],
  );
  const tvdbId = tvdbResult.rows[0]?.tvdb_id;
  if (tvdbId) {
    const xemResult = await client.query<{ absolute_number: number | null }>(
      `SELECT absolute_number FROM xem_episode_mappings
       WHERE tvdb_id=$1 AND season_number=$2 AND episode_number=$3 LIMIT 1`,
      [tvdbId, season, episode],
    );
    const absolute = xemResult.rows[0]?.absolute_number;
    if (typeof absolute === "number" && absolute > 0 && seasons.length > 0) {
      let cumulative = 0;
      for (const row of seasons) {
        const count = row.episode_count ?? 0;
        if (absolute > cumulative && absolute <= cumulative + count) {
          return { season: row.season_number, episode: absolute - cumulative, virtual: true };
        }
        cumulative += count;
      }
    }
  }

  const mappingsResult = await client.query<{ season_number: number; episode_offset: number }>(
    `SELECT DISTINCT season_number, episode_offset FROM anime_mappings
     WHERE tmdb_id=$1 AND media_type='tv' AND season_number IS NOT NULL
     ORDER BY season_number, episode_offset`,
    [tmdbId],
  );
  if (mappingsResult.rows.length > 0) {
    const offsetsBySeason = new Map<number, number[]>();
    for (const row of mappingsResult.rows) {
      const offsets = offsetsBySeason.get(row.season_number) ?? [];
      if (!offsets.includes(row.episode_offset)) offsets.push(row.episode_offset);
      offsetsBySeason.set(row.season_number, offsets);
    }
    const firstSeason = Math.min(...offsetsBySeason.keys());
    const offsets = offsetsBySeason.get(firstSeason) ?? [];
    const offset = offsets[season - 1];
    if (offset !== undefined) {
      const tmdbEpisode = episode + offset;
      const firstCount = seasons.find((row) => row.season_number === firstSeason)?.episode_count;
      if (firstCount === null || firstCount === undefined || tmdbEpisode <= firstCount) {
        return { season: firstSeason, episode: tmdbEpisode, virtual: true };
      }
    }
  }

  return { season, episode, virtual: false };
}

export async function resolveSkipEpisode(
  tmdbId: number,
  season: number,
  episode: number,
): Promise<ResolvedSkipEpisode> {
  return withClient((client) => resolveSkipEpisodeWithClient(client, tmdbId, season, episode));
}

export async function fetchAniSkip(malId: number, episode: number, durationMs?: number | null): Promise<AniSkipFetch> {
  const length = typeof durationMs === "number" && Number.isFinite(durationMs) && durationMs > 0
    ? Math.max(1, Math.round(durationMs / 1000))
    : 0;
  const url = `https://api.aniskip.com/v2/skip-times/${malId}/${episode}?types=op&types=ed&types=mixed-op&types=mixed-ed&types=recap&episodeLength=${length}`;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 6000);
  try {
    const res = await fetch(url, {
      signal: controller.signal,
      headers: { "User-Agent": "MovieDB/1.0" },
    });
    if (res.status === 429) return {
      status: "rate_limited",
      markers: null,
      variants: [],
      flags: emptySkipFlags(),
      retryAfter: retryAfterFromHeaders(res.headers, 60),
    };
    if (res.status === 404) return {
      status: "not_found",
      markers: null,
      variants: [],
      flags: emptySkipFlags(),
      retryAfter: null,
    };
    if (!res.ok) return {
      status: "error",
      markers: null,
      variants: [],
      flags: emptySkipFlags(),
      retryAfter: 60,
    };
    const data = await res.json();
    const parsed = parseAniSkipPayload(data, durationMs ?? null);
    return {
      status: parsed.status,
      markers: parsed.markers,
      variants: parsed.variants,
      flags: parsed.flags,
      retryAfter: null,
    };
  } catch {
    return { status: "error", markers: null, variants: [], flags: emptySkipFlags(), retryAfter: 60 };
  } finally {
    clearTimeout(timer);
  }
}

export async function requestAniSkip(malId: number, episode: number, durationMs?: number | null): Promise<SkipMarkers | null> {
  return (await fetchAniSkip(malId, episode, durationMs)).markers;
}

async function findAniSkipMappings(client: PoolClient, tmdbId: number): Promise<AniSkipMapping[]> {
  const result = await client.query<AniSkipMapping>(
    `WITH season_counts AS (
       SELECT season_number, COALESCE(episode_count, 0)::int AS episode_count
       FROM seasons WHERE tmdb_id=$1 AND media_type='tv'
     ), mappings AS (
       SELECT m.mal_id, m.season_number, m.episode_offset,
         (SELECT COALESCE(sum(sc.episode_count), 0)::int
          FROM season_counts sc WHERE sc.season_number < m.season_number) AS absolute_start,
         count(*) OVER (PARTITION BY m.mal_id)::int AS mal_season_count
       FROM anime_mappings m
       WHERE m.tmdb_id=$1 AND m.media_type='tv' AND m.season_number IS NOT NULL
     )
     SELECT mal_id, season_number, episode_offset, absolute_start, mal_season_count
     FROM mappings ORDER BY season_number, episode_offset`,
    [tmdbId],
  );
  return result.rows;
}

async function resolveAniSkipTarget(client: PoolClient, input: IntroDbInput): Promise<AniSkipTarget | null> {
  if (input.type !== "tv" || input.season === undefined || input.episode === undefined) return null;

  const explicitMalId = typeof input.malId === "number" && input.malId > 0 ? input.malId : null;
  if (explicitMalId && typeof input.malEpisode === "number" && input.malEpisode > 0) {
    return { malId: explicitMalId, episode: Math.max(1, input.malEpisode) };
  }

  const resolved = await resolveSkipEpisodeWithClient(client, input.tmdbId, input.season, input.episode);
  const mappings = await findAniSkipMappings(client, input.tmdbId);
  const seasonRows = mappings.filter((mapping) => mapping.season_number === resolved.season);
  if (seasonRows.length === 0 && !explicitMalId) return null;

  const candidates = [...seasonRows].sort((left, right) => left.episode_offset - right.episode_offset);
  const match = [...candidates].reverse().find((mapping) => resolved.episode > mapping.episode_offset)
    ?? candidates[0]
    ?? null;

  const malId = explicitMalId ?? match?.mal_id;
  if (!malId) return null;

  const offset = match?.episode_offset ?? 0;
  const continuous = !explicitMalId && Boolean(match && match.mal_season_count > 1 && offset === 0);
  const malEpisode = resolved.episode - offset + (continuous && match ? match.absolute_start : 0);
  return { malId, episode: Math.max(1, malEpisode) };
}

async function fetchIntroDbProvider(
  input: IntroDbInput,
  options: IntroDbRequestOptions = {},
): Promise<SkipProviderEntry> {
  try {
    const result = await requestIntroDb(input, options);
    if ("rateLimited" in result) {
      return {
        status: "rate_limited",
        markers: null,
        updatedAt: new Date(),
        variants: [],
        flags: emptySkipFlags(),
        durationMs: input.durationMs ?? null,
        retryAfter: result.retryAfter ?? null,
      };
    }
    if (!result.found) {
      return {
        status: "not_found",
        markers: null,
        updatedAt: new Date(),
        variants: [],
        flags: emptySkipFlags(),
        durationMs: input.durationMs ?? null,
        retryAfter: result.retryAfter ?? null,
      };
    }
    const parsed = parseIntroDbPayload(result.data, input.durationMs ?? null);
    const effectiveDuration = resolveIntroDbDuration(input.durationMs ?? null, parsed.groupDurationMs ?? null);
    return {
      status: parsed.status,
      markers: parsed.markers,
      updatedAt: new Date(),
      variants: parsed.variants.map((variant) => ({
        ...variant,
        durationMs: variant.durationMs ?? effectiveDuration,
      })),
      flags: parsed.flags,
      durationMs: effectiveDuration,
      confidence: parsed.confidence ?? null,
      sourceUpdatedAt: parsed.sourceUpdatedAt ?? null,
      retryAfter: null,
    };
  } catch (cause) {
    console.warn("[lazy-enrichment] IntroDB request failed", cause);
    return {
      status: "error",
      markers: null,
      updatedAt: new Date(),
      variants: [],
      flags: emptySkipFlags(),
      durationMs: input.durationMs ?? null,
      retryAfter: 60,
    };
  }
}

async function fetchIntroDbAppProvider(input: IntroDbInput): Promise<SkipProviderEntry> {
  if (!input.imdbId) {
    return {
      status: "unavailable",
      markers: null,
      updatedAt: null,
      variants: [],
      flags: emptySkipFlags(),
      reason: "imdb_id_required",
    };
  }
  if (input.type === "tv" && (input.season === undefined || input.episode === undefined)) {
    return { status: "skipped", markers: null, updatedAt: null, variants: [], flags: emptySkipFlags() };
  }
  // KinoGo fork: IntroDB's daily dump (lib/introdb-dump.ts) answers once it is laid; its API only before that
  try {
    if (await introDbDumpLoaded()) {
      const tv = input.type === "tv";
      const dump = await readIntroDbDump(input.imdbId, tv ? input.season : undefined, tv ? input.episode : undefined, input.durationMs);
      return dump ?? { status: "not_found", markers: null, updatedAt: new Date(), variants: [], flags: emptySkipFlags(), durationMs: input.durationMs ?? null, retryAfter: null };
    }
  } catch (cause) {
    console.warn("[lazy-enrichment] IntroDB dump read failed", cause);
  }
  try {
    const base = apiBase(process.env.INTRODB_APP_API_BASE);
    const search = new URLSearchParams({ imdb_id: input.imdbId });
    if (input.type === "movie") {
      search.set("is_movie", "true");
    } else {
      search.set("season", String(input.season));
      search.set("episode", String(input.episode));
    }
    await introDbAppLimiter.acquire();
    await acquireDistributedQuota("introdb_app", 5);
    const response = await fetch(`${base}/segments?${search}`, {
      headers: { Accept: "application/json" },
      signal: timeoutSignal(),
    });
    if (response.status === 404) {
      return { status: "not_found", markers: null, updatedAt: new Date(), variants: [], flags: emptySkipFlags(), durationMs: input.durationMs ?? null, retryAfter: null };
    }
    if (response.status === 429) {
      return { status: "rate_limited", markers: null, updatedAt: new Date(), variants: [], flags: emptySkipFlags(), durationMs: input.durationMs ?? null, retryAfter: retryAfterFromHeaders(response.headers, 60) };
    }
    if (!response.ok) {
      return { status: "error", markers: null, updatedAt: new Date(), variants: [], flags: emptySkipFlags(), durationMs: input.durationMs ?? null, retryAfter: 60 };
    }
    const parsed = parseIntroDbAppPayload(await response.json(), input.durationMs ?? null);
    return {
      status: parsed.status,
      markers: parsed.markers,
      updatedAt: new Date(),
      variants: parsed.variants,
      flags: parsed.flags,
      durationMs: input.durationMs ?? null,
      confidence: parsed.confidence ?? null,
      sourceUpdatedAt: parsed.sourceUpdatedAt ?? null,
      retryAfter: null,
    };
  } catch (cause) {
    console.warn("[lazy-enrichment] IntroDB.app request failed", cause);
    return { status: "error", markers: null, updatedAt: new Date(), variants: [], flags: emptySkipFlags(), durationMs: input.durationMs ?? null, retryAfter: 60 };
  }
}

async function fetchAniSkipProvider(target: AniSkipTarget, durationMs?: number | null): Promise<SkipProviderEntry> {
  const result = await fetchAniSkip(target.malId, target.episode, durationMs);
  return {
    status: result.status,
    markers: result.markers,
    updatedAt: new Date(),
    variants: result.variants,
    flags: result.flags,
    durationMs: durationMs ?? null,
    retryAfter: result.retryAfter ?? null,
  };
}

async function upsertSkipProviderEntry(
  client: PoolClient,
  input: IntroDbInput,
  provider: SkipProvider,
  entry: SkipProviderEntry,
) {
  const markers = entry.markers ?? emptySkipMarkers();
  const flags = entry.flags ?? emptySkipFlags();
  const variants = entry.variants ?? [];
  await client.query(
    `INSERT INTO skip_timestamp_providers
       (tmdb_id, media_type, season_number, episode_number, provider, status,
        intro_start, intro_end, recap_start, recap_end, credits_start, credits_end, preview_start, preview_end,
        duration_ms, variants, no_intro, no_recap, no_credits, no_preview, exact, updated_at)
     VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16::jsonb,$17,$18,$19,$20,$21,NOW())
     ON CONFLICT (tmdb_id, media_type, season_number, episode_number, provider) DO UPDATE SET
       status=EXCLUDED.status,
       intro_start=EXCLUDED.intro_start, intro_end=EXCLUDED.intro_end,
       recap_start=EXCLUDED.recap_start, recap_end=EXCLUDED.recap_end,
       credits_start=EXCLUDED.credits_start, credits_end=EXCLUDED.credits_end,
       preview_start=EXCLUDED.preview_start, preview_end=EXCLUDED.preview_end,
       duration_ms=EXCLUDED.duration_ms, variants=EXCLUDED.variants,
       no_intro=EXCLUDED.no_intro, no_recap=EXCLUDED.no_recap,
       no_credits=EXCLUDED.no_credits, no_preview=EXCLUDED.no_preview,
       exact=EXCLUDED.exact,
       updated_at=NOW()`,
    [
      input.tmdbId, input.type, input.season ?? null, input.episode ?? null, provider, entry.status,
      markers.introStart, markers.introEnd, markers.recapStart, markers.recapEnd,
      markers.creditsStart, markers.creditsEnd, markers.previewStart, markers.previewEnd,
      entry.durationMs ?? input.durationMs ?? null, JSON.stringify(variants),
      flags.noIntro, flags.noRecap, flags.noCredits, flags.noPreview,
      entry.exact === true ? true : entry.exact === false ? false : null,
    ],
  );

  const durationMs = entry.durationMs ?? input.durationMs ?? null;
  const hasData = hasAnyMarker(markers)
    || flags.noIntro || flags.noRecap || flags.noCredits || flags.noPreview;
  if (!hasData) {
    await client.query(
      `DELETE FROM skip_timestamp_cuts
       WHERE tmdb_id=$1 AND media_type=$2
         AND season_number IS NOT DISTINCT FROM $3
         AND episode_number IS NOT DISTINCT FROM $4
         AND provider=$5
         AND duration_ms IS NOT DISTINCT FROM $6`,
      [input.tmdbId, input.type, input.season ?? null, input.episode ?? null, provider, durationMs],
    );
    return;
  }

  await client.query(
    `INSERT INTO skip_timestamp_cuts
       (tmdb_id, media_type, season_number, episode_number, provider, duration_ms,
        intro_start, intro_end, recap_start, recap_end, credits_start, credits_end, preview_start, preview_end,
        variants, no_intro, no_recap, no_credits, no_preview, confidence, source_updated_at, exact, updated_at)
     VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15::jsonb,$16,$17,$18,$19,$20,$21,$22,NOW())
     ON CONFLICT (tmdb_id, media_type, season_number, episode_number, provider, duration_ms) DO UPDATE SET
       intro_start=EXCLUDED.intro_start, intro_end=EXCLUDED.intro_end,
       recap_start=EXCLUDED.recap_start, recap_end=EXCLUDED.recap_end,
       credits_start=EXCLUDED.credits_start, credits_end=EXCLUDED.credits_end,
       preview_start=EXCLUDED.preview_start, preview_end=EXCLUDED.preview_end,
       variants=EXCLUDED.variants,
       no_intro=EXCLUDED.no_intro, no_recap=EXCLUDED.no_recap,
       no_credits=EXCLUDED.no_credits, no_preview=EXCLUDED.no_preview,
       confidence=EXCLUDED.confidence, source_updated_at=EXCLUDED.source_updated_at,
       exact=EXCLUDED.exact,
       updated_at=NOW()`,
    [
      input.tmdbId, input.type, input.season ?? null, input.episode ?? null, provider, durationMs,
      markers.introStart, markers.introEnd, markers.recapStart, markers.recapEnd,
      markers.creditsStart, markers.creditsEnd, markers.previewStart, markers.previewEnd,
      JSON.stringify(variants), flags.noIntro, flags.noRecap, flags.noCredits, flags.noPreview,
      entry.confidence ?? null, entry.sourceUpdatedAt ?? null,
      entry.exact === true ? true : entry.exact === false ? false : null,
    ],
  );
}

async function upsertMergedSkipMarkers(
  client: PoolClient,
  input: IntroDbInput,
  markers: NormalizedSkipMarkers,
  usedProviders: readonly SkipProvider[],
  entries: Partial<Record<SkipProvider, SkipProviderEntry>>,
  sources: Record<SkipSegment, SkipProvider | null>,
) {
  const source = usedProviders.length > 1 ? "merged" : usedProviders[0] ?? null;
  const priority = mergePriority(entries, DEFAULT_SKIP_PROVIDERS);
  const flags = mergeFlagsByWinner(entries, priority, markers);
  const variants = priority.flatMap((provider) => entries[provider]?.variants ?? []);
  await client.query(
    `INSERT INTO skip_timestamps
       (tmdb_id, media_type, season_number, episode_number, intro_start, intro_end,
        recap_start, recap_end, credits_start, credits_end, preview_start, preview_end,
        source, updated_at, duration_ms, variants, no_intro, no_recap, no_credits, no_preview, segment_sources)
     VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,NOW(),$14,$15::jsonb,$16,$17,$18,$19,$20::jsonb)
     ON CONFLICT (tmdb_id, media_type, season_number, episode_number) DO UPDATE SET
       intro_start=EXCLUDED.intro_start, intro_end=EXCLUDED.intro_end,
       recap_start=EXCLUDED.recap_start, recap_end=EXCLUDED.recap_end,
       credits_start=EXCLUDED.credits_start, credits_end=EXCLUDED.credits_end,
       preview_start=EXCLUDED.preview_start, preview_end=EXCLUDED.preview_end,
       source=EXCLUDED.source, updated_at=NOW(),
       duration_ms=EXCLUDED.duration_ms, variants=EXCLUDED.variants,
       no_intro=EXCLUDED.no_intro, no_recap=EXCLUDED.no_recap,
       no_credits=EXCLUDED.no_credits, no_preview=EXCLUDED.no_preview,
       segment_sources=EXCLUDED.segment_sources`,
    [
      input.tmdbId, input.type, input.season ?? null, input.episode ?? null,
      markers.introStart, markers.introEnd, markers.recapStart, markers.recapEnd,
      markers.creditsStart, markers.creditsEnd, markers.previewStart, markers.previewEnd,
      source, input.durationMs ?? null, JSON.stringify(variants),
      flags.noIntro, flags.noRecap, flags.noCredits, flags.noPreview,
      JSON.stringify(sources),
    ],
  );
}

async function persistSkipMarkers(
  client: PoolClient,
  input: IntroDbInput,
  entries: Partial<Record<SkipProvider, SkipProviderEntry>>,
  fetchedProviders: ReadonlySet<SkipProvider>,
) {
  const completed = completedProviderMarkers(entries);
  const priority = mergePriority(entries, DEFAULT_SKIP_PROVIDERS);
  const merged = mergeSkipMarkers(completed, priority);
  const hasMerged = hasAnyMarker(merged.markers);
  const flags = mergeFlagsByWinner(entries, priority, merged.markers);
  const hasFlags = flags.noIntro || flags.noRecap || flags.noCredits || flags.noPreview;
  if (fetchedProviders.size === 0 && !hasMerged && !hasFlags) return;

  await client.query("BEGIN");
  try {
    for (const provider of DEFAULT_SKIP_PROVIDERS) {
      if (!fetchedProviders.has(provider)) continue;
      const entry = entries[provider];
      if (!entry) continue;
      await upsertSkipProviderEntry(client, input, provider, entry);
    }
    if (hasMerged || hasFlags) {
      await upsertMergedSkipMarkers(client, input, merged.markers, merged.usedProviders, entries, merged.sources);
    }
    if (fetchedProviders.has("theintrodb")) {
      const status = entries.theintrodb?.status;
      await updateIntroDbStatus(
        client,
        input,
        status === "done" ? "done" : status === "not_found" ? "not_found" : "pending",
      );
    }
    await client.query("COMMIT");
  } catch (cause) {
    await client.query("ROLLBACK");
    throw cause;
  }
}

function explicitProvidersUnavailable(input: IntroDbInput): boolean {
  return input.type !== "tv" || input.season === undefined || input.episode === undefined;
}

function hasStoredMarkers(state: SkipState): boolean {
  return Boolean(state.row && hasAnyMarker(sanitizeSkipMarkers(state.row, state.row.durationMs)));
}

function cachedAutoResult(
  state: SkipState,
  entries: Partial<Record<SkipProvider, SkipProviderEntry>>,
  durationMs?: number | null,
): SkipMarkersResult {
  if (typeof durationMs === "number" && durationMs > 0) {
    const merged = buildMergedResult(DEFAULT_SKIP_PROVIDERS, entries, durationMs);
    if (merged.markers) return merged;
  }
  return resultFromStoredRow(state.row!, entries);
}

function skipdbIdentity(input: IntroDbInput): SkipdbIdentity | null {
  if (!input.imdbId || !/^tt\d{5,12}$/.test(input.imdbId)) return null;
  if (input.type === "tv" && (input.season === undefined || input.episode === undefined)) return null;
  return {
    imdbId: input.imdbId,
    mediaType: input.type === "tv" ? "series" : "movie",
    season: input.type === "tv" ? input.season! : 0,
    episode: input.type === "tv" ? input.episode! : 0,
    durationMs: input.durationMs ?? null,
  };
}

async function readSkipdbProvider(input: IntroDbInput, allowLive: boolean): Promise<SkipProviderEntry> {
  const identity = skipdbIdentity(input);
  if (!identity) {
    return {
      status: "unavailable",
      markers: null,
      updatedAt: null,
      variants: [],
      flags: emptySkipFlags(),
      reason: "imdb_id_required",
    };
  }

  const local = await readSkipdbSegments(identity);
  if (local.exact) {
    await recordSkipdbExactHit().catch(() => undefined);
    return local.entry;
  }
  if (!allowLive) {
    if (local.entry.status === "pending") await recordSkipdbDemand(identity).catch(() => undefined);
    return local.entry;
  }

  if (local.entry.fromApi && !shouldFetchSkipProvider(local.entry, null)) {
    return local.entry;
  }

  const live = await fetchSkipdbApiEntry(identity, input.tmdbId, input.type);
  if (live.markers || live.status === "done" || live.status === "not_found") return live;
  if (local.entry.markers) {
    return { ...local.entry, status: "done", retryAfter: live.retryAfter ?? local.entry.retryAfter ?? null, partial: true };
  }
  return live;
}

async function readAniSkipProvider(
  input: IntroDbInput,
  target: AniSkipTarget,
  allowLive: boolean,
): Promise<SkipProviderEntry> {
  if (aniskipDumpEnabled) {
    const dump = await readAniSkipDump(target.malId, target.episode, input.durationMs);
    if (dump) return dump;
    if (!allowLive) {
      return {
        status: "not_found",
        markers: null,
        updatedAt: null,
        variants: [],
        flags: emptySkipFlags(),
        durationMs: input.durationMs ?? null,
        retryAfter: null,
      };
    }
  }
  return fetchAniSkipProvider(target, input.durationMs);
}

async function fetchAutoSkipMarkers(
  client: PoolClient,
  input: IntroDbInput,
  state: SkipState,
): Promise<SkipMarkersResult> {
  const entries = legacyEntries(state);
  const effective = { ...entries };
  const fetchedProviders = new Set<SkipProvider>();
  const providers: Partial<Record<SkipProvider, SkipProviderStatus>> = {};
  const tasks: Array<{ provider: SkipProvider; promise: Promise<SkipProviderEntry> }> = [];

  for (const provider of DEFAULT_SKIP_PROVIDERS) {
    const cached = entries[provider];
    if (provider === "skipdb" && input.durationMs == null && cached?.exact === true
      && !shouldFetchSkipProvider(cached, state.meta)) {
      effective.skipdb = cached;
      providers.skipdb = cached.status;
      continue;
    }
    if (provider !== "skipdb" && cached && !shouldFetchSkipProvider(cached, state.meta) && providerDurationMatches(cached, input.durationMs)) {
      effective[provider] = cached;
      providers[provider] = cached.status;
      continue;
    }
    if (providerFetchIsImpossible(provider, input)) {
      const status: SkipProviderStatus = (provider === "introdb_app" || provider === "skipdb") && !input.imdbId
        ? "unavailable"
        : "skipped";
      providers[provider] = status;
      if (!effective[provider]) {
        effective[provider] = {
          status,
          markers: null,
          updatedAt: null,
          variants: [],
          flags: emptySkipFlags(),
          reason: status === "unavailable" ? "imdb_id_required" : null,
        };
      }
      continue;
    }

    if (provider === "skipdb") {
      const entry = await readSkipdbProvider(input, false);
      effective.skipdb = entry;
      providers.skipdb = entry.status;
      if (entry.markers || entry.flags?.noIntro || entry.flags?.noRecap || entry.flags?.noCredits || entry.flags?.noPreview) {
        fetchedProviders.add("skipdb");
      }
      continue;
    }

    if (provider === "theintrodb") {
      if (shouldSkipIntroDb(state.meta)) {
        const status = state.meta?.status === "not_found" ? "not_found" : "skipped";
        providers.theintrodb = status;
        if (!effective.theintrodb) {
          effective.theintrodb = {
            status,
            markers: null,
            updatedAt: state.meta?.updatedAt ?? null,
            variants: [],
            flags: emptySkipFlags(),
          };
        }
      } else {
        tasks.push({ provider, promise: fetchIntroDbProvider(input) });
      }
      continue;
    }

    if (provider === "introdb_app") {
      tasks.push({ provider, promise: fetchIntroDbAppProvider(input) });
      continue;
    }

    if (provider === "aniskip") {
      if (explicitProvidersUnavailable(input)) {
        providers.aniskip = "skipped";
        continue;
      }
      const target = await resolveAniSkipTarget(client, input);
      if (!target) {
        providers.aniskip = "unavailable";
        continue;
      }
      tasks.push({ provider, promise: readAniSkipProvider(input, target, false) });
    }
  }

  const settled = await Promise.allSettled(tasks.map((task) => task.promise));
  settled.forEach((outcome, index) => {
    const provider = tasks[index].provider;
    fetchedProviders.add(provider);
    effective[provider] = outcome.status === "fulfilled"
      ? outcome.value
      : { status: "error", markers: null, updatedAt: new Date(), variants: [], flags: emptySkipFlags() };
    providers[provider] = effective[provider]!.status;
  });

  await persistSkipMarkers(client, input, effective, fetchedProviders);
  const result = buildMergedResult(DEFAULT_SKIP_PROVIDERS, effective, input.durationMs);
  if (!result.markers && hasStoredMarkers(state)) {
    return { ...resultFromStoredRow(state.row!, entries, true), providers, partial: true, stale: true };
  }
  return result;
}

async function fetchExplicitSkipMarkers(
  client: PoolClient,
  input: IntroDbInput,
  requested: readonly SkipProvider[],
  state: SkipState,
): Promise<SkipMarkersResult> {
  const overrideAniSkip = typeof input.malId === "number" && input.malId > 0;
  const entries = legacyEntries(state);
  const cachedAniSkip = entries.aniskip;
  if (overrideAniSkip) delete entries.aniskip;
  const effective = { ...entries };
  const fetchedProviders = new Set<SkipProvider>();
  const tasks: Array<{ provider: SkipProvider; promise: Promise<SkipProviderEntry> }> = [];

  const wantsAniSkip = requested.includes("aniskip");
  const aniSkipNeedsFetch = wantsAniSkip
    && (!entries.aniskip
      || shouldFetchSkipProvider(entries.aniskip, state.meta)
      || !providerDurationMatches(entries.aniskip, input.durationMs));
  let aniSkipTarget: AniSkipTarget | null = null;

  if (aniSkipNeedsFetch) {
    if (explicitProvidersUnavailable(input)) {
      effective.aniskip = { status: "skipped", markers: null, updatedAt: null, variants: [], flags: emptySkipFlags() };
    } else {
      aniSkipTarget = await resolveAniSkipTarget(client, input);
      if (!aniSkipTarget) {
        effective.aniskip = { status: "unavailable", markers: null, updatedAt: null, variants: [], flags: emptySkipFlags() };
      } else {
        // A stale AniSkip entry must not shadow the fresh request below.
        delete effective.aniskip;
      }
    }
  }

  for (const provider of requested) {
    const cached = entries[provider];
    if (provider !== "skipdb" && cached && !shouldFetchSkipProvider(cached, state.meta) && providerDurationMatches(cached, input.durationMs)) {
      effective[provider] = cached;
      continue;
    }

    if (provider === "theintrodb") {
      if (!enabled || getIntroDbKeys().length === 0) {
        effective.theintrodb = { status: "skipped", markers: null, updatedAt: null, variants: [], flags: emptySkipFlags() };
      } else if (shouldSkipIntroDb(state.meta)) {
        effective.theintrodb = {
          status: state.meta?.status === "not_found" ? "not_found" : "skipped",
          markers: null,
          updatedAt: state.meta?.updatedAt ?? null,
          variants: [],
          flags: emptySkipFlags(),
        };
      } else {
        tasks.push({ provider: "theintrodb", promise: fetchIntroDbProvider(input) });
      }
      continue;
    }

    if (provider === "introdb_app") {
      if (!enabled) {
        effective.introdb_app = { status: "skipped", markers: null, updatedAt: null, variants: [], flags: emptySkipFlags() };
      } else if (!input.imdbId) {
        effective.introdb_app = { status: "unavailable", markers: null, updatedAt: null, variants: [], flags: emptySkipFlags(), reason: "imdb_id_required" };
      } else {
        tasks.push({ provider: "introdb_app", promise: fetchIntroDbAppProvider(input) });
      }
      continue;
    }

    if (provider === "skipdb") {
      if (!skipdbEnabled) {
        effective.skipdb = { status: "skipped", markers: null, updatedAt: null, variants: [], flags: emptySkipFlags() };
      } else if (!input.imdbId) {
        effective.skipdb = { status: "unavailable", markers: null, updatedAt: null, variants: [], flags: emptySkipFlags(), reason: "imdb_id_required" };
      } else {
        const entry = await readSkipdbProvider(input, true);
        effective.skipdb = entry;
        if (entry.status !== "skipped" && entry.status !== "unavailable") {
          fetchedProviders.add("skipdb");
        }
      }
      continue;
    }

    if (effective.aniskip) continue;
    if (aniSkipTarget) {
      tasks.push({ provider: "aniskip", promise: readAniSkipProvider(input, aniSkipTarget, true) });
    }
  }

  const settled = await Promise.allSettled(tasks.map((task) => task.promise));
  settled.forEach((outcome, index) => {
    const provider = tasks[index].provider;
    fetchedProviders.add(provider);
    effective[provider] = outcome.status === "fulfilled"
      ? outcome.value
      : { status: "error", markers: null, updatedAt: new Date(), variants: [], flags: emptySkipFlags() };
  });

  const persistEntries = { ...effective };
  const persistFetched = new Set(fetchedProviders);
  if (overrideAniSkip) {
    delete persistEntries.aniskip;
    persistFetched.delete("aniskip");
    if (cachedAniSkip) persistEntries.aniskip = cachedAniSkip;
  }
  await persistSkipMarkers(client, input, persistEntries, persistFetched);
  const result = buildExplicitResult(requested, effective, input.durationMs);
  if (!result.markers && hasStoredMarkers(state)) {
    return { ...resultFromStoredRow(state.row!, entries, true), providers: result.providers, partial: true, stale: true };
  }
  return result;
}

function fallbackResult(mode: SkipProvidersMode, state: SkipState, durationMs?: number | null): SkipMarkersResult {
  const entries = legacyEntries(state);
  if (mode.mode === "auto") {
    if (state.row && hasStoredMarkers(state)) {
      return { ...resultFromStoredRow(state.row, entries, true), partial: true, stale: true };
    }
    return {
      markers: null,
      providers: providerStatuses(entries),
      sources: null,
      partial: true,
      flags: mergeSkipFlags(DEFAULT_SKIP_PROVIDERS.map((provider) => entries[provider]).filter((entry): entry is SkipProviderEntry => Boolean(entry))),
      variants: [],
      updatedAt: null,
      stale: false,
      providerData: providerDataFromEntries(entries, DEFAULT_SKIP_PROVIDERS, durationMs),
      status: resolveSkipStatus(providerStatuses(entries), false),
      retryAfter: minRetryAfter(entries, DEFAULT_SKIP_PROVIDERS),
    };
  }
  return { ...buildExplicitResult(mode.providers, entries, durationMs), partial: true, stale: true };
}

function modeNeedsImdbId(mode: SkipProvidersMode): boolean {
  const requested = mode.mode === "auto" ? DEFAULT_SKIP_PROVIDERS : mode.providers;
  return requested.some((provider) => {
    if (provider === "introdb_app") return enabled;
    if (provider === "skipdb") return enabled && skipdbEnabled;
    return false;
  });
}

export async function getOrFetchSkipMarkers(
  input: IntroDbInput,
  mode: SkipProvidersMode = { mode: "auto" },
): Promise<SkipMarkersResult> {
  let effectiveInput = input;
  if (effectiveInput.imdbId === undefined) {
    const imdb = await withClient((client) => client.query<{ imdb_id: string | null }>(
      "SELECT imdb_id FROM titles WHERE id=$1 AND media_type=$2",
      [effectiveInput.tmdbId, effectiveInput.type],
    ));
    effectiveInput = { ...effectiveInput, imdbId: imdb.rows[0]?.imdb_id ?? null };
  }
  if (effectiveInput.type === "tv" && effectiveInput.season !== undefined && effectiveInput.episode !== undefined) {
    const resolved = await withClient((client) => resolveSkipEpisodeWithClient(
      client,
      effectiveInput.tmdbId,
      effectiveInput.season as number,
      effectiveInput.episode as number,
    ));
    if (resolved.virtual) {
      effectiveInput = { ...effectiveInput, season: resolved.season, episode: resolved.episode };
    }
  }

  const readCachedResult = async (): Promise<SkipMarkersResult | null> => {
    const state = await withClient((client) => readSkipState(client, effectiveInput));
    if (mode.mode === "auto") {
      if (!hasStoredMarkers(state)) return null;
      const entries = legacyEntries(state);
      const needsRefresh = DEFAULT_SKIP_PROVIDERS.some((provider) => providerNeedsRefresh(provider, entries, effectiveInput, state.meta));
      return needsRefresh ? null : cachedAutoResult(state, entries, effectiveInput.durationMs);
    }
    const entries = legacyEntries(state);
    if (explicitProvidersNeedImdbId(mode.providers, entries, effectiveInput, state.meta)) return null;
    return cachedExplicitResult(mode.providers, state, effectiveInput);
  };

  // A fresh local answer must not wait on TMDB. Resolve the IMDb id only when
  // this request actually needs to fetch, and only when a provider that is
  // part of the request needs it.
  const cached = await readCachedResult();
  if (cached) return cached;

  if (!effectiveInput.imdbId && imdbResolverEnabled && modeNeedsImdbId(mode)) {
    const resolvedImdb = await resolveImdbId(effectiveInput.tmdbId, effectiveInput.type).catch(() => null);
    if (resolvedImdb) effectiveInput = { ...effectiveInput, imdbId: resolvedImdb };
  }

  const lockKey = `introdb:${effectiveInput.type}:${effectiveInput.tmdbId}:${effectiveInput.season ?? 0}:${effectiveInput.episode ?? 0}:${effectiveInput.durationMs ?? 0}`;
  for (let attempt = 0; attempt < 8; attempt++) {
    const locked = await runLocked<{ result: SkipMarkersResult }>(lockKey, async (client) => {
      const state = await readSkipState(client, effectiveInput);
      if (mode.mode === "auto") {
        if (hasStoredMarkers(state)) {
          const entries = legacyEntries(state);
          const needsRefresh = DEFAULT_SKIP_PROVIDERS.some((provider) => providerNeedsRefresh(provider, entries, effectiveInput, state.meta));
          if (!needsRefresh) return { result: cachedAutoResult(state, entries, effectiveInput.durationMs) };
        }
        return { result: await fetchAutoSkipMarkers(client, effectiveInput, state) };
      }
      const cached = cachedExplicitResult(mode.providers, state, effectiveInput);
      if (cached) return { result: cached };
      return { result: await fetchExplicitSkipMarkers(client, effectiveInput, mode.providers, state) };
    });
    if (locked) return locked.result;

    await sleep(150 + attempt * 50);
    const state = await withClient((client) => readSkipState(client, effectiveInput));
    if (mode.mode === "auto") {
      if (hasStoredMarkers(state)) {
        const entries = legacyEntries(state);
        const needsRefresh = DEFAULT_SKIP_PROVIDERS.some((provider) => providerNeedsRefresh(provider, entries, effectiveInput, state.meta));
        if (!needsRefresh) return cachedAutoResult(state, entries, effectiveInput.durationMs);
      }
    } else {
      const cached = cachedExplicitResult(mode.providers, state, effectiveInput);
      if (cached) return cached;
    }
  }

  const state = await withClient((client) => readSkipState(client, effectiveInput));
  return fallbackResult(mode, state, effectiveInput.durationMs);
}

export interface SeasonSkipMarkersItem {
  episodeNumber: number;
  markers: NormalizedSkipMarkers | null;
  variants: SkipVariant[];
  providers: Partial<Record<SkipProvider, SkipProviderStatus>>;
  sources: Record<SkipSegment, SkipProvider | null> | null;
  flags: SkipFlags;
  updatedAt: Date | null;
  stale: boolean;
  resolved: { season: number; episode: number } | null;
  providerData: SkipProviderData[];
  status: SkipResultStatus;
  retryAfter: number | null;
}

export interface SeasonSkipMarkersResult {
  items: SeasonSkipMarkersItem[];
  meta: {
    count: number;
    requested: number;
    durationMs: number | null;
    refreshed: boolean;
  };
}

function syntheticCut(entry: SkipProviderEntry): SkipCut[] {
  if (!entry.markers) return [];
  return [{
    durationMs: entry.durationMs ?? null,
    markers: entry.markers,
    variants: entry.variants ?? [],
    flags: entry.flags ?? emptySkipFlags(),
    confidence: entry.confidence ?? null,
    sourceUpdatedAt: entry.sourceUpdatedAt ?? null,
    updatedAt: entry.updatedAt,
    exact: entry.exact,
  }];
}

export function providerDataFromEntries(
  entries: Partial<Record<SkipProvider, SkipProviderEntry>>,
  requested: readonly SkipProvider[],
  durationMs?: number | null,
): SkipProviderData[] {
  return requested.map((provider) => {
    const entry = entries[provider];
    const done = entry?.status === "done";
    const cuts = done && entry?.cuts?.length ? entry.cuts : done && entry ? syntheticCut(entry) : [];
    const selected = done && entry ? selectSkipCut(entry, durationMs) : null;
    return {
      provider,
      name: SKIP_PROVIDER_NAMES[provider],
      url: SKIP_PROVIDER_URLS[provider],
      status: entry?.status ?? "skipped",
      updatedAt: selected?.updatedAt ?? entry?.updatedAt ?? maxDate(cuts.map((cut) => cut.updatedAt)),
      sourceUpdatedAt: selected?.sourceUpdatedAt ?? entry?.sourceUpdatedAt ?? maxDate(cuts.map((cut) => cut.sourceUpdatedAt)),
      markers: done ? selected?.markers ?? entry?.markers ?? null : null,
      flags: selected?.flags ?? entry?.flags ?? emptySkipFlags(),
      cuts,
      selectedDurationMs: durationMs ?? null,
      retryAfter: entry?.retryAfter ?? null,
    };
  });
}

async function readCachedSkipMarkers(
  input: IntroDbInput,
  mode: SkipProvidersMode,
): Promise<{
  result: SkipMarkersResult;
  entries: Partial<Record<SkipProvider, SkipProviderEntry>>;
}> {
  const state = await withClient((client) => readSkipState(client, input));
  const entries = legacyEntries(state);
  const requested = mode.mode === "auto" ? DEFAULT_SKIP_PROVIDERS : mode.providers;
  const result = mode.mode === "auto"
    ? buildMergedResult(DEFAULT_SKIP_PROVIDERS, entries, input.durationMs)
    : buildExplicitResult(mode.providers, entries, input.durationMs);
  const withStoredFallback = !result.markers && hasStoredMarkers(state)
    ? resultFromStoredRow(state.row!, entries)
    : result;
  const stale = requested.some((provider) => {
    const entry = entries[provider];
    return Boolean(entry) && shouldFetchSkipProvider(entry, state.meta);
  });
  return { result: { ...withStoredFallback, stale }, entries };
}

async function virtualSeasonEpisodeNumbers(tmdbId: number, season: number): Promise<number[]> {
  const tvdb = await query<{ tvdb_id: number }>(
    `SELECT tvdb_id FROM anime_mappings
     WHERE tmdb_id=$1 AND media_type='tv' AND tvdb_id IS NOT NULL
     ORDER BY season_number NULLS LAST LIMIT 1`,
    [tmdbId],
  );
  const tvdbId = tvdb.rows[0]?.tvdb_id;
  if (tvdbId) {
    const xem = await query<{ max_episode: number | null }>(
      `SELECT max(episode_number) AS max_episode FROM xem_episode_mappings
       WHERE tvdb_id=$1 AND season_number=$2`,
      [tvdbId, season],
    );
    const maxEpisode = xem.rows[0]?.max_episode;
    if (typeof maxEpisode === "number" && maxEpisode > 0) {
      return Array.from({ length: maxEpisode }, (_, index) => index + 1);
    }
  }

  const mappings = await query<{ episode_offset: number }>(
    `SELECT DISTINCT season_number, episode_offset FROM anime_mappings
     WHERE tmdb_id=$1 AND media_type='tv' AND season_number IS NOT NULL
     ORDER BY season_number, episode_offset`,
    [tmdbId],
  );
  const offsets = [...new Set(mappings.rows.map((row) => row.episode_offset))].sort((left, right) => left - right);
  const offset = offsets[season - 1];
  const next = offsets[season];
  if (offset === undefined) return [];
  if (next !== undefined) {
    const count = next - offset;
    return count > 0 ? Array.from({ length: count }, (_, index) => index + 1) : [];
  }
  const firstSeason = await query<{ episode_count: number | null }>(
    `SELECT episode_count FROM seasons WHERE tmdb_id=$1 AND media_type='tv' ORDER BY season_number LIMIT 1`,
    [tmdbId],
  );
  const total = firstSeason.rows[0]?.episode_count ?? 0;
  const count = total - offset;
  return count > 0 ? Array.from({ length: count }, (_, index) => index + 1) : [];
}

export async function getSeasonSkipMarkers(
  tmdbId: number,
  season: number,
  options: {
    mode: SkipProvidersMode;
    episodes?: number[] | null;
    durationMs?: number | null;
    refresh?: boolean;
    limit?: number;
  },
): Promise<SeasonSkipMarkersResult> {
  const [episodeRows, titleRow] = await Promise.all([
    query<{ episode_number: number }>(
      `SELECT e.episode_number FROM episodes e
       JOIN seasons s ON s.id=e.season_id
       WHERE s.tmdb_id=$1 AND s.media_type='tv' AND s.season_number=$2
       ORDER BY e.episode_number`,
      [tmdbId, season],
    ),
    query<{ imdb_id: string | null }>(
      "SELECT imdb_id FROM titles WHERE id=$1 AND media_type='tv'",
      [tmdbId],
    ),
  ]);
  const imdbId = titleRow.rows[0]?.imdb_id ?? null;
  const realEpisodes = episodeRows.rows.map((row) => row.episode_number);
  const virtual = realEpisodes.length === 0;
  const allEpisodes = virtual ? await virtualSeasonEpisodeNumbers(tmdbId, season) : realEpisodes;
  const requested = options.episodes && options.episodes.length > 0
    ? allEpisodes.filter((episode) => options.episodes!.includes(episode))
    : allEpisodes;
  const limit = Math.min(500, Math.max(1, options.limit ?? 500));
  const selected = requested.slice(0, limit);
  const requestedProviders = options.mode.mode === "auto" ? DEFAULT_SKIP_PROVIDERS : options.mode.providers;
  const refresh = options.refresh === true;

  const processEpisode = async (episodeNumber: number): Promise<SeasonSkipMarkersItem> => {
    const resolved = virtual
      ? await resolveSkipEpisode(tmdbId, season, episodeNumber)
      : { season, episode: episodeNumber, virtual: false };
    const input: IntroDbInput = {
      tmdbId,
      type: "tv",
      season: resolved.season,
      episode: resolved.episode,
      imdbId,
      durationMs: options.durationMs ?? null,
    };
    if (refresh) await getOrFetchSkipMarkers(input, options.mode);
    const { result, entries } = await readCachedSkipMarkers(input, options.mode);
    return {
      episodeNumber,
      markers: result.markers,
      variants: result.variants,
      providers: result.providers,
      sources: result.sources,
      flags: result.flags,
      updatedAt: result.updatedAt,
      stale: result.stale,
      resolved: resolved.virtual ? { season: resolved.season, episode: resolved.episode } : null,
      providerData: providerDataFromEntries(entries, requestedProviders, options.durationMs),
      status: result.status,
      retryAfter: result.retryAfter,
    };
  };

  const items: SeasonSkipMarkersItem[] = [];
  for (let index = 0; index < selected.length; index += 4) {
    const chunk = selected.slice(index, index + 4);
    items.push(...await Promise.all(chunk.map(processEpisode)));
  }

  return {
    items,
    meta: {
      count: items.length,
      requested: requested.length,
      durationMs: options.durationMs ?? null,
      refreshed: refresh,
    },
  };
}

const omdbLimiter = new TokenBucketLimiter(10);

interface OmdbRating {
  Source: string;
  Value: string;
}

interface OmdbResponse {
  Response?: string;
  Error?: string;
  Ratings?: OmdbRating[];
}

export function omdbRateLimitExpired(updatedAt: string | Date | null | undefined, now = Date.now()): boolean {
  if (!updatedAt) return true;
  const timestamp = updatedAt instanceof Date ? updatedAt.getTime() : Date.parse(updatedAt);
  return !Number.isFinite(timestamp) || now - timestamp >= omdbRateLimitCooldownMs;
}

export async function enrichTitleOmdb(row: TitleRow): Promise<TitleRow> {
  const key = process.env.OMDB_API_KEY?.trim();
  const imdbId = row.imdb_id;
  if (!enabled || !key || !imdbId || !imdbId.startsWith("tt")) return row;
  if (row.omdb_ratings && row.omdb_ratings.length > 0) return row;
  if (["done", "not_found", "ignored", "processing"].includes(row.omdb_status ?? "")) return row;
  if (row.omdb_status === "rate_limited" && !omdbRateLimitExpired(row.updated_at)) return row;
  if (Date.now() < omdbLazyBudgetExhaustedUntil) return row;
  if (!(await getAvailableProviderKey("omdb", [key]))) return row;

  const lockKey = `omdb:details:${imdbId}`;
  const ratings = await runLocked<OmdbRating[]>(lockKey, async (client) => {
    try {
      const current = await client.query<{ omdb_ratings: OmdbRating[] | null; omdb_status: string | null; updated_at: string | null }>(
        "SELECT omdb_ratings, omdb_status, updated_at FROM titles WHERE id=$1 AND media_type=$2",
        [row.id, row.media_type],
      );
      const stored = current.rows[0];
      if (stored?.omdb_ratings && stored.omdb_ratings.length > 0) return stored.omdb_ratings;
      if (["done", "not_found", "ignored", "processing"].includes(stored?.omdb_status ?? "")) return null;
      if (stored?.omdb_status === "rate_limited" && !omdbRateLimitExpired(stored.updated_at)) return null;
      if (Date.now() < omdbLazyBudgetExhaustedUntil) return null;
      if (!(await getAvailableProviderKey("omdb", [key]))) return null;

      await omdbLimiter.acquire();
      const reservation = await reserveProviderRequest("omdb:lazy", { dailyLimit: omdbLazyDailyLimit });
      if (reservation !== "ok") {
        omdbLazyBudgetExhaustedUntil = Date.now() + secondsUntilUtcMidnight() * 1000;
        if (Date.now() - omdbLazyBudgetWarnedAt > 3_600_000) {
          console.warn("[lazy-enrichment] OMDb daily lazy budget exhausted");
          omdbLazyBudgetWarnedAt = Date.now();
        }
        return null;
      }
      const apiBaseUrl = apiBase(process.env.OMDB_API_BASE);
      const url = `${apiBaseUrl}/?apikey=${encodeURIComponent(key)}&i=${encodeURIComponent(imdbId)}`;
      const response = await fetch(url, { signal: enrichTimeoutSignal() });

      if (response.status === 401 || response.status === 402 || response.status === 403 || response.status === 429) {
        console.warn(`[lazy-enrichment] OMDb rate limit or key error: HTTP ${response.status}`);
        await markProviderKeyCooldown("omdb", key, omdbKeyCooldownSec, "rate_limited");
        await client.query("UPDATE titles SET omdb_status='rate_limited', updated_at=NOW() WHERE id=$1 AND media_type=$2", [row.id, row.media_type]);
        return null;
      }
      if (response.status !== 200) throw new Error(`OMDb HTTP ${response.status}`);

      const data = await response.json() as OmdbResponse;
      if (data.Response === "False") {
        if (data.Error && data.Error.toLowerCase().includes("limit")) {
          console.warn("[lazy-enrichment] OMDb rate limit reached:", data.Error);
          await markProviderKeyCooldown("omdb", key, omdbKeyCooldownSec, "rate_limited");
          await client.query("UPDATE titles SET omdb_status='rate_limited', updated_at=NOW() WHERE id=$1 AND media_type=$2", [row.id, row.media_type]);
          return null;
        }
        await client.query("UPDATE titles SET omdb_status='not_found' WHERE id=$1 AND media_type=$2", [row.id, row.media_type]);
        return null;
      }

      const rawRatings = Array.isArray(data.Ratings) ? data.Ratings : [];
      const ratingsList = rawRatings.filter((item) => item && item.Source !== "Internet Movie Database");
      await client.query(
        "UPDATE titles SET omdb_ratings=$1::jsonb, omdb_status='done' WHERE id=$2 AND media_type=$3",
        [JSON.stringify(ratingsList), row.id, row.media_type],
      );
      return ratingsList;
    } catch (cause) {
      console.warn("[lazy-enrichment] OMDb request failed", cause);
      return null;
    }
  });

  return ratings ? { ...row, omdb_ratings: ratings, omdb_status: "done" } : row;
}
