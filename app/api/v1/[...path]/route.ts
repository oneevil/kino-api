import { NextRequest, NextResponse } from "next/server";
import { createHash, randomUUID } from "node:crypto";
import { query, queryPrepared } from "@/lib/db";
import { authorize, error, finiteNumber, integer, isMasterApiKey, json, splitList } from "@/lib/http";
import { enrichTitleImages, enrichTitleOmdb, getOrFetchSkipMarkers, getSeasonSkipMarkers, parseSkipProviders, resolveSkipEpisode } from "@/lib/lazy-cache";
import type { SkipProviderData } from "@/lib/skip-markers";
import { type MediaType, type TitleRow, type SceneSeasonTitles, type AnimeFillerType, titleResource } from "@/lib/types";
import { checkIpRateLimit, extractClientIp } from "@/lib/rate-limit";
import { memoizeAsync } from "@/lib/memoize";
import { countryCodeForName, genreNamesForDb, labelLocale, localeKey, localizeCountry, localizeCountryCode, localizeGenre, requestLocale, type RequestLocale } from "@/lib/localization";
import { decodeRecommendationCache, encodeRecommendationCache, isLegacyRecommendationCache, mergeCachedRecommendationResources, type CachedRecommendation } from "@/lib/recommendation-cache";
import { buildRecommendationQuery } from "@/lib/recommendation-query";
import { readSharedCache, readSharedCacheAny, withSharedSingleflight, writeSharedCache } from "@/lib/shared-cache";
import { reserveProviderRequest } from "@/lib/provider-quota";
import { kpLazyAllowedForIp, kpLazyDailyLimit } from "@/lib/kp-lazy";
import { cachedEndpoint } from "@/lib/endpoint-cache";
import { buildTitleSearchQuery, escapeLike } from "@/lib/title-search";
import { buildDirectBatchQuery, directBatchId, isDirectBatchSource, type DirectBatchRow } from "@/lib/title-batch";
import { countryFilterClause, minVotesClause, parseMinVotes } from "@/lib/title-filters";
import { creditsKey, groupCredits, type TitleCreditRow } from "@/lib/credits";
import { applyExternalCollectionIds, applyLocalCollectionIds, collectionCard, collectionPayloadMeta, resolveCollection, type CollectionCard, type CollectionPayload, type ExternalCollectionIds } from "@/lib/collections";
import { TMDB_LISTS, buildTmdbCollectionPayload, mergeTmdbCard, resolveTmdbList, tmdbCollectionAlias, tmdbListCard, type TmdbCard, type TmdbCollectionPayload, type TmdbLocalOverlay } from "@/lib/tmdb-collections";
import { attachLocalRelationIds, boxOfficeForTitle, capActorCredits, cleanFactText, dedupeVideos, filterRelations, kpStaffPosterUrl, mergeStaffAndCredits, parseKpPerson, personResource, premieresForTitle, relationCounts, richIncludeValues, richMetadataForTitle, type KpPersonRow, type KpRelation, type RichMetadataRow } from "@/lib/rich-metadata";
import { parseView, projectPayload, viewKindForPath, viewSupportsInclude } from "@/lib/resource-views";
import { applySync, syncAuthorized, syncManifest, syncSchema } from "@/lib/database-sync";
import { catalogSyncAuthorized, catalogSyncFile, catalogSyncManifest, catalogSyncServerEnabled, catalogSyncVersion } from "@/lib/catalog-sync";
import { extractKeyPrefix, normalizeEndpoint, recordApiMetric } from "@/lib/metrics";

export const dynamic = "force-dynamic";

const titleColumns = `i.id, i.media_type, i.title_ru, i.title_en, i.original_title,
  i.overview_ru, i.overview_en, i.tagline_ru, i.tagline_en, i.short_description_ru,
  i.year, i.release_date, i.runtime, i.genres_ru, i.countries_ru, i.country_codes, i.age_rating,
  i.rating_tmdb, i.votes_tmdb, i.rating_kp, i.votes_kp, i.rating_imdb, i.votes_imdb,
  i.tmdb_poster_path, i.tmdb_backdrop_path, i.apbugall_poster_path, i.cover_url, i.logo_url,
  i.tmdb_posters, i.tmdb_backdrops, i.kp_images, i.kp_stills, i.budget, i.revenue, i.popularity,
  i.voiceovers, i.trailer_key_ru, i.trailer_key_en, i.kp_id, i.kp_year, to_char(i.kp_release_date, 'YYYY-MM-DD') AS kp_release_date, i.kp_status, i.mapping_status, i.mapping_conflict, i.imdb_id, i.status,
  i.updated_at, i.shikimori_id, i.myanimelist_id, i.rating_shikimori, i.rating_mal,
  i.anime_genres_ru, i.anime_studios, i.omdb_ratings, i.omdb_status,
  i.rating_mpaa, i.kp_age_rating, i.has_imax, i.has_3d, i.editor_annotation, i.production_status,
  i.start_year, i.end_year, i.completed, i.reviews_count, i.rating_good_review,
  i.rating_good_review_votes, i.rating_rf_critics, i.votes_rf_critics, i.kp_hd_id,
  to_char(i.kp_premiere_world, 'YYYY-MM-DD') AS kp_premiere_world,
  to_char(i.kp_premiere_ru, 'YYYY-MM-DD') AS kp_premiere_ru,
  to_char(i.kp_premiere_digital, 'YYYY-MM-DD') AS kp_premiere_digital,
  to_char(i.kp_premiere_dvd, 'YYYY-MM-DD') AS kp_premiere_dvd,
  to_char(i.kp_premiere_bluray, 'YYYY-MM-DD') AS kp_premiere_bluray,
  i.kp_distributors, i.kp_details_checked_at, i.tmdb_release_dates,
  i.tmdb_collection, i.production_companies, i.networks, i.spoken_languages,
  i.original_language, i.keywords, i.creators`;

const RECOMMENDATION_SCORING = "genre+people+ratings+type+year+country+popularity";
const richFamilies = new Set(["facts", "awards", "box-office", "premieres", "relations", "videos", "staff"]);
const CREDITS_ACTOR_LIMIT = 40;

// Short in-process circuit breaker. Durable collection rows already serve a
// stale page; this only avoids paying the upstream timeout for pages that have
// never been fetched yet.
const collectionFailureUntil = new Map<string, number>();

type DirectIdentifierSource = "tmdb" | "kinopoisk" | "imdb" | "shikimori" | "myanimelist";
const identifierFields: Record<DirectIdentifierSource, string> = {
  tmdb: "i.id", kinopoisk: "i.kp_id", imdb: "i.imdb_id",
  shikimori: "i.shikimori_id", myanimelist: "i.myanimelist_id",
};

type IdentifierSource = DirectIdentifierSource | "tvdb" | "anidb" | "anilist";
const allIdentifierSources = new Set<string>([
  "tmdb", "kinopoisk", "imdb", "shikimori", "myanimelist", "tvdb", "anidb", "anilist",
]);

function identifierSource(value: string): IdentifierSource | null {
  return allIdentifierSources.has(value) ? value as IdentifierSource : null;
}

async function resolveTitle(source: IdentifierSource, rawId: string, requestedType?: string | null) {
  if (source === "imdb" && !/^tt\d{5,12}$/i.test(rawId)) return null;
  const cleanId = source === "kinopoisk" ? rawId.replace(/^kp_?/i, "") : rawId;
  const numericId = source === "imdb" ? rawId.toLowerCase() : id(cleanId);
  if (!numericId) return null;
  const type = requestedType ? mediaType(requestedType) : null;
  if (source === "tmdb" && !type) return null;

  if (source in identifierFields) {
    const directSource = source as DirectIdentifierSource;
    const values: unknown[] = [numericId];
    const typeClause = type ? ` AND i.media_type=$2` : "";
    if (type) values.push(type);
    const result = await query<{ id: number; media_type: MediaType; imdb_id: string | null }>(
      `SELECT i.id,i.media_type,i.imdb_id FROM titles i
       WHERE ${identifierFields[directSource]}=$1${typeClause}
         AND i.tmdb_status <> 'failed'
       ORDER BY i.popularity DESC NULLS LAST LIMIT 1`, values,
    );
    if (result.rows[0]) return result.rows[0];

    // IMDb sometimes keeps a second, older ID for the same title and redirects
    // it on imdb.com.  Trackers often link that old ID.  Resolve it through the
    // small alias table before giving up.
    if (source === "imdb") {
      const alias = await query<{ new_id: string }>(
        `WITH RECURSIVE chain AS (
           SELECT new_id, 1 AS depth FROM imdb_id_aliases WHERE old_id=$1
           UNION ALL
           SELECT a.new_id, c.depth + 1
           FROM imdb_id_aliases a JOIN chain c ON a.old_id = c.new_id
           WHERE c.depth < 4
         )
         SELECT new_id FROM chain LIMIT 1`,
        [numericId],
      );
      const aliasedId = alias.rows[0]?.new_id;
      if (aliasedId) {
        const aliasValues: unknown[] = [aliasedId];
        const aliasTypeClause = type ? " AND i.media_type=$2" : "";
        if (type) aliasValues.push(type);
        const aliased = await query<{ id: number; media_type: MediaType; imdb_id: string | null }>(
          `SELECT i.id,i.media_type,i.imdb_id FROM titles i
           WHERE i.imdb_id=$1${aliasTypeClause}
             AND i.tmdb_status <> 'failed'
           ORDER BY i.popularity DESC NULLS LAST LIMIT 1`, aliasValues,
        );
        if (aliased.rows[0]) return aliased.rows[0];
      }
    }
  }

  const animeMappingColumnMap: Partial<Record<IdentifierSource, string>> = {
    myanimelist: "m.mal_id",
    tvdb: "m.tvdb_id",
    anidb: "m.anidb_id",
    anilist: "m.anilist_id",
  };
  const mappingCol = animeMappingColumnMap[source];
  if (mappingCol) {
    const mappingValues: unknown[] = [numericId];
    const mappingTypeClause = type ? ` AND m.media_type=$2` : "";
    if (type) mappingValues.push(type);
    const mappingResult = await query<{ id: number; media_type: MediaType; imdb_id: string | null }>(
      `SELECT i.id, i.media_type, i.imdb_id
       FROM anime_mappings m
       JOIN titles i ON i.id = m.tmdb_id AND i.media_type = m.media_type
       WHERE ${mappingCol} = $1${mappingTypeClause}
         AND i.tmdb_status <> 'failed'
       ORDER BY i.popularity DESC NULLS LAST LIMIT 1`, mappingValues,
    );
    if (mappingResult.rows[0]) return mappingResult.rows[0];
  }

  return null;
}

function mediaType(value: string): MediaType | null {
  return value === "movie" || value === "tv" ? value : null;
}

function id(value: string) {
  const parsed = Number(value);
  return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : null;
}

function pagination(request: NextRequest) {
  const limit = integer(request.nextUrl.searchParams.get("limit"), 24, 1, 100);
  const page = integer(request.nextUrl.searchParams.get("page"), 1, 1, 1_000);
  return { limit, page, offset: (page - 1) * limit };
}

function meta(page: number, limit: number, count: number, hasNext = count === limit) {
  return { page, limit, count, hasNext };
}

