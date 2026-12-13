#!/usr/bin/env python3
"""Careful TMDB metadata enrichment for the whole catalog.

The worker reads a prioritized queue from ``titles``, fetches one TMDB
details response per title (with translations, images, videos, external ids,
credits and age ratings), and writes only validated, changed values.  Missing,
zero and empty values never overwrite existing data.

It is intentionally separate from ``daily_updater.py``: the daily job owns
fresh releases and ongoing shows, while this worker backfills and periodically
refreshes the long tail.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, List, Mapping, Optional, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiohttp
import asyncpg

from cache_invalidation import invalidate_title_caches
from metadata_enrichment import build_metadata_changes

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]

TMDB_API_BASE = os.environ["TMDB_API_BASE"].rstrip("/")
TMDB_API_KEY = os.environ["TMDB_API_KEY"].strip()
TMDB_PROXY = os.environ["TMDB_PROXY"].strip() or None

BATCH_SIZE = max(1, int(os.environ["METADATA_WORKER_BATCH"]))
CONCURRENCY = max(1, int(os.environ["METADATA_WORKER_CONCURRENCY"]))
RPS = max(0.1, float(os.environ["METADATA_WORKER_RPS"]))
# Version 2 refreshes titles once for migration 128 TMDB metadata/collections.
VERSION = max(2, int(os.environ["METADATA_WORKER_VERSION"]))
REFRESH_DAYS = max(1, int(os.environ["METADATA_WORKER_REFRESH_DAYS"]))
NOT_FOUND_DAYS = max(1, int(os.environ["METADATA_WORKER_NOT_FOUND_DAYS"]))
# Titles released within the last year (or upcoming) that still have no
# Russian title or overview are refreshed this often: TMDB's Russian translation usually
# appears days or weeks after the card itself.
NO_RU_DAYS = max(1, int(os.environ.get("METADATA_WORKER_NO_RU_DAYS") or 7))
# Prioritize older, genuinely popular titles that still have no poster or no
# rating at all.  The default threshold (2.0) targets the visible long tail
# without pulling the huge 0.1-1.0 popularity band to the front.
PRIORITY_OLD_YEARS = max(0, int(os.environ["METADATA_WORKER_OLD_YEARS"]))
PRIORITY_POPULARITY = max(0.0, float(os.environ["METADATA_WORKER_PRIORITY_POPULARITY"]))
CAST_LIMIT = max(0, int(os.environ["METADATA_WORKER_CAST_LIMIT"]))
INCLUDE_CREDITS = os.environ["METADATA_WORKER_CREDITS"].lower() in ("true", "1", "yes")
WORKER_TIMEZONE = os.environ["METADATA_WORKER_TIMEZONE"]
RUN_AT = os.environ["METADATA_WORKER_RUN_AT"]
JOB_NAME = "metadata-enrichment"
DRY_RUN_SAMPLES = max(0, int(os.environ["METADATA_WORKER_DRY_RUN_SAMPLES"]))
DB_LOCK_TIMEOUT = max(1, int(os.environ.get("METADATA_WORKER_LOCK_TIMEOUT") or 30))
DB_COMMAND_TIMEOUT = max(5, int(os.environ.get("METADATA_WORKER_COMMAND_TIMEOUT") or 120))
PROGRESS_EVERY = 5000

JSON_COLUMNS = {
    "tmdb_posters",
    "tmdb_backdrops",
    "tmdb_release_dates",
    "tmdb_collection",
    "production_companies",
    "networks",
    "spoken_languages",
    "keywords",
    "creators",
}
ARRAY_COLUMNS = {"country_codes"}

QUEUE_SQL = """
SELECT i.id, i.media_type,
       i.title_ru, i.title_en, i.original_title,
       i.overview_ru, i.overview_en,
       i.tagline_ru, i.tagline_en,
       i.year, i.release_date, i.runtime,
       i.genres_ru, i.countries_ru, i.country_codes, i.age_rating,
       i.rating_tmdb, i.votes_tmdb, i.popularity, i.status,
       i.tmdb_poster_path, i.tmdb_backdrop_path,
       i.tmdb_posters, i.tmdb_backdrops,
       i.trailer_key_ru, i.trailer_key_en,
       i.budget, i.revenue, i.imdb_id,
       i.tmdb_release_dates, i.tmdb_release_dates_at,
       i.tmdb_collection, i.production_companies, i.networks,
       i.spoken_languages, i.original_language, i.keywords, i.creators,
       i.metadata_version, i.metadata_checked_at