function validDate(value: string | null) {
  if (!value || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
  const parsed = new Date(`${value}T00:00:00.000Z`);
  return Number.isNaN(parsed.getTime()) ? null : value;
}

function encodeCursor(value: unknown) {
  return Buffer.from(JSON.stringify(value)).toString("base64url");
}

function decodeCursor(value: string | null): { updatedAt: string; id: number; type: MediaType } | null {
  if (!value) return null;
  try {
    const parsed = JSON.parse(Buffer.from(value, "base64url").toString("utf8")) as Record<string, unknown>;
    const parsedId = id(String(parsed.id ?? ""));
    const type = mediaType(String(parsed.type ?? ""));
    const updatedAt = String(parsed.updatedAt ?? "");
    if (!parsedId || !type || Number.isNaN(Date.parse(updatedAt))) return null;
    return { updatedAt, id: parsedId, type };
  } catch { return null; }
}

// a genre set's "rare?" answer; bounded: genre= is free text, each unknown value would stay for ever
const rareGenreCache = new Map<string, boolean>();
const RARE_GENRE_CACHE_MAX = 256;

async function listTitles(request: NextRequest) {
  const { limit, page, offset } = pagination(request);
  const locale = requestLocale(request);
  const search = request.nextUrl.searchParams;
  const values: unknown[] = [];
  const where = ["i.tmdb_status IN ('done', 'ignored') AND (i.id > 0 OR i.kp_id IS NOT NULL)"];
  let genreCte = "";
  let fromClause = "titles i";
  const add = (fragment: string, value: unknown) => { values.push(value); where.push(fragment.replace("?", `$${values.length}`)); };
  const type = search.get("type");
  if (type && !mediaType(type)) return error(400, "INVALID_REQUEST", "type must be movie or tv");
  if (type) add("i.media_type = ?", type);
  for (const [name, operator] of [["year", "="], ["yearFrom", ">="], ["yearTo", "<="]] as const) {
    const raw = search.get(name);
    if (raw !== null) {
      const value = finiteNumber(raw, { min: 1870, max: 2200 });
      if (value === null || !Number.isInteger(value)) return error(400, "INVALID_REQUEST", `${name} must be a valid year`);
      add(`i.year ${operator} ?`, value);
    }
  }
  if (search.get("genre")) {
    const value = search.get("genre")?.trim();
    if (value && value.length > 200) return error(400, "INVALID_REQUEST", "genre is too long");
    if (value) {
      const names = genreNamesForDb(value).map((name) => name.toLowerCase());
      if (names.length) {
        const key = names.join("|");
        let rare = rareGenreCache.get(key);
        if (rare === undefined) {
          // Sample at most 5001 matching ids through the GIN index. This is
          // ~0.4 ms for a rare genre and ~90 ms once for a common one; the
          // answer is cached per process because the genre set is tiny.
          const sampled = await query<{ n: string }>(
            `SELECT count(*)::text AS n FROM (
               SELECT 1 FROM titles g
               WHERE g.tmdb_status IN ('done', 'ignored')
                 AND g.genres_ru IS NOT NULL
                 AND string_to_array(lower(replace(g.genres_ru, ', ', ',')), ',') && $1::text[]
               LIMIT 5001
             ) sample`,
            [names],
          );
          rare = Number(sampled.rows[0]?.n ?? 0) <= 5_000;
          if (rareGenreCache.size >= RARE_GENRE_CACHE_MAX) {
            const oldest = rareGenreCache.keys().next().value;
            if (oldest !== undefined) rareGenreCache.delete(oldest);
          }
          rareGenreCache.set(key, rare);
        }
        const genreParam = `$${values.length + 1}`;
        values.push(names);
        if (rare) {
          // Force the GIN path for rare genres: with ORDER BY popularity and
          // LIMIT, the planner otherwise walks the popularity index and
          // filters ~1M rows.
          genreCte = `WITH genre_ids AS MATERIALIZED (
            SELECT g.id, g.media_type FROM titles g
            WHERE g.tmdb_status IN ('done', 'ignored')
              AND g.genres_ru IS NOT NULL
              AND string_to_array(lower(replace(g.genres_ru, ', ', ',')), ',') && ${genreParam}::text[]
          ) `;
          fromClause = "titles i JOIN genre_ids gf ON gf.id=i.id AND gf.media_type=i.media_type";
        } else {
          where.push(`i.genres_ru IS NOT NULL AND string_to_array(lower(replace(i.genres_ru, ', ', ',')), ',') && ${genreParam}::text[]`);
        }
      }
    }
  }
  if (search.get("country")) {
    const value = search.get("country")?.trim();
    if (value) {
      const code = countryCodeForName(value, locale);
      const names = [value];
      if (code) {
        const russian = localizeCountryCode(code, { requested: "ru", language: "ru" });
        if (russian && russian !== value) names.push(russian);
      }
      values.push(names);
      const namesParam = `$${values.length}`;
      let codeParam: string | null = null;
      if (code) {
        values.push(code);
        codeParam = `$${values.length}`;
      }
      where.push(countryFilterClause(namesParam, codeParam));
    }
  }
  if (search.get("minRating") !== null) {
    const rating = finiteNumber(search.get("minRating"), { min: 0, max: 10 });
    if (rating === null) return error(400, "INVALID_REQUEST", "minRating must be between 0 and 10");
    add("GREATEST(COALESCE(i.rating_kp,0), COALESCE(i.rating_imdb,0), COALESCE(i.rating_tmdb,0)) >= ?", rating);
  }
  const sortName = search.get("sort") ?? "popularity";
  const rawMinVotes = search.get("minVotes");
  if (rawMinVotes !== null) {
    const minVotes = parseMinVotes(rawMinVotes);
    if (minVotes === null || minVotes === undefined) {
      return error(400, "INVALID_REQUEST", "minVotes must be an integer between 0 and 10000000");
    }
    values.push(minVotes);
    where.push(minVotesClause(`$${values.length}`, sortName));
  }
  const sortMap: Record<string, string> = {
    popularity: "i.popularity", year: "i.year", updated: "i.updated_at",
    tmdb: "i.rating_tmdb", kinopoisk: "i.rating_kp", imdb: "i.rating_imdb",
  };
  const sort = sortMap[sortName] ?? sortMap.popularity;
  const direction = search.get("order") === "asc" ? "ASC" : "DESC";
  values.push(limit + 1, offset);
  const resultRows = await memoizeAsync(`titles:list:${search.toString()}`, 15_000, async () => {
    const result = await query<TitleRow>(
      `${genreCte}SELECT ${titleColumns} FROM ${fromClause} WHERE ${where.join(" AND ")}
       ORDER BY ${sort} ${direction} NULLS LAST, i.id ASC LIMIT $${values.length - 1} OFFSET $${values.length}`,
      values,
    );
    return result.rows;
  });
  const rows = resultRows.slice(0, limit);
  return json({ data: rows.map((row) => titleResource(row, new Set(), locale)), meta: meta(page, limit, rows.length, resultRows.length > limit) });
}

async function searchTitles(request: NextRequest) {
  const term = request.nextUrl.searchParams.get("q")?.trim();
  const locale = requestLocale(request);
  if (!term || term.length < 2 || term.length > 100) return error(400, "INVALID_REQUEST", "Parameter q must contain from 2 to 100 characters");
  const { limit, page, offset } = pagination(request);
  const typeValue = request.nextUrl.searchParams.get("type");
  const type = typeValue ? mediaType(typeValue) : null;
  if (typeValue && !type) return error(400, "INVALID_REQUEST", "type must be movie or tv");
  const exactValue = request.nextUrl.searchParams.get("exact");
  if (exactValue !== null && exactValue !== "true" && exactValue !== "false") {
    return error(400, "INVALID_REQUEST", "exact must be true or false");
  }
  const searchQuery = buildTitleSearchQuery({
    columns: titleColumns, term, rawYear: request.nextUrl.searchParams.get("year"), type,
    exact: exactValue === "true", thePrefix: exactValue !== "true", limit, offset,
  });
  if (!searchQuery) return error(400, "INVALID_REQUEST", "year must be a valid year");
  const result = await query<TitleRow>(searchQuery.text, searchQuery.values);
  const rows = result.rows.slice(0, limit);
  return json({ data: rows.map((row) => titleResource(row, new Set(), locale)), meta: meta(page, limit, rows.length, result.rows.length > limit) });
}

async function latestTitles(request: NextRequest) {
  const { limit } = pagination(request);
  const locale = requestLocale(request);
  const result = await query<TitleRow>(
    `SELECT ${titleColumns} FROM titles i WHERE i.tmdb_status IN ('done', 'ignored')
       AND i.release_date IS NOT NULL AND i.release_date <= to_char(CURRENT_DATE, 'YYYY-MM-DD')
     ORDER BY i.release_date DESC, i.popularity DESC NULLS LAST LIMIT $1`, [limit],
  );
  return json({ data: result.rows.map((row) => titleResource(row, new Set(), locale)), meta: { limit, count: result.rowCount ?? 0 } });
}

async function animeTitles(request: NextRequest) {
  const { limit, page, offset } = pagination(request);
  const locale = requestLocale(request);
  const rows = await memoizeAsync(`titles:anime:${limit}:${page}`, 60_000, async () => {
    const result = await query<TitleRow>(
      `WITH candidates AS (
         SELECT i.id, i.media_type FROM titles i
         WHERE i.tmdb_status='done' AND i.shikimori_id IS NOT NULL
         UNION
         SELECT i.id, i.media_type FROM titles i
         WHERE i.tmdb_status='done' AND i.myanimelist_id IS NOT NULL
         UNION
         SELECT i.id, i.media_type FROM anime_mappings am
         JOIN titles i ON i.id=am.tmdb_id AND i.media_type=am.media_type
         WHERE i.tmdb_status='done'
       )
       SELECT ${titleColumns} FROM titles i
       JOIN candidates c ON c.id=i.id AND c.media_type=i.media_type
       ORDER BY GREATEST(COALESCE(i.rating_shikimori,0),COALESCE(i.rating_mal,0),COALESCE(i.popularity/10,0)) DESC NULLS LAST, i.id ASC
       LIMIT $1 OFFSET $2`, [limit + 1, offset],
    );
    return result.rows;
  });
  const visible = rows.slice(0, limit);
  return json({ data: visible.map((row) => titleResource(row, new Set(), locale)), meta: meta(page, limit, visible.length, rows.length > limit) });
}

const titleInFlight = new Map<string, Promise<Response>>();

async function getTitle(request: NextRequest, type: MediaType, tmdbId: number) {
  const includeKey = [...new Set(splitList(request.nextUrl.searchParams.get("include")))].sort().join(",") || "base";
  const locale = requestLocale(request);
  const cacheKey = `title:${type}:${tmdbId}:${includeKey}:${localeKey(locale)}`;
  const cached = await readSharedCache<{ data: unknown; meta: unknown }>(cacheKey, "title");
  if (cached) return json(cached);
  // Deduplicate concurrent cold cards in one replica. Without this, five
  // parallel requests performed five OMDb/KP enrichments and five cache writes.
  const pending = titleInFlight.get(cacheKey);
  if (pending) return (await pending).clone();
  const promise = (async () => {
    const result = await queryPrepared<TitleRow>("title-by-tmdb", `SELECT ${titleColumns} FROM titles i WHERE i.id=$1 AND i.media_type=$2`, [tmdbId, type]);
    if (!result.rows[0]) return error(404, "NOT_FOUND", "Title not found");
    const response = await titleResponse(request, result.rows[0], locale);
    if (response.ok) {
      const payload = await response.clone().json();
      await writeSharedCache(cacheKey, "title", payload, 21600);
    }
    return response;
  })();
  titleInFlight.set(cacheKey, promise);
  try {
    return (await promise).clone();
  } finally {
    titleInFlight.delete(cacheKey);
  }
}

async function loadRichMetadata(itemId: number, mediaType: MediaType, kpId: number | null) {
  if (kpId == null) return null;
  const result = await query<RichMetadataRow>(
    `SELECT item_id, media_type, kp_id, facts, awards, box_office, distributions,
            relations, videos, staff, staff_total, updated_at
     FROM title_kp_rich WHERE item_id=$1 AND media_type=$2 AND kp_id=$3`,
    [itemId, mediaType, kpId],
  );
  return result.rows[0] ?? null;
}

async function loadRelationLocalIds(relations: readonly KpRelation[]) {
  const ids = [...new Set(
    relations.map((relation) => relation.kinopoiskId).filter((id) => Number.isInteger(id) && id > 0),
  )];
  if (!ids.length) return new Map<number, { id: number; imdb_id: string | null }>();
  const result = await query<{ kp_id: number; id: number; imdb_id: string | null }>(
    `SELECT kp_id,id,imdb_id FROM titles
     WHERE kp_id = ANY($1::bigint[]) AND id > 0`,
    [ids],
  );
  return new Map(result.rows.map((row) => [row.kp_id, row]));
}

async function titleResponse(request: NextRequest, title: TitleRow, locale = requestLocale(request)) {
  const include = new Set(splitList(request.nextUrl.searchParams.get("include")));
  const supported = new Set(["images", ...richIncludeValues]);
  const unsupported = [...include].filter((value) => !supported.has(value));
  if (unsupported.length) return error(400, "INVALID_REQUEST", `Unsupported include value: ${unsupported.join(", ")}`);
  const needsRich = [...include].some((value) => richIncludeValues.has(value));
  const kpRichId = title.mapping_status === null || title.mapping_status === "verified" ? title.kp_id : null;
  // Images and OMDb update independent columns; the rich families and staff
  // are also independent read-only queries. Run them in parallel so a cold
  // card waits for the slowest provider, not the sum of all of them.
  const [imageRow, omdbRow, richResult, staffCredits] = await Promise.all([
    include.has("images") ? enrichTitleImages(title) : Promise.resolve(title),
    enrichTitleOmdb(title),
    needsRich ? loadRichMetadata(title.id, title.media_type, kpRichId) : Promise.resolve(null),
    include.has("staff") ? creditsRows(title.id, title.media_type) : Promise.resolve([]),
  ]);
  let rich = richResult;
  if (rich && include.has("relations") && rich.relations?.length) {
    rich = { ...rich, relations: attachLocalRelationIds(rich.relations, await loadRelationLocalIds(rich.relations)) };
  }
  const row = {
    ...imageRow,
    ...(omdbRow.omdb_ratings
      ? { omdb_ratings: omdbRow.omdb_ratings, omdb_status: omdbRow.omdb_status }
      : {}),
  };
  return json({
    data: { ...titleResource(row, include, locale), ...richMetadataForTitle(row, rich, include, staffCredits) },
    meta: { included: [...include] },
  });
}

async function creditsRows(tmdbId: number, type: MediaType) {
  const result = await query<TitleCreditRow>(
    `SELECT id, name_ru, name_en, profile_path, birth_date,
            profession, character_ru, character_en, order_index, source
     FROM (
       SELECT p.id, p.name_ru,
          CASE WHEN p.name_en ~ '[А-Яа-яЁё]' THEN NULL ELSE p.name_en END AS name_en,
          p.profile_path, p.birth_date,
          mc.profession, mc.character_ru, mc.character_en, mc.order_index,
          'tmdb' AS source,
          row_number() OVER (PARTITION BY mc.profession ORDER BY mc.order_index NULLS LAST, mc.person_id) AS rn
       FROM movie_cast mc JOIN cast_crew p ON p.id=mc.person_id
       WHERE mc.movie_id=$1 AND mc.media_type=$2
     ) q
     WHERE q.profession <> 'actor' OR q.rn <= ${CREDITS_ACTOR_LIMIT}
     ORDER BY q.profession, q.order_index NULLS LAST`, [tmdbId, type],
  );
  return result.rows;
}

type KpStaffPayload = {
  staffId?: number;
  nameRu?: string | null;
  nameEn?: string | null;
  description?: string | null;
  posterUrl?: string | null;
  professionKey?: string | null;
};

/** KP-only cards have no movie_cast rows; expose their stored actors read-only. */
async function kinopoiskStaffCredits(tmdbId: number, type: MediaType): Promise<TitleCreditRow[]> {
  const result = await query<{ staff: KpStaffPayload[] | null }>(
    `SELECT r.staff
     FROM title_kp_rich r
     JOIN titles i ON i.id=r.item_id AND i.media_type=r.media_type
     WHERE r.item_id=$1 AND r.media_type=$2 AND i.kp_id IS NOT NULL`,
    [tmdbId, type],
  );
  const staff = result.rows[0]?.staff;
  if (!Array.isArray(staff)) return [];
  const rows: TitleCreditRow[] = [];
  for (const person of staff) {
    if (!Number.isInteger(person?.staffId) || person.staffId! <= 0) continue;
    if (person.professionKey !== "ACTOR") continue;
    const nameRu = person.nameRu && /[\u0400-\u04FF]/.test(person.nameRu) ? person.nameRu : null;
    const nameEn = person.nameEn && !/[\u0400-\u04FF]/.test(person.nameEn) ? person.nameEn : null;
    const description = person.description?.trim() || null;
    rows.push({
      movie_id: tmdbId,
      media_type: type,
      id: -person.staffId!,
      name_ru: nameRu,
      name_en: nameEn,
      profile_path: person.posterUrl ?? kpStaffPosterUrl(person.staffId),
      birth_date: null,
      profession: "actor",
      character_ru: description && /[\u0400-\u04FF]/.test(description) ? description : null,
      character_en: description && !/[\u0400-\u04FF]/.test(description) ? description : null,
      order_index: rows.length,
      source: "kinopoisk",
      kinopoiskId: person.staffId!,
    });
    if (rows.length >= CREDITS_ACTOR_LIMIT) break;
  }
  return rows;
}

async function credits(tmdbId: number, type: MediaType) {
  const payload = await cachedEndpoint(`credits:${type}:${tmdbId}`, "title", 43200, async () => {
    let rows = await creditsRows(tmdbId, type);
    if (!rows.length) rows = await kinopoiskStaffCredits(tmdbId, type);
    const data = rows.map(({ movie_id: _movieId, media_type: _mediaType, ...credit }) => credit);
    return { data, meta: { count: data.length } };
  });
  return json(payload);
}

async function kinopoiskPerson(request: NextRequest, kpPersonId: number) {
  const cached = await query<KpPersonRow>(
    `SELECT kp_person_id, name_ru, name_en, sex, web_url, poster_url, growth,
            to_char(birthday, 'YYYY-MM-DD') AS birthday,
            to_char(death, 'YYYY-MM-DD') AS death,
            age, birthplace, deathplace, spouses, has_awards, profession,
            facts, films, checked_at, updated_at
     FROM kp_persons WHERE kp_person_id=$1`,
    [kpPersonId],
  );
  const row = cached.rows[0];
  const refresh = request.nextUrl.searchParams.get("refresh") === "true" && isMasterApiKey(request);
  const checkedAt = row?.checked_at ? new Date(row.checked_at).getTime() : 0;
  const fresh = Boolean(row && Number.isFinite(checkedAt) && Date.now() - checkedAt < 30 * 24 * 60 * 60 * 1000);
  if (row && !refresh && fresh) {
    return json({ data: personResource(row), meta: { source: "kinopoisk", cached: true } });
  }
  const staleResponse = () => row
    ? json({ data: personResource(row), meta: { source: "kinopoisk", cached: true, stale: true } })
    : error(503, "UPSTREAM_UNAVAILABLE", "Kinopoisk person is temporarily unavailable");

  const key = process.env.KP_API_KEY!.trim();
  if (!key) return error(503, "UPSTREAM_UNAVAILABLE", "Kinopoisk API key is not configured");
  // an id Kinopoisk said it does not know: not asked again for a day (random ids would burn the daily quota)
  const missingKey = `kp-person-missing:${kpPersonId}`;
  if (!row && !refresh && (await readSharedCache<boolean>(missingKey, "person"))) {
    return error(404, "NOT_FOUND", "Person not found");
  }
  // only people the catalog already knows are fetched on demand: any other id is not asked of Kinopoisk at all
  if (!row && !refresh) {
    const known = await query("SELECT 1 FROM cast_crew WHERE kinopoisk_id=$1 LIMIT 1", [kpPersonId]);
    if (!known.rows[0]) return error(404, "NOT_FOUND", "Person not found");
  }
  if (!refresh && !kpLazyAllowedForIp(extractClientIp(request.headers))) return staleResponse();
  // the API's own daily share of Kinopoisk (KP_LAZY_DAILY_LIMIT), then the shared budget the workers count
  // (a request past either is not made): one key cannot leave the workers without Kinopoisk for the day
  const lazy = await reserveProviderRequest("kp-lazy", { dailyLimit: kpLazyDailyLimit() });
  if (lazy !== "ok") return staleResponse();
  const kpDailyLimit = Number(process.env.KP_DAILY_LIMIT);
  const reservation = await reserveProviderRequest("kp", {
    dailyLimit: Number.isFinite(kpDailyLimit) && kpDailyLimit > 0 ? kpDailyLimit : null,
  });
  if (reservation !== "ok") return staleResponse();
  const base = process.env.KP_API_BASE!.replace(/\/$/, "");
  let response: Response;
  try {
    response = await fetch(`${base}/api/v1/staff/${kpPersonId}`, {
      headers: { "X-API-KEY": key, Accept: "application/json" },
      signal: AbortSignal.timeout(5000),
    });
  } catch {
    return staleResponse();
  }
  if (response.status === 404) {
    if (!row) await writeSharedCache(missingKey, "person", true, 24 * 60 * 60).catch(() => undefined);
    return row ? staleResponse() : error(404, "NOT_FOUND", "Person not found");
  }
  if (response.status !== 200) return staleResponse();
  const payload = await response.json().catch(() => null);
  const person = parseKpPerson(payload);
  if (!person) return staleResponse();
  await query(
    `INSERT INTO kp_persons (
       kp_person_id, name_ru, name_en, sex, web_url, poster_url, growth,
       birthday, death, age, birthplace, deathplace, spouses, has_awards,
       profession, facts, films, checked_at, updated_at
     ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13::jsonb,$14,$15,$16::jsonb,$17::jsonb,NOW(),NOW())
     ON CONFLICT (kp_person_id) DO UPDATE SET
       name_ru=COALESCE(EXCLUDED.name_ru, kp_persons.name_ru),
       name_en=COALESCE(EXCLUDED.name_en, kp_persons.name_en),
       sex=COALESCE(EXCLUDED.sex, kp_persons.sex),
       web_url=COALESCE(EXCLUDED.web_url, kp_persons.web_url),
       poster_url=COALESCE(EXCLUDED.poster_url, kp_persons.poster_url),
       growth=COALESCE(EXCLUDED.growth, kp_persons.growth),
       birthday=COALESCE(EXCLUDED.birthday, kp_persons.birthday),
       death=COALESCE(EXCLUDED.death, kp_persons.death),
       age=COALESCE(EXCLUDED.age, kp_persons.age),
       birthplace=COALESCE(EXCLUDED.birthplace, kp_persons.birthplace),
       deathplace=COALESCE(EXCLUDED.deathplace, kp_persons.deathplace),
       spouses=CASE WHEN jsonb_array_length(EXCLUDED.spouses) > 0 THEN EXCLUDED.spouses ELSE kp_persons.spouses END,
       has_awards=COALESCE(EXCLUDED.has_awards, kp_persons.has_awards),
       profession=COALESCE(EXCLUDED.profession, kp_persons.profession),
       facts=CASE WHEN jsonb_array_length(EXCLUDED.facts) > 0 THEN EXCLUDED.facts ELSE kp_persons.facts END,
       films=CASE WHEN jsonb_array_length(EXCLUDED.films) > 0 THEN EXCLUDED.films ELSE kp_persons.films END,
       checked_at=NOW(),
       updated_at=NOW()`,
    [
      person.kp_person_id, person.name_ru, person.name_en, person.sex, person.web_url,
      person.poster_url, person.growth, person.birthday, person.death, person.age,
      person.birthplace, person.deathplace, JSON.stringify(person.spouses),
      person.has_awards, person.profession, JSON.stringify(person.facts),
      JSON.stringify(person.films),
    ],
  );
  return json({ data: personResource(person), meta: { source: "kinopoisk", cached: false } });
}

function flattenStrings(val: unknown): string[] {
  const result: string[] = [];
  const traverse = (v: unknown) => {
    if (Array.isArray(v)) {
      for (const item of v) {
        if (typeof item === "string" && item.trim() && !result.includes(item.trim())) {
          result.push(item.trim());
        }
      }
    } else if (v && typeof v === "object") {
      for (const sub of Object.values(v as Record<string, unknown>)) {
        traverse(sub);
      }
    }
  };
  traverse(val);
  return result;
}

function extractSceneNamesBySeason(namesData: unknown): Record<string, string[]> {
  if (!namesData || typeof namesData !== "object" || Array.isArray(namesData)) return {};
  const dict = namesData as Record<string, unknown>;
  const result: Record<string, string[]> = {};
  for (const [key, val] of Object.entries(dict)) {
    const list = flattenStrings(val);
    if (list.length > 0) {
      result[key] = list;
    }
  }
  return result;
}

function isSeasonSpecificSubtitle(title: string): boolean {
  return (
    /\b(?:Final\s+Season|Saison\s+Finale|Part\s+\d+|Partie\s+\d+)\b/i.test(title) ||
    /[-:]\s*.*\b(?:arc|arco|hen)\b/i.test(title) ||
    /[-_]hen\b/i.test(title)
  );
}

function detectSeasonFromTitle(title: string, seasonNames?: Map<number, string[]>): number | null {
  const sMatch = title.match(/\b(?:S|Season|Saison)\s*0*([1-9]\d?)\b/i);
  if (sMatch) return parseInt(sMatch[1], 10);

  const ordMatch = title.match(/\b([1-9]\d?)(?:st|nd|rd|th)\s+Season\b/i);
  if (ordMatch) return parseInt(ordMatch[1], 10);

  const lower = title.toLowerCase();
  if (lower.includes("mugen ressha") || lower.includes("infinity train") || lower.includes("mugen train")) return 2;
  if (lower.includes("yuukaku") || lower.includes("entertainment district")) return 3;
  if (lower.includes("katanakaji") || lower.includes("swordsmith village")) return 4;
  if (lower.includes("hashira geiko") || lower.includes("hashira training")) return 5;
  if (/\b(?:final\s+season|saison\s+finale)\b/i.test(title)) {
    if (seasonNames) {
      for (const [sNum, kws] of seasonNames.entries()) {
        if (kws.some((k) => /final/i.test(k))) return sNum;
      }
    }
    return 4;
  }

  if (seasonNames) {
    for (const [sNum, keywords] of seasonNames.entries()) {
      for (const kw of keywords) {
        if (kw.length >= 4 && lower.includes(kw.toLowerCase())) {
          return sNum;
        }
      }
    }
  }

  return null;
}

function extractSceneNamesForSeason(
  namesData: unknown,
  season?: number | null,
  seasonNames?: Map<number, string[]>,
): SceneSeasonTitles | undefined {
  if (!namesData) return undefined;
  if (Array.isArray(namesData)) {
    const list = flattenStrings(namesData);
    return list.length > 0 ? { season: [], general: list } : undefined;
  }
  const bySeason = extractSceneNamesBySeason(namesData);
  const hasAnyKeys = Object.keys(bySeason).length > 0;
  if (!hasAnyKeys) return undefined;

  const rawGeneralList = bySeason["all"] ?? [];
  const seasonKey = season !== undefined && season !== null ? String(season) : null;
  const explicitSeasonList = seasonKey && bySeason[seasonKey] ? bySeason[seasonKey] : [];

  let seasonList = [...explicitSeasonList];
  let generalList: string[] = [];

  for (const name of rawGeneralList) {
    if (seasonList.includes(name)) continue;

    const detectedSeason = detectSeasonFromTitle(name, seasonNames);
    if (detectedSeason !== null) {
      if (season !== undefined && season !== null && detectedSeason === season) {
        seasonList.push(name);
      }
    } else if (!isSeasonSpecificSubtitle(name)) {
      generalList.push(name);
    }
  }

  seasonList = Array.from(new Set(seasonList));
  generalList = Array.from(new Set(generalList.filter((g) => !seasonList.includes(g))));

  if (seasonList.length === 0 && generalList.length === 0) {
    return undefined;
  }

  return {
    season: seasonList,
    general: generalList,
  };
}

async function loadSeasons(tmdbId: number) {
  const result = await query<{
    season_number: number;
    name_ru: string | null;
    name_en: string | null;
    overview_ru: string | null;
    overview_en: string | null;
    episode_count: number | null;
    air_date: string | null;
    poster_path: string | null;
    kinopoisk_id: number | null;
    anime_mappings: Array<{
      mal_id: number;
      episode_offset: number;
      anilist_id: number | null;
      anidb_id: number | null;
      kitsu_id: number | null;
      tvdb_id: number | null;
    }>;
  }>(
    `SELECT s.season_number, s.name_ru, s.name_en,
            COALESCE(NULLIF(s.overview_ru, ''), CASE WHEN s.season_number = 1 THEN i.overview_ru ELSE NULL END) AS overview_ru,
            COALESCE(NULLIF(s.overview_en, ''), CASE WHEN s.season_number = 1 THEN i.overview_en ELSE NULL END) AS overview_en,
            s.episode_count, s.air_date, s.poster_path,
            CASE WHEN has.tmdb_id IS NOT NULL THEN kc.kp_id ELSE i.kp_id END AS kinopoisk_id,
            COALESCE(
              jsonb_agg(
                jsonb_build_object(
                  'mal_id', m.mal_id,
                  'episode_offset', m.episode_offset,
                  'anilist_id', m.anilist_id,
                  'anidb_id', m.anidb_id,
                  'kitsu_id', m.kitsu_id,
                  'tvdb_id', m.tvdb_id
                ) ORDER BY m.episode_offset, m.mal_id
              ) FILTER (WHERE m.mal_id IS NOT NULL),
              '[]'::jsonb
            ) AS anime_mappings
     FROM seasons s
     LEFT JOIN titles i ON i.id=s.tmdb_id AND i.media_type='tv'
     LEFT JOIN (SELECT DISTINCT tmdb_id FROM kp_season_cards WHERE media_type='tv') has
       ON has.tmdb_id=s.tmdb_id
     LEFT JOIN kp_season_cards kc ON kc.tmdb_id=s.tmdb_id AND kc.media_type='tv' AND kc.season_number=s.season_number
     LEFT JOIN anime_mappings m ON m.tmdb_id=s.tmdb_id AND m.media_type='tv' AND m.season_number=s.season_number
     WHERE s.tmdb_id=$1
     GROUP BY s.id, s.season_number, s.name_ru, s.name_en, s.overview_ru, s.overview_en, i.overview_ru, i.overview_en, i.kp_id, has.tmdb_id, kc.kp_id, s.episode_count, s.air_date, s.poster_path
     ORDER BY s.season_number`, [tmdbId],
  );

  let tvdbId = result.rows.flatMap((r) => r.anime_mappings).find((m) => m?.tvdb_id)?.tvdb_id;
  if (!tvdbId) {
    const fallbackTvdb = await query<{ tvdb_id: number }>(
      `SELECT tvdb_id FROM anime_mappings WHERE tmdb_id=$1 AND media_type='tv' AND tvdb_id IS NOT NULL LIMIT 1`,
      [tmdbId],
    );
    tvdbId = fallbackTvdb.rows[0]?.tvdb_id;
  }
  let xemSeriesNames: Record<string, unknown> = {};
  if (tvdbId) {
    const xemSeries = await query<{ names: Record<string, unknown> }>(
      `SELECT names FROM xem_series WHERE tvdb_id=$1`, [tvdbId],
    );
    if (xemSeries.rows[0]?.names) {
      xemSeriesNames = xemSeries.rows[0].names;
    }
  }

  const seasonNamesMap = new Map<number, string[]>();
  for (const r of result.rows) {
    const words: string[] = [];
    if (r.name_en) {
      const clean = r.name_en.replace(/\s*Arc$/i, "").trim();
      if (clean && !clean.match(/^Season\s+\d+$/i)) words.push(clean);
    }
    if (r.name_ru) {
      const cleanRu = r.name_ru.replace(/\s*Арка$/i, "").trim();
      if (cleanRu && !cleanRu.match(/^Сезон\s+\d+$/i)) words.push(cleanRu);
    }
    if (words.length > 0) seasonNamesMap.set(r.season_number, words);
  }

  const rows = result.rows.map((row) => {
    const sceneNames = extractSceneNamesForSeason(xemSeriesNames, row.season_number, seasonNamesMap);
    const mappings = row.anime_mappings && row.anime_mappings.length > 0
      ? row.anime_mappings.map((m) => ({
          ...m,
          scene_names: sceneNames,
        }))
      : null;
    return {
      season_number: row.season_number,
      name_ru: row.name_ru,
      name_en: row.name_en,
      overview_ru: row.overview_ru,
      overview_en: row.overview_en,
      episode_count: row.episode_count,
      air_date: row.air_date,
      poster_path: row.poster_path,
      kinopoisk_id: row.kinopoisk_id,
      myanimelist_id: mappings ? mappings[0].mal_id : null,
      anime_mappings: mappings,
    };
  });
  return { data: rows, meta: { count: result.rowCount ?? 0 } };
}

async function seasons(tmdbId: number) {
  const payload = await cachedEndpoint(`tv:seasons:${tmdbId}`, "title", 21600, () => loadSeasons(tmdbId));
  return json(payload);
}

async function loadEpisodes(tmdbId: number, seasonNumber: number) {
  const result = await query<{
    episode_number: number;
    name_ru: string | null;
    name_en: string | null;
    overview_ru: string | null;
    overview_en: string | null;
    air_date: string | null;
    rating_tmdb: number | null;
    rating_imdb: number | null;
    runtime: number | null;
    still_path: string | null;
    introdb_status: string | null;
  }>(
    `SELECT e.episode_number, e.name_ru, e.name_en, e.overview_ru, e.overview_en,
      e.air_date, e.rating_tmdb, e.rating_imdb, e.runtime, e.still_path, e.introdb_status
     FROM episodes e JOIN seasons s ON s.id=e.season_id
     WHERE s.tmdb_id=$1 AND s.season_number=$2 ORDER BY e.episode_number`, [tmdbId, seasonNumber],
  );

  let mappingsResult = await query<{
    mal_id: number;
    episode_offset: number;
    anilist_id: number | null;
    anidb_id: number | null;
    tvdb_id: number | null;
  }>(
    `SELECT mal_id, episode_offset, anilist_id, anidb_id, tvdb_id
     FROM anime_mappings
     WHERE tmdb_id=$1 AND media_type='tv' AND (season_number=$2 OR season_number IS NULL)
     ORDER BY (CASE WHEN season_number=$2 THEN 0 ELSE 1 END), episode_offset DESC`, [tmdbId, seasonNumber],
  );
  if (!mappingsResult.rows.length) {
    mappingsResult = await query<{
      mal_id: number;
      episode_offset: number;
      anilist_id: number | null;
      anidb_id: number | null;
      tvdb_id: number | null;
    }>(
      `SELECT mal_id, episode_offset, anilist_id, anidb_id, tvdb_id
       FROM anime_mappings
       WHERE tmdb_id=$1 AND media_type='tv'
       ORDER BY (CASE WHEN season_number IS NULL THEN 0 ELSE 1 END), season_number ASC, episode_offset DESC`, [tmdbId],
    );
  }

  let tvdbId = mappingsResult.rows.find((m) => m.tvdb_id)?.tvdb_id;
  if (!tvdbId) {
    const fallbackTvdb = await query<{ tvdb_id: number }>(
      `SELECT tvdb_id FROM anime_mappings WHERE tmdb_id=$1 AND media_type='tv' AND tvdb_id IS NOT NULL LIMIT 1`,
      [tmdbId],
    );
    tvdbId = fallbackTvdb.rows[0]?.tvdb_id;
  }

  const xemByEp = new Map<number, {
    scene_season: number | null;
    scene_episode: number | null;
    scene_absolute: number | null;
    anidb_id: number | null;
    anidb_season: number | null;
    anidb_episode: number | null;
    anidb_absolute: number | null;
    absolute_number: number | null;
  }>();
  let seasonSceneNames: SceneSeasonTitles | null = null;

  if (tvdbId) {
    const [xemEpResult, xemSeriesResult] = await Promise.all([
      query<{
        episode_number: number;
        scene_season: number | null;
        scene_episode: number | null;
        scene_absolute: number | null;
        anidb_id: number | null;
        anidb_season: number | null;
        anidb_episode: number | null;
        anidb_absolute: number | null;
        absolute_number: number | null;
      }>(
        `SELECT episode_number, scene_season, scene_episode, scene_absolute,
                anidb_id, anidb_season, anidb_episode, anidb_absolute, absolute_number
         FROM xem_episode_mappings
         WHERE tvdb_id=$1 AND season_number=$2`, [tvdbId, seasonNumber],
      ),
      query<{ names: Record<string, unknown> }>(
        `SELECT names FROM xem_series WHERE tvdb_id=$1`, [tvdbId],
      ),
    ]);
    for (const r of xemEpResult.rows) {
      xemByEp.set(r.episode_number, r);
    }
    if (xemSeriesResult.rows[0]?.names) {
      seasonSceneNames = extractSceneNamesForSeason(xemSeriesResult.rows[0].names, seasonNumber) ?? null;
    }
  }

  const mappings = mappingsResult.rows;
  const malIds = Array.from(new Set(mappings.map((m) => m.mal_id).filter((id): id is number => typeof id === "number")));
  const fillerByMalAndEp = new Map<string, AnimeFillerType>();
  if (malIds.length > 0) {
    const fillersRes = await query<{ mal_id: number; episode_number: number; filler_type: AnimeFillerType }>(
      `SELECT mal_id, episode_number, filler_type FROM anime_fillers WHERE mal_id = ANY($1)`,
      [malIds],
    );
    for (const f of fillersRes.rows) {
      fillerByMalAndEp.set(`${f.mal_id}:${f.episode_number}`, f.filler_type);
    }
  }

  const rows = result.rows.map((ep) => {
    let mappingInfo: {
      mal_id: number | null;
      mal_episode_number: number | null;
      episode_offset: number;
      anilist_id: number | null;
      anidb_id: number | null;
      tvdb_id: number | null;
      scene?: { season: number; episode: number; absolute: number | null } | null;
      scene_names?: SceneSeasonTitles | null;
      filler_type?: AnimeFillerType | null;
      is_filler?: boolean;
      anidb?: { id: number | null; season: number | null; episode: number | null; absolute: number | null } | null;
      tvdb?: { id: number | null; season: number | null; episode: number | null; absolute: number | null } | null;
    } | null = null;

    const match = mappings.length > 0
      ? (mappings.find((m) => ep.episode_number > m.episode_offset) ?? mappings[mappings.length - 1])
      : null;
    const xemEp = xemByEp.get(ep.episode_number);

    if (match || xemEp) {
      const malEp = match ? Math.max(1, ep.episode_number - match.episode_offset) : null;
      const fillerType = (match?.mal_id && malEp) ? (fillerByMalAndEp.get(`${match.mal_id}:${malEp}`) ?? null) : null;
      mappingInfo = {
        mal_id: match ? match.mal_id : null,
        mal_episode_number: malEp,
        episode_offset: match ? match.episode_offset : 0,
        anilist_id: match?.anilist_id ?? null,
        anidb_id: match?.anidb_id ?? xemEp?.anidb_id ?? null,
        tvdb_id: tvdbId ?? null,
        scene: (xemEp && xemEp.scene_season !== null && xemEp.scene_episode !== null) ? {
          season: xemEp.scene_season,
          episode: xemEp.scene_episode,
          absolute: xemEp.scene_absolute,
        } : null,
        scene_names: seasonSceneNames,
        filler_type: fillerType,
        is_filler: fillerType === "filler",
        anidb: (xemEp && (xemEp.anidb_season !== null || xemEp.anidb_episode !== null || xemEp.anidb_absolute !== null)) ? {
          id: xemEp.anidb_id ?? match?.anidb_id ?? null,
          season: xemEp.anidb_season,
          episode: xemEp.anidb_episode,
          absolute: xemEp.anidb_absolute,
        } : (match?.anidb_id || xemEp?.anidb_id ? {
          id: match?.anidb_id ?? xemEp?.anidb_id ?? null,
          season: null,
          episode: null,
          absolute: null,
        } : null),
        tvdb: tvdbId ? {
          id: tvdbId,
          season: seasonNumber,
          episode: ep.episode_number,
          absolute: xemEp?.absolute_number ?? null,
        } : null,
      };
    }

    return {
      ...ep,
      anime_mapping: mappingInfo,
    };
  });

  return { data: rows, meta: { count: result.rowCount ?? 0 } };
}

async function episodes(tmdbId: number, seasonNumber: number) {
  const payload = await cachedEndpoint(`tv:episodes:${tmdbId}:${seasonNumber}`, "title", 21600, () => loadEpisodes(tmdbId, seasonNumber));
  return json(payload);
}

async function episode(tmdbId: number, seasonNumber: number, episodeNumber: number) {
  const result = await query(
    `SELECT e.episode_number, e.name_ru, e.name_en, e.overview_ru, e.overview_en,
      e.air_date, e.rating_tmdb, e.rating_imdb, e.runtime, e.still_path, e.introdb_status
     FROM episodes e JOIN seasons s ON s.id=e.season_id
     WHERE s.tmdb_id=$1 AND s.season_number=$2 AND e.episode_number=$3`, [tmdbId, seasonNumber, episodeNumber],
  );
  if (!result.rows[0]) return error(404, "NOT_FOUND", "Episode not found");

  let mappingsResult = await query<{
    mal_id: number;
    episode_offset: number;
    anilist_id: number | null;
    anidb_id: number | null;
    tvdb_id: number | null;
  }>(
    `SELECT mal_id, episode_offset, anilist_id, anidb_id, tvdb_id
     FROM anime_mappings
     WHERE tmdb_id=$1 AND media_type='tv' AND (season_number=$2 OR season_number IS NULL)
     ORDER BY (CASE WHEN season_number=$2 THEN 0 ELSE 1 END), episode_offset DESC`, [tmdbId, seasonNumber],
  );
  if (!mappingsResult.rows.length) {
    mappingsResult = await query<{
      mal_id: number;
      episode_offset: number;
      anilist_id: number | null;
      anidb_id: number | null;
      tvdb_id: number | null;
    }>(
      `SELECT mal_id, episode_offset, anilist_id, anidb_id, tvdb_id
       FROM anime_mappings
       WHERE tmdb_id=$1 AND media_type='tv'
       ORDER BY (CASE WHEN season_number IS NULL THEN 0 ELSE 1 END), season_number ASC, episode_offset DESC`, [tmdbId],
    );
  }
  const mappings = mappingsResult.rows;
  let tvdbId = mappings.find((m) => m.tvdb_id)?.tvdb_id;
  if (!tvdbId) {
    const fallbackTvdb = await query<{ tvdb_id: number }>(
      `SELECT tvdb_id FROM anime_mappings WHERE tmdb_id=$1 AND media_type='tv' AND tvdb_id IS NOT NULL LIMIT 1`,
      [tmdbId],
    );
    tvdbId = fallbackTvdb.rows[0]?.tvdb_id;
  }

  let xemEp: {
    scene_season: number | null;
    scene_episode: number | null;
    scene_absolute: number | null;
    anidb_id: number | null;
    anidb_season: number | null;
    anidb_episode: number | null;
    anidb_absolute: number | null;
    absolute_number: number | null;
  } | null = null;
  let seasonSceneNames: SceneSeasonTitles | null = null;
  if (tvdbId) {
    const [xemEpResult, xemSeriesResult] = await Promise.all([
      query<{
        scene_season: number | null;
        scene_episode: number | null;
        scene_absolute: number | null;
        anidb_id: number | null;
        anidb_season: number | null;
        anidb_episode: number | null;
        anidb_absolute: number | null;
        absolute_number: number | null;
      }>(
        `SELECT scene_season, scene_episode, scene_absolute,
                anidb_id, anidb_season, anidb_episode, anidb_absolute, absolute_number
         FROM xem_episode_mappings
         WHERE tvdb_id=$1 AND season_number=$2 AND episode_number=$3 LIMIT 1`, [tvdbId, seasonNumber, episodeNumber],
      ),
      query<{ names: Record<string, unknown> }>(
        `SELECT names FROM xem_series WHERE tvdb_id=$1`, [tvdbId],
      ),
    ]);
    if (xemEpResult.rows[0]) xemEp = xemEpResult.rows[0];
    if (xemSeriesResult.rows[0]?.names) {
      seasonSceneNames = extractSceneNamesForSeason(xemSeriesResult.rows[0].names, seasonNumber) ?? null;
    }
  }

  let mappingInfo: {
    mal_id: number | null;
    mal_episode_number: number | null;
    episode_offset: number;
    anilist_id: number | null;
    anidb_id: number | null;
    tvdb_id: number | null;
    scene?: { season: number; episode: number; absolute: number | null } | null;
    scene_names?: SceneSeasonTitles | null;
    filler_type?: AnimeFillerType | null;
    is_filler?: boolean;
    anidb?: { id: number | null; season: number | null; episode: number | null; absolute: number | null } | null;
    tvdb?: { id: number | null; season: number | null; episode: number | null; absolute: number | null } | null;
  } | null = null;

  const match = mappings.length > 0
    ? (mappings.find((m) => episodeNumber > m.episode_offset) ?? mappings[mappings.length - 1])
    : null;

  if (match || xemEp) {
    const malEp = match ? Math.max(1, episodeNumber - match.episode_offset) : null;
    let fillerType: AnimeFillerType | null = null;
    if (match?.mal_id && malEp) {
      const fillerRes = await query<{ filler_type: AnimeFillerType }>(
        `SELECT filler_type FROM anime_fillers WHERE mal_id=$1 AND episode_number=$2 LIMIT 1`,
        [match.mal_id, malEp],
      );
      fillerType = fillerRes.rows[0]?.filler_type ?? null;
    }

    mappingInfo = {
      mal_id: match ? match.mal_id : null,
      mal_episode_number: malEp,
      episode_offset: match ? match.episode_offset : 0,
      anilist_id: match?.anilist_id ?? null,
      anidb_id: match?.anidb_id ?? xemEp?.anidb_id ?? null,
      tvdb_id: tvdbId ?? null,
      scene: (xemEp && xemEp.scene_season !== null && xemEp.scene_episode !== null) ? {
        season: xemEp.scene_season,
        episode: xemEp.scene_episode,
        absolute: xemEp.scene_absolute,
      } : null,
      scene_names: seasonSceneNames,
      filler_type: fillerType,
      is_filler: fillerType === "filler",
      anidb: (xemEp && (xemEp.anidb_season !== null || xemEp.anidb_episode !== null || xemEp.anidb_absolute !== null)) ? {
        id: xemEp.anidb_id ?? match?.anidb_id ?? null,
        season: xemEp.anidb_season,
        episode: xemEp.anidb_episode,
        absolute: xemEp.anidb_absolute,
      } : (match?.anidb_id || xemEp?.anidb_id ? {
        id: match?.anidb_id ?? xemEp?.anidb_id ?? null,
        season: null,
        episode: null,
        absolute: null,
      } : null),
      tvdb: tvdbId ? {
        id: tvdbId,
        season: seasonNumber,
        episode: episodeNumber,
        absolute: xemEp?.absolute_number ?? null,
      } : null,
    };
  }

  return json({ data: { ...result.rows[0], anime_mapping: mappingInfo } });
}


async function animeMappingsByTmdb(tmdbId: number, mediaType?: MediaType | null) {
  const values: unknown[] = [tmdbId];
  let filter = "WHERE tmdb_id = $1";
  if (mediaType) {
    values.push(mediaType);
    filter += " AND media_type = $2";
  }
  const result = await query<{
    media_type: string;
    season_number: number | null;
    episode_offset: number;
    mal_id: number;
    anidb_id: number | null;
    anilist_id: number | null;
    kitsu_id: number | null;
    tvdb_id: number | null;
  }>(
    `SELECT media_type, season_number, episode_offset, mal_id, anidb_id, anilist_id, kitsu_id, tvdb_id
     FROM anime_mappings
     ${filter}
     ORDER BY media_type, season_number NULLS FIRST, episode_offset, mal_id`, values,
  );
  if (!result.rows.length) return error(404, "NOT_FOUND", "Anime mapping not found");
  const inferredMediaType = mediaType ?? (result.rows.every((r) => r.media_type === result.rows[0].media_type) ? result.rows[0].media_type : undefined);
  const tvdbId = result.rows.find((r) => r.tvdb_id)?.tvdb_id;
  let xemSeriesNames: Record<string, unknown> = {};
  if (tvdbId) {
    const xemRes = await query<{ names: Record<string, unknown> }>(`SELECT names FROM xem_series WHERE tvdb_id=$1`, [tvdbId]);
    if (xemRes.rows[0]?.names) xemSeriesNames = xemRes.rows[0].names;
  }
  const bySeason = extractSceneNamesBySeason(xemSeriesNames);
  const hasNames = Object.keys(bySeason).length > 0;

  return json({
    data: {
      tmdb_id: tmdbId,
      tvdb_id: tvdbId ?? null,
      ...(inferredMediaType ? { media_type: inferredMediaType } : {}),
      scene_names: hasNames ? bySeason : undefined,
      mappings: result.rows.map((row) => {
        const sceneNames = extractSceneNamesForSeason(xemSeriesNames, row.season_number ?? 1);
        return {
          media_type: row.media_type,
          season_number: row.season_number,
          episode_offset: row.episode_offset,
          mal_id: row.mal_id,
          anilist_id: row.anilist_id,
          anidb_id: row.anidb_id,
          kitsu_id: row.kitsu_id,
          tvdb_id: row.tvdb_id,
          scene_names: sceneNames,
        };
      }),
    },
    meta: { count: result.rowCount ?? 0 },
  });
}

async function animeMappingByMal(malId: number) {
  const result = await query<{
    tmdb_id: number;
    media_type: MediaType;
    season_number: number | null;
    episode_offset: number;
    mal_id: number;
    anidb_id: number | null;
    anilist_id: number | null;
    kitsu_id: number | null;
    tvdb_id: number | null;
  }>(
    `SELECT tmdb_id, media_type, season_number, episode_offset, mal_id, anidb_id, anilist_id, kitsu_id, tvdb_id
     FROM anime_mappings
     WHERE mal_id=$1
     LIMIT 1`, [malId],
  );
  if (!result.rows[0]) return error(404, "NOT_FOUND", "Anime mapping not found");
  const mapping = result.rows[0];
  let xemSeriesNames: Record<string, unknown> = {};
  if (mapping.tvdb_id) {
    const xemRes = await query<{ names: Record<string, unknown> }>(`SELECT names FROM xem_series WHERE tvdb_id=$1`, [mapping.tvdb_id]);
    if (xemRes.rows[0]?.names) xemSeriesNames = xemRes.rows[0].names;
  }
  const sceneNames = extractSceneNamesForSeason(xemSeriesNames, mapping.season_number ?? 1);
  const bySeason = extractSceneNamesBySeason(xemSeriesNames);
  const hasNames = Object.keys(bySeason).length > 0;

  return json({
    data: {
      mal_id: mapping.mal_id,
      tmdb_id: mapping.tmdb_id,
      media_type: mapping.media_type,
      season_number: mapping.season_number,
      episode_offset: mapping.episode_offset,
      anilist_id: mapping.anilist_id,
      anidb_id: mapping.anidb_id,
      kitsu_id: mapping.kitsu_id,
      tvdb_id: mapping.tvdb_id,
      scene_names: sceneNames,
      all_scene_names: hasNames ? bySeason : undefined,
    },
  });
}

async function animeMappingByTvdb(tvdbId: number) {
  const result = await query<{
    tmdb_id: number;
    media_type: MediaType;
    season_number: number | null;
    episode_offset: number;
    mal_id: number;
    anidb_id: number | null;
    anilist_id: number | null;
    kitsu_id: number | null;
    tvdb_id: number | null;
  }>(
    `SELECT tmdb_id, media_type, season_number, episode_offset, mal_id, anidb_id, anilist_id, kitsu_id, tvdb_id
     FROM anime_mappings
     WHERE tvdb_id=$1
     ORDER BY season_number NULLS FIRST, episode_offset, mal_id`, [tvdbId],
  );
  if (!result.rows.length) return error(404, "NOT_FOUND", "Anime mapping not found for this TVDB ID");
  const first = result.rows[0];
  const xemRes = await query<{ names: Record<string, unknown> }>(`SELECT names FROM xem_series WHERE tvdb_id=$1`, [tvdbId]);
  const xemSeriesNames = xemRes.rows[0]?.names ?? {};
  const bySeason = extractSceneNamesBySeason(xemSeriesNames);
  const hasNames = Object.keys(bySeason).length > 0;

  return json({
    data: {
      tvdb_id: tvdbId,
      tmdb_id: first.tmdb_id,
      media_type: first.media_type,
      scene_names: hasNames ? bySeason : undefined,
      mappings: result.rows.map((row) => {
        const sceneNames = extractSceneNamesForSeason(xemSeriesNames, row.season_number ?? 1);
        return {
          season_number: row.season_number,
          episode_offset: row.episode_offset,
          mal_id: row.mal_id,
          anidb_id: row.anidb_id,
          anilist_id: row.anilist_id,
          kitsu_id: row.kitsu_id,
          tvdb_id: row.tvdb_id,
          scene_names: sceneNames,
        };
      }),
    },
    meta: { count: result.rows.length },
  });
}

async function animeMappingByAnidb(anidbId: number) {
  const result = await query<{
    tmdb_id: number;
    media_type: MediaType;
    season_number: number | null;
    episode_offset: number;
    mal_id: number;
    anidb_id: number | null;
    anilist_id: number | null;
    kitsu_id: number | null;
    tvdb_id: number | null;
  }>(
    `SELECT tmdb_id, media_type, season_number, episode_offset, mal_id, anidb_id, anilist_id, kitsu_id, tvdb_id
     FROM anime_mappings
     WHERE anidb_id=$1
     ORDER BY season_number NULLS FIRST, episode_offset, mal_id`, [anidbId],
  );
  if (!result.rows.length) return error(404, "NOT_FOUND", "Anime mapping not found for this AniDB ID");
  const first = result.rows[0];
  const tvdbId = result.rows.find((r) => r.tvdb_id)?.tvdb_id;
  let xemSeriesNames: Record<string, unknown> = {};
  if (tvdbId) {
    const xemRes = await query<{ names: Record<string, unknown> }>(`SELECT names FROM xem_series WHERE tvdb_id=$1`, [tvdbId]);
    if (xemRes.rows[0]?.names) xemSeriesNames = xemRes.rows[0].names;
  }
  const bySeason = extractSceneNamesBySeason(xemSeriesNames);
  const hasNames = Object.keys(bySeason).length > 0;

  return json({
    data: {
      anidb_id: anidbId,
      tmdb_id: first.tmdb_id,
      tvdb_id: tvdbId ?? null,
      media_type: first.media_type,
      scene_names: hasNames ? bySeason : undefined,
      mappings: result.rows.map((row) => {
        const sceneNames = extractSceneNamesForSeason(xemSeriesNames, row.season_number ?? 1);
        return {
          season_number: row.season_number,
          episode_offset: row.episode_offset,
          mal_id: row.mal_id,
          anidb_id: row.anidb_id,
          anilist_id: row.anilist_id,
          kitsu_id: row.kitsu_id,
          tvdb_id: row.tvdb_id,
          scene_names: sceneNames,
        };
      }),
    },
    meta: { count: result.rows.length },
  });
}

async function animeMappingByAnilist(anilistId: number) {
  const result = await query<{
    tmdb_id: number;
    media_type: MediaType;
    season_number: number | null;
    episode_offset: number;
    mal_id: number;
    anidb_id: number | null;
    anilist_id: number | null;
    kitsu_id: number | null;
    tvdb_id: number | null;
  }>(
    `SELECT tmdb_id, media_type, season_number, episode_offset, mal_id, anidb_id, anilist_id, kitsu_id, tvdb_id
     FROM anime_mappings
     WHERE anilist_id=$1
     ORDER BY season_number NULLS FIRST, episode_offset, mal_id`, [anilistId],
  );
  if (!result.rows.length) return error(404, "NOT_FOUND", "Anime mapping not found for this AniList ID");
  const first = result.rows[0];
  const tvdbId = result.rows.find((r) => r.tvdb_id)?.tvdb_id;
  let xemSeriesNames: Record<string, unknown> = {};
  if (tvdbId) {
    const xemRes = await query<{ names: Record<string, unknown> }>(`SELECT names FROM xem_series WHERE tvdb_id=$1`, [tvdbId]);
    if (xemRes.rows[0]?.names) xemSeriesNames = xemRes.rows[0].names;
  }
  const bySeason = extractSceneNamesBySeason(xemSeriesNames);
  const hasNames = Object.keys(bySeason).length > 0;

  return json({
    data: {
      anilist_id: anilistId,
      tmdb_id: first.tmdb_id,
      tvdb_id: tvdbId ?? null,
      media_type: first.media_type,
      scene_names: hasNames ? bySeason : undefined,
      mappings: result.rows.map((row) => {
        const sceneNames = extractSceneNamesForSeason(xemSeriesNames, row.season_number ?? 1);
        return {
          season_number: row.season_number,
          episode_offset: row.episode_offset,
          mal_id: row.mal_id,
          anidb_id: row.anidb_id,
          anilist_id: row.anilist_id,
          kitsu_id: row.kitsu_id,
          tvdb_id: row.tvdb_id,
          scene_names: sceneNames,
        };
      }),
    },
    meta: { count: result.rows.length },
  });
}

async function animeMappingByKitsu(kitsuId: number) {
  const result = await query<{
    tmdb_id: number;
    media_type: MediaType;
    season_number: number | null;
    episode_offset: number;
    mal_id: number;
    anidb_id: number | null;
    anilist_id: number | null;
    kitsu_id: number | null;
    tvdb_id: number | null;
  }>(
    `SELECT tmdb_id, media_type, season_number, episode_offset, mal_id, anidb_id, anilist_id, kitsu_id, tvdb_id
     FROM anime_mappings
     WHERE kitsu_id=$1
     ORDER BY season_number NULLS FIRST, episode_offset, mal_id`, [kitsuId],
  );
  if (!result.rows.length) return error(404, "NOT_FOUND", "Anime mapping not found for this Kitsu ID");
  const first = result.rows[0];
  const tvdbId = result.rows.find((r) => r.tvdb_id)?.tvdb_id;
  let xemSeriesNames: Record<string, unknown> = {};
  if (tvdbId) {
    const xemRes = await query<{ names: Record<string, unknown> }>(`SELECT names FROM xem_series WHERE tvdb_id=$1`, [tvdbId]);
    if (xemRes.rows[0]?.names) xemSeriesNames = xemRes.rows[0].names;
  }
  const bySeason = extractSceneNamesBySeason(xemSeriesNames);
  const hasNames = Object.keys(bySeason).length > 0;

  return json({
    data: {
      kitsu_id: kitsuId,
      tmdb_id: first.tmdb_id,
      tvdb_id: tvdbId ?? null,
      media_type: first.media_type,
      scene_names: hasNames ? bySeason : undefined,
      mappings: result.rows.map((row) => {
        const sceneNames = extractSceneNamesForSeason(xemSeriesNames, row.season_number ?? 1);
        return {
          season_number: row.season_number,
          episode_offset: row.episode_offset,
          mal_id: row.mal_id,
          anidb_id: row.anidb_id,
          anilist_id: row.anilist_id,
          kitsu_id: row.kitsu_id,
          tvdb_id: row.tvdb_id,
          scene_names: sceneNames,
        };
      }),
    },
    meta: { count: result.rows.length },
  });
}

async function animeEpisodesByMal(malId: number) {
  const mappingResult = await query<{
    tmdb_id: number;
    media_type: MediaType;
    season_number: number | null;
    episode_offset: number;
    anidb_id: number | null;
    tvdb_id: number | null;
  }>(
    `SELECT tmdb_id, media_type, season_number, episode_offset, anidb_id, tvdb_id
     FROM anime_mappings
     WHERE mal_id=$1
     LIMIT 1`, [malId],
  );
  if (!mappingResult.rows[0] || mappingResult.rows[0].season_number === null) {
    return error(404, "NOT_FOUND", "Anime mapping not found for TV series");
  }
  const mapping = mappingResult.rows[0];

  const nextMapping = await query<{ episode_offset: number }>(
    `SELECT episode_offset FROM anime_mappings
     WHERE tmdb_id=$1 AND media_type='tv' AND season_number=$2 AND episode_offset > $3
     ORDER BY episode_offset ASC LIMIT 1`,
    [mapping.tmdb_id, mapping.season_number, mapping.episode_offset],
  );
  const maxTmdbEp = nextMapping.rows[0]?.episode_offset;

  const whereClause = maxTmdbEp
    ? `s.tmdb_id=$1 AND s.season_number=$2 AND e.episode_number > $3 AND e.episode_number <= $4`
    : `s.tmdb_id=$1 AND s.season_number=$2 AND e.episode_number > $3`;
  const values = maxTmdbEp
    ? [mapping.tmdb_id, mapping.season_number, mapping.episode_offset, maxTmdbEp]
    : [mapping.tmdb_id, mapping.season_number, mapping.episode_offset];

  const episodesResult = await query<{
    episode_number: number;
    name_ru: string | null;
    name_en: string | null;
    overview_ru: string | null;
    overview_en: string | null;
    air_date: string | null;
    rating_tmdb: number | null;
    rating_imdb: number | null;
    runtime: number | null;
    still_path: string | null;
    introdb_status: string | null;
  }>(
    `SELECT e.episode_number, e.name_ru, e.name_en, e.overview_ru, e.overview_en,
            e.air_date, e.rating_tmdb, e.rating_imdb, e.runtime, e.still_path, e.introdb_status
     FROM episodes e JOIN seasons s ON s.id=e.season_id
     WHERE ${whereClause}
     ORDER BY e.episode_number`, values,
  );

  const xemByEp = new Map<number, {
    scene_season: number | null;
    scene_episode: number | null;
    scene_absolute: number | null;
    anidb_id: number | null;
    anidb_season: number | null;
    anidb_episode: number | null;
    anidb_absolute: number | null;
    absolute_number: number | null;
  }>();
  let seasonSceneNames: SceneSeasonTitles | null = null;

  if (mapping.tvdb_id) {
    const [xemEpResult, xemSeriesResult] = await Promise.all([
      query<{
        episode_number: number;
        scene_season: number | null;
        scene_episode: number | null;
        scene_absolute: number | null;
        anidb_id: number | null;
        anidb_season: number | null;
        anidb_episode: number | null;
        anidb_absolute: number | null;
        absolute_number: number | null;
      }>(
        `SELECT episode_number, scene_season, scene_episode, scene_absolute,
                anidb_id, anidb_season, anidb_episode, anidb_absolute, absolute_number
         FROM xem_episode_mappings
         WHERE tvdb_id=$1 AND season_number=$2`, [mapping.tvdb_id, mapping.season_number],
      ),
      query<{ names: Record<string, unknown> }>(
        `SELECT names FROM xem_series WHERE tvdb_id=$1`, [mapping.tvdb_id],
      ),
    ]);
    for (const r of xemEpResult.rows) {
      xemByEp.set(r.episode_number, r);
    }
    if (xemSeriesResult.rows[0]?.names) {
      seasonSceneNames = extractSceneNamesForSeason(xemSeriesResult.rows[0].names, mapping.season_number ?? 1) ?? null;
    }
  }

  const fillersRes = await query<{ episode_number: number; filler_type: AnimeFillerType }>(
    `SELECT episode_number, filler_type FROM anime_fillers WHERE mal_id=$1`, [malId],
  );
  const fillerMap = new Map<number, AnimeFillerType>();
  for (const f of fillersRes.rows) {
    fillerMap.set(f.episode_number, f.filler_type);
  }

  const rows = episodesResult.rows.map((ep) => {
    const xemEp = xemByEp.get(ep.episode_number);
    const malEp = ep.episode_number - mapping.episode_offset;
    const fillerType = fillerMap.get(malEp) ?? null;
    return {
      mal_episode_number: malEp,
      tmdb_episode_number: ep.episode_number,
      season_number: mapping.season_number,
      tvdb_id: mapping.tvdb_id,
      anidb_id: xemEp?.anidb_id ?? mapping.anidb_id,
      scene: (xemEp && xemEp.scene_season !== null && xemEp.scene_episode !== null) ? {
        season: xemEp.scene_season,
        episode: xemEp.scene_episode,
        absolute: xemEp.scene_absolute,
      } : null,
      scene_names: seasonSceneNames,
      filler_type: fillerType,
      is_filler: fillerType === "filler",
      anidb: (xemEp && (xemEp.anidb_season !== null || xemEp.anidb_episode !== null || xemEp.anidb_absolute !== null)) ? {
        id: xemEp.anidb_id ?? mapping.anidb_id,
        season: xemEp.anidb_season,
        episode: xemEp.anidb_episode,
        absolute: xemEp.anidb_absolute,
      } : (mapping.anidb_id || xemEp?.anidb_id ? {
        id: mapping.anidb_id ?? xemEp?.anidb_id ?? null,
        season: null,
        episode: null,
        absolute: null,
      } : null),
      tvdb: mapping.tvdb_id ? {
        id: mapping.tvdb_id,
        season: mapping.season_number,
        episode: ep.episode_number,
        absolute: xemEp?.absolute_number ?? null,
      } : null,
      name_ru: ep.name_ru,
      name_en: ep.name_en,
      overview_ru: ep.overview_ru,
      overview_en: ep.overview_en,
      air_date: ep.air_date,
      rating_tmdb: ep.rating_tmdb,
      rating_imdb: ep.rating_imdb,
      runtime: ep.runtime,
      still_path: ep.still_path,
    };
  });

  return json({
    data: rows,
    meta: {
      mal_id: malId,
      tmdb_id: mapping.tmdb_id,
      tvdb_id: mapping.tvdb_id,
      season_number: mapping.season_number,
      episode_offset: mapping.episode_offset,
      count: rows.length,
    },
  });
}

async function animeEpisodesByTmdb(tmdbId: number, requestedSeason?: number | null) {
  const whereClauses = ["s.tmdb_id = $1"];
  const values: unknown[] = [tmdbId];
  if (requestedSeason) {
    values.push(requestedSeason);
    whereClauses.push(`s.season_number = $${values.length}`);
  }

  const episodesResult = await query<{
    episode_number: number;
    season_number: number;
    name_ru: string | null;
    name_en: string | null;
    overview_ru: string | null;
    overview_en: string | null;
    air_date: string | null;
    rating_tmdb: number | null;
    rating_imdb: number | null;
    runtime: number | null;
    still_path: string | null;
  }>(
    `SELECT e.episode_number, s.season_number, e.name_ru, e.name_en, e.overview_ru, e.overview_en,
            e.air_date, e.rating_tmdb, e.rating_imdb, e.runtime, e.still_path
     FROM episodes e JOIN seasons s ON s.id=e.season_id
     WHERE ${whereClauses.join(" AND ")}
     ORDER BY s.season_number, e.episode_number`, values,
  );

  if (!episodesResult.rows.length) {
    return error(404, "NOT_FOUND", "Episodes not found for this anime");
  }

  const mappingsResult = await query<{
    season_number: number | null;
    episode_offset: number;
    mal_id: number;
    anilist_id: number | null;
    anidb_id: number | null;
    tvdb_id: number | null;
  }>(
    `SELECT season_number, episode_offset, mal_id, anilist_id, anidb_id, tvdb_id
     FROM anime_mappings
     WHERE tmdb_id = $1 AND media_type = 'tv'
     ORDER BY season_number, episode_offset DESC`, [tmdbId],
  );

  const tvdbId = mappingsResult.rows.find((m) => m.tvdb_id)?.tvdb_id;
  const xemBySeasonAndEp = new Map<string, {
    scene_season: number | null;
    scene_episode: number | null;
    scene_absolute: number | null;
    anidb_id: number | null;
    anidb_season: number | null;
    anidb_episode: number | null;
    anidb_absolute: number | null;
    absolute_number: number | null;
  }>();
  let xemSeriesNames: Record<string, unknown> = {};

  if (tvdbId) {
    const seasonFilter = requestedSeason ? "AND season_number = $2" : "";
    const xemValues: unknown[] = requestedSeason ? [tvdbId, requestedSeason] : [tvdbId];
    const [xemEpResult, xemSeriesResult] = await Promise.all([
      query<{
        season_number: number;
        episode_number: number;
        scene_season: number | null;
        scene_episode: number | null;
        scene_absolute: number | null;
        anidb_id: number | null;
        anidb_season: number | null;
        anidb_episode: number | null;
        anidb_absolute: number | null;
        absolute_number: number | null;
      }>(
        `SELECT season_number, episode_number, scene_season, scene_episode, scene_absolute,
                anidb_id, anidb_season, anidb_episode, anidb_absolute, absolute_number
         FROM xem_episode_mappings
         WHERE tvdb_id = $1 ${seasonFilter}`, xemValues,
      ),
      query<{ names: Record<string, unknown> }>(
        `SELECT names FROM xem_series WHERE tvdb_id = $1`, [tvdbId],
      ),
    ]);
    for (const r of xemEpResult.rows) {
      xemBySeasonAndEp.set(`${r.season_number}:${r.episode_number}`, r);
    }
    if (xemSeriesResult.rows[0]?.names) {
      xemSeriesNames = xemSeriesResult.rows[0].names;
    }
  }

  const mappingsBySeason = new Map<number, Array<{ season_number: number | null; episode_offset: number; mal_id: number; anilist_id: number | null; anidb_id: number | null; tvdb_id: number | null }>>();
  for (const m of mappingsResult.rows) {
    if (m.season_number !== null) {
      const list = mappingsBySeason.get(m.season_number) ?? [];
      list.push(m);
      mappingsBySeason.set(m.season_number, list);
    }
  }

  const malIds = Array.from(new Set(mappingsResult.rows.map((m) => m.mal_id).filter((id): id is number => typeof id === "number")));
  const fillerByMalAndEp = new Map<string, AnimeFillerType>();
  if (malIds.length > 0) {
    const fillersRes = await query<{ mal_id: number; episode_number: number; filler_type: AnimeFillerType }>(
      `SELECT mal_id, episode_number, filler_type FROM anime_fillers WHERE mal_id = ANY($1)`,
      [malIds],
    );
    for (const f of fillersRes.rows) {
      fillerByMalAndEp.set(`${f.mal_id}:${f.episode_number}`, f.filler_type);
    }
  }

  const defaultMappings = mappingsResult.rows.filter((m) => m.season_number === null);

  const rows = episodesResult.rows.map((ep) => {
    const seasonMappings = mappingsBySeason.get(ep.season_number) ?? (defaultMappings.length > 0 ? defaultMappings : []);
    const match = seasonMappings.find((m) => ep.episode_number > m.episode_offset) ?? seasonMappings[seasonMappings.length - 1];
    const xemEp = xemBySeasonAndEp.get(`${ep.season_number}:${ep.episode_number}`);
    const sceneNames = extractSceneNamesForSeason(xemSeriesNames, ep.season_number) ?? null;
    const malEp = match ? Math.max(1, ep.episode_number - match.episode_offset) : null;
    const fillerType = (match?.mal_id && malEp) ? (fillerByMalAndEp.get(`${match.mal_id}:${malEp}`) ?? null) : null;
    return {
      season_number: ep.season_number,
      tmdb_episode_number: ep.episode_number,
      mal_id: match?.mal_id ?? null,
      mal_episode_number: malEp,
      episode_offset: match?.episode_offset ?? 0,
      anilist_id: match?.anilist_id ?? null,
      anidb_id: xemEp?.anidb_id ?? match?.anidb_id ?? null,
      tvdb_id: tvdbId ?? null,
      scene: (xemEp && xemEp.scene_season !== null && xemEp.scene_episode !== null) ? {
        season: xemEp.scene_season,
        episode: xemEp.scene_episode,
        absolute: xemEp.scene_absolute,
      } : null,
      scene_names: sceneNames,
      filler_type: fillerType,
      is_filler: fillerType === "filler",
      anidb: (xemEp && (xemEp.anidb_season !== null || xemEp.anidb_episode !== null || xemEp.anidb_absolute !== null)) ? {
        id: xemEp.anidb_id ?? match?.anidb_id ?? null,
        season: xemEp.anidb_season,
        episode: xemEp.anidb_episode,
        absolute: xemEp.anidb_absolute,
      } : (match?.anidb_id || xemEp?.anidb_id ? {
        id: match?.anidb_id ?? xemEp?.anidb_id ?? null,
        season: null,
        episode: null,
        absolute: null,
      } : null),
      tvdb: tvdbId ? {
        id: tvdbId,
        season: ep.season_number,
        episode: ep.episode_number,
        absolute: xemEp?.absolute_number ?? null,
      } : null,
      name_ru: ep.name_ru,
      name_en: ep.name_en,
      overview_ru: ep.overview_ru,
      overview_en: ep.overview_en,
      air_date: ep.air_date,
      rating_tmdb: ep.rating_tmdb,
      rating_imdb: ep.rating_imdb,
      runtime: ep.runtime,
      still_path: ep.still_path,
    };
  });

  return json({
    data: rows,
    meta: {
      tmdb_id: tmdbId,
      tvdb_id: tvdbId ?? null,
      ...(requestedSeason ? { season_number: requestedSeason } : {}),
      count: rows.length,
    },
  });
}

async function animeEpisodesByTvdb(tvdbId: number, requestedSeason?: number | null) {
  const mapRes = await query<{ tmdb_id: number }>(
    `SELECT tmdb_id FROM anime_mappings WHERE tvdb_id=$1 AND media_type='tv' LIMIT 1`, [tvdbId],
  );
  if (!mapRes.rows[0]) return error(404, "NOT_FOUND", "Anime mapping not found for this TVDB ID");
  return animeEpisodesByTmdb(mapRes.rows[0].tmdb_id, requestedSeason);
}

async function animeEpisodesByAnidb(anidbId: number) {
  const mapRes = await query<{ tmdb_id: number; season_number: number | null }>(
    `SELECT tmdb_id, season_number FROM anime_mappings WHERE anidb_id=$1 AND media_type='tv' LIMIT 1`, [anidbId],
  );
  if (!mapRes.rows[0]) return error(404, "NOT_FOUND", "Anime mapping not found for this AniDB ID");
  return animeEpisodesByTmdb(mapRes.rows[0].tmdb_id, mapRes.rows[0].season_number);
}

async function animeEpisodesByAnilist(anilistId: number) {
  const mapRes = await query<{ tmdb_id: number; season_number: number | null }>(
    `SELECT tmdb_id, season_number FROM anime_mappings WHERE anilist_id=$1 AND media_type='tv' LIMIT 1`, [anilistId],
  );
  if (!mapRes.rows[0]) return error(404, "NOT_FOUND", "Anime mapping not found for this AniList ID");
  return animeEpisodesByTmdb(mapRes.rows[0].tmdb_id, mapRes.rows[0].season_number);
}

async function animeEpisodesByKitsu(kitsuId: number) {
  const mapRes = await query<{ tmdb_id: number; season_number: number | null }>(
    `SELECT tmdb_id, season_number FROM anime_mappings WHERE kitsu_id=$1 AND media_type='tv' LIMIT 1`, [kitsuId],
  );
  if (!mapRes.rows[0]) return error(404, "NOT_FOUND", "Anime mapping not found for this Kitsu ID");
  return animeEpisodesByTmdb(mapRes.rows[0].tmdb_id, mapRes.rows[0].season_number);
}

function episodeNumbers(value: string | null): { numbers: number[] | null; invalid: boolean } {
  const raw = (value ?? "").trim();
  if (!raw || raw.toLowerCase() === "all") return { numbers: null, invalid: false };
  const numbers = new Set<number>();
  for (const part of raw.split(",")) {
    const token = part.trim();
    if (!token) return { numbers: null, invalid: true };
    if (token.includes("-")) {
      const [startRaw, endRaw] = token.split("-", 2);
      const start = Number(startRaw);
      const end = Number(endRaw);
      if (!Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start < 1 || end < start || end > 100_000) {
        return { numbers: null, invalid: true };
      }
      for (let number = start; number <= end; number++) numbers.add(number);
    } else {
      const number = Number(token);
      if (!Number.isSafeInteger(number) || number < 1 || number > 100_000) {
        return { numbers: null, invalid: true };
      }
      numbers.add(number);
    }
  }
  return { numbers: [...numbers].sort((left, right) => left - right), invalid: false };
}

function freshness(date: Date | null | undefined) {
  const ms = date ? date.getTime() : null;
  return {
    updatedAt: date?.toISOString() ?? null,
    updatedAtMs: ms,
    ageSeconds: ms === null ? null : Math.max(0, Math.round((Date.now() - ms) / 1000)),
  };
}

function providerDataJson(data: SkipProviderData[]) {
  return data.map((provider) => ({
    provider: provider.provider,
    name: provider.name,
    url: provider.url,
    status: provider.status,
    ...freshness(provider.updatedAt),
    sourceUpdatedAt: provider.sourceUpdatedAt?.toISOString() ?? null,
    retryAfter: provider.retryAfter,
    markers: provider.markers,
    flags: provider.flags,
    selectedDurationMs: provider.selectedDurationMs,
    cuts: provider.cuts.map((cut) => ({
      durationMs: cut.durationMs,
      ...freshness(cut.updatedAt),
      sourceUpdatedAt: cut.sourceUpdatedAt?.toISOString() ?? null,
      confidence: cut.confidence,
      exact: cut.exact ?? null,
      markers: cut.markers,
      flags: cut.flags,
      variants: cut.variants,
    })),
  }));
}

async function skipMarkers(
  request: NextRequest,
  tmdbId: number,
  type: MediaType,
  season?: number,
  episodeNumber?: number,
) {
  const providers = parseSkipProviders(request.nextUrl.searchParams.get("providers"));
  if (!providers) {
    return error(400, "INVALID_REQUEST", "providers must be auto, theintrodb, introdb_app, aniskip, skipdb or a comma-separated combination (introdb is accepted as a legacy alias)");
  }
  if (providers.mode === "explicit" && providers.providers.length === 1
    && providers.providers[0] === "aniskip" && type !== "tv") {
    return error(400, "INVALID_REQUEST", "providers=aniskip is only available for TV episodes");
  }
  if (type === "tv" && (season === undefined || episodeNumber === undefined)) {
    return error(400, "INVALID_REQUEST", "season and episode are required for TV skip markers");
  }

  const rawMalId = request.nextUrl.searchParams.get("mal_id");
  const malId = rawMalId === null ? undefined : id(rawMalId);
  if (rawMalId !== null && malId === null) {
    return error(400, "INVALID_REQUEST", "mal_id must be a positive integer");
  }
  const rawMalEpisode = request.nextUrl.searchParams.get("mal_episode");
  const malEpisode = rawMalEpisode === null ? undefined : id(rawMalEpisode);
  if (rawMalEpisode !== null && malEpisode === null) {
    return error(400, "INVALID_REQUEST", "mal_episode must be a positive integer");
  }
  if (malEpisode !== undefined && malId === undefined) {
    return error(400, "INVALID_REQUEST", "mal_episode requires mal_id");
  }
  if (malId !== undefined) {
    if (providers.mode === "auto" || !providers.providers.includes("aniskip")) {
      return error(400, "INVALID_REQUEST", "mal_id requires providers=aniskip or providers=theintrodb,aniskip");
    }
    if (type !== "tv" || season === undefined || episodeNumber === undefined) {
      return error(400, "INVALID_REQUEST", "mal_id is only available for TV episodes");
    }
  }

  const rawDuration = request.nextUrl.searchParams.get("duration_ms");
  let durationMs: number | undefined;
  if (rawDuration !== null) {
    const parsed = Number(rawDuration);
    if (!Number.isSafeInteger(parsed) || parsed <= 0 || parsed > 86_400_000) {
      return error(400, "INVALID_REQUEST", "duration_ms must be a positive integer (milliseconds)");
    }
    durationMs = parsed;
  }

  const title = await query<{ imdb_id: string | null }>("SELECT imdb_id FROM titles WHERE id=$1 AND media_type=$2", [tmdbId, type]);
  if (!title.rows[0]) return error(404, "NOT_FOUND", "Title not found");

  let resolvedSeason = season;
  let resolvedEpisode = episodeNumber;
  let resolvedVirtual = false;
  if (type === "tv" && season !== undefined && episodeNumber !== undefined) {
    const resolved = await resolveSkipEpisode(tmdbId, season, episodeNumber);
    resolvedSeason = resolved.season;
    resolvedEpisode = resolved.episode;
    resolvedVirtual = resolved.virtual;

    const seasonInfo = await query<{ episode_count: number | null }>(
      `SELECT episode_count FROM seasons WHERE tmdb_id=$1 AND media_type='tv' AND season_number=$2`,
      [tmdbId, resolvedSeason],
    );
    const episodeCount = seasonInfo.rows[0]?.episode_count;
    if (typeof episodeCount === "number" && episodeCount > 0
      && resolvedEpisode !== undefined && resolvedEpisode > episodeCount) {
      return error(404, "NOT_FOUND", "Episode not found");
    }
  }

  // A coarse runtime fallback lets us reject obviously wrong boundaries even
  // when the client does not send duration_ms (e.g. credits at second zero).
  if (durationMs === undefined) {
    const runtime = type === "movie"
      ? await query<{ runtime: number | null }>(
          "SELECT runtime FROM titles WHERE id=$1 AND media_type='movie'",
          [tmdbId],
        )
      : await query<{ runtime: number | null }>(
          `SELECT e.runtime FROM episodes e JOIN seasons s ON s.id=e.season_id
           WHERE s.tmdb_id=$1 AND s.media_type='tv' AND s.season_number=$2 AND e.episode_number=$3`,
          [tmdbId, resolvedSeason, resolvedEpisode],
        );
    const minutes = runtime.rows[0]?.runtime;
    if (typeof minutes === "number" && Number.isFinite(minutes) && minutes > 0) {
      durationMs = Math.round(minutes * 60_000);
    }
  }

  const result = await getOrFetchSkipMarkers(
    {
      tmdbId, type, season: resolvedSeason, episode: resolvedEpisode, imdbId: title.rows[0].imdb_id,
      malId: malId ?? null, malEpisode: malEpisode ?? null, durationMs: durationMs ?? null,
    },
    providers,
  );
  return json({
    data: result.markers,
    variants: result.variants,
    providerData: providerDataJson(result.providerData),
    meta: {
      found: Boolean(result.markers),
      status: result.status,
      retryAfter: result.retryAfter,
      providers: result.providers,
      sources: result.sources,
      partial: result.partial,
      ...freshness(result.updatedAt),
      stale: result.stale,
      noIntro: result.flags.noIntro,
      noRecap: result.flags.noRecap,
      noCredits: result.flags.noCredits,
      noPreview: result.flags.noPreview,
      durationMs: durationMs ?? null,
      resolved: resolvedVirtual ? { season: resolvedSeason, episode: resolvedEpisode } : null,
    },
  });
}

async function seasonSkipMarkers(
  request: NextRequest,
  tmdbId: number,
  season: number,
) {
  const providers = parseSkipProviders(request.nextUrl.searchParams.get("providers"));
  if (!providers) {
    return error(400, "INVALID_REQUEST", "providers must be auto, theintrodb, introdb_app, aniskip, skipdb or a comma-separated combination");
  }
  const selection = episodeNumbers(request.nextUrl.searchParams.get("episodes"));
  if (selection.invalid) {
    return error(400, "INVALID_REQUEST", "episodes must be all, a comma-separated list or a range like 1-24");
  }

  const rawDuration = request.nextUrl.searchParams.get("duration_ms");
  let durationMs: number | undefined;
  if (rawDuration !== null) {
    const parsed = Number(rawDuration);
    if (!Number.isSafeInteger(parsed) || parsed <= 0 || parsed > 86_400_000) {
      return error(400, "INVALID_REQUEST", "duration_ms must be a positive integer (milliseconds)");
    }
    durationMs = parsed;
  }

  const refresh = ["1", "true", "yes"].includes((request.nextUrl.searchParams.get("refresh") ?? "").toLowerCase());
  if (refresh && !isMasterApiKey(request)) {
    return error(403, "FORBIDDEN", "refresh=true requires a master API key");
  }
  const limit = integer(request.nextUrl.searchParams.get("limit"), 100, 1, 500);
  const result = await getSeasonSkipMarkers(tmdbId, season, {
    mode: providers,
    episodes: selection.numbers,
    durationMs: durationMs ?? null,
    refresh,
    limit,
  });
  if (result.meta.requested === 0) {
    return error(404, "NOT_FOUND", "Season not found or has no episodes");
  }

  const data = result.items.map((item) => {
    const partial = Object.values(item.providers).some((status) => status === "rate_limited" || status === "error" || status === "pending");
    return {
      episodeNumber: item.episodeNumber,
      data: item.markers,
      variants: item.variants,
      providerData: providerDataJson(item.providerData),
      meta: {
        found: Boolean(item.markers),
        status: item.status,
        retryAfter: item.retryAfter,
        providers: item.providers,
        sources: item.sources,
        partial,
        ...freshness(item.updatedAt),
        stale: item.stale,
        noIntro: item.flags.noIntro,
        noRecap: item.flags.noRecap,
        noCredits: item.flags.noCredits,
        noPreview: item.flags.noPreview,
        durationMs: durationMs ?? null,
        resolved: item.resolved,
      },
    };
  });
  const newest = result.items.reduce<Date | null>((latest, item) => {
    if (!item.updatedAt) return latest;
    return !latest || item.updatedAt.getTime() > latest.getTime() ? item.updatedAt : latest;
  }, null);

  return json({
    data,
    meta: {
      count: result.meta.count,
      requested: result.meta.requested,
      truncated: result.meta.requested > result.meta.count,
      refreshed: result.meta.refreshed,
      ...freshness(newest),
      durationMs: durationMs ?? null,
    },
  });
}

async function people(request: NextRequest) {
  const { limit, page, offset } = pagination(request);
  const term = request.nextUrl.searchParams.get("q")?.trim();
  if (term !== undefined && term.length > 100) {
    return error(400, "INVALID_REQUEST", "q must be 2 to 100 characters");
  }
  // one character: too broad to search (a scan of all cast_crew) — an empty page, as for no match
  if (term !== undefined && term.length === 1) {
    return json({ data: [], meta: meta(page, limit, 0, false) });
  }
  // a prefix search: % and _ in q are plain characters, not wildcards (q=%а% would scan and sort all of cast_crew)
  const values = term ? [`${escapeLike(term)}%`, limit + 1, offset] : [limit + 1, offset];
  const resultRows = await memoizeAsync(`people:${term?.toLocaleLowerCase() ?? "all"}:${page}:${limit}`, 30_000, async () => {
    const result = await query(
      `SELECT id, name_ru, name_en, profile_path, birth_date,
              death_date, place_of_birth, imdb_id, known_for_department, popularity
       FROM cast_crew
       ${term ? "WHERE lower(name_ru) LIKE lower($1) ESCAPE '\\' OR lower(name_en) LIKE lower($1) ESCAPE '\\'" : ""}
       ORDER BY name_ru NULLS LAST, name_en NULLS LAST LIMIT $${term ? 2 : 1} OFFSET $${term ? 3 : 2}`, values,
    );
    return result.rows;
  });
  const rows = resultRows.slice(0, limit);
  return json({ data: rows, meta: meta(page, limit, rows.length, resultRows.length > limit) });
}

async function person(personId: number) {
  const result = await query(
    `SELECT id, name_ru, name_en, profile_path, birth_date,
            death_date, place_of_birth, imdb_id, known_for_department, popularity
     FROM cast_crew WHERE id=$1`, [personId],
  );
  if (!result.rows[0]) return error(404, "NOT_FOUND", "Person not found");
  return json({ data: result.rows[0], meta: { source: "tmdb" } });
}

async function filmography(request: NextRequest, personId: number) {
  const locale = requestLocale(request);
  const payload = await cachedEndpoint(`person:filmography:${personId}:${localeKey(locale)}`, "title", 3600, async () => {
    const result = await queryPrepared<TitleRow & { profession: string; character_ru: string | null; character_en: string | null }>(
      "person-filmography",
      `SELECT ${titleColumns}, mc.profession, mc.character_ru, mc.character_en
       FROM movie_cast mc JOIN titles i ON i.id=mc.movie_id AND i.media_type=mc.media_type
       WHERE mc.person_id=$1 ORDER BY i.year DESC NULLS LAST, i.popularity DESC NULLS LAST LIMIT 100`, [personId],
    );
    return { data: result.rows.map((row) => ({ ...titleResource(row, new Set(), locale), credit: { profession: row.profession, character: row.character_ru ?? row.character_en } })), meta: { count: result.rowCount ?? 0 } };
  });
  return json(payload);
}

function mergeCatalogEntries(rows: Array<{ name: string; titles: number }>) {
  const merged = new Map<string, { name: string; titles: number }>();
  for (const row of rows) {
    const key = row.name.trim().toLocaleLowerCase("ru");
    const existing = merged.get(key);
    if (existing) existing.titles += row.titles;
    else merged.set(key, { ...row });
  }
  return [...merged.values()].sort((left, right) => right.titles - left.titles);
}

async function countryCatalogRows(locale: RequestLocale | null) {
  const result = await query<{ kind: string; value: string; titles: string }>(
    `SELECT 'code' AS kind, code AS value, count(*)::text AS titles
     FROM titles, unnest(country_codes) code
     WHERE country_codes IS NOT NULL AND cardinality(country_codes) > 0 AND tmdb_status='done'
     GROUP BY code
     UNION ALL
     SELECT 'name' AS kind, trim(token) AS value, count(*)::text AS titles
     FROM titles, unnest(string_to_array(countries_ru, ',')) token
     WHERE (country_codes IS NULL OR cardinality(country_codes) = 0)
       AND countries_ru IS NOT NULL AND tmdb_status='done'
       AND btrim(token) <> ''
     GROUP BY trim(token)`,
  );
  return mergeCatalogEntries(result.rows.map((row) => ({
    name: row.kind === "code" ? localizeCountryCode(row.value, locale) : localizeCountry(row.value, locale),
    titles: Number(row.titles),
  })));
}

async function dictionary(request: NextRequest, column: "genres_ru" | "countries_ru") {
  const locale = requestLocale(request);
  const language = labelLocale(locale);
  const data = await cachedEndpoint(`catalog:${column}:${language}`, "catalog", 604800, async () => {
    if (column === "countries_ru") return countryCatalogRows(locale);
    const result = await query<{ value: string; titles: string }>(
      `SELECT trim(value) AS value, count(*)::text AS titles
       FROM titles, unnest(string_to_array(${column}, ',')) value
       WHERE ${column} IS NOT NULL AND tmdb_status='done'
       GROUP BY trim(value) ORDER BY count(*) DESC`,
    );
    return mergeCatalogEntries(result.rows.map((row) => ({
      name: localizeGenre(row.value, locale),
      titles: Number(row.titles),
    })));
  });
  return json({ data }, { headers: { "Cache-Control": "private, max-age=3600" } });
}

async function catalogFilters(request: NextRequest) {
  const locale = requestLocale(request);
  const language = labelLocale(locale);
  const data = await cachedEndpoint(`catalog:filters:${language}`, "catalog", 604800, async () => {
    const genreRows = async () => {
      const result = await query<{ value: string; titles: string }>(
        `SELECT trim(value) AS value, count(*)::text AS titles
         FROM titles, unnest(string_to_array(genres_ru, ',')) value
         WHERE genres_ru IS NOT NULL AND tmdb_status='done'
         GROUP BY trim(value) ORDER BY count(*) DESC`,
      );
      return mergeCatalogEntries(result.rows.map((row) => ({ name: localizeGenre(row.value, locale), titles: Number(row.titles) })));
    };
    const yearRows = async () => {
      const result = await query<{ year: number; titles: string }>(
        `SELECT year,count(*)::text titles FROM titles
         WHERE year IS NOT NULL AND tmdb_status='done'
         GROUP BY year ORDER BY year DESC`,
      );
      return result.rows.map((row) => ({ year: row.year, titles: Number(row.titles) }));
    };
    const voiceoverRows = async () => {
      const result = await query<{ name: string; titles: string }>(
        `SELECT value name,count(*)::text titles FROM titles,
         LATERAL jsonb_array_elements_text(COALESCE(voiceovers,'[]'::jsonb)) value
         WHERE tmdb_status='done'
         GROUP BY value ORDER BY count(*) DESC LIMIT 500`,
      );
      return result.rows.map((row) => ({ name: row.name, titles: Number(row.titles) }));
    };
    const [genres, countries, yearsData, voiceoversData] = await Promise.all([
      genreRows(),
      countryCatalogRows(locale),
      yearRows(),
      voiceoverRows(),
    ]);
    return { genres, countries, years: yearsData, voiceovers: voiceoversData };
  });
  return json({ data }, { headers: { "Cache-Control": "private, max-age=3600" } });
}

async function years() {
  const data = await cachedEndpoint("catalog:years", "catalog", 604800, async () => {
    const result = await query<{ year: number; titles: string }>(
      `SELECT year,count(*)::text titles FROM titles WHERE year IS NOT NULL AND tmdb_status='done'
       GROUP BY year ORDER BY year DESC`,
    );
    return result.rows.map((row) => ({ year: row.year, titles: Number(row.titles) }));
  });
  return json({ data }, { headers: { "Cache-Control": "private, max-age=3600" } });
}

async function voiceovers() {
  const data = await cachedEndpoint("catalog:voiceovers", "catalog", 604800, async () => {
    const result = await query<{ name: string; titles: string }>(
      `SELECT value name,count(*)::text titles FROM titles,
       LATERAL jsonb_array_elements_text(COALESCE(voiceovers,'[]'::jsonb)) value
       GROUP BY value ORDER BY count(*) DESC LIMIT 500`,
    );
    return result.rows.map((row) => ({ name: row.name, titles: Number(row.titles) }));
  });
  return json({ data }, { headers: { "Cache-Control": "private, max-age=3600" } });
}

async function suggestions(request: NextRequest) {
  const term = request.nextUrl.searchParams.get("q")?.trim();
  if (!term || term.length < 2) {
    return json({ data: [], meta: { count: 0 } }, {
      headers: { "Cache-Control": "public, max-age=60, s-maxage=300, stale-while-revalidate=600" },
    });
  }
  if (term.length > 100) return error(400, "INVALID_REQUEST", "q must contain from 2 to 100 characters");
  const limit = integer(request.nextUrl.searchParams.get("limit"), 8, 1, 20);
  const typeValue = request.nextUrl.searchParams.get("type");
  const type = typeValue ? mediaType(typeValue) : null;
  if (typeValue && !type) return error(400, "INVALID_REQUEST", "type must be movie or tv");
  const rawYear = request.nextUrl.searchParams.get("year");

  const cacheKey = `search:suggest:${term.toLowerCase()}:${type ?? "all"}:${rawYear ?? "all"}:${limit}`;
  const rows = await memoizeAsync(cacheKey, 60_000, async () => {
    const searchQuery = buildTitleSearchQuery({
      columns: `i.id, i.media_type AS type, i.title_ru, i.title_en, i.original_title, i.year,
        COALESCE(i.tmdb_poster_path, i.apbugall_poster_path) AS poster,
        NULLIF(ROUND(((COALESCE(NULLIF(i.rating_kp, 0), 0) + COALESCE(NULLIF(i.rating_imdb, 0), 0) + COALESCE(NULLIF(i.rating_tmdb, 0), 0)) /
          NULLIF((CASE WHEN i.rating_kp > 0 THEN 1 ELSE 0 END + CASE WHEN i.rating_imdb > 0 THEN 1 ELSE 0 END + CASE WHEN i.rating_tmdb > 0 THEN 1 ELSE 0 END), 0)
        )::numeric, 1), 0)::real AS rating,
        (COALESCE(i.votes_kp, 0) + COALESCE(i.votes_imdb, 0) + COALESCE(i.votes_tmdb, 0))::integer AS votes`,
      term, rawYear, type, limit, thePrefix: true,
    });
    if (!searchQuery) return null;
    const result = await query(searchQuery.text, searchQuery.values);
    return result.rows.slice(0, limit);
  });

  if (rows === null) return error(400, "INVALID_REQUEST", "year must be a valid year");
  return json({ data: rows, meta: { count: rows.length } }, {
    headers: { "Cache-Control": "public, max-age=60, s-maxage=300, stale-while-revalidate=600" },
  });
}

async function releaseCalendar(request: NextRequest) {
  const locale = requestLocale(request);
  const today = new Date().toISOString().slice(0, 10);
  const defaultTo = new Date(Date.now() + 30 * 86400_000).toISOString().slice(0, 10);
  const from = validDate(request.nextUrl.searchParams.get("from") ?? today);
  const to = validDate(request.nextUrl.searchParams.get("to") ?? defaultTo);
  if (!from || !to || from > to) return error(400, "INVALID_REQUEST", "from and to must be valid dates and from must not exceed to");
  if ((Date.parse(to) - Date.parse(from)) / 86400_000 > 93) return error(400, "INVALID_REQUEST", "date range cannot exceed 93 days");
  const typeValue = request.nextUrl.searchParams.get("type");
  const type = typeValue ? mediaType(typeValue) : null;
  if (typeValue && !type) return error(400, "INVALID_REQUEST", "type must be movie or tv");
  const limit = integer(request.nextUrl.searchParams.get("limit"), 50, 1, 100);
  const values: unknown[] = [from, to, limit];
  const typeClause = type ? " AND i.media_type=$4" : "";
  if (type) values.push(type);
  const result = await query<TitleRow>(
    `SELECT ${titleColumns} FROM titles i
     WHERE i.tmdb_status='done' AND i.release_date BETWEEN $1 AND $2${typeClause}
     ORDER BY i.release_date ASC, i.popularity DESC NULLS LAST, i.id ASC LIMIT $3`, values,
  );
  return json({ data: result.rows.map((row) => titleResource(row, new Set(), locale)), meta: { from, to, count: result.rowCount ?? 0 } });
}

async function changes(request: NextRequest) {
  const limit = integer(request.nextUrl.searchParams.get("limit"), 100, 1, 500);
  const cursorValue = request.nextUrl.searchParams.get("cursor");
  const cursor = decodeCursor(cursorValue);
  if (cursorValue && !cursor) return error(400, "INVALID_REQUEST", "Invalid cursor");
  const since = request.nextUrl.searchParams.get("since");
  if (!cursor && since && Number.isNaN(Date.parse(since))) return error(400, "INVALID_REQUEST", "since must be an ISO date-time");
  const start = cursor?.updatedAt ?? since ?? new Date(Date.now() - 86400_000).toISOString();
  const typeValue = request.nextUrl.searchParams.get("type");
  const type = typeValue ? mediaType(typeValue) : null;
  if (typeValue && !type) return error(400, "INVALID_REQUEST", "type must be movie or tv");
  const cursorId = cursor?.id ?? 0;
  const cursorType = cursor?.type ?? "movie";
  const typeClause = type ? " AND media_type=$5" : "";
  const result = await query<{ id: number; media_type: MediaType; updated_at: string; kp_id: number | null }>(
    `SELECT id,media_type,updated_at,kp_id FROM titles
     WHERE tmdb_status='done' AND (updated_at,id,media_type) > ($1::timestamptz,$2,$3)${typeClause}
     ORDER BY updated_at ASC,id ASC,media_type ASC LIMIT $4`, type ? [start, cursorId, cursorType, limit + 1, type] : [start, cursorId, cursorType, limit + 1],
  );
  const hasMore = result.rows.length > limit;
  const rows = result.rows.slice(0, limit);
  const last = rows.at(-1);
  const payload = {
    data: rows.map((row) => ({ id: { tmdb: row.id, kinopoisk: row.kp_id }, type: row.media_type, updatedAt: row.updated_at })),
    meta: { count: rows.length, hasMore, nextCursor: hasMore && last ? encodeCursor({ updatedAt: last.updated_at, id: last.id, type: last.media_type }) : null },
  };
  const etag = `"${createHash("sha1").update(JSON.stringify(payload)).digest("hex")}"`;
  if (request.headers.get("if-none-match") === etag) {
    return new NextResponse(null, { status: 304, headers: { ETag: etag, "Cache-Control": "private, no-store" } });
  }
  return json(payload, { headers: { ETag: etag } });
}

async function warmRecommendationPeople(tmdbId: number, type: MediaType) {
  await query(
    `WITH target_people AS (
       SELECT DISTINCT person_id, profession
       FROM movie_cast WHERE movie_id=$1 AND media_type=$2
     ), people_to_warm AS (
       SELECT tp.person_id, tp.profession
       FROM target_people tp
       WHERE NOT EXISTS (
         SELECT 1 FROM recommendation_person_cache pc
         WHERE pc.person_id=tp.person_id AND pc.profession=tp.profession AND pc.expires_at > NOW()
       )
     ), ranked AS (
       SELECT mc.person_id, mc.profession, mc.movie_id, mc.media_type,
         ROW_NUMBER() OVER (
           PARTITION BY mc.person_id, mc.profession
           ORDER BY i.popularity DESC NULLS LAST, mc.movie_id ASC
         ) AS position
       FROM movie_cast mc JOIN people_to_warm pw
         ON pw.person_id=mc.person_id AND pw.profession=mc.profession
       JOIN titles i ON i.id=mc.movie_id AND i.media_type=mc.media_type
       WHERE i.tmdb_status='done' AND NOT (i.id=$1 AND i.media_type=$2)
     )
     INSERT INTO recommendation_person_cache
       (person_id,profession,payload_ids,expires_at)
     SELECT person_id, profession,
       array_agg(CASE media_type WHEN 'tv' THEN -movie_id ELSE movie_id END ORDER BY position),
       NOW()+INTERVAL '30 days'
     FROM ranked WHERE position <= 1000
     GROUP BY person_id,profession
     ON CONFLICT (person_id,profession) DO UPDATE SET
       payload_ids=EXCLUDED.payload_ids, expires_at=EXCLUDED.expires_at`, [tmdbId, type],
  );
}

/**
 * Rebuild a cached recommendation response from the compact [id,type,score]
 * triples. Full cards are read from titles, so the cache stores only
 * the expensive ranking result instead of duplicating every card ~20 times.
 */
async function cachedRecommendationResponse(entries: CachedRecommendation[], locale: RequestLocale | null = null) {
  if (entries.length === 0) {
    return { data: [], meta: { count: 0, scoring: RECOMMENDATION_SCORING, source: "local" } };
  }

  const unique = new Map<string, CachedRecommendation>();
  for (const entry of entries) unique.set(`${entry.id}:${entry.type}`, entry);
  const values: unknown[] = [];
  const tuples = [...unique.values()].map((entry) => {
    values.push(entry.id, entry.type);
    return `($${values.length - 1}::bigint,$${values.length}::text)`;
  });
  const result = await query<TitleRow>(
    `SELECT ${titleColumns} FROM titles i
     WHERE (i.id,i.media_type) IN (${tuples.join(",")}) AND i.tmdb_status='done'`, values,
  );
  const resources = new Map(result.rows.map((row) => [`${row.id}:${row.media_type}`, titleResource(row, new Set(), locale)]));
  const data = mergeCachedRecommendationResources(entries, resources);
  return { data, meta: { count: data.length, scoring: RECOMMENDATION_SCORING, source: "local" } };
}

async function cachedRecommendationPayload(payload: unknown, locale: RequestLocale | null = null) {
  if (isLegacyRecommendationCache(payload)) return payload;
  const entries = decodeRecommendationCache(payload);
  return entries ? await cachedRecommendationResponse(entries, locale) : null;
}

/**
 * Rank candidates with explainable, bounded features. Candidate generation is
 * deliberately capped before the scoring joins so a recommendation request
 * never scans the whole catalogue.
 */
async function externalLinkPayload(
  type: MediaType,
  tmdbId: number,
  locale: ReturnType<typeof requestLocale>,
  force: boolean,
  kind: "similar" | "recommendations",
  limit: number,
) {
  const column = kind === "recommendations" ? "recommendation_ids" : "similar_ids";
  // Cache one payload for the common 12/20 requests and one for the 60 max.
  // The response is sliced to the requested limit by rankedTitles, so a
  // limit=12 request can reuse the limit=20 cache entry.
  const target = limit <= 20 ? 20 : 60;
  const links = await query<{ ids: number[] }>(
    `SELECT ${column} AS ids FROM title_tmdb_links WHERE item_id=$1 AND media_type=$2`,
    [tmdbId, type],
  );
  const ids = Array.from(new Set(
    (links.rows[0]?.ids ?? [])
      .filter((value): value is number => Number.isInteger(value) && value > 0),
  )).slice(0, 60);
  if (ids.length < 3) return null;

  const load = async () => {
    const tuples = ids.map((_, index) => `($${index * 2 + 1},$${index * 2 + 2})`).join(",");
    const values = ids.flatMap((value) => [value, type]);
    const rows = await query<TitleRow>(
      `SELECT ${titleColumns} FROM titles i
       WHERE (i.id, i.media_type) IN (${tuples})
         AND i.tmdb_status IN ('done', 'ignored')`,
      values,
    );
    if (rows.rows.length < 3) return null;
    const byKey = new Map(rows.rows.map((row) => [`${row.id}:${row.media_type}`, row]));
    const candidateIds = rows.rows.map((row) => row.id);
    const scored = await query<TitleRow & { recommendation_score: number }>(
      buildRecommendationQuery(titleColumns),
      [tmdbId, type, target, candidateIds],
    );
    const scores = new Map(
      scored.rows.map((row) => [`${row.id}:${row.media_type}`, Number(row.recommendation_score.toFixed(4))]),
    );
    const externalRows = ids
      .map((value) => byKey.get(`${value}:${type}`))
      .filter((row): row is TitleRow => Boolean(row))
      .slice(0, target);
    const data = externalRows.map((row) => ({
      ...titleResource(row, new Set(), locale),
      recommendationScore: scores.get(`${row.id}:${row.media_type}`) ?? 0,
    }));
    if (data.length < 3) return null;
    let source: "tmdb" | "tmdb+local" = "tmdb";
    if (data.length < target) {
      const seen = new Set(rows.rows.map((row) => `${row.id}:${row.media_type}`));
      const local = await query<TitleRow & { recommendation_score: number }>(
        buildRecommendationQuery(titleColumns),
        [tmdbId, type, target, []],
      );
      for (const row of local.rows) {
        const key = `${row.id}:${row.media_type}`;
        if (seen.has(key)) continue;
        seen.add(key);
        data.push({
          ...titleResource(row, new Set(), locale),
          recommendationScore: Number(row.recommendation_score.toFixed(4)),
        });
        if (data.length >= target) break;
      }
      if (data.length > externalRows.length) source = "tmdb+local";
    }
    return {
      data,
      meta: {
        count: data.length,
        scoring: kind === "recommendations"
          ? "tmdb-recommendations+local-score"
          : "tmdb-similar+local-score",
        source,
      },
    };
  };

  const key = `${kind}:v2:${type}:${tmdbId}:${target}:${localeKey(locale)}`;
  if (force) {
    const payload = await load();
    if (payload) await writeSharedCache(key, "title", payload, 21600);
    return payload;
  }
  return cachedEndpoint(key, "title", 21600, load);
}


async function rankedTitles(
  type: MediaType,
  tmdbId: number,
  request: NextRequest,
  kind: "similar" | "recommendations" = "similar",
) {
  const limit = integer(request.nextUrl.searchParams.get("limit"), 20, 1, 60);
  const cacheLimit = 60;
  const algorithmVersion = "ranking-v4";
  const force = request.nextUrl.searchParams.get("force") === "true" && isMasterApiKey(request);
  const locale = requestLocale(request);
  const external = await externalLinkPayload(type, tmdbId, locale, force, kind, limit);
  if (external) {
    return json({
      data: external.data.slice(0, limit),
      meta: { ...external.meta, count: Math.min(limit, external.data.length) },
    });
  }
  const runScoring = async () => withSharedSingleflight(`recommendation:${algorithmVersion}:${type}:${tmdbId}:${localeKey(locale)}`, async () => {
    const cached = await query<{ target_updated_at: string; cache_target_updated_at: string | null; is_fresh: boolean; is_not_expired: boolean; payload: unknown }>(
      `SELECT i.recommendation_updated_at AS target_updated_at, c.target_updated_at AS cache_target_updated_at,
              (c.expires_at > NOW()) AS is_not_expired,
              (c.expires_at > NOW() AND abs(extract(epoch from (c.target_updated_at - i.recommendation_updated_at))) < 2) AS is_fresh,
              c.payload
       FROM titles i
       LEFT JOIN recommendation_cache c
         ON c.target_id=i.id AND c.target_media_type=i.media_type
        AND c.algorithm_version=$3
       WHERE i.id=$1 AND i.media_type=$2 AND i.tmdb_status='done'`, [tmdbId, type, algorithmVersion],
    );
    const cachedPayload = cached.rows[0]?.payload;
    if (!force && cached.rows[0]?.is_fresh && cachedPayload) {
      const cachedResponse = await cachedRecommendationPayload(cachedPayload, locale);
      if (cachedResponse) return cachedResponse;
    }
    // A stale result is better than making the first request wait for a full
    // rebuild. The background precompute worker will refresh it asynchronously.
    if (!force && cached.rows[0]?.is_not_expired && cachedPayload) {
      const cachedResponse = await cachedRecommendationPayload(cachedPayload, locale);
      if (cachedResponse) return cachedResponse;
    }
    const targetUpdatedAt = cached.rows[0]?.target_updated_at;
    if (!targetUpdatedAt) return { data: [], meta: { count: 0, scoring: RECOMMENDATION_SCORING, source: "local" } };
    await warmRecommendationPeople(tmdbId, type);
    const result = await query<TitleRow & { recommendation_score: number }>(
      buildRecommendationQuery(titleColumns),
      [tmdbId, type, cacheLimit, []],
    );
    const responsePayload = {
      data: result.rows.map((row) => ({ ...titleResource(row, new Set(), locale), recommendationScore: Number(row.recommendation_score.toFixed(4)) })),
      meta: { count: result.rowCount ?? 0, scoring: RECOMMENDATION_SCORING, source: "local" },
    };
    const cacheEntries: CachedRecommendation[] = result.rows.map((row) => ({
      id: row.id,
      type: row.media_type,
      score: Number(row.recommendation_score.toFixed(4)),
    }));
    await query(
      `INSERT INTO recommendation_cache
         (target_id,target_media_type,algorithm_version,target_updated_at,expires_at,payload)
       VALUES ($1,$2,$3,(SELECT recommendation_updated_at FROM titles WHERE id=$1 AND media_type=$2),NOW()+INTERVAL '30 days',$4::json)
       ON CONFLICT (target_id,target_media_type,algorithm_version) DO UPDATE SET
         target_updated_at=EXCLUDED.target_updated_at,
         expires_at=EXCLUDED.expires_at,
         payload=EXCLUDED.payload,
         created_at=NOW()`, [tmdbId, type, algorithmVersion, JSON.stringify(encodeRecommendationCache(cacheEntries))],
    );
    // A concurrent scoring update may have happened while the cache row was
    // being written; only mark valid when the stored version still matches.
    await query(
      `UPDATE titles i SET recommendation_cache_valid=TRUE
       WHERE i.id=$1 AND i.media_type=$2
         AND EXISTS (
           SELECT 1 FROM recommendation_cache c
           WHERE c.target_id=i.id AND c.target_media_type=i.media_type
             AND c.algorithm_version=$3
             AND c.target_updated_at=i.recommendation_updated_at
         )`, [tmdbId, type, algorithmVersion],
    );
    return responsePayload;
  });
  const payload = force ? await runScoring() : await memoizeAsync(`titles:ranked:v4:${type}:${tmdbId}:${localeKey(locale)}`, 60_000, runScoring);
  return json({
    data: payload.data.slice(0, limit),
    meta: { ...payload.meta, count: Math.min(limit, payload.data.length) },
  });
}

type RichTitleRow = {
  id: number;
  media_type: MediaType;
  kp_id: number | null;
  budget: string | null;
  revenue: string | null;
  kp_premiere_world: string | null;
  kp_premiere_ru: string | null;
  kp_premiere_digital: string | null;
  kp_premiere_dvd: string | null;
  kp_premiere_bluray: string | null;
  kp_distributors: TitleRow["kp_distributors"];
  tmdb_release_dates: TitleRow["tmdb_release_dates"];
  mapping_status: TitleRow["mapping_status"];
  trailer_key_ru: string | null;
  trailer_key_en: string | null;
};

async function richEndpoint(
  request: NextRequest,
  type: MediaType,
  tmdbId: number,
  family: string,
  options: { mediaTypeInQuery?: boolean } = {},
) {
  const titleResult = await query<RichTitleRow>(
    `SELECT id, media_type, kp_id, budget, revenue,
            to_char(kp_premiere_world, 'YYYY-MM-DD') AS kp_premiere_world,
            to_char(kp_premiere_ru, 'YYYY-MM-DD') AS kp_premiere_ru,
            to_char(kp_premiere_digital, 'YYYY-MM-DD') AS kp_premiere_digital,
            to_char(kp_premiere_dvd, 'YYYY-MM-DD') AS kp_premiere_dvd,
            to_char(kp_premiere_bluray, 'YYYY-MM-DD') AS kp_premiere_bluray,
            kp_distributors, tmdb_release_dates, mapping_status, trailer_key_ru, trailer_key_en
     FROM titles
     WHERE id=$1 AND media_type=$2 AND tmdb_status IN ('done', 'ignored')`,
    [tmdbId, type],
  );
  const title = titleResult.rows[0];
  if (!title) return error(404, "NOT_FOUND", "Title not found");
  const kpRichId = title.mapping_status === null || title.mapping_status === "verified" ? title.kp_id : null;
  const rich = await loadRichMetadata(title.id, title.media_type, kpRichId);

  if (family === "facts") {
    const facts = (rich?.facts ?? []).map((fact) => ({ ...fact, text: cleanFactText(fact.text) }));
    return json({ data: facts, meta: { count: facts.length, spoilers: facts.filter((fact) => fact.spoiler).length } });
  }
  if (family === "awards") {
    const awards = rich?.awards ?? [];
    return json({
      data: awards,
      meta: {
        count: awards.length,
        wins: awards.filter((award) => award.win).length,
        nominations: awards.filter((award) => !award.win).length,
      },
    });
  }
  if (family === "box-office") {
    const summary = boxOfficeForTitle(title, rich);
    return json({
      data: summary.items,
      meta: {
        count: summary.items.length,
        budget: summary.budget,
        revenue: summary.revenue,
        currency: summary.currency,
        source: summary.source,
      },
    });
  }
  if (family === "premieres") {
    const premieres = premieresForTitle(title);
    return json({
      data: premieres,
      meta: {
        available: Boolean(
          premieres.world || premieres.russia || premieres.digital || premieres.dvd ||
          premieres.bluray || premieres.physical || premieres.distributors.length
        ),
        sources: premieres.sources,
      },
    });
  }
  if (family === "relations") {
    const all = rich?.relations ?? [];
    const limit = integer(request.nextUrl.searchParams.get("limit"), 500, 1, 1000);
    // On /titles/by/{source}/{id}/relations, `type` is the movie/tv selector
    // required for TMDB, so the relation filter has its own name.
    const relationFilter = request.nextUrl.searchParams.get("relation_type")
      ?? (options.mediaTypeInQuery ? null : request.nextUrl.searchParams.get("type"));
    const enriched = attachLocalRelationIds(all, await loadRelationLocalIds(all));
    const items = filterRelations(enriched, relationFilter, limit);
    return json({ data: items, meta: { count: items.length, total: all.length, counts: relationCounts(all) } });
  }
  if (family === "videos") {
    const all = rich?.videos ?? [];
    const videos = dedupeVideos(all, Boolean(title.trailer_key_ru || title.trailer_key_en));
    return json({ data: videos, meta: { count: videos.length, filtered: all.length - videos.length } });
  }
  if (family === "staff") {
    const creditsList = await creditsRows(title.id, title.media_type);
    const merged = mergeStaffAndCredits(rich?.staff, creditsList);
    const staff = capActorCredits(merged);
    const tmdbOnly = Math.max(0, merged.length - (rich?.staff?.length ?? 0));
    const total = (rich?.staff_total ?? 0) + tmdbOnly;
    return json({
      data: staff,
      meta: { count: staff.length, total, truncated: total > staff.length },
    });
  }
  return error(404, "NOT_FOUND", "Endpoint not found");
}

async function schedule(tmdbId: number) {
  const result = await query(
    `SELECT s.season_number,e.episode_number,e.name_ru,e.name_en,e.air_date,e.runtime,e.still_path
     FROM seasons s JOIN episodes e ON e.season_id=s.id
     WHERE s.tmdb_id=$1 AND s.media_type='tv' AND NULLIF(e.air_date,'')::date >= CURRENT_DATE
     ORDER BY e.air_date ASC,s.season_number ASC,e.episode_number ASC LIMIT 50`, [tmdbId],
  );
  return json({ data: result.rows, meta: { count: result.rowCount ?? 0 } });
}

async function similarTitles(type: MediaType, tmdbId: number, request: NextRequest) {
  return rankedTitles(type, tmdbId, request);
}

async function nextEpisode(tmdbId: number) {
  const result = await query(
    `SELECT s.season_number,e.episode_number,e.name_ru,e.name_en,e.overview_ru,e.overview_en,
       e.air_date,e.runtime,e.still_path
     FROM seasons s JOIN episodes e ON e.season_id=s.id
     WHERE s.tmdb_id=$1 AND s.media_type='tv' AND NULLIF(e.air_date,'')::date >= CURRENT_DATE
     ORDER BY e.air_date ASC,s.season_number ASC,e.episode_number ASC LIMIT 1`, [tmdbId],
  );
  return result.rows[0] ? json({ data: result.rows[0] }) : error(404, "NOT_FOUND", "No upcoming episode found");
}

async function batchTitles(request: NextRequest) {
  const locale = requestLocale(request);
  const include = new Set(splitList(request.nextUrl.searchParams.get("include")));
  const unsupported = [...include].filter((value) => value !== "credits");
  if (unsupported.length) return error(400, "INVALID_REQUEST", `Unsupported include value: ${unsupported.join(", ")}`);
  const contentLength = Number(request.headers.get("content-length") ?? 0);
  if (contentLength > 64 * 1024) return error(413, "INVALID_REQUEST", "Request body is too large");
  let payload: unknown;
  try { payload = await request.json(); } catch { return error(400, "INVALID_REQUEST", "Body must be valid JSON"); }
  const input = (payload as { items?: unknown[] })?.items;
  if (!Array.isArray(input) || input.length < 1 || input.length > 50) return error(400, "INVALID_REQUEST", "items must contain from 1 to 50 identifiers");
  const requested = input.map((entry) => {
    const value = entry as { source?: unknown; id?: unknown; type?: unknown };
    const rawType = value.type == null ? "" : String(value.type).trim();
    const type = rawType ? mediaType(rawType) : null;
    return {
      source: identifierSource(String(value.source ?? "")),
      rawId: String(value.id ?? ""),
      type,
      invalidType: rawType.length > 0 && type === null,
    };
  });
  if (requested.some((item) => !item.source || (item.source === "tmdb" && !item.type) || item.invalidType)) {
    return error(400, "INVALID_REQUEST", "Every item must contain source and id; type is required for TMDB and optional for other sources");
  }
  // Resolve the common direct identifiers in one query. IMDb aliases and
  // anime-only mappings still use the per-item resolver below.
  const directItems = requested.flatMap((item, index) => {
    if (!item.source || !isDirectBatchSource(item.source)) return [];
    const rawId = directBatchId(item.source, item.rawId);
    if (!rawId) return [];
    return [{ index, source: item.source, rawId, type: item.type }];
  });
  const directQuery = buildDirectBatchQuery(directItems);
  let directRows: DirectBatchRow[] = [];
  if (directQuery) {
    try {
      directRows = (await query<DirectBatchRow>(directQuery.text, directQuery.values)).rows;
    } catch (cause) {
      console.error("[titles/batch] direct resolve failed; falling back", cause);
    }
  }
  const directByIndex = new Map(directRows.map((row) => [row.idx, row]));
  const items = await Promise.all(requested.map(async (item, index) => {
    if (!item.source) return null;
    const resolved = directByIndex.get(index) ?? await resolveTitle(item.source, item.rawId, item.type);
    return resolved ? { ...item, id: resolved.id, type: resolved.media_type } : null;
  }));
  const resolvedItems = items.filter((item): item is NonNullable<typeof item> => Boolean(item));
  const values: unknown[] = [];
  const tuples = resolvedItems.map((item) => {
    values.push(item.id, item.type);
    return `($${values.length - 1}::bigint,$${values.length}::text)`;
  });
  if (!tuples.length) return json({ data: requested.map(() => null), meta: { requested: requested.length, found: 0 } });
  const result = await query<TitleRow>(
    // KP-only cards live under negative technical ids and usually have
    // tmdb_status='ignored'. They are still valid records for clients that
    // address the catalog by Kinopoisk id.
    `SELECT ${titleColumns} FROM titles i
     WHERE (i.id,i.media_type) IN (${tuples.join(",")}) AND i.tmdb_status <> 'failed'`, values,
  );
  const resources = new Map<string, Record<string, unknown>>(
    result.rows.map((row) => [creditsKey(row.id, row.media_type), titleResource(row, new Set(), locale)]),
  );
  if (include.has("credits") && result.rows.length) {
    // One query for all requested cards instead of one /credits request per
    // title. titleResource intentionally does not include credits by default.
    const credits = await query<TitleCreditRow>(
      `SELECT mc.movie_id, mc.media_type, p.id, p.name_ru,
         CASE WHEN p.name_en ~ '[А-Яа-яЁё]' THEN NULL ELSE p.name_en END AS name_en,
         p.profile_path, p.birth_date,
         mc.profession, mc.character_ru, mc.character_en, mc.order_index,
         'tmdb' AS source
       FROM movie_cast mc JOIN cast_crew p ON p.id=mc.person_id
       WHERE (mc.movie_id,mc.media_type) IN (${tuples.join(",")})
       ORDER BY mc.movie_id, mc.media_type, mc.profession, mc.order_index NULLS LAST`,
      values,
    );
    for (const [key, rows] of groupCredits(credits.rows)) {
      const resource = resources.get(key);
      if (resource) resource.credits = rows;
    }
  }
  return json({
    data: items.map((item) => item ? resources.get(creditsKey(item.id, item.type)) ?? null : null),
    meta: { requested: requested.length, found: result.rowCount ?? 0, included: [...include] },
  });
}

async function databaseSync(request: NextRequest) {
  const contentLength = Number(request.headers.get("content-length") ?? 0);
  if (contentLength > 50 * 1024 * 1024) return error(413, "INVALID_REQUEST", "Sync payload is too large");
  let payload: unknown;
  try { payload = await request.json(); } catch { return error(400, "INVALID_REQUEST", "Body must be valid JSON"); }
  if (!payload || typeof payload !== "object" || !((payload as { tables?: unknown }).tables)) return error(400, "INVALID_REQUEST", "tables is required");
  const result = await applySync(payload as { tables: Record<string, { upserts?: Record<string, unknown>[]; deletes?: Record<string, unknown>[] }> });
  return json({ data: result });
}

type StoredCollectionRow = {
  payload: CollectionPayload;
  fetched_at: Date | string;
  recent_error: boolean;
};

async function markCollectionFailure(alias: string, page: number, message: string) {
  collectionFailureUntil.set(`${alias}:${page}`, Date.now() + 60_000);
  try {
    await query(
      `UPDATE kp_collections SET last_error_at=NOW(), last_error=$3
       WHERE collection=$1 AND page=$2`,
      [alias, page, message.slice(0, 500)],
    );
  } catch (cause) {
    console.error("[collections] failed to record upstream error", cause);
  }
}

async function enrichCollectionData(data: CollectionCard[]): Promise<CollectionCard[]> {
  if (!data.length) return data;
  const ids = data.map((item) => item.id.kinopoisk);
  const local = await query<{ kp_id: number; id: number; imdb_id: string | null }>(
    `SELECT kp_id,id,imdb_id FROM titles
     WHERE kp_id = ANY($1::bigint[]) AND id > 0`,
    [ids],
  );
  let externalRows: Array<{ kp_id: number } & ExternalCollectionIds> = [];
  try {
    const external = await query<{ kp_id: number } & ExternalCollectionIds>(
      `SELECT kp_id::int AS kp_id,imdb_id,tmdb_id::int AS tmdb_id,status
       FROM kp_external_ids WHERE kp_id = ANY($1::bigint[])`,
      [ids],
    );
    externalRows = external.rows;
  } catch {
    // Migration not applied yet: keep the strict null fallback.
  }
  const byKp = new Map(local.rows.map((row) => [row.kp_id, row]));
  const byExternal = new Map(externalRows.map((row) => [row.kp_id, row]));
  const enriched = data.map((item) => ({ ...item, id: { ...item.id } }));
  for (const item of enriched) {
    const row = byKp.get(item.id.kinopoisk);
    const external = byExternal.get(item.id.kinopoisk);
    if (row) {
      applyLocalCollectionIds(item, row);
      if (!row.imdb_id) applyExternalCollectionIds(item, external);
    } else {
      applyExternalCollectionIds(item, external);
    }
  }
  return enriched;
}

async function collection(request: NextRequest, alias: string) {
  const resolved = resolveCollection(alias);
  if (!resolved) {
    return error(400, "INVALID_REQUEST", "collection must be top250-movies, top250-tv, popular-movies, popular-tv or popular");
  }
  const page = integer(request.nextUrl.searchParams.get("page"), 1, 1, 50);
  // Collections are durable: serve the stored page without touching
  // Kinopoisk. The daily sync worker passes refresh=true with a master key.
  const refresh = request.nextUrl.searchParams.get("refresh") === "true" && isMasterApiKey(request);
  const storedResult = await query<StoredCollectionRow>(
    `SELECT payload, fetched_at,
            last_error_at IS NOT NULL AND last_error_at > NOW() - interval '60 seconds' AS recent_error
     FROM kp_collections WHERE collection=$1 AND page=$2`,
    [resolved.alias, page],
  );
  const stored = storedResult.rows[0];
  const serveStored = async (row: StoredCollectionRow, stale: boolean) => {
    const data = await enrichCollectionData((row.payload.data as CollectionCard[]) ?? []);
    return json(collectionPayloadMeta({ ...row.payload, data }, row.fetched_at, stale), {
      headers: { "Cache-Control": "private, max-age=60" },
    });
  };
  if (stored && !refresh) return serveStored(stored, false);
  const unavailable = () => stored
    ? serveStored(stored, true)
    : error(503, "UPSTREAM_UNAVAILABLE", "Kinopoisk collection is temporarily unavailable");
  const failureKey = `${resolved.alias}:${page}`;
  if (!refresh && !stored && (collectionFailureUntil.get(failureKey) ?? 0) > Date.now()) return unavailable();

  const key = process.env.KP_API_KEY?.trim();
  if (!key) return unavailable();
  const base = process.env.KP_API_BASE!.replace(/\/$/, "");
  const timeoutMs = Math.min(15_000, Math.max(1_000, Number(process.env.KP_COLLECTION_TIMEOUT_MS!)));
  let response: Response;
  try {
    response = await fetch(`${base}/api/v2.2/films/collections?type=${encodeURIComponent(resolved.type)}&page=${page}`, {
      headers: { "X-API-KEY": key, Accept: "application/json" },
      signal: AbortSignal.timeout(timeoutMs),
    });
  } catch {
    await markCollectionFailure(resolved.alias, page, "request failed");
    return unavailable();
  }
  if (response.status !== 200) {
    await markCollectionFailure(resolved.alias, page, `HTTP ${response.status}`);
    return unavailable();
  }
  const payload = await response.json().catch(() => null) as {
    items?: unknown[];
    total?: number;
    totalPages?: number;
  } | null;
  if (!payload || !Array.isArray(payload.items)) {
    await markCollectionFailure(resolved.alias, page, "invalid payload");
    return unavailable();
  }
  const data: CollectionCard[] = payload.items
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === "object"))
    .map(collectionCard)
    .filter((item): item is CollectionCard => Boolean(item));
  const totalPages = typeof payload.totalPages === "number" ? payload.totalPages : null;
  if (!data.length && (totalPages === null || page <= totalPages)) {
    await markCollectionFailure(resolved.alias, page, "empty payload");
    return unavailable();
  }
  const enrichedData = await enrichCollectionData(data);
  const result: CollectionPayload = {
    data: enrichedData,
    meta: {
      collection: resolved.alias,
      page,
      count: enrichedData.length,
      total: payload.total ?? null,
      totalPages,
    },
  };
  if (enrichedData.length) {
    try {
      await query(
        `INSERT INTO kp_collections (collection,page,payload,item_count,fetched_at,last_error_at,last_error)
         VALUES ($1,$2,$3::jsonb,$4,NOW(),NULL,NULL)
         ON CONFLICT (collection,page) DO UPDATE SET
           payload=EXCLUDED.payload,
           item_count=EXCLUDED.item_count,
           fetched_at=NOW(),
           last_error_at=NULL,
           last_error=NULL`,
        [resolved.alias, page, JSON.stringify(result), enrichedData.length],
      );
      collectionFailureUntil.delete(failureKey);
    } catch (cause) {
      console.error("[collections] failed to persist collection page", cause);
    }
  }
  return json(collectionPayloadMeta(result, new Date(), false));
}

const TMDB_COLLECTION_CACHE_NAMESPACE = "tmdb-collection";

class TmdbRequestError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
}

function tmdbApiBase(): string {
  return (process.env.TMDB_API_BASE ?? "https://api.themoviedb.org/3").replace(/\/+$/, "");
}

function tmdbImageBase(): string {
  return (process.env.TMDB_IMAGE_BASE ?? "https://image.tmdb.org/t/p/original").replace(/\/+$/, "");
}

function tmdbCacheTtlSeconds(): number {
  const configured = Number(process.env.TMDB_COLLECTION_CACHE_TTL_SECONDS ?? 21600);
  return Number.isFinite(configured) && configured >= 60 ? Math.round(configured) : 21600;
}

async function fetchTmdbJson(path: string, params: Record<string, string>, timeoutMs = 8000): Promise<Record<string, unknown>> {
  const apiKey = process.env.TMDB_API_KEY?.trim();
  if (!apiKey) throw new TmdbRequestError(503, "TMDB_API_KEY is not configured");
  const url = new URL(`${tmdbApiBase()}/${path.replace(/^\/+/, "")}`);
  for (const [key, value] of Object.entries(params)) url.searchParams.set(key, value);
  url.searchParams.set("api_key", apiKey);
  let response: Response;
  try {
    response = await fetch(url, {
      headers: { Accept: "application/json" },
      signal: AbortSignal.timeout(timeoutMs),
      cache: "no-store",
    });
  } catch (cause) {
    throw new TmdbRequestError(503, `TMDB request failed: ${String(cause)}`);
  }
  if (!response.ok) {
    throw new TmdbRequestError(response.status, `TMDB HTTP ${response.status}`);
  }
  const payload = await response.json().catch(() => null);
  if (!payload || typeof payload !== "object") throw new TmdbRequestError(503, "Invalid TMDB payload");
  return payload as Record<string, unknown>;
}