FROM titles i
WHERE i.id > 0
  AND i.tmdb_status = 'done'
  AND (
      i.metadata_version < $1::int
      OR i.metadata_checked_at IS NULL
      OR i.metadata_checked_at <= NOW() - CASE
          WHEN i.metadata_status = 'error' THEN INTERVAL '1 day'
          WHEN i.metadata_status = 'not_found' THEN ($3::int * INTERVAL '1 day')
          ELSE ($4::int * INTERVAL '1 day')
      END
      OR NOT EXISTS (
        SELECT 1 FROM title_tmdb_links l
        WHERE l.item_id = i.id AND l.media_type = i.media_type
      )
      OR (
        i.metadata_checked_at <= NOW() - ($7::int * INTERVAL '1 day')
        AND (i.title_ru IS NULL OR btrim(i.title_ru) = '' OR i.title_ru !~ '[А-Яа-яЁё]'
             OR i.overview_ru IS NULL OR btrim(i.overview_ru) = '' OR i.overview_ru !~ '[А-Яа-яЁё]')
        AND i.release_date >= to_char(CURRENT_DATE - 365, 'YYYY-MM-DD')
      )
  )
ORDER BY
  CASE
    -- Fresh titles still waiting for a Russian title or overview go first: they are what
    -- people are watching now.
    WHEN (i.title_ru IS NULL OR btrim(i.title_ru) = '' OR i.title_ru !~ '[А-Яа-яЁё]'
          OR i.overview_ru IS NULL OR btrim(i.overview_ru) = '' OR i.overview_ru !~ '[А-Яа-яЁё]')
      AND i.release_date >= to_char(CURRENT_DATE - 365, 'YYYY-MM-DD') THEN 0
    -- Old, popular titles that still look empty are the most valuable
    -- backfill targets.  This tier runs before the generic IMDb/TV rotation.
    WHEN i.year IS NOT NULL
      AND i.year <= EXTRACT(YEAR FROM CURRENT_DATE)::int - $5::int
      AND COALESCE(i.popularity, 0) >= $6::real
      AND (
        (i.tmdb_poster_path IS NULL AND i.apbugall_poster_path IS NULL AND i.cover_url IS NULL)
        OR (
          COALESCE(i.rating_tmdb, 0) = 0
          AND COALESCE(i.rating_kp, 0) = 0
          AND COALESCE(i.rating_imdb, 0) = 0
        )
      ) THEN 0
    WHEN i.imdb_id ~ '^tt[0-9]{5,12}$' AND EXISTS (
      SELECT 1 FROM seasons s
      WHERE s.tmdb_id = i.id
        AND s.media_type = i.media_type
        AND s.season_number > 0
    ) THEN 1
    WHEN i.imdb_id ~ '^tt[0-9]{5,12}$' THEN 2
    ELSE 3
  END,
  i.metadata_version ASC,
  i.metadata_checked_at ASC NULLS FIRST,
  i.popularity DESC NULLS LAST,
  i.id, i.media_type
LIMIT $2;
"""

SEASON_SQL = """
INSERT INTO seasons
  (tmdb_id, media_type, season_number, name_ru, overview_ru, episode_count, air_date, poster_path)
VALUES ($1, 'tv', $2, $3, $4, $5, $6, $7)
ON CONFLICT (tmdb_id, season_number) DO UPDATE SET
  name_ru = CASE
    WHEN EXCLUDED.name_ru IS NULL OR EXCLUDED.name_ru = '' THEN seasons.name_ru
    WHEN seasons.name_ru IS NULL OR seasons.name_ru = '' THEN EXCLUDED.name_ru
    WHEN EXCLUDED.name_ru ~ '[А-Яа-яЁё]' THEN EXCLUDED.name_ru
    ELSE seasons.name_ru
  END,
  overview_ru = CASE
    WHEN EXCLUDED.overview_ru IS NULL OR EXCLUDED.overview_ru = '' THEN seasons.overview_ru
    WHEN seasons.overview_ru IS NULL OR seasons.overview_ru = '' THEN EXCLUDED.overview_ru
    WHEN EXCLUDED.overview_ru ~ '[А-Яа-яЁё]' THEN EXCLUDED.overview_ru
    ELSE seasons.overview_ru
  END,
  episode_count = CASE
    WHEN EXCLUDED.episode_count IS NOT NULL AND EXCLUDED.episode_count > 0 THEN EXCLUDED.episode_count
    ELSE seasons.episode_count
  END,
  air_date = COALESCE(NULLIF(EXCLUDED.air_date, ''), seasons.air_date),
  poster_path = COALESCE(EXCLUDED.poster_path, seasons.poster_path)