async function enrichTmdbCards(cards: TmdbCard[], locale: RequestLocale): Promise<TmdbCard[]> {
  if (!cards.length) return cards;
  const ids = [...new Set(cards.map((card) => card.id.tmdb))];
  const result = await query<TitleRow>(
    `SELECT ${titleColumns} FROM titles i WHERE i.id = ANY($1::bigint[])`,
    [ids],
  );
  const overlays = new Map<string, TmdbLocalOverlay>();
  for (const row of result.rows) {
    const resource = titleResource(row, new Set(), null);
    const descriptions = resource.description && typeof resource.description === "object"
      ? resource.description as Record<string, string>
      : null;
    const description = descriptions
      ? locale.language === "en"
        ? descriptions.en ?? descriptions.ru ?? descriptions.short ?? null
        : descriptions.ru ?? descriptions.en ?? descriptions.short ?? null
      : null;
    const ratings = resource.ratings as {
      tmdb?: { value?: number } | null;
      imdb?: { value?: number } | null;
      kinopoisk?: { value?: number } | null;
    };
    overlays.set(`${row.id}:${row.media_type}`, {
      kinopoisk: resource.id.kinopoisk ?? null,
      imdb: resource.id.imdb ?? null,
      title: resource.title as TmdbLocalOverlay["title"],
      description,
      year: resource.release?.year ?? null,
      releaseDate: resource.release?.date ?? null,
      ratings: {
        tmdb: ratings.tmdb?.value ?? null,
        imdb: ratings.imdb?.value ?? null,
        kinopoisk: ratings.kinopoisk?.value ?? null,
      },
      poster: resource.images?.poster ?? null,
      backdrop: resource.images?.backdrop ?? null,
    });
  }
  return cards.map((card) => {
    const local = overlays.get(`${card.id.tmdb}:${card.type}`);
    return local ? mergeTmdbCard(card, local) : card;
  });
}

async function tmdbList(request: NextRequest, alias: string) {
  const resolved = resolveTmdbList(alias);
  if (!resolved) {
    return error(400, "INVALID_REQUEST", `Unknown TMDB list; expected one of: ${Object.keys(TMDB_LISTS).join(", ")}`);
  }
  const page = integer(request.nextUrl.searchParams.get("page"), 1, 1, 500);
  const locale = requestLocale(request) ?? { requested: "ru", language: "ru" as const };
  const language = locale.language === "en" ? "en-US" : "ru-RU";
  const cacheKey = `list:${resolved.alias}:${language}:${page}`;
  const cached = await readSharedCache<TmdbCollectionPayload>(cacheKey, TMDB_COLLECTION_CACHE_NAMESPACE);
  if (cached) {
    return json(cached, { headers: { "Cache-Control": "private, max-age=60" } });
  }
  let payload: TmdbCollectionPayload;
  try {
    payload = await cachedEndpoint(cacheKey, TMDB_COLLECTION_CACHE_NAMESPACE, tmdbCacheTtlSeconds(), async () => {
      const data = await fetchTmdbJson(resolved.path, { language, page: String(page) });
      const rawResults = Array.isArray(data.results) ? data.results : [];
      const cards = rawResults
        .map((item) => item && typeof item === "object"
          ? tmdbListCard(item as Record<string, unknown>, resolved.defaultType, tmdbImageBase())
          : null)
        .filter((card): card is TmdbCard => Boolean(card));
      const enriched = await enrichTmdbCards(cards, locale);
      return {
        data: enriched,
        meta: {
          collection: resolved.alias,
          source: "tmdb",
          page,
          count: enriched.length,
          totalPages: typeof data.total_pages === "number" ? data.total_pages : null,
          total: typeof data.total_results === "number" ? data.total_results : null,
        },
      };
    });
  } catch {
    const stale = await readSharedCacheAny<TmdbCollectionPayload>(cacheKey, TMDB_COLLECTION_CACHE_NAMESPACE);
    if (stale) {
      return json({ ...stale, meta: { ...stale.meta, stale: true } }, {
        headers: { "Cache-Control": "private, max-age=60" },
      });
    }
    return error(503, "UPSTREAM_UNAVAILABLE", "TMDB collection is temporarily unavailable");
  }
  return json(payload, { headers: { "Cache-Control": "private, max-age=60" } });
}