"""

CAST_SQL = """
INSERT INTO cast_crew (id, name_en, name_ru, profile_path)
VALUES ($1, $2, $3, $4)
ON CONFLICT (id) DO UPDATE SET
  name_en = CASE
    WHEN NULLIF(cast_crew.name_en, '') IS NULL THEN NULLIF(EXCLUDED.name_en, '')
    WHEN cast_crew.name_en !~ '[А-Яа-яЁё]' THEN cast_crew.name_en
    ELSE COALESCE(NULLIF(EXCLUDED.name_en, ''), cast_crew.name_en)
  END,
  name_ru = CASE
    WHEN NULLIF(cast_crew.name_ru, '') IS NULL THEN NULLIF(EXCLUDED.name_ru, '')
    WHEN cast_crew.name_ru ~ '[А-Яа-яЁё]' THEN cast_crew.name_ru
    ELSE COALESCE(NULLIF(EXCLUDED.name_ru, ''), cast_crew.name_ru)
  END,
  profile_path = COALESCE(NULLIF(cast_crew.profile_path, ''), NULLIF(EXCLUDED.profile_path, ''))
WHERE cast_crew.name_en IS DISTINCT FROM (
    CASE
      WHEN NULLIF(cast_crew.name_en, '') IS NULL THEN NULLIF(EXCLUDED.name_en, '')
      WHEN cast_crew.name_en !~ '[А-Яа-яЁё]' THEN cast_crew.name_en
      ELSE COALESCE(NULLIF(EXCLUDED.name_en, ''), cast_crew.name_en)
    END
  )
  OR cast_crew.name_ru IS DISTINCT FROM (
    CASE
      WHEN NULLIF(cast_crew.name_ru, '') IS NULL THEN NULLIF(EXCLUDED.name_ru, '')
      WHEN cast_crew.name_ru ~ '[А-Яа-яЁё]' THEN cast_crew.name_ru
      ELSE COALESCE(NULLIF(EXCLUDED.name_ru, ''), cast_crew.name_ru)
    END
  )
  OR cast_crew.profile_path IS DISTINCT FROM COALESCE(NULLIF(cast_crew.profile_path, ''), NULLIF(EXCLUDED.profile_path, ''))
"""

MOVIE_CAST_SQL = """
INSERT INTO movie_cast
  (movie_id, media_type, person_id, profession, character_ru, character_en, order_index)
VALUES ($1, $2, $3, $4, $5, $6, $7)
ON CONFLICT (movie_id, media_type, person_id, profession) DO UPDATE SET
  character_ru = COALESCE(NULLIF(EXCLUDED.character_ru, ''), movie_cast.character_ru),
  character_en = COALESCE(NULLIF(EXCLUDED.character_en, ''), movie_cast.character_en),
  order_index = COALESCE(EXCLUDED.order_index, movie_cast.order_index)
WHERE movie_cast.character_ru IS DISTINCT FROM COALESCE(NULLIF(EXCLUDED.character_ru, ''), movie_cast.character_ru)
   OR movie_cast.character_en IS DISTINCT FROM COALESCE(NULLIF(EXCLUDED.character_en, ''), movie_cast.character_en)
   OR movie_cast.order_index IS DISTINCT FROM COALESCE(EXCLUDED.order_index, movie_cast.order_index)
"""

TRIM_MOVIE_CAST_SQL = """
WITH ranked AS (
  SELECT person_id,
         row_number() OVER (ORDER BY order_index NULLS LAST, person_id) AS rn
  FROM movie_cast
  WHERE movie_id=$1 AND media_type=$2 AND profession='actor'
)
DELETE FROM movie_cast mc
USING ranked r
WHERE mc.movie_id=$1 AND mc.media_type=$2 AND mc.profession='actor'
  AND mc.person_id=r.person_id AND r.rn > $3