async function tmdbCollectionById(request: NextRequest, collectionId: number, selectedLocale?: RequestLocale) {
  const alias = tmdbCollectionAlias(collectionId);
  const locale = selectedLocale ?? requestLocale(request) ?? { requested: "ru", language: "ru" as const };
  const language = locale.language === "en" ? "en-US" : "ru-RU";
  const storedResult = await query<{ payload: TmdbCollectionPayload; fetched_at: Date }>(
    `SELECT payload, fetched_at FROM kp_collections WHERE collection=$1 AND page=1`,
    [alias],
  );
  const stored = storedResult.rows[0];
  let base = stored?.payload ?? null;
  let fetchedAt = stored?.fetched_at ? new Date(stored.fetched_at).toISOString() : null;
  let stale = false;
  if (!base || !Array.isArray(base.data) || !base.data.length) {
    const cacheKey = `collection:${collectionId}:${language}`;
    try {
      base = await cachedEndpoint(cacheKey, TMDB_COLLECTION_CACHE_NAMESPACE, tmdbCacheTtlSeconds(), async () => {
        const data = await fetchTmdbJson(`collection/${collectionId}`, { language });
        const built = buildTmdbCollectionPayload(data, tmdbImageBase());
        if (!built || !built.data.length) throw new TmdbRequestError(404, "TMDB collection not found");
        return built;
      });
      fetchedAt = new Date().toISOString();
    } catch (cause) {
      const cached = await readSharedCacheAny<TmdbCollectionPayload>(cacheKey, TMDB_COLLECTION_CACHE_NAMESPACE);
      if (cached && Array.isArray(cached.data) && cached.data.length) {
        base = cached;
        stale = true;
      } else if (cause instanceof TmdbRequestError && cause.status === 404) {
        return error(404, "NOT_FOUND", "Collection not found");
      } else {
        return error(503, "UPSTREAM_UNAVAILABLE", "TMDB collection is temporarily unavailable");
      }
    }
  }
  if (!base || !Array.isArray(base.data) || !base.data.length) {
    return error(404, "NOT_FOUND", "Collection not found");
  }
  const data = await enrichTmdbCards(base.data, locale);
  const meta = {
    ...(base.meta ?? {}),
    collection: alias,
    collectionId,
    source: "tmdb",
    page: 1,
    count: data.length,
    total: data.length,
    totalPages: 1,
    fetchedAt: fetchedAt ?? base.meta?.fetchedAt ?? null,
    ...(stale ? { stale: true } : {}),
  };
  return json({ data, meta }, { headers: { "Cache-Control": "private, max-age=60" } });
}

async function titleCollection(request: NextRequest, rawSource: string, rawId: string) {
  const source = identifierSource(rawSource);
  if (!source) {
    return error(400, "INVALID_REQUEST", "source must be tmdb, kinopoisk, imdb, shikimori, myanimelist, tvdb, anidb or anilist");
  }
  const requestedType = request.nextUrl.searchParams.get("type");
  if (requestedType && !mediaType(requestedType)) {
    return error(400, "INVALID_REQUEST", "type must be movie or tv");
  }
  if (source === "tmdb" && !mediaType(requestedType ?? "")) {
    return error(400, "INVALID_REQUEST", "type=movie is required for TMDB identifiers");
  }
  const resolved = await resolveTitle(source, rawId, requestedType);
  if (!resolved) return error(404, "NOT_FOUND", "Title not found");
  if (resolved.media_type !== "movie") return error(404, "NOT_FOUND", "Collection not found");

  const stored = await query<{ tmdb_collection: { id?: number } | null }>(
    `SELECT tmdb_collection FROM titles WHERE id=$1 AND media_type=$2`,
    [resolved.id, resolved.media_type],
  );
  const locale = requestLocale(request) ?? { requested: "ru", language: "ru" as const };
  const language = locale.language === "en" ? "en-US" : "ru-RU";
  const storedId = stored.rows[0]?.tmdb_collection?.id;
  let collectionId = typeof storedId === "number" && Number.isSafeInteger(storedId) && storedId > 0
    ? storedId
    : null;
  if (!collectionId && resolved.id > 0) {
    try {
      const lookup = await cachedEndpoint(
        `movie-collection:${resolved.id}:${language}`,
        TMDB_COLLECTION_CACHE_NAMESPACE,
        tmdbCacheTtlSeconds(),
        async () => {
          const data = await fetchTmdbJson(`movie/${resolved.id}`, { language });
          const block = data.belongs_to_collection;
          const value = block && typeof block === "object" ? (block as Record<string, unknown>).id : null;
          const parsed = typeof value === "number" && Number.isSafeInteger(value) && value > 0
            ? value
            : typeof value === "string" && /^\d+$/.test(value)
              ? Number(value)
              : 0;
          return { id: parsed };
        },
      );
      if (lookup.id > 0) collectionId = lookup.id;
    } catch {
      // The title exists locally but TMDB collection lookup is unavailable.
    }
  }
  if (!collectionId) return error(404, "NOT_FOUND", "Collection not found");
  return tmdbCollectionById(request, collectionId, locale);
}

async function stats() {
  try {
    const counters = await query<{ movies: string; shows: string; seasons: string; episodes: string; people: string; markers: string }>(
      `SELECT movies,shows,seasons,episodes,people,markers FROM catalog_stats WHERE id`,
    );
    if (counters.rows[0]) {
      const data = Object.fromEntries(
        Object.entries(counters.rows[0]).map(([key, value]) => [key, Number(value)]),
      );
      return json({ data }, { headers: { "Cache-Control": "private, max-age=60" } });
    }
  } catch {
    // Migration not applied yet: fall through to the exact count query.
  }
  const cached = await readSharedCache<Record<string, number>>("stats", "catalog");
  if (cached) return json({ data: cached }, { headers: { "Cache-Control": "private, max-age=300" } });
  const data = await memoizeAsync("stats", 5 * 60_000, async () => {
    const result = await query<{ movies: string; shows: string; seasons: string; episodes: string; people: string; markers: string }>(
      `SELECT
        count(*) FILTER (WHERE media_type='movie')::text movies,
        count(*) FILTER (WHERE media_type='tv')::text shows,
        (SELECT count(*) FROM seasons)::text seasons,
        (SELECT count(*) FROM episodes)::text episodes,
        (SELECT count(*) FROM cast_crew)::text people,
        (SELECT count(*) FROM skip_timestamps)::text markers
       FROM titles WHERE tmdb_status='done'`,
    );
    return Object.fromEntries(Object.entries(result.rows[0]).map(([key, value]) => [key, Number(value)]));
  });
  await writeSharedCache("stats", "catalog", data, 300);
  return json({ data }, { headers: { "Cache-Control": "private, max-age=300" } });
}