"""

LINKS_SQL = """
INSERT INTO title_tmdb_links (item_id, media_type, similar_ids, recommendation_ids, checked_at)
VALUES ($1, $2, $3::integer[], $4::integer[], NOW())
ON CONFLICT (item_id, media_type) DO UPDATE SET
  similar_ids = CASE
    WHEN cardinality(EXCLUDED.similar_ids) >= cardinality(title_tmdb_links.similar_ids)
    THEN EXCLUDED.similar_ids
    ELSE title_tmdb_links.similar_ids
  END,
  recommendation_ids = CASE
    WHEN cardinality(EXCLUDED.recommendation_ids) >= cardinality(title_tmdb_links.recommendation_ids)
    THEN EXCLUDED.recommendation_ids
    ELSE title_tmdb_links.recommendation_ids
  END,
  checked_at = NOW()
"""

MARK_SQL = """
UPDATE titles
SET metadata_checked_at = NOW(),
    metadata_status = $1,
    metadata_version = $2::smallint
WHERE id = $3 AND media_type = $4
"""

logger = logging.getLogger("metadata-worker")


class RateLimiter:
    """Simple global token bucket that keeps requests below ``rps``."""

    def __init__(self, rps: float) -> None:
        self.interval = 1.0 / max(0.1, rps)
        self.lock = asyncio.Lock()
        self.next_at = 0.0

    async def wait(self) -> None:
        async with self.lock:
            now = time.monotonic()
            delay = self.next_at - now
            if delay > 0:
                await asyncio.sleep(delay)
                now = time.monotonic()
            self.next_at = max(self.next_at, now) + self.interval


limiter = RateLimiter(RPS)
stop_event = asyncio.Event()


def validate_config() -> None:
    missing = [
        name
        for name, value in (("DB_PASSWORD", DB_PASSWORD), ("TMDB_API_KEY", TMDB_API_KEY))
        if not value
    ]
    if missing:
        raise RuntimeError(f"Missing required environment variables: {', '.join(missing)}")


async def fetch_json(
    session: aiohttp.ClientSession,
    url: str,
    params: Mapping[str, Any],
) -> tuple[Optional[Mapping[str, Any]], Optional[int]]:
    """Fetch JSON with retries and a global request-rate limit."""

    for attempt in range(3):
        if stop_event.is_set():
            return None, None
        await limiter.wait()
        try:
            async with session.get(
                url,
                params=params,
                proxy=TMDB_PROXY,
                timeout=aiohttp.ClientTimeout(total=20),
            ) as response:
                if response.status == 404:
                    return None, 404
                if response.status in (401, 403):
                    stop_event.set()
                    logger.error("TMDB returned %s: stopping enrichment run", response.status)
                    return None, response.status
                if response.status == 429:
                    retry_after = response.headers.get("Retry-After")
                    try:
                        delay = float(retry_after) if retry_after else 2 ** attempt
                    except ValueError:
                        delay = 2 ** attempt
                    await asyncio.sleep(min(30.0, max(1.0, delay)))
                    continue
                if response.status >= 500:
                    await asyncio.sleep(min(30.0, 2 ** attempt))
                    continue
                if response.status != 200:
                    return None, response.status
                data = await response.json(content_type=None)
                if not isinstance(data, Mapping):
                    return None, response.status
                return data, response.status
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as error:
            logger.debug("TMDB request failed (%s): %s", attempt + 1, error)
            await asyncio.sleep(min(30.0, 2 ** attempt))
    return None, None


async def record_job_run(pool: asyncpg.Pool, status: str, error_message: Optional[str] = None) -> None:
    async with pool.acquire() as connection:
        await connection.execute(
            """
            INSERT INTO scheduled_job_runs
              (job_name, run_date, status, started_at, finished_at, error_message)
            VALUES ($1, CURRENT_DATE, $2, NOW(),
                    CASE WHEN $2 = 'running' THEN NULL ELSE NOW() END, $3)
            ON CONFLICT (job_name, run_date) DO UPDATE SET
              status = EXCLUDED.status,
              started_at = CASE
                WHEN EXCLUDED.status = 'running' THEN NOW()
                ELSE scheduled_job_runs.started_at
              END,
              finished_at = EXCLUDED.finished_at,
              error_message = EXCLUDED.error_message
            """,
            JOB_NAME,
            status,
            error_message,
        )


async def mark_status(pool: asyncpg.Pool, row: Mapping[str, Any], status: str) -> None:
    async with pool.acquire() as connection:
        await connection.execute(MARK_SQL, status, VERSION, row["id"], row["media_type"])


async def apply_changes(
    pool: asyncpg.Pool,
    row: Mapping[str, Any],
    result: MetadataChanges,
    status: str,
) -> None:
    params: List[Any] = []
    assignments: List[str] = []
    index = 1
    for column, value in result.changes.items():
        if column in JSON_COLUMNS:
            assignments.append(f"{column} = ${index}::jsonb")
            params.append(json.dumps(value, ensure_ascii=False))
        elif column in ARRAY_COLUMNS:
            assignments.append(f"{column} = ${index}::text[]")
            params.append(value)
        else:
            assignments.append(f"{column} = ${index}")
            params.append(value)
        index += 1

    # TMDB is the canonical source for its own external IMDb ids.  A fill from
    # TMDB must not enter the GraphQL audit queue again: mark it checked so the
    # audit keeps draining resolver/legacy rows instead of re-checking TMDB.
    if "imdb_id" in result.changes:
        assignments.append("imdb_checked_at = NOW()")
        assignments.append("imdb_status = 'done'")
    if "tmdb_release_dates" in result.changes:
        assignments.append("tmdb_release_dates_at = NOW()")

    assignments.append("metadata_checked_at = NOW()")
    assignments.append(f"metadata_status = ${index}")
    params.append(status)
    index += 1
    assignments.append(f"metadata_version = ${index}::smallint")
    params.append(VERSION)
    index += 1
    params.extend([row["id"], row["media_type"]])

    update_sql = (
        f"UPDATE titles SET {', '.join(assignments)} "
        f"WHERE id = ${index} AND media_type = ${index + 1}"
    )

    async with pool.acquire() as connection:
        async with connection.transaction():
            await connection.execute(update_sql, *params)
            if result.seasons:
                await connection.executemany(
                    SEASON_SQL,
                    [
                        (
                            row["id"],
                            season["season_number"],
                            season["name_ru"],
                            season["overview_ru"],
                            season["episode_count"],
                            season["air_date"],
                            season["poster_path"],
                        )
                        for season in result.seasons
                    ],
                )
            if result.people:
                await connection.executemany(
                    CAST_SQL,
                    [
                        (
                            person["id"],
                            person["name_en"],
                            person["name_ru"],
                            person["profile_path"],
                        )
                        # titles are written in parallel and share people: rows locked in one order (by id),
                        # or two titles' transactions can wait on each other (deadlock)
                        for person in sorted(result.people, key=lambda p: p["id"])
                    ],
                )
                await connection.executemany(
                    MOVIE_CAST_SQL,
                    [
                        (
                            row["id"],
                            row["media_type"],
                            person["id"],
                            person["profession"],
                            person["character_ru"],
                            person["character_en"],
                            person["order_index"],
                        )
                        for person in result.people
                    ],
                )
            if CAST_LIMIT > 0:
                await connection.execute(
                    TRIM_MOVIE_CAST_SQL,
                    row["id"],
                    row["media_type"],
                    CAST_LIMIT,
                )
            if result.links:
                await connection.execute(
                    LINKS_SQL,
                    row["id"],
                    row["media_type"],
                    result.links.get("similar", []),
                    result.links.get("recommendations", []),
                )
            if result.changes or result.people or result.seasons or result.links:
                await invalidate_title_caches(
                    connection,
                    row["media_type"],
                    row["id"],
                    credits=bool(result.people),
                    tv=row["media_type"] == "tv" and bool(result.seasons),
                    person_ids=[
                        person.get("id")
                        for person in result.people
                        if isinstance(person, dict)
                    ],
                )


def compact_value(value: Any, limit: int = 120) -> Any:
    if isinstance(value, str):
        return value if len(value) <= limit else f"{value[:limit]}…"
    if isinstance(value, list):
        return value[:5]
    return value


async def process_item(
    row: Mapping[str, Any],
    pool: asyncpg.Pool,
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    stats: Counter,
    dry_run: bool,
) -> None:
    try:
        await _process_item(row, pool, session, semaphore, stats, dry_run)
    finally:
        # KinoGo fork: a line every PROGRESS_EVERY titles, so a long run (and where it stands) is seen in the log
        stats["done"] += 1
        if stats["done"] % PROGRESS_EVERY == 0:
            logger.info(
                "Metadata enrichment progress: %s done, checked=%s changed=%s not_found=%s errors=%s db_errors=%s",
                stats["done"], stats["checked"], stats["changed"], stats["not_found"], stats["errors"],
                stats["db_errors"],
            )


async def _process_item(
    row: Mapping[str, Any],
    pool: asyncpg.Pool,
    session: aiohttp.ClientSession,
    semaphore: asyncio.Semaphore,
    stats: Counter,
    dry_run: bool,
) -> None:
    if stop_event.is_set():
        stats["stopped"] += 1
        return

    async with semaphore:
        if stop_event.is_set():
            stats["stopped"] += 1
            return
        media_type = row["media_type"]
        append_parts = [
            "translations", "external_ids", "images", "videos",
            "similar", "recommendations", "keywords",
        ]
        if INCLUDE_CREDITS:
            append_parts.append("credits")
            if media_type == "tv":
                append_parts.append("aggregate_credits")
        append_parts.append("release_dates" if media_type == "movie" else "content_ratings")
        append = ",".join(append_parts)
        payload, http_status = await fetch_json(
            session,
            f"{TMDB_API_BASE}/{media_type}/{row['id']}",
            {
                "api_key": TMDB_API_KEY,
                "language": "ru-RU",
                "append_to_response": append,
                "include_image_language": "ru,en,null",
                "include_video_language": "ru,en,null",
            },
        )

        if http_status == 404:
            stats["not_found"] += 1
            if not dry_run:
                await mark_status(pool, row, "not_found")
            return
        if http_status in (401, 403):
            stats["auth_errors"] += 1
            return
        if payload is None:
            stats["errors"] += 1
            if not dry_run:
                await mark_status(pool, row, "error")
            logger.warning(
                "TMDB metadata failed for %s/%s (status=%s)",
                media_type,
                row["id"],
                http_status,
            )
            return

        result = build_metadata_changes(
            dict(row),
            payload,
            media_type,
            cast_limit=CAST_LIMIT,
        )
        status = "fallback" if result.fallback else "ok"
        stats["checked"] += 1
        if result.fallback:
            stats["fallback"] += 1
        if result.changes:
            stats["changed"] += 1
        if result.seasons:
            stats["season_rows"] += len(result.seasons)
        if result.people:
            stats["people_rows"] += len(result.people)
        if result.notes:
            stats["noted"] += 1

        if dry_run:
            if stats["checked"] <= DRY_RUN_SAMPLES:
                logger.info(
                    "[dry-run] %s/%s fields=%s seasons=%s people=%s fallback=%s notes=%s",
                    media_type,
                    row["id"],
                    {key: compact_value(value) for key, value in result.changes.items()},
                    len(result.seasons),
                    len(result.people),
                    result.fallback,
                    result.notes,
                )
            return

        try:
            await apply_changes(pool, row, result, status)
        except Exception as error:  # noqa: BLE001
            stats["db_errors"] += 1
            logger.warning(
                "Metadata update failed for %s/%s: %s",
                media_type,
                row["id"],
                error,
            )


async def run_batch(limit: int, dry_run: bool) -> int:
    validate_config()
    stats: Counter = Counter()
    pool = await asyncpg.create_pool(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        min_size=2,
        max_size=max(4, CONCURRENCY + 4),
        # KinoGo fork: a row another session holds (a long transaction) must not stop the run: a write waits
        # LOCK_TIMEOUT for its lock, any statement COMMAND_TIMEOUT, then fails as that title's db_error
        command_timeout=DB_COMMAND_TIMEOUT,
        server_settings={"application_name": "metadata-worker", "lock_timeout": f"{DB_LOCK_TIMEOUT}s"},
    )
    session = aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(limit=CONCURRENCY + 4),
        headers={"Accept": "application/json"},
    )
    try:
        if not dry_run:
            await record_job_run(pool, "running")
        async with pool.acquire() as connection:
            rows = await connection.fetch(
                QUEUE_SQL,
                VERSION,
                limit,
                NOT_FOUND_DAYS,
                REFRESH_DAYS,
                PRIORITY_OLD_YEARS,
                PRIORITY_POPULARITY,
                NO_RU_DAYS,
            )
        if not rows:
            logger.info("Metadata enrichment queue is empty")
            if not dry_run:
                await record_job_run(pool, "succeeded")
            return 0

        logger.info(
            "Metadata enrichment: %s titles queued (limit %s, concurrency %s, rps %s, "
            "version %s, priority_old_years=%s, priority_popularity=%s, dry_run=%s)",
            len(rows),
            limit,
            CONCURRENCY,
            RPS,
            VERSION,
            PRIORITY_OLD_YEARS,
            PRIORITY_POPULARITY,
            dry_run,
        )
        semaphore = asyncio.Semaphore(CONCURRENCY)
        tasks = [
            process_item(row, pool, session, semaphore, stats, dry_run)
            for row in rows
        ]
        outcomes = await asyncio.gather(*tasks, return_exceptions=True)
        for outcome in outcomes:
            if isinstance(outcome, Exception):
                stats["task_errors"] += 1
                logger.warning("Metadata task failed: %s", outcome)

        logger.info(
            "Metadata enrichment done: checked=%s changed=%s fallback=%s not_found=%s "
            "errors=%s db_errors=%s task_errors=%s seasons=%s people=%s stopped=%s",
            stats["checked"],
            stats["changed"],
            stats["fallback"],
            stats["not_found"],
            stats["errors"],
            stats["db_errors"],
            stats["task_errors"],
            stats["season_rows"],
            stats["people_rows"],
            stats["stopped"],
        )
        if not dry_run:
            if stop_event.is_set() or stats["db_errors"] or stats["task_errors"]:
                await record_job_run(pool, "failed", "stopped or processing errors")
            else:
                await record_job_run(pool, "succeeded")
        return 0 if not (stop_event.is_set() or stats["db_errors"] or stats["task_errors"]) else 1
    finally:
        await session.close()
        await pool.close()


def parse_run_times(value: str) -> List[tuple[int, int]]:
    times: List[tuple[int, int]] = []
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            hour, minute = (int(item) for item in part.split(":", 1))
        except ValueError as error:
            raise RuntimeError(f"Invalid METADATA_WORKER_RUN_AT value: {part}") from error
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise RuntimeError(f"Invalid METADATA_WORKER_RUN_AT value: {part}")
        times.append((hour, minute))
    if not times:
        raise RuntimeError("METADATA_WORKER_RUN_AT must contain at least one HH:MM value")
    return times


def next_run_at(now: datetime, times: Sequence[tuple[int, int]]) -> datetime:
    try:
        zone = ZoneInfo(WORKER_TIMEZONE)
    except ZoneInfoNotFoundError as error:
        raise RuntimeError(f"Unknown METADATA_WORKER_TIMEZONE: {WORKER_TIMEZONE}") from error
    local = now.astimezone(zone)
    candidates = []
    for hour, minute in times:
        candidate = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate <= local:
            candidate += timedelta(days=1)
        candidates.append(candidate)
    return min(candidates).astimezone(timezone.utc)


async def run(args: argparse.Namespace) -> int:
    limit = args.limit if args.limit and args.limit > 0 else BATCH_SIZE
    if args.dry_run:
        return await run_batch(limit, True)
    if args.once:
        return await run_batch(limit, False)

    times = parse_run_times(RUN_AT)
    while True:
        next_at = next_run_at(datetime.now(timezone.utc), times)
        logger.info("Next metadata enrichment: %s", next_at.isoformat())
        delay = max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds())
        await asyncio.sleep(delay)
        try:
            await run_batch(limit, False)
        except Exception:  # noqa: BLE001
            logger.exception("Metadata enrichment run failed; keeping the daemon alive")


def main() -> None:
    logging.basicConfig(
        level=os.environ["LOG_LEVEL"].upper(),
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    parser = argparse.ArgumentParser(description="TMDB metadata enrichment worker")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="Run one batch and exit")
    mode.add_argument("--daemon", action="store_true", help="Run forever on the configured schedule")
    parser.add_argument("--dry-run", action="store_true", help="Fetch and report changes without writing")
    parser.add_argument("--limit", type=int, default=0, help="Override the batch size")
    args = parser.parse_args()
    if not args.once and not args.daemon:
        args.once = True
    try:
        sys.exit(asyncio.run(run(args)))
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