async function dispatchGet(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
  const { path } = await context.params;
  try {
    if (path.length === 1 && path[0] === "titles") return listTitles(request);
    if (path.join("/") === "titles/search") return searchTitles(request);
    if (path.join("/") === "search/suggest") return suggestions(request);
    if (path.join("/") === "titles/latest") return latestTitles(request);
    if (path.join("/") === "releases/calendar") return releaseCalendar(request);
    if (path.join("/") === "changes") return changes(request);
    if (path[0] === "collections" && path.length === 2) return collection(request, path[1]);
    if (path[0] === "collections" && path.length === 4 && path[1] === "tmdb" && path[2] === "lists") {
      return tmdbList(request, path[3]);
    }
    if (path[0] === "collections" && path.length === 3) {
      return titleCollection(request, path[1], path[2]);
    }
    if (path.join("/") === "anime") return animeTitles(request);
    if (path.join("/") === "people") return people(request);
    if (path.join("/") === "catalog/genres") return dictionary(request, "genres_ru");
    if (path.join("/") === "catalog/countries") return dictionary(request, "countries_ru");
    if (path.join("/") === "catalog/years") return years();
    if (path.join("/") === "catalog/voiceovers") return voiceovers();
    if (path.join("/") === "catalog/filters") return catalogFilters(request);
    if (path.join("/") === "stats") return stats();
    if (path[0] === "people" && path[1] === "by" && path.length === 4) {
      const source = identifierSource(path[2]);
      if (!source) return error(400, "INVALID_REQUEST", "Invalid identifier source");
      const personId = id(path[3]);
      if (!personId) return error(400, "INVALID_REQUEST", "Invalid person id");
      if (source === "kinopoisk") return kinopoiskPerson(request, personId);
      if (source !== "tmdb") return error(404, "NOT_FOUND", "External person identifiers are not populated yet");
      return person(personId);
    }
    if (path[0] === "people" && path.length >= 2) {
      const personId = id(path[1]);
      if (!personId) return error(400, "INVALID_REQUEST", "Invalid person id");
      if (path.length === 2) return person(personId);
      if (path.length === 3 && path[2] === "filmography") return filmography(request, personId);
    }


    if (path[0] === "titles" && path[1] === "by" && path.length >= 4) {
      const source = identifierSource(path[2]);
      if (!source) return error(400, "INVALID_REQUEST", "source must be tmdb, kinopoisk, imdb, shikimori, myanimelist, tvdb, anidb or anilist");
      const requestedType = request.nextUrl.searchParams.get("type");
      if (source === "tmdb" && !mediaType(requestedType ?? "")) {
        return error(400, "INVALID_REQUEST", "type=movie or type=tv is required for TMDB identifiers");
      }
      if (source !== "tmdb" && requestedType && !mediaType(requestedType)) {
        return error(400, "INVALID_REQUEST", "type must be movie or tv");
      }
      // For a TMDB title card the id itself is the key: getTitle queries
      // (id, media_type) directly, so resolveTitle would be a redundant SELECT.
      if (source === "tmdb" && path.length === 4) {
        const type = mediaType(requestedType ?? "");
        const tmdbId = id(path[3]);
        if (!type || !tmdbId) return error(404, "NOT_FOUND", "Title not found");
        return getTitle(request, type, tmdbId);
      }
      const resolved = await resolveTitle(source, path[3], requestedType);
      if (!resolved) return error(404, "NOT_FOUND", "Title not found");
      if (path.length === 4) return getTitle(request, resolved.media_type, resolved.id);
      if (path.length === 5 && path[4] === "credits") return credits(resolved.id, resolved.media_type);
      if (path.length === 5 && richFamilies.has(path[4])) return richEndpoint(request, resolved.media_type, resolved.id, path[4], { mediaTypeInQuery: true });
      if (path.length === 5 && path[4] === "skip-markers") return skipMarkers(request, resolved.id, resolved.media_type);
    }

    if (path[0] === "tv" && path[1] === "by" && path.length >= 5 && path[4] === "seasons") {
      const source = identifierSource(path[2]);
      if (!source) return error(400, "INVALID_REQUEST", "Invalid identifier source");
      const resolved = await resolveTitle(source, path[3], "tv");
      if (!resolved || resolved.media_type !== "tv") return error(404, "NOT_FOUND", "TV title not found");
      if (path.length === 5) return seasons(resolved.id);
      if (path.length === 7 && path[6] === "skip-markers") {
        const batchSeason = id(path[5]);
        if (!batchSeason) return error(400, "INVALID_REQUEST", "Invalid season number");
        return seasonSkipMarkers(request, resolved.id, batchSeason);
      }
      let seasonNumber = id(path[5]);
      if (!seasonNumber || path[6] !== "episodes") return error(400, "INVALID_REQUEST", "Invalid season route");
      let episodeNumber = path.length >= 8 ? id(path[7]) : null;
      if (path.length >= 8 && !episodeNumber) return error(400, "INVALID_REQUEST", "Invalid episode number");

      if (source === "myanimelist" || source === "anilist" || source === "anidb") {
        const entityId = id(path[3]);
        const col = source === "myanimelist" ? "mal_id" : source === "anilist" ? "anilist_id" : "anidb_id";
        if (entityId) {
          const animeMap = await query<{ season_number: number | null; episode_offset: number }>(
            `SELECT season_number, episode_offset FROM anime_mappings
             WHERE tmdb_id=$1 AND ${col}=$2 AND season_number IS NOT NULL
             ORDER BY (CASE WHEN season_number=$3 THEN 0 ELSE 1 END), episode_offset ASC LIMIT 1`,
            [resolved.id, entityId, seasonNumber],
          );
          const map = animeMap.rows[0];
          if (map && map.season_number !== null) {
            if (seasonNumber === 1 || seasonNumber === map.season_number) {
              seasonNumber = map.season_number;
              if (episodeNumber !== null) {
                episodeNumber = episodeNumber + map.episode_offset;
              }
            }
          }
        }
      }

      if (path.length === 7) return episodes(resolved.id, seasonNumber);
      if (path.length === 8 && episodeNumber !== null) return episode(resolved.id, seasonNumber, episodeNumber);
      if (path.length === 9 && path[8] === "skip-markers" && episodeNumber !== null) return skipMarkers(request, resolved.id, "tv", seasonNumber, episodeNumber);
    }

    if (path[0] === "titles" && path.length === 4 && richFamilies.has(path[3])) {
      const type = mediaType(path[1]);
      const tmdbId = id(path[2]);
      if (!type || !tmdbId) return error(400, "INVALID_REQUEST", "Invalid media type or TMDB id");
      return richEndpoint(request, type, tmdbId, path[3]);
    }
    if (path[0] === "titles" && path.length === 4 && path[3] === "similar") {
      const type = mediaType(path[1]);
      const tmdbId = id(path[2]);
      if (!type || !tmdbId) return error(400, "INVALID_REQUEST", "Invalid media type or TMDB id");
      return similarTitles(type, tmdbId, request);
    }
    if (path[0] === "titles" && path.length === 4 && path[3] === "recommendations") {
      const type = mediaType(path[1]);
      const tmdbId = id(path[2]);
      if (!type || !tmdbId) return error(400, "INVALID_REQUEST", "Invalid media type or TMDB id");
      return rankedTitles(type, tmdbId, request, "recommendations");
    }
    if (path[0] === "titles" && path.length === 4 && path[3] === "skip-markers") {
      const type = mediaType(path[1]);
      const tmdbId = id(path[2]);
      if (!type || !tmdbId) return error(400, "INVALID_REQUEST", "Invalid media type or TMDB id");
      return skipMarkers(request, tmdbId, type);
    }

    if (path[0] === "tv" && path.length === 7 && path[2] === "seasons" && path[4] === "episodes" && path[6] === "skip-markers") {
      const tmdbId = id(path[1]);
      const seasonNumber = id(path[3]);
      const episodeNumber = id(path[5]);
      if (!tmdbId || !seasonNumber || !episodeNumber) return error(400, "INVALID_REQUEST", "Invalid TMDB id, season or episode number");
      return skipMarkers(request, tmdbId, "tv", seasonNumber, episodeNumber);
    }

    if (path[0] === "tv" && path.length === 3 && path[2] === "next-episode") {
      const tmdbId = id(path[1]);
      if (!tmdbId) return error(400, "INVALID_REQUEST", "Invalid TMDB id");
      return nextEpisode(tmdbId);
    }
    if (path[0] === "tv" && path.length === 3 && path[2] === "schedule") {
      const tmdbId = id(path[1]);
      if (!tmdbId) return error(400, "INVALID_REQUEST", "Invalid TMDB id");
      return schedule(tmdbId);
    }

    if (path[0] === "anime" && path[1] === "mappings" && path[2] === "by" && path.length >= 5) {
      const source = path[3];
      if (source !== "tmdb" && source !== "myanimelist" && source !== "tvdb" && source !== "anidb" && source !== "anilist" && source !== "kitsu") {
        return error(400, "INVALID_REQUEST", "source must be tmdb, myanimelist, tvdb, anidb, anilist or kitsu");
      }
      const entityId = id(path[4]);
      if (!entityId) return error(400, "INVALID_REQUEST", "Invalid id");
      if (path.length === 5) {
        if (source === "tmdb") {
          const typeParam = request.nextUrl.searchParams.get("type");
          if (typeParam && typeParam !== "movie" && typeParam !== "tv") {
            return error(400, "INVALID_REQUEST", "type must be movie or tv");
          }
          return animeMappingsByTmdb(entityId, typeParam ? mediaType(typeParam) : null);
        }
        if (source === "myanimelist") return animeMappingByMal(entityId);
        if (source === "tvdb") return animeMappingByTvdb(entityId);
        if (source === "anidb") return animeMappingByAnidb(entityId);
        if (source === "anilist") return animeMappingByAnilist(entityId);
        if (source === "kitsu") return animeMappingByKitsu(entityId);
      }
      if (path.length === 6 && path[5] === "episodes") {
        if (source === "myanimelist") {
          return animeEpisodesByMal(entityId);
        }
        if (source === "tvdb") {
          const seasonParam = request.nextUrl.searchParams.get("season");
          const seasonNumber = seasonParam ? id(seasonParam) : null;
          return animeEpisodesByTvdb(entityId, seasonNumber);
        }
        if (source === "anidb") {
          return animeEpisodesByAnidb(entityId);
        }
        if (source === "anilist") {
          return animeEpisodesByAnilist(entityId);
        }
        if (source === "kitsu") {
          return animeEpisodesByKitsu(entityId);
        }
        if (source === "tmdb") {
          const seasonParam = request.nextUrl.searchParams.get("season");
          const seasonNumber = seasonParam ? id(seasonParam) : null;
          return animeEpisodesByTmdb(entityId, seasonNumber);
        }
      }
    }

    return error(404, "NOT_FOUND", "Endpoint not found");
  } catch (cause) {
    console.error(cause);
    return error(503, "DATABASE_UNAVAILABLE", "The request could not be completed");
  }
}

export async function GET(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
  const startedAt = Date.now();
  const requestId = request.headers.get("x-request-id")?.slice(0, 100) || randomUUID();
  let keyPrefix = "anonymous";
  let endpoint = "/api/v1";
  try {
    const { path } = await context.params;
    endpoint = normalizeEndpoint(path);
    keyPrefix = extractKeyPrefix(request.headers.get("authorization")?.replace(/^Bearer\s+/i, "") || request.headers.get("x-api-key"));
    const viewKind = viewKindForPath(path);
    const view = checkView(request, viewKind);

    const isSuggest = path.join("/") === "search/suggest";

    if (path.join("/") === "sync") {
      if (process.env.SYNC_SERVER_ENABLED !== "true") {
        const response = withRequestId(error(404, "NOT_FOUND", "Endpoint not found"), requestId);
        recordApiMetric({ keyPrefix, endpoint, status: 404, durationMs: Date.now() - startedAt });
        return response;
      }
      if (!syncAuthorized(request)) {
        // a wrong sync key counts against the address like an anonymous call (guessing it costs the address's
        // budget and, past the threshold, a ban)
        const rate = await checkIpRateLimit(request, { endpoint, keyPrefix });
        if (!rate.allowed) {
          const limited = withRequestId(error(429, "RATE_LIMITED", "Too many requests"), requestId);
          recordApiMetric({ keyPrefix, endpoint, status: 429, durationMs: Date.now() - startedAt });
          return limited;
        }
        const response = withRequestId(error(401, "UNAUTHORIZED", "Pass a valid sync key"), requestId);
        recordApiMetric({ keyPrefix, endpoint, status: 401, durationMs: Date.now() - startedAt });
        return response;
      }
      const table = request.nextUrl.searchParams.get("table");
      const response = withRequestId(json({ data: table ? { manifest: await syncManifest(table) } : { schema: await syncSchema() } }), requestId);
      recordApiMetric({ keyPrefix, endpoint, status: 200, durationMs: Date.now() - startedAt });
      return response;
    }
    if (path[0] === "catalog-sync") {
      if (!catalogSyncServerEnabled()) {
        const response = withRequestId(error(403, "FORBIDDEN", "Catalog sync server is disabled"), requestId);
        recordApiMetric({ keyPrefix, endpoint, status: 403, durationMs: Date.now() - startedAt });
        return response;
      }
      if (!catalogSyncAuthorized(request)) {
        // Unauthenticated callers stay behind the anonymous IP bucket to make
        // key guessing expensive. A valid sync key is a trusted service
        // credential and must not share that 8 rps bucket: several targets can
        // sit behind one NAT, and a bulk seed would otherwise trigger 429 or
        // an auto-ban.
        const rate = await checkIpRateLimit(request, { endpoint, keyPrefix });
        if (!rate.allowed) {
          const response = rateLimitError(rate, requestId);
          recordApiMetric({ keyPrefix, endpoint, status: response.status, durationMs: Date.now() - startedAt });
          return response;
        }
        const response = withRequestId(error(401, "UNAUTHORIZED", "Pass a valid sync key"), requestId);
        recordApiMetric({ keyPrefix, endpoint, status: 401, durationMs: Date.now() - startedAt });
        return response;
      }
      let response: Response;
      if (path.length === 2 && (path[1] === "manifest" || path[1] === "manifest.json")) {
        response = await catalogSyncManifest(request);
      } else if (path.length === 2 && (path[1] === "version" || path[1] === "version.json")) {
        response = await catalogSyncVersion(request);
      } else if (path.length === 3 && path[1] === "files") {
        response = await catalogSyncFile(path[2]);
      } else {
        response = error(404, "NOT_FOUND", "Unknown catalog sync path");
      }
      withRequestId(response, requestId);
      recordApiMetric({ keyPrefix, endpoint, status: response.status, durationMs: Date.now() - startedAt });
      return response;
    }
    const rate = await checkIpRateLimit(request, { endpoint, keyPrefix });
    if (!rate.allowed) {
      const response = rateLimitError(rate, requestId);
      recordApiMetric({ keyPrefix, endpoint, status: response.status, durationMs: Date.now() - startedAt });
      return response;
    }
    if (!isSuggest && !(await authorize(request))) {
      const response = error(401, "UNAUTHORIZED", "Pass a valid Bearer token or X-API-Key header");
      response.headers.set("X-Request-Id", requestId);
      recordApiMetric({ keyPrefix, endpoint, status: 401, durationMs: Date.now() - startedAt });
      return response;
    }
    if (view instanceof NextResponse) {
      view.headers.set("X-RateLimit-Limit", String(rate.limit));
      view.headers.set("X-RateLimit-Remaining", String(rate.remaining));
      view.headers.set("X-RateLimit-Scope", "ip");
      view.headers.set("X-Request-Id", requestId);
      recordApiMetric({ keyPrefix, endpoint, status: view.status, durationMs: Date.now() - startedAt });
      return view;
    }
    let response: Response = await dispatchGet(request, context);
    if (view === "compact") response = await compactResponse(response, viewKind);
    response.headers.set("X-RateLimit-Limit", String(rate.limit));
    response.headers.set("X-RateLimit-Remaining", String(rate.remaining));
    response.headers.set("X-RateLimit-Scope", "ip");
    response.headers.set("X-Request-Id", requestId);
    recordApiMetric({ keyPrefix, endpoint, status: response.status, durationMs: Date.now() - startedAt });
    return response;
  } catch (cause) {
    console.error(`[api:${requestId}]`, cause);
    const response = error(503, "DATABASE_UNAVAILABLE", "The request could not be completed");
    response.headers.set("X-Request-Id", requestId);
    recordApiMetric({ keyPrefix, endpoint, status: 503, durationMs: Date.now() - startedAt });
    return response;
  }
}

export async function POST(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
  const startedAt = Date.now();
  const requestId = request.headers.get("x-request-id")?.slice(0, 100) || randomUUID();
  let keyPrefix = "anonymous";
  let endpoint = "/api/v1";
  try {
    const { path } = await context.params;
    endpoint = normalizeEndpoint(path);
    keyPrefix = extractKeyPrefix(request.headers.get("authorization")?.replace(/^Bearer\s+/i, "") || request.headers.get("x-api-key"));

    if (path.join("/") === "sync") {
      if (process.env.SYNC_SERVER_ENABLED !== "true") {
        const response = withRequestId(error(404, "NOT_FOUND", "Endpoint not found"), requestId);
        recordApiMetric({ keyPrefix, endpoint, status: 404, durationMs: Date.now() - startedAt });
        return response;
      }
      if (!syncAuthorized(request)) {
        // a wrong sync key counts against the address like an anonymous call (guessing it costs the address's
        // budget and, past the threshold, a ban)
        const rate = await checkIpRateLimit(request, { endpoint, keyPrefix });
        if (!rate.allowed) {
          const limited = withRequestId(error(429, "RATE_LIMITED", "Too many requests"), requestId);
          recordApiMetric({ keyPrefix, endpoint, status: 429, durationMs: Date.now() - startedAt });
          return limited;
        }
        const response = withRequestId(error(401, "UNAUTHORIZED", "Pass a valid sync key"), requestId);
        recordApiMetric({ keyPrefix, endpoint, status: 401, durationMs: Date.now() - startedAt });
        return response;
      }
      const response = withRequestId(await databaseSync(request), requestId);
      recordApiMetric({ keyPrefix, endpoint, status: 200, durationMs: Date.now() - startedAt });
      return response;
    }
    const rate = await checkIpRateLimit(request, { endpoint, keyPrefix });
    if (!rate.allowed) {
      const response = rateLimitError(rate, requestId);
      recordApiMetric({ keyPrefix, endpoint, status: response.status, durationMs: Date.now() - startedAt });
      return response;
    }
    if (!(await authorize(request))) {
      const response = withRequestId(error(401, "UNAUTHORIZED", "Pass a valid Bearer token or X-API-Key header"), requestId);
      recordApiMetric({ keyPrefix, endpoint, status: 401, durationMs: Date.now() - startedAt });
      return response;
    }
    const viewKind = path.join("/") === "titles/batch" ? "title-batch" as const : null;
    const view = checkView(request, viewKind);
    if (view instanceof NextResponse) {
      view.headers.set("X-RateLimit-Limit", String(rate.limit));
      view.headers.set("X-RateLimit-Remaining", String(rate.remaining));
      view.headers.set("X-RateLimit-Scope", "ip");
      recordApiMetric({ keyPrefix, endpoint, status: view.status, durationMs: Date.now() - startedAt });
      return withRequestId(view, requestId);
    }
    let response: Response = path.join("/") === "titles/batch"
      ? await batchTitles(request)
      : error(404, "NOT_FOUND", "Endpoint not found");
    if (view === "compact") response = await compactResponse(response, viewKind);
    response.headers.set("X-RateLimit-Limit", String(rate.limit));
    response.headers.set("X-RateLimit-Remaining", String(rate.remaining));
    response.headers.set("X-RateLimit-Scope", "ip");
    recordApiMetric({ keyPrefix, endpoint, status: response.status, durationMs: Date.now() - startedAt });
    return withRequestId(response, requestId);
  } catch (cause) {
    console.error(`[api:${requestId}]`, cause);
    const response = withRequestId(error(503, "DATABASE_UNAVAILABLE", "The request could not be completed"), requestId);
    recordApiMetric({ keyPrefix, endpoint, status: 503, durationMs: Date.now() - startedAt });
    return response;
  }
}

function rateLimitError(rate: Awaited<ReturnType<typeof checkIpRateLimit>>, requestId: string) {
  const response = rate.banned
    ? error(403, "IP_BANNED", "This IP is temporarily blocked", {
        retryAfter: rate.retryAfter,
        reason: rate.banReason,
      })
    : error(429, "RATE_LIMITED", "Too many requests. Wait before retrying.");
  response.headers.set("Retry-After", String(rate.retryAfter));
  response.headers.set("X-RateLimit-Limit", String(rate.limit));
  response.headers.set("X-RateLimit-Remaining", "0");
  response.headers.set("X-RateLimit-Scope", "ip");
  response.headers.set("X-Request-Id", requestId);
  return response;
}

function withRequestId<T extends Response>(response: T, requestId: string) {
  response.headers.set("X-Request-Id", requestId);
  return response;
}

function checkView(request: NextRequest, kind: ReturnType<typeof viewKindForPath>) {
  if (!kind) return null;
  const view = parseView(request.nextUrl.searchParams.get("view"));
  if (view === "invalid") {
    return error(400, "INVALID_REQUEST", "view must be full or compact");
  }
  if (view === "compact" && viewSupportsInclude(kind) && splitList(request.nextUrl.searchParams.get("include")).length > 0) {
    return error(400, "INVALID_REQUEST", "view=compact cannot be combined with include");
  }
  return view;
}

async function compactResponse(response: Response, kind: ReturnType<typeof viewKindForPath>) {
  if (!kind || !response.ok) return response;
  try {
    const payload = await response.clone().json();
    return json(projectPayload(payload, kind));
  } catch {
    return response;
  }
}

export async function OPTIONS() {
  return new Response(null, {
    status: 204,
    headers: {
      "Access-Control-Allow-Origin": "*",
      "Access-Control-Allow-Headers": "Authorization, X-API-Key, Content-Type, X-Request-Id",
      "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
      "Access-Control-Max-Age": "86400",
    },
  });
}
