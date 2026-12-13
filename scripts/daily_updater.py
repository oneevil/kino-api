import asyncio
import argparse
import asyncpg
import aiohttp
import html
import json
import logging
import os
import re
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Optional, List, Dict, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from cache_invalidation import invalidate_title_caches
from image_validation import clean_image_map, tmdb_image_url, valid_image_url
from mapping_validation import kp_type_matches, normalize_title, title_similarity, titles_match, validate_kp_details
from metadata_enrichment import people_from_payload, tmdb_extras_from_payload, tmdb_link_ids, tmdb_premieres, translation_for
from omdb_season import parse_omdb_season
from skip_marker_utils import build_introdb_markers, markers_for_sql
from provider_quota import (
    INTRODB_BACKGROUND_LIMIT,
    INTRODB_DAILY_LIMIT,
    KpBudgetExhausted,
    acquire_token,
    available_key,
    clear_key_cooldown,
    mark_key_exhausted,
    media_available,
    record_media_response,
    record_response,
    reserve_kp,
    reserve_request,
    retry_after_from_headers,
)
from skip_sync import seed_skipdb_dump, sync_aniskip_dump, sync_skipdb_api

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(os.environ["UPDATER_LOG_PATH"], encoding="utf-8")
    ]
)
logger = logging.getLogger(__name__)

# Database Config
DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]

TMDB_API_KEY = os.environ["TMDB_API_KEY"]
APBUGALL_TOKEN = os.environ["APBUGALL_TOKEN"]
RAW_INTRODB_KEYS = os.environ["INTRODB_API_KEYS"]
INTRODB_API_KEYS = [k.strip() for k in re.split(r"[,;\s]+", RAW_INTRODB_KEYS) if k.strip()]
INTRODB_API_KEY = INTRODB_API_KEYS[0] if INTRODB_API_KEYS else ""
ENABLE_INTRODB_SYNC = os.environ["ENABLE_INTRODB_SYNC"].lower() in ("true", "1", "yes")
ENABLE_SKIPDB_API_SYNC = os.environ["ENABLE_SKIPDB_API_SYNC"].lower() in ("true", "1", "yes")
ENABLE_ANISKIP_DUMP = os.environ["ENABLE_ANISKIP_DUMP"].lower() in ("true", "1", "yes")
KP_API_BASE = os.environ["KP_API_BASE"]
KP_API_KEY = os.environ["KP_API_KEY"].strip()
KP_RPS = float(os.environ["KP_RPS"])
_kp_rate_lock = asyncio.Lock()
_kp_next_request_at = 0.0
TMDB_API_BASE = os.environ["TMDB_API_BASE"]
TMDB_PROXY = os.environ["TMDB_PROXY"] or None
TMDB_IMAGE_BASE = os.environ["TMDB_IMAGE_BASE"]
TMDB_CAST_LIMIT = max(1, int(os.environ["DAILY_TMDB_CAST_LIMIT"]))
APBUGALL_BASE = os.environ["APBUGALL_BASE"]
APBUGALL_LATEST_URL = os.environ["APBUGALL_LATEST_URL"]
APBUGALL_DETAILS_URL = os.environ["APBUGALL_DETAILS_URL"]
APBUGALL_CATALOG_URL = os.environ["APBUGALL_CATALOG_URL"]
APBUGALL_FULL_SCAN_PAGES = max(0, int(os.environ["APBUGALL_FULL_SCAN_PAGES"]))
INTRODB_API_BASE = os.environ["INTRODB_API_BASE"].rstrip("/").removesuffix("/v3")
SHIKIMORI_API_BASE = os.environ["SHIKIMORI_API_BASE"]
MAL_API_BASE = os.environ["MAL_API_BASE"]
MAL_CLIENT_ID = os.environ["MAL_CLIENT_ID"]
ANIME_LOOKUP_DAYS = max(1, int(os.environ["ANIME_LOOKUP_DAYS"]))
ANIME_LOOKUP_BATCH_SIZE = max(1, int(os.environ["ANIME_LOOKUP_BATCH_SIZE"]))
APBUGALL_LOOKUP_DAYS = max(1, int(os.environ["APBUGALL_LOOKUP_DAYS"]))
APBUGALL_LOOKUP_BATCH_SIZE = max(1, int(os.environ["APBUGALL_LOOKUP_BATCH_SIZE"]))
ONGOING_BATCH_SIZE = max(1, int(os.environ["ONGOING_BATCH_SIZE"]))
# Series that ended within the last year still get their episodes' Russian
# names and overviews on TMDB after the fact (the whole season out at once,
# translated later).  This many of them, whose episodes still miss a Russian
# overview, are refreshed a day, the longest untouched first (~a week a round).
RECENT_ENDED_BATCH_SIZE = max(0, int(os.environ.get("RECENT_ENDED_BATCH_SIZE") or 400))
# TMDB ratings move most during the first year after release.  Refresh released
# titles in that window on an age-dependent cadence instead of once at import:
# 0-30 days every day, 31-90 days every week, 91-365 days every two months.
RATING_REFRESH_WINDOW_DAYS = max(1, int(os.environ["RATING_REFRESH_WINDOW_DAYS"]))
RATING_REFRESH_BATCH_SIZE = max(1, int(os.environ["RATING_REFRESH_BATCH_SIZE"]))
RATING_REFRESH_CONCURRENCY = max(1, int(os.environ["RATING_REFRESH_CONCURRENCY"]))
RATING_REFRESH_KP = os.environ["RATING_REFRESH_KP"].lower() in ("true", "1", "yes")
RATING_REFRESH_IMDB = os.environ["RATING_REFRESH_IMDB"].lower() in ("true", "1", "yes")
RATING_REFRESH_OMDB_LIMIT = max(0, int(os.environ["RATING_REFRESH_OMDB_LIMIT"]))
RATING_REFRESH_OMDB_TITLE_LIMIT = max(0, int(os.environ["RATING_REFRESH_OMDB_TITLE_LIMIT"]))
RATING_REFRESH_OMDB_SEASON_LIMIT = max(0, int(os.environ["RATING_REFRESH_OMDB_SEASON_LIMIT"]))
RATING_REFRESH_OMDB_RPS = max(0.1, float(os.environ["RATING_REFRESH_OMDB_RPS"]))
OMDB_COOLDOWN_MINUTES = max(1, int(os.environ["OMDB_COOLDOWN_MINUTES"]))
OMDB_API_KEY = os.environ["OMDB_API_KEY"].strip()
OMDB_API_BASE = os.environ["OMDB_API_BASE"].rstrip("/")
UPDATER_TIMEZONE = os.environ["UPDATER_TIMEZONE"]
UPDATER_RUN_AT = os.environ["UPDATER_RUN_AT"]
UPDATER_RETRY_MINUTES = int(os.environ["UPDATER_RETRY_MINUTES"])
UPDATER_JOB_NAME = "daily-database-update"
SYNC_TARGET_URL = os.environ["SYNC_TARGET_URL"].rstrip("/")
SYNC_API_KEY = os.environ["SYNC_API_KEY"].strip()
SYNC_ENABLED_SETTING = os.environ["SYNC_ENABLED"].strip().lower()
# An unset switch preserves the old behaviour: a configured target + key means
# enabled. An explicit false disables capture even when the endpoint is set.
SYNC_ENABLED = (
    SYNC_ENABLED_SETTING in {"1", "true", "yes", "on"}
    if SYNC_ENABLED_SETTING
    else bool(SYNC_TARGET_URL and SYNC_API_KEY)
)
SYNC_TABLES = tuple(filter(None, (value.strip() for value in os.environ["SYNC_TABLES"].split(","))))
SYNC_TIMEOUT = max(10, int(os.environ["SYNC_TIMEOUT_SECONDS"]))
SYNC_BATCH_SIZE = min(2000, max(1, int(os.environ["SYNC_BATCH_SIZE"])))
ANIBRIDGE_MAPPINGS_URL = os.environ["ANIBRIDGE_MAPPINGS_URL"]
ANIME_MAPPINGS_URL = os.environ["ANIME_MAPPINGS_URL"]
ANIME_FILLERS_BASE = os.environ["ANIME_FILLERS_BASE"]
XEM_API_BASE = os.environ["XEM_API_BASE"]
XEM_USER_AGENT = os.environ["XEM_USER_AGENT"]
XEM_BATCH_LIMIT = max(10, int(os.environ["XEM_BATCH_LIMIT"]))

# ---------------- HELPER API FUNCTIONS ----------------

def strip_bbcode(text: Optional[str]) -> Optional[str]:
    if not text:
        return None
    cleaned = re.sub(r'\[/?[a-z_]+(?:=[^\]]+)?\]', '', text)
    cleaned = re.sub(r'\n{3,}', '\n\n', cleaned).strip()
    return cleaned or None

def is_cyrillic(text: str) -> bool:
    if not text:
        return False
    return any('а' <= c <= 'я' or 'А' <= c <= 'Я' for c in text)

async def fetch_json(session: aiohttp.ClientSession, url: str, params: dict = None, headers: dict = None, proxy: str = None) -> Optional[dict]:
    try:
        async with session.get(url, params=params, headers=headers, proxy=proxy, timeout=15) as resp:
            if resp.status == 200:
                return await resp.json(content_type=None)
    except Exception as e:
        logger.debug(f"HTTP Error {url}: {e}")
    return None


async def fetch_json_meta(
    session: aiohttp.ClientSession,
    url: str,
    params: dict = None,
    headers: dict = None,
    proxy: str = None,
) -> tuple[Optional[dict], Optional[int], Any]:
    """Same as fetch_json, but returns status and headers for quota accounting."""
    try:
        async with session.get(url, params=params, headers=headers, proxy=proxy, timeout=15) as resp:
            data = await resp.json(content_type=None) if resp.status == 200 else None
            return data, resp.status, resp.headers
    except Exception as e:
        logger.debug(f"HTTP Error {url}: {e}")
        return None, None, None


async def local_sync_schema(pool: asyncpg.Pool) -> dict:
    async with pool.acquire() as conn:
        tables = await conn.fetch("""
            SELECT c.relname AS table_name
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='public' AND c.relkind IN ('r','p')
              AND EXISTS (SELECT 1 FROM pg_index i WHERE i.indrelid=c.oid AND i.indisprimary)
            ORDER BY c.relname
        """)
        result = {}
        for record in tables:
            table = record["table_name"]
            if SYNC_TABLES and table not in SYNC_TABLES:
                continue
            primary_key = await conn.fetch("""
                SELECT a.attname AS name
                FROM pg_index i
                JOIN unnest(i.indkey) WITH ORDINALITY AS k(attnum,ord) ON TRUE
                JOIN pg_attribute a ON a.attrelid=i.indrelid AND a.attnum=k.attnum
                WHERE i.indrelid=($1::text)::regclass AND i.indisprimary ORDER BY k.ord
            """, f"public.{table}")
            columns = await conn.fetch("""
                SELECT column_name AS name,data_type,is_generated
                FROM information_schema.columns
                WHERE table_schema='public' AND table_name=$1 ORDER BY ordinal_position
            """, table)
            result[table] = {
                "primaryKey": [row["name"] for row in primary_key],
                "columns": [dict(row) for row in columns],
            }
        return result


def sync_wire_row(row: dict, columns: list) -> dict:
    bigint_columns = {column["name"] for column in columns if column["data_type"] == "bigint"}
    return {key: str(value) if key in bigint_columns and value is not None else value for key, value in row.items()}


def parse_jsonb(value):
    return json.loads(value) if isinstance(value, str) else value


async def ensure_sync_tracking(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as conn:
        installed = await conn.fetchval("SELECT install_database_sync_triggers()")
        enabled = await conn.fetchval("SELECT set_database_sync_capture(TRUE)")
        if installed or enabled:
            logger.info(
                "🔁 Захват изменений для синхронизации включён: установлено=%s, включено=%s.",
                installed or 0, enabled or 0,
            )


async def disable_sync_tracking(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as conn:
        disabled = await conn.fetchval("SELECT set_database_sync_capture(FALSE)")
        if disabled:
            logger.info("🔁 Захват изменений для синхронизации отключён: триггеров=%s.", disabled)


async def sync_database(pool: asyncpg.Pool, session: aiohttp.ClientSession) -> dict:
    if not SYNC_ENABLED:
        logger.info("🔁 Синхронизация отключена (SYNC_ENABLED=false).")
        return {"upserts": 0, "deletes": 0}
    if not SYNC_TARGET_URL or not SYNC_API_KEY:
        logger.info("🔁 Синхронизация пропущена: SYNC_TARGET_URL или SYNC_API_KEY не настроен.")
        return {"upserts": 0, "deletes": 0}

    await ensure_sync_tracking(pool)

    headers = {"X-Sync-Key": SYNC_API_KEY, "Accept": "application/json", "Content-Type": "application/json"}
    sync_endpoint = f"{SYNC_TARGET_URL}/api/v1/sync"
    logger.info("🔁 Синхронизация: endpoint=%s, размер пачки=%s.", sync_endpoint, SYNC_BATCH_SIZE)
    async with session.get(sync_endpoint, headers=headers, timeout=SYNC_TIMEOUT) as response:
        if response.status != 200:
            raise RuntimeError(f"Sync manifest request failed with HTTP {response.status}: {await response.text()}")
        remote_schema = (await response.json()).get("data", {}).get("schema", {})
    local_schema = await local_sync_schema(pool)
    remote_tables = remote_schema.get("tables", {})
    upserts = 0
    deletes = 0
    patches_sent = 0
    patches_applied = 0
    async with pool.acquire() as conn:
        initial_queue = await conn.fetchval(
            "SELECT count(*) FROM database_sync_changes WHERE table_name=ANY($1::text[])", list(SYNC_TABLES)
        )
    logger.info("🔁 Синхронизация: изменений в очереди перед отправкой=%s.", initial_queue)
    while True:
        async with pool.acquire() as conn:
            changes = await conn.fetch("""
                SELECT id,table_name,operation,key_data,row_data
                FROM database_sync_changes
                WHERE table_name=ANY($1::text[])
                ORDER BY id LIMIT $2
            """, list(SYNC_TABLES), SYNC_BATCH_SIZE)
        if not changes:
            break

        tables = {}
        acknowledged_ids = []
        for change in changes:
            table = change["table_name"]
            if table not in local_schema or table not in remote_tables:
                raise RuntimeError(f"Sync table {table} is missing on source or target")
            local_meta = local_schema[table]
            remote_meta = remote_tables[table]
            local_columns = {column["name"] for column in local_meta["columns"] if column["is_generated"] == "NEVER"}
            remote_columns = {column["name"] for column in remote_meta["columns"] if column["is_generated"] == "NEVER"}
            if local_columns != remote_columns or local_meta["primaryKey"] != remote_meta["primaryKey"]:
                raise RuntimeError(f"Sync schema mismatch for table {table}; run the same migrations on both machines")
            table_payload = tables.setdefault(table, {"upserts": [], "deletes": []})
            if change["operation"] == "delete":
                row = parse_jsonb(change["key_data"])
                table_payload["deletes"].append(sync_wire_row(row, local_meta["columns"]))
                deletes += 1
            else:
                row = parse_jsonb(change["row_data"])
                table_payload["upserts"].append(sync_wire_row(row, local_meta["columns"]))
                upserts += 1
            acknowledged_ids.append(change["id"])

        payload = {"version": 1, "generatedAt": datetime.now(timezone.utc).isoformat(), "tables": tables}
        patch_operations = len(acknowledged_ids)
        patches_sent += 1
        logger.info("🔁 Пачка #%s отправляется: операций=%s.", patches_sent, patch_operations)
        async with session.post(sync_endpoint, headers=headers, json=payload, timeout=SYNC_TIMEOUT) as response:
            if response.status != 200:
                raise RuntimeError(f"Sync apply request failed with HTTP {response.status}: {await response.text()}")
            result = await response.json()
            patches_applied += 1
            applied_operations = result.get("data", {}).get("operations", patch_operations)
        async with pool.acquire() as conn:
            await conn.execute("DELETE FROM database_sync_changes WHERE id=ANY($1::bigint[])", acknowledged_ids)
            remaining_queue = await conn.fetchval(
                "SELECT count(*) FROM database_sync_changes WHERE table_name=ANY($1::text[])", list(SYNC_TABLES)
            )
        logger.info(
            "🔁 Пачка #%s применена: операций=%s; пачек отправлено=%s; пачек применено=%s; осталось в очереди=%s.",
            patches_sent, applied_operations, patches_sent, patches_applied, remaining_queue,
        )

    if not upserts and not deletes:
        logger.info("🔁 Синхронизация завершена: изменений нет; пачек отправлено=0; осталось в очереди=0.")
        return {"upserts": 0, "deletes": 0}
    logger.info(
        "🔁 Синхронизация завершена: добавлено/изменено=%s, удалено=%s; пачек отправлено=%s; пачек применено=%s; осталось в очереди=0.",
        upserts, deletes, patches_sent, patches_applied,
    )
    return {"upserts": upserts, "deletes": deletes}

# ---------------- STEP 1: DISCOVER NEW TMDB TITLES ----------------

async def discover_new_tmdb_titles(pool: asyncpg.Pool, session: aiohttp.ClientSession) -> int:
    logger.info("📡 [1/7] Поиск общих новинок, релизов и трендов в TMDB...")

    endpoints = [
        (f"{TMDB_API_BASE}/movie/now_playing", "movie"),
        (f"{TMDB_API_BASE}/movie/upcoming", "movie"),
        (f"{TMDB_API_BASE}/tv/on_the_air", "tv"),
        (f"{TMDB_API_BASE}/trending/all/day", None),
    ]

    new_items = set()
    for base_url, default_type in endpoints:
        for page in range(1, 4):
            params = {"api_key": TMDB_API_KEY, "language": "ru-RU", "page": page}
            data = await fetch_json(session, base_url, params=params, proxy=TMDB_PROXY)
            if not data or "results" not in data:
                continue

            for item in data["results"]:
                tmdb_id = item.get("id")
                media_type = item.get("media_type") or default_type
                if tmdb_id and media_type in ("movie", "tv"):
                    new_items.add((int(tmdb_id), media_type))

    inserted_count = 0
    async with pool.acquire() as conn:
        for tmdb_id, media_type in new_items:
            result = await conn.execute("""
                INSERT INTO titles (id, media_type, tmdb_status)
                VALUES ($1, $2, 'pending')
                ON CONFLICT (id, media_type) DO NOTHING
            """, tmdb_id, media_type)
            if result == "INSERT 0 1":
                inserted_count += 1

    logger.info(
        "  └─ ✅ Получено уникальных тайтлов TMDB: %s; добавлено новых: %s.",
        len(new_items),
        inserted_count,
    )
    return inserted_count


# ---------------- STEP 3: DISCOVER AND SYNC RECENT APBUGALL ADDITIONS ----------------

async def sync_recent_apbugall_releases(pool: asyncpg.Pool, session: aiohttp.ClientSession, pages_to_scan: int = 40) -> int:
    scan_started_at = datetime.now(timezone.utc)
    logger.info(f"🎥 [3/7] Обновление по последним страницам Apbugall (страницы 1-{pages_to_scan})...")
    headers = {"Authorization": f"Bearer {APBUGALL_TOKEN}", "Accept": "application/json"}

    updated_count = 0
    inserted_count = 0
    inserted_items = []
    for page in range(1, pages_to_scan + 1):
        # `/latest` is sorted by file-addition time.  The regular catalog
        # endpoint is not the feed of newly added files we need here.
        url = f"{APBUGALL_LATEST_URL}?page={page}"
        data = await fetch_json(session, url, headers=headers)
        if not data or "data" not in data:
            break

        for item in data["data"]:
            ids = item.get("ids") or {}
            tmdb_id = ids.get("tmdb")
            imdb_id = ids.get("imdb")
            kp_id = ids.get("kp")

            try: tmdb_id = int(tmdb_id) if tmdb_id else None
            except: tmdb_id = None

            try: kp_id = int(kp_id) if kp_id else None
            except: kp_id = None
            imdb_id = str(imdb_id) if imdb_id else None

            if not tmdb_id and not imdb_id:
                continue

            cat_slug = item.get("category", {}).get("slug", "") if isinstance(item.get("category"), dict) else ""
            media_type = "tv" if cat_slug in ("serial", "anime-serial", "tv-show") else "movie"

            kp_rating = item.get("rating", {}).get("kp")
            imdb_rating = item.get("rating", {}).get("imdb")
            try: kp_rating = float(kp_rating) if kp_rating else None
            except: kp_rating = None
            try: imdb_rating = float(imdb_rating) if imdb_rating else None
            except: imdb_rating = None

            poster = valid_image_url(item.get("poster"))
            translations = item.get("translations") or []
            apb_voiceovers = [t.get("name") for t in translations if isinstance(t, dict) and t.get("name")]

            if not tmdb_id:
                # Records without a TMDB ID are imported by the full catalog
                # pass with a stable technical key.  Matching them by IMDb
                # here would let a provider card overwrite an unrelated
                # TMDB-backed row.
                continue

            async with pool.acquire() as conn:
                insert_result = await conn.execute("""
                    INSERT INTO titles (
                        id, media_type, tmdb_status, kp_id, imdb_id,
                        rating_kp, rating_imdb, apbugall_poster_path, voiceovers,
                        apbugall_status, apbugall_catalog_seen_at, apbugall_lookup_started_at,
                        apbugall_lookup_next_at, apbugall_lookup_expires_at,
                        is_fully_scanned, mapping_status, alloha_voiceovers_checked_at
                    )
                    VALUES (
                        $1, $2, 'pending', $3::integer, NULL, $5::real, $6::real, $7::text, $8::jsonb,
                        'done', NOW(),
                        CASE WHEN $3::integer IS NULL OR $4::text IS NULL THEN NOW() END,
                        CASE WHEN $3::integer IS NULL OR $4::text IS NULL THEN NOW() + INTERVAL '1 day' END,
                        CASE WHEN $3::integer IS NULL OR $4::text IS NULL THEN NOW() + ($9::integer * INTERVAL '1 day') END,
                        FALSE,
                        CASE WHEN $3::integer IS NULL THEN NULL ELSE 'unverified' END,
                        NOW()
                    )
                    ON CONFLICT (id, media_type) DO NOTHING
                """, tmdb_id, media_type, kp_id, imdb_id, kp_rating, imdb_rating,
                     poster, json.dumps(apb_voiceovers), APBUGALL_LOOKUP_DAYS)
                if insert_result == "INSERT 0 1":
                    inserted_count += 1
                    inserted_items.append((tmdb_id, media_type))

                existing = await conn.fetchrow("""
                    SELECT imdb_id, kp_id
                    FROM titles
                    WHERE id=$1 AND media_type=$2
                """, tmdb_id, media_type)

                imdb_conflict = bool(
                    existing and existing["imdb_id"] and imdb_id
                    and existing["imdb_id"].casefold() != imdb_id.casefold()
                )
                if imdb_conflict:
                    logger.warning(
                        "⚠️ Apbugall: IMDb mismatch for %s/%s: db=%s provider=%s; KP candidate %s ignored",
                        media_type, tmdb_id, existing["imdb_id"], imdb_id, kp_id,
                    )
                    await conn.execute("""
                        UPDATE titles SET
                            apbugall_status='conflict',
                            mapping_status='conflict',
                            mapping_conflict=$3,
                            mapping_checked_at=NOW()
                        WHERE id=$1 AND media_type=$2
                          AND mapping_status IS DISTINCT FROM 'verified'
                    """, tmdb_id, media_type,
                         f"alloha_imdb_mismatch:{existing['imdb_id']}!={imdb_id}")
                    continue

                res = await conn.execute("""
                    UPDATE titles SET
                        kp_id = COALESCE(kp_id, $1),
                        rating_kp = COALESCE(rating_kp, $3),
                        rating_imdb = CASE
                            WHEN COALESCE(NULLIF(imdb_id, ''), '') <> '' THEN COALESCE(rating_imdb, $4)
                            ELSE NULL
                        END,
                        apbugall_poster_path = CASE WHEN $5::text IS NOT NULL THEN $5::text ELSE apbugall_poster_path END,
                        voiceovers = $6::jsonb,
                        alloha_voiceovers_checked_at = NOW(),
                        apbugall_status = 'done',
                        apbugall_catalog_seen_at = NOW(),
                        kp_status = CASE WHEN kp_id IS NULL AND $1 IS NOT NULL THEN 'pending' ELSE kp_status END,
                        introdb_status = CASE WHEN kp_id IS NULL AND $1 IS NOT NULL THEN 'pending' ELSE introdb_status END,
                        mapping_status = CASE WHEN kp_id IS NULL AND $1 IS NOT NULL THEN 'unverified' ELSE mapping_status END,
                        apbugall_lookup_started_at = CASE
                            WHEN COALESCE(kp_id, $1) IS NULL OR COALESCE(imdb_id, $2) IS NULL
                                THEN COALESCE(apbugall_lookup_started_at, NOW())
                            ELSE apbugall_lookup_started_at
                        END,
                        apbugall_lookup_expires_at = CASE
                            WHEN COALESCE(kp_id, $1) IS NULL OR COALESCE(imdb_id, $2) IS NULL
                                THEN COALESCE(apbugall_lookup_expires_at, NOW() + ($9::integer * INTERVAL '1 day'))
                            ELSE apbugall_lookup_expires_at
                        END,
                        apbugall_lookup_next_at = CASE
                            WHEN COALESCE(kp_id, $1) IS NOT NULL AND COALESCE(imdb_id, $2) IS NOT NULL THEN NULL
                            WHEN apbugall_lookup_expires_at IS NULL OR apbugall_lookup_expires_at >= NOW()
                                THEN NOW() + INTERVAL '1 day'
                            ELSE NULL
                        END,
                        is_fully_scanned = CASE
                            WHEN kp_id IS NULL AND $1 IS NOT NULL THEN FALSE
                            WHEN COALESCE(kp_id, $1) IS NULL OR COALESCE(imdb_id, $2) IS NULL THEN FALSE
                            ELSE (tmdb_status IN ('done', 'ignored', 'failed') AND kp_status IN ('done', 'not_found', 'ignored', 'failed') AND introdb_status IN ('done', 'not_found', 'ignored', 'failed') AND shikimori_status IN ('done', 'ignored', 'failed') AND myanimelist_status IN ('done', 'ignored', 'failed'))
                        END
                    WHERE id = $7 AND media_type = $8
                """, kp_id, imdb_id, kp_rating, imdb_rating, poster, json.dumps(apb_voiceovers),
                     tmdb_id, media_type, APBUGALL_LOOKUP_DAYS)
                
                if res != "UPDATE 0":
                    updated_count += 1

        await asyncio.sleep(0.5)

    logger.info(
        "  └─ ✅ Добавлено тайтлов из Apbugall: %s; обновлено карточек: %s.",
        inserted_count,
        updated_count,
    )
    async with pool.acquire() as conn:
        pending_apbugall_items = await conn.fetch("""
            SELECT id, media_type
            FROM titles
            WHERE tmdb_status='pending'
              AND id > 0
            ORDER BY apbugall_catalog_seen_at NULLS FIRST, updated_at ASC
            LIMIT $1
        """, APBUGALL_LOOKUP_BATCH_SIZE)
    inserted_items.extend(
        (item["id"], item["media_type"])
        for item in pending_apbugall_items
        if (item["id"], item["media_type"]) not in inserted_items
    )
    if inserted_items:
        await enrich_tmdb_items_added_by_apbugall(pool, session, inserted_items)

    await enrich_all_pending_kp_items(pool, session)
    return updated_count


def apbugall_technical_id(kp_id: Optional[int], imdb_id: Optional[str]) -> Optional[int]:
    """Return a stable non-TMDB key for catalog records without a TMDB ID.

    titles historically uses a non-null integer PK, so negative IDs are
    reserved for source-native records. They can never collide with TMDB IDs.
    """
    if kp_id:
        return -int(kp_id)
    if imdb_id:
        # PostgreSQL bigint is not needed here; keep the value in a safe int32 range.
        value = sum((index + 1) * ord(char) for index, char in enumerate(imdb_id))
        return -(2_000_000_000 + (value % 100_000_000))
    return None


async def sync_full_apbugall_catalog(
    pool: asyncpg.Pool,
    session: aiohttp.ClientSession,
    max_pages: int = 0,
) -> int:
    """Import the complete Apbugall catalog, including entries without TMDB IDs.

    `max_pages=0` means follow the API's `meta.has_more` until the last page.
    Records with a TMDB ID use that ID; KP-only records use a stable negative
    technical key and are enriched by the normal Kinopoisk stage.
    """
    logger.info("📚 Полный проход каталога Apbugall%s...", f" (до {max_pages} страниц)" if max_pages else "")
    headers = {"Authorization": f"Bearer {APBUGALL_TOKEN}", "Accept": "application/json"}
    imported = 0
    page = 1

    while True:
        if max_pages and page > max_pages:
            break
        data = await fetch_json(session, APBUGALL_CATALOG_URL, params={"page": page}, headers=headers)
        if not data or not isinstance(data.get("data"), list):
            logger.warning("Apbugall: остановка полного прохода на странице %s", page)
            break

        async with pool.acquire() as conn:
            async with conn.transaction():
                for item in data["data"]:
                    ids = item.get("ids") or {}
                    try:
                        tmdb_id = int(ids["tmdb"]) if ids.get("tmdb") else None
                    except (TypeError, ValueError):
                        tmdb_id = None
                    try:
                        kp_id = int(ids["kp"]) if ids.get("kp") else None
                    except (TypeError, ValueError):
                        kp_id = None
                    imdb_id = str(ids["imdb"]) if ids.get("imdb") else None
                    item_id = tmdb_id or apbugall_technical_id(kp_id, imdb_id)
                    if not item_id:
                        continue

                    category = item.get("category") if isinstance(item.get("category"), dict) else {}
                    media_type = "tv" if category.get("slug") in ("serial", "anime-serial", "tv-show") else "movie"
                    rating = item.get("rating") or {}
                    translations = item.get("translations") or []
                    voices = [t.get("name") for t in translations if isinstance(t, dict) and t.get("name")]
                    try:
                        year = int(item["year"]) if item.get("year") else None
                    except (TypeError, ValueError):
                        year = None

                    # Always address the row by its own (TMDB id, media_type)
                    # or by a stable negative technical key.  Never merge a
                    # provider card into a row of another media_type just
                    # because kp_id/imdb_id happen to match: that is how a
                    # TV card used to overwrite a movie row (and vice versa).
                    target_id = item_id
                    target_type = media_type
                    existing = await conn.fetchrow(
                        "SELECT imdb_id FROM titles WHERE id=$1 AND media_type=$2",
                        target_id, target_type,
                    )
                    imdb_conflict = bool(
                        existing and existing["imdb_id"] and imdb_id
                        and existing["imdb_id"].casefold() != imdb_id.casefold()
                    )
                    if imdb_conflict:
                        logger.warning(
                            "⚠️ Apbugall catalog: IMDb mismatch for %s/%s: db=%s provider=%s; card skipped",
                            target_type, target_id, existing["imdb_id"], imdb_id,
                        )
                        await conn.execute("""
                            UPDATE titles SET
                                apbugall_status='conflict',
                                mapping_status='conflict',
                                mapping_conflict=$3,
                                mapping_checked_at=NOW()
                            WHERE id=$1 AND media_type=$2
                              AND mapping_status IS DISTINCT FROM 'verified'
                        """, target_id, target_type,
                             f"alloha_imdb_mismatch:{existing['imdb_id']}!={imdb_id}")
                        continue

                    await conn.execute("""
                        INSERT INTO titles (
                            id, media_type, title_ru, title_en, original_title, year,
                            genres_ru, countries_ru, age_rating, rating_kp, rating_imdb,
                            apbugall_poster_path, voiceovers, kp_id, imdb_id,
                            tmdb_status, apbugall_status, kp_status, introdb_status,
                            shikimori_status, myanimelist_status, apbugall_catalog_seen_at,
                            is_fully_scanned, updated_at, mapping_status
                        ) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,
                                  CASE WHEN $1 < 0 THEN $15::text ELSE NULL END,
                                  CASE WHEN $1 < 0 THEN 'ignored' ELSE 'pending' END,
                                  'done', CASE WHEN $14::integer IS NULL THEN 'not_found' ELSE 'pending' END,
                                  'ignored','ignored','ignored',NOW(),FALSE,NOW(),
                                  CASE WHEN $14::integer IS NULL THEN NULL ELSE 'unverified' END)
                        ON CONFLICT (id, media_type) DO UPDATE SET
                            title_ru=COALESCE(titles.title_ru, EXCLUDED.title_ru),
                            title_en=COALESCE(titles.title_en, EXCLUDED.title_en),
                            original_title=COALESCE(titles.original_title, EXCLUDED.original_title),
                            year=COALESCE(titles.year, EXCLUDED.year),
                            genres_ru=COALESCE(titles.genres_ru, EXCLUDED.genres_ru),
                            countries_ru=COALESCE(titles.countries_ru, EXCLUDED.countries_ru),
                            age_rating=COALESCE(titles.age_rating, EXCLUDED.age_rating),
                            rating_kp=COALESCE(titles.rating_kp, EXCLUDED.rating_kp),
                            rating_imdb=COALESCE(titles.rating_imdb, EXCLUDED.rating_imdb),
                            apbugall_poster_path=CASE WHEN EXCLUDED.apbugall_poster_path IS NOT NULL THEN EXCLUDED.apbugall_poster_path ELSE titles.apbugall_poster_path END,
                            voiceovers=EXCLUDED.voiceovers,
                            alloha_voiceovers_checked_at=NOW(),
                            kp_id=COALESCE(titles.kp_id, EXCLUDED.kp_id),
                            imdb_id=CASE
                                WHEN titles.id < 0 THEN COALESCE(titles.imdb_id, EXCLUDED.imdb_id)
                                ELSE titles.imdb_id
                            END,
                            apbugall_status='done', apbugall_catalog_seen_at=NOW(), updated_at=NOW(),
                            kp_status=CASE
                                WHEN titles.kp_id IS NULL AND EXCLUDED.kp_id IS NOT NULL THEN 'pending'
                                ELSE titles.kp_status
                            END,
                            mapping_status=CASE
                                WHEN titles.kp_id IS NULL AND EXCLUDED.kp_id IS NOT NULL THEN 'unverified'
                                ELSE titles.mapping_status
                            END,
                            is_fully_scanned=FALSE
                    """, target_id, target_type, item.get("name"), item.get("name"),
                         item.get("original_name"), year, item.get("genre"), item.get("country"),
                         str((rating.get("age") or "")) or None, rating.get("kp"), rating.get("imdb"),
                         item.get("poster"), json.dumps(voices), kp_id, imdb_id)
                    imported += 1

        if page % 20 == 0:
            logger.info("  └─ Apbugall: обработано страниц %s, записей %s", page, imported)
        meta = data.get("meta") or {}
        if not meta.get("has_more") and not (data.get("links") or {}).get("next"):
            break
        page += 1
        await asyncio.sleep(0.2)

    logger.info("  └─ ✅ Полный каталог Apbugall: обработано записей %s", imported)
    return imported


def get_rus_countries(countries: list) -> str:
    return ", ".join(
        country.get("name")
        for country in countries
        if isinstance(country, dict) and country.get("name")
    )


def _has_cyrillic(value: Optional[str]) -> bool:
    return bool(value and re.search(r"[А-Яа-яЁё]", value))


def _russian_text(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    text = html.unescape(value).strip()
    return text if _has_cyrillic(text) else None


def _english_text(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    text = html.unescape(value).strip()
    return text if text and not _has_cyrillic(text) else None


def _pick_tmdb_russian_title(data_ru: dict, media_type: str) -> Optional[str]:
    title_key = "title" if media_type == "movie" else "name"
    direct = data_ru.get(title_key)
    if _has_cyrillic(direct):
        return direct

    alt_block = data_ru.get("alternative_titles") or {}
    alternatives = alt_block.get("titles") if media_type == "movie" else alt_block.get("results")
    if not isinstance(alternatives, list):
        return None
    for alt in alternatives:
        if not isinstance(alt, dict):
            continue
        if (alt.get("iso_3166_1") == "RU" or alt.get("iso_639_1") == "ru") and _has_cyrillic(alt.get("title")):
            return alt["title"]
    for alt in alternatives:
        if isinstance(alt, dict) and _has_cyrillic(alt.get("title")):
            return alt["title"]
    return None


def collect_tmdb_aliases(
    data_ru: dict,
    media_type: str,
    existing: tuple[Optional[str], ...] = (),
) -> list[str]:
    """Return alternative titles from a TMDB ``alternative_titles`` block.

    Search should find a title by any known localized name, not only by the
    primary TMDB title.  The block is already present in the daily payload, so
    collecting it costs no extra request.
    """
    block = data_ru.get("alternative_titles") or {}
    alternatives = block.get("titles") if media_type == "movie" else block.get("results")
    if not isinstance(alternatives, list):
        return []
    skip = {
        html.unescape(value).strip().casefold()
        for value in existing
        if isinstance(value, str) and value.strip()
    }
    aliases: list[str] = []
    seen = set(skip)
    for alt in alternatives:
        if not isinstance(alt, dict):
            continue
        value = alt.get("title")
        if not isinstance(value, str):
            continue
        value = html.unescape(value).strip()
        if not value or len(value) > 400:
            continue
        key = value.casefold()
        if key in seen:
            continue
        seen.add(key)
        aliases.append(value)
    return aliases


def _english_payload(data: Optional[dict], media_type: str) -> Optional[dict]:
    """Build the English view from translations on the single ru-RU request."""
    if not isinstance(data, dict):
        return None
    title_key = "title" if media_type == "movie" else "name"
    translation = translation_for(data, "en")
    return {
        "title": translation.get(title_key) or data.get(title_key),
        "name": translation.get(title_key) or data.get(title_key),
        "overview": translation.get("overview"),
        "tagline": translation.get("tagline"),
        "videos": data.get("videos"),
    }


def _pick_tmdb_english_title(data_ru: dict, data_en: Optional[dict], media_type: str) -> Optional[str]:
    title_key = "title" if media_type == "movie" else "name"
    original_key = "original_title" if media_type == "movie" else "original_name"
    direct = (data_en or {}).get(title_key)
    if direct and not _has_cyrillic(direct):
        return direct
    original = data_ru.get(original_key)
    if data_ru.get("original_language") == "en" or (isinstance(original, str) and original.isascii()):
        return original
    return None


def _tmdb_other_type_matches(row: dict, data: dict, media_type: str) -> bool:
    """Check that TMDB's other media type is the same title, not an id collision.

    TMDB movie and TV ids are separate namespaces: the same number can point to
    unrelated works.  A category mismatch is accepted only with a shared IMDb
    id or matching title/year.
    """
    if not row or not data:
        return False
    old_imdb = str(row.get("imdb_id") or "").strip().casefold()
    tmdb_imdb = str(
        (data.get("external_ids") or {}).get("imdb_id")
        or data.get("imdb_id")
        or ""
    ).strip().casefold()
    if old_imdb and tmdb_imdb and old_imdb == tmdb_imdb:
        return True

    title_key = "title" if media_type == "movie" else "name"
    original_key = "original_title" if media_type == "movie" else "original_name"
    date_key = "release_date" if media_type == "movie" else "first_air_date"
    old_titles = [
        row.get("title_ru"), row.get("title_en"), row.get("original_title"),
    ]
    tmdb_titles = [
        _pick_tmdb_russian_title(data, media_type),
        data.get(title_key),
        data.get(original_key),
    ]
    matched = any(
        old and new and titles_match(old, new)
        for old in old_titles if old
        for new in tmdb_titles if new
    )
    if not matched:
        return False

    old_year = row.get("year")
    tmdb_year = None
    date_value = data.get(date_key)
    if isinstance(date_value, str) and len(date_value) >= 4 and date_value[:4].isdigit():
        tmdb_year = int(date_value[:4])
    if old_year and tmdb_year and abs(int(old_year) - tmdb_year) > 1:
        return False
    return True


def _country_codes(data_ru: dict) -> List[str]:
    codes: List[str] = []
    items = data_ru.get("production_countries") or []
    if not items:
        items = [{"iso_3166_1": code} for code in (data_ru.get("origin_country") or [])]
    for item in items:
        if not isinstance(item, dict):
            continue
        code = item.get("iso_3166_1")
        if isinstance(code, str) and re.fullmatch(r"[A-Za-z]{2}", code):
            normalized = code.upper()
            if normalized not in codes:
                codes.append(normalized)
    return codes


async def fetch_tmdb_full_item_meta(
    session: aiohttp.ClientSession,
    tmdb_id: int,
    media_type: str,
    language: str,
) -> tuple[Optional[dict], Optional[int], Any]:
    append = "alternative_titles,translations,videos,credits,images,external_ids,similar,recommendations,keywords"
    if media_type == "movie":
        append += ",release_dates"
    else:
        append += ",content_ratings,aggregate_credits"
    return await fetch_json_meta(
        session,
        f"{TMDB_API_BASE}/{media_type}/{tmdb_id}",
        params={
            "api_key": TMDB_API_KEY,
            "language": language,
            "append_to_response": append,
            "include_video_language": "ru,en,null",
        },
        proxy=TMDB_PROXY,
    )


async def fetch_tmdb_full_item(
    session: aiohttp.ClientSession,
    tmdb_id: int,
    media_type: str,
    language: str,
) -> Optional[dict]:
    data, _, _ = await fetch_tmdb_full_item_meta(session, tmdb_id, media_type, language)
    return data


def tmdb_lookup_is_missing(statuses: set) -> bool:
    """Only an explicit 404 from every request means the title is absent.

    A timeout, 429 or 5xx also yields no payload; treating it as 404 would
    hide a valid row forever, so those stay pending and are retried.
    """
    return set(statuses) == {404}


def normalize_tmdb_imdb_id(value: Any) -> Optional[str]:
    """TMDB occasionally returns an empty or malformed imdb_id.

    Writing it through would violate chk_imdb_id_format and roll back the
    whole enrichment transaction, so only a canonical tt id is accepted.
    """
    if not value:
        return None
    text = str(value).strip()
    return text if re.fullmatch(r"tt\d{5,12}", text) else None


CAST_UPSERT_SQL = """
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

MOVIE_CAST_UPSERT_SQL = """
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


async def upsert_tmdb_people(conn, tmdb_id: int, media_type: str, people: list) -> None:
    if people:
        await conn.executemany(
            CAST_UPSERT_SQL,
            [
                (person["id"], person["name_en"], person["name_ru"], person["profile_path"])
                # titles are written in parallel and share people: rows locked in one order (by id), or deadlock
                for person in sorted(people, key=lambda p: p["id"])
            ],
        )
        await conn.executemany(
            MOVIE_CAST_UPSERT_SQL,
            [
                (
                    tmdb_id,
                    media_type,
                    person["id"],
                    person["profession"],
                    person["character_ru"],
                    person["character_en"],
                    person["order_index"],
                )
                for person in people
            ],
        )
    if TMDB_CAST_LIMIT > 0:
        await conn.execute(
            TRIM_MOVIE_CAST_SQL,
            tmdb_id,
            media_type,
            TMDB_CAST_LIMIT,
        )


async def update_tmdb_release_dates(conn, tmdb_id: int, media_type: str, payload: dict) -> None:
    if media_type != "movie":
        return
    summary = tmdb_premieres(payload)
    if not summary:
        return
    await conn.execute(
        """
        UPDATE titles
        SET tmdb_release_dates = COALESCE(tmdb_release_dates, '{}'::jsonb) || $3::jsonb,
            tmdb_release_dates_at = NOW()
        WHERE id = $1 AND media_type = $2
        """,
        tmdb_id,
        media_type,
        json.dumps(summary, ensure_ascii=False),
    )


async def update_tmdb_extras(conn, tmdb_id: int, media_type: str, payload: dict) -> None:
    extras = tmdb_extras_from_payload(payload, media_type)
    if not extras:
        return
    assignments: List[str] = []
    values: List[Any] = []
    index = 1
    for column, value in extras.items():
        if column == "original_language":
            assignments.append(f"{column} = ${index}")
            values.append(value)
        else:
            assignments.append(f"{column} = ${index}::jsonb")
            values.append(json.dumps(value, ensure_ascii=False))
        index += 1
    values.extend([tmdb_id, media_type])
    await conn.execute(
        f"UPDATE titles SET {', '.join(assignments)}, updated_at = NOW() "
        f"WHERE id = ${index} AND media_type = ${index + 1}",
        *values,
    )


async def update_tmdb_links(conn, tmdb_id: int, media_type: str, payload: dict) -> None:
    if "similar" not in payload and "recommendations" not in payload:
        return
    await conn.execute(
        """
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
        """,
        tmdb_id,
        media_type,
        tmdb_link_ids(payload, "similar"),
        tmdb_link_ids(payload, "recommendations"),
    )
    await invalidate_title_caches(
        conn,
        media_type,
        tmdb_id,
        credits=True,
        tv=media_type == "tv",
    )


async def enrich_tmdb_item_added_by_apbugall(
    pool: asyncpg.Pool,
    session: aiohttp.ClientSession,
    tmdb_id: int,
    media_type: str,
) -> bool:
    data_ru, status_ru, _ = await fetch_tmdb_full_item_meta(session, tmdb_id, media_type, "ru-RU")
    data_en = _english_payload(data_ru, media_type)
    if not data_ru:
        # The Alloha category may be wrong.  Before keeping a row that TMDB
        # does not know in this namespace, try the other media type.
        other_type = "tv" if media_type == "movie" else "movie"
        other_ru, other_status_ru, _ = await fetch_tmdb_full_item_meta(
            session, tmdb_id, other_type, "ru-RU"
        )
        other_en = _english_payload(other_ru, other_type)
        if other_ru:
            old_row = await pool.fetchrow(
                """
                SELECT title_ru, title_en, original_title, year, imdb_id, kp_id
                FROM titles WHERE id=$1 AND media_type=$2
                """,
                tmdb_id, media_type,
            )
            if not _tmdb_other_type_matches(dict(old_row) if old_row else {}, other_ru, other_type):
                logger.warning(
                    "⚠️ TMDB id namespace conflict for %s/%s: other type %s is a different title; keeping row hidden",
                    media_type, tmdb_id, other_type,
                )
                async with pool.acquire() as conn:
                    await conn.execute(
                        """
                        UPDATE titles SET
                            tmdb_status='failed',
                            apbugall_status='conflict',
                            mapping_status='conflict',
                            mapping_conflict='tmdb_id_namespace_conflict',
                            mapping_checked_at=NOW(),
                            is_fully_scanned=FALSE
                        WHERE id=$1 AND media_type=$2
                        """,
                        tmdb_id, media_type,
                    )
                return False
            logger.warning(
                "⚠️ Apbugall category mismatch for %s/%s: TMDB knows it as %s; checking move",
                media_type, tmdb_id, other_type,
            )
            async with pool.acquire() as conn:
                async with conn.transaction():
                    target_exists = await conn.fetchval(
                        "SELECT 1 FROM titles WHERE id=$1 AND media_type=$2",
                        tmdb_id, other_type,
                    )
                    if target_exists:
                        # Never delete a row because TMDB reused the numeric id
                        # for another media type.  Keep every conflict hidden and
                        # recoverable; unique ids and children can appear later.
                        await conn.execute(
                            """
                            UPDATE titles SET
                                tmdb_status='failed',
                                apbugall_status='conflict',
                                mapping_status='conflict',
                                mapping_conflict=$3,
                                mapping_checked_at=NOW(),
                                is_fully_scanned=FALSE
                            WHERE id=$1 AND media_type=$2
                            """,
                            tmdb_id, media_type,
                            f"type_conflict_with:{other_type}",
                        )
                        logger.warning(
                            "⚠️ Keeping old %s/%s hidden: TMDB knows this id as %s",
                            media_type, tmdb_id, other_type,
                        )
                        return False
                    else:
                        has_children = await conn.fetchval(
                            """
                            SELECT EXISTS (SELECT 1 FROM movie_cast WHERE movie_id=$1 AND media_type=$2)
                                OR EXISTS (SELECT 1 FROM seasons WHERE tmdb_id=$1 AND media_type=$2)
                                OR EXISTS (SELECT 1 FROM skip_timestamps WHERE tmdb_id=$1 AND media_type=$2)
                                OR EXISTS (SELECT 1 FROM skip_timestamp_providers WHERE tmdb_id=$1 AND media_type=$2)
                                OR EXISTS (SELECT 1 FROM skip_timestamp_cuts WHERE tmdb_id=$1 AND media_type=$2)
                                OR EXISTS (SELECT 1 FROM item_title_aliases WHERE tmdb_id=$1 AND media_type=$2)
                                OR EXISTS (SELECT 1 FROM anime_mappings WHERE tmdb_id=$1 AND media_type=$2)
                            """,
                            tmdb_id, media_type,
                        )
                        if has_children:
                            # Keep kp_id: it is external evidence about this row
                            # and must survive even when the row is hidden.
                            await conn.execute(
                                """
                                UPDATE titles SET
                                    tmdb_status='failed',
                                    apbugall_status='conflict',
                                    mapping_status='conflict',
                                    mapping_conflict='move_blocked_by_children',
                                    mapping_checked_at=NOW(),
                                    is_fully_scanned=FALSE
                                WHERE id=$1 AND media_type=$2
                                """,
                                tmdb_id, media_type,
                            )
                            logger.warning(
                                "⚠️ Keeping old %s/%s hidden: it has child rows",
                                media_type, tmdb_id,
                            )
                            return False
                        await conn.execute(
                            "UPDATE titles SET media_type=$3 WHERE id=$1 AND media_type=$2",
                            tmdb_id, media_type, other_type,
                        )
                        logger.info(
                            "↔️ Moved %s/%s to %s", media_type, tmdb_id, other_type
                        )
            media_type = other_type
            data_ru, data_en = other_ru, other_en
        else:
            statuses = {status_ru, other_status_ru}
            if tmdb_lookup_is_missing(statuses):
                logger.warning(
                    "TMDB не знает добавленный Apbugall тайтл %s/%s ни в одном типе (404)",
                    media_type, tmdb_id,
                )
                async with pool.acquire() as conn:
                    await conn.execute("""
                        UPDATE titles SET
                            tmdb_status='failed',
                            apbugall_status='conflict',
                            mapping_status='conflict',
                            mapping_conflict=$3,
                            mapping_checked_at=NOW()
                        WHERE id=$1 AND media_type=$2
                    """, tmdb_id, media_type, "tmdb_404_for_both_types")
            else:
                # A timeout/429/5xx must not be mistaken for a missing title:
                # keep the row pending and retry on the next daily run.
                logger.warning(
                    "TMDB lookup failed for %s/%s with statuses=%s; keeping row pending",
                    media_type, tmdb_id, sorted(str(s) for s in statuses),
                )
            return False

    original_key = "original_title" if media_type == "movie" else "original_name"
    release_key = "release_date" if media_type == "movie" else "first_air_date"
    title_ru = _pick_tmdb_russian_title(data_ru, media_type)
    title_en = _pick_tmdb_english_title(data_ru, data_en, media_type)
    original_title = data_ru.get(original_key) or title_en
    overview_ru = _russian_text(data_ru.get("overview"))
    overview_en = _english_text((data_en or {}).get("overview"))
    rel_date = data_ru.get(release_key) or ""
    year = int(rel_date[:4]) if len(rel_date) >= 4 and rel_date[:4].isdigit() else None

    runtime = data_ru.get("runtime") or 0
    if media_type == "tv" and data_ru.get("episode_run_time"):
        runtime = sum(data_ru["episode_run_time"]) // len(data_ru["episode_run_time"])
    genres = ", ".join(g.get("name") for g in data_ru.get("genres", []) if g.get("name"))
    countries = get_rus_countries(data_ru.get("production_countries", []))
    country_codes = _country_codes(data_ru)
    poster = tmdb_image_url(data_ru.get("poster_path"))
    backdrop = tmdb_image_url(data_ru.get("backdrop_path"))
    images = data_ru.get("images") or {}
    posters = [url for p in images.get("posters", []) if (url := tmdb_image_url(p.get("file_path")))][:5]
    backdrops = [url for b in images.get("backdrops", []) if (url := tmdb_image_url(b.get("file_path")))][:5]

    age_rating = None
    if media_type == "movie":
        for group in (data_ru.get("release_dates") or {}).get("results", []):
            if group.get("iso_3166_1") in ("RU", "US"):
                age_rating = next(
                    (x.get("certification") for x in group.get("release_dates", []) if x.get("certification")),
                    None,
                )
                if age_rating:
                    break
    else:
        age_rating = next(
            (x.get("rating") for x in (data_ru.get("content_ratings") or {}).get("results", [])
             if x.get("iso_3166_1") in ("RU", "US") and x.get("rating")),
            None,
        )

    trailers = {"ru": None, "en": None}
    for video in (data_ru.get("videos") or {}).get("results", []):
        if video.get("site") == "YouTube" and video.get("type") == "Trailer":
            if video.get("iso_639_1") == "ru":
                trailers["ru"] = video.get("key")
            elif video.get("iso_639_1") == "en":
                trailers["en"] = video.get("key")

    year_is_future = year is not None and year > datetime.now().year + 1
    status = "ignored" if year_is_future else "done"
    has_animation = any(g.get("id") == 16 for g in data_ru.get("genres", []))
    has_japan = (
        "JP" in (data_ru.get("origin_country") or [])
        or any(c.get("iso_3166_1") == "JP" for c in data_ru.get("production_countries", []))
    )
    is_anime = has_animation and (has_japan or data_ru.get("original_language") == "ja")
    shiki_status = "pending" if is_anime and not year_is_future else "ignored"
    mal_status = "pending" if is_anime and not year_is_future else "ignored"
    raw_imdb_id = data_ru.get("imdb_id") or (data_ru.get("external_ids") or {}).get("imdb_id")
    imdb_id = normalize_tmdb_imdb_id(raw_imdb_id)
    if raw_imdb_id and not imdb_id:
        logger.warning(
            "TMDB returned invalid IMDb id %r for %s/%s; ignoring it",
            raw_imdb_id, media_type, tmdb_id,
        )

    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("""
                UPDATE titles SET
                    title_ru=CASE WHEN NULLIF($1::text, '') IS NULL THEN title_ru ELSE $1::text END,
                    title_en=COALESCE($2::text, title_en),
                    original_title=COALESCE($3::text, original_title),
                    overview_ru=CASE WHEN NULLIF($4::text, '') IS NULL THEN overview_ru ELSE $4::text END,
                    overview_en=COALESCE($5::text, overview_en),
                    year=COALESCE(NULLIF($6::int, 0), year),
                    release_date=COALESCE(NULLIF($7::text, ''), release_date),
                    runtime=CASE WHEN $8::int > 0 THEN $8::int ELSE runtime END,
                    genres_ru=COALESCE(NULLIF($9::text, ''), genres_ru),
                    countries_ru=COALESCE(NULLIF($10::text, ''), countries_ru),
                    country_codes=COALESCE(NULLIF($30::text[], '{}'::text[]), country_codes),
                    age_rating=COALESCE($11::text, age_rating),
                    rating_tmdb=CASE WHEN $12::real > 0 THEN $12::real ELSE rating_tmdb END,
                    votes_tmdb=CASE WHEN $13::int > 0 THEN $13::int ELSE votes_tmdb END,
                    tmdb_poster_path=CASE WHEN $14::text IS NOT NULL THEN $14::text ELSE tmdb_poster_path END,
                    tmdb_backdrop_path=CASE WHEN $15::text IS NOT NULL THEN $15::text ELSE tmdb_backdrop_path END,
                    tmdb_posters=CASE WHEN $16::jsonb <> '[]'::jsonb THEN $16::jsonb ELSE tmdb_posters END,
                    tmdb_backdrops=CASE WHEN $17::jsonb <> '[]'::jsonb THEN $17::jsonb ELSE tmdb_backdrops END,
                    trailer_key_ru=COALESCE($18::text, trailer_key_ru),
                    trailer_key_en=COALESCE($19::text, trailer_key_en),
                    status=COALESCE($20::text, status),
                    budget=CASE WHEN $21::bigint > 0 THEN $21::bigint ELSE budget END,
                    revenue=CASE WHEN $22::bigint > 0 THEN $22::bigint ELSE revenue END,
                    popularity=CASE WHEN $23::real > 0 THEN $23::real ELSE popularity END,
                    tmdb_status=$24::varchar(20),
                    shikimori_status=CASE WHEN $24::varchar(20)='ignored' THEN 'ignored' ELSE $25 END,
                    myanimelist_status=CASE WHEN $24::varchar(20)='ignored' THEN 'ignored' ELSE $26 END,
                    imdb_id=COALESCE($27, imdb_id),
                    updated_at=NOW()
                WHERE id=$28 AND media_type=$29
            """, title_ru, title_en, original_title, overview_ru, overview_en, year, rel_date, runtime,
                 genres, countries, age_rating, data_ru.get("vote_average"), data_ru.get("vote_count"),
                 poster, backdrop, json.dumps(posters), json.dumps(backdrops), trailers["ru"], trailers["en"],
                 data_ru.get("status"), data_ru.get("budget") or 0, data_ru.get("revenue") or 0,
                 data_ru.get("popularity") or 0.0, status, shiki_status, mal_status, imdb_id, tmdb_id, media_type,
                 country_codes)

            aliases = collect_tmdb_aliases(
                data_ru, media_type, (title_ru, title_en, original_title),
            )
            if aliases:
                await conn.executemany(
                    """
                    INSERT INTO item_title_aliases (tmdb_id, media_type, alias, source)
                    VALUES ($1, $2, $3, 'tmdb')
                    ON CONFLICT DO NOTHING
                    """,
                    [(tmdb_id, media_type, alias) for alias in aliases],
                )

            people = people_from_payload(data_ru, media_type, cast_limit=TMDB_CAST_LIMIT)
            await upsert_tmdb_people(conn, tmdb_id, media_type, people)
            await update_tmdb_release_dates(conn, tmdb_id, media_type, data_ru)
            await update_tmdb_extras(conn, tmdb_id, media_type, data_ru)
            await update_tmdb_links(conn, tmdb_id, media_type, data_ru)
    return True


async def enrich_tmdb_items_added_by_apbugall(pool: asyncpg.Pool, session: aiohttp.ClientSession, items: list) -> int:
    logger.info("🧩 [3/7] TMDB-обогащение %s новых карточек Apbugall (актеры, описания, изображения)...", len(items))
    semaphore = asyncio.Semaphore(5)

    async def enrich_one(tmdb_id: int, media_type: str):
        async with semaphore:
            return await enrich_tmdb_item_added_by_apbugall(pool, session, tmdb_id, media_type)

    results = await asyncio.gather(
        *(enrich_one(tmdb_id, media_type) for tmdb_id, media_type in items),
        return_exceptions=True,
    )
    failures = [result for result in results if isinstance(result, Exception)]
    if failures:
        logger.warning(
            "  └─ ⚠️ TMDB-обогащение: %s ошибок; первая: %r",
            len(failures), failures[0],
        )
    success = sum(result is True for result in results)
    logger.info("  └─ ✅ TMDB-детали сохранены для %s из %s карточек Apbugall.", success, len(items))
    return success


def apbugall_category_matches(media_type: str, category_slug: str) -> bool:
    if not category_slug:
        return True
    if media_type == "tv":
        return category_slug in ("serial", "anime-serial", "tv-show")
    return category_slug in ("movie", "anime")


def apbugall_target_category(media_type: str, is_anime: bool) -> str:
    if media_type == "tv":
        return "anime-serial" if is_anime else "serial"
    return "anime" if is_anime else "movie"


def select_apbugall_root(data: dict, media_type: str, is_anime: bool) -> Optional[dict]:
    payload = data.get("data") if isinstance(data, dict) else None
    candidates = payload if isinstance(payload, list) else [payload]
    matching = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        category = candidate.get("category") or {}
        category_slug = category.get("slug", "") if isinstance(category, dict) else ""
        if apbugall_category_matches(media_type, category_slug):
            matching.append((candidate, category_slug))

    if not matching:
        return None

    target_category = apbugall_target_category(media_type, is_anime)
    for candidate, category_slug in matching:
        if category_slug == target_category:
            return candidate
    return matching[0][0]


async def fetch_apbugall_by_tmdb(
    session: aiohttp.ClientSession,
    tmdb_id: int,
    media_type: str,
    is_anime: bool,
    imdb_id: Optional[str],
) -> Optional[dict]:
    headers = {"Authorization": f"Bearer {APBUGALL_TOKEN}", "Accept": "application/json"}
    tmdb_url = f"{APBUGALL_DETAILS_URL}/{tmdb_id}"

    try:
        async with session.get(tmdb_url, headers=headers, timeout=15) as response:
            if response.status == 200:
                data = await response.json()
                root = select_apbugall_root(data, media_type, is_anime)
                if root:
                    return {"data": root}

                # У фильма и сериала TMDB ID могут совпадать. В таком случае уточняем категорию.
                target_category = apbugall_target_category(media_type, is_anime)
                await asyncio.sleep(0.5)
                async with session.get(
                    tmdb_url,
                    params={"category": target_category},
                    headers=headers,
                    timeout=15,
                ) as targeted_response:
                    if targeted_response.status == 200:
                        targeted_data = await targeted_response.json()
                        targeted_root = select_apbugall_root(targeted_data, media_type, is_anime)
                        if targeted_root:
                            return {"data": targeted_root}
                    if targeted_response.status in (403, 429):
                        return {"_failed": True}
                return None

            if response.status in (403, 429):
                return {"_failed": True}
    except Exception as error:
        logger.warning("Ошибка запроса Apbugall по TMDB ID %s: %s", tmdb_id, error)
        return {"_failed": True}

    # Сохраняем fallback crawler'а: если TMDB-поиск пуст, пробуем уже известный IMDb ID.
    if imdb_id:
        try:
            await asyncio.sleep(0.5)
            async with session.get(
                f"{APBUGALL_BASE}/imdb/{imdb_id}",
                headers=headers,
                timeout=15,
            ) as response:
                if response.status == 200:
                    data = await response.json()
                    root = select_apbugall_root(data, media_type, is_anime)
                    return {"data": root} if root else None
                if response.status in (403, 429):
                    return {"_failed": True}
        except Exception as error:
            logger.warning("Ошибка fallback-запроса Apbugall по IMDb ID %s: %s", imdb_id, error)
            return {"_failed": True}

    return None


async def refresh_single_apbugall_id(pool: asyncpg.Pool, session: aiohttp.ClientSession, item) -> bool:
    result = await fetch_apbugall_by_tmdb(
        session,
        item["id"],
        item["media_type"],
        item["shikimori_status"] != "ignored",
        item["imdb_id"],
    )
    expired = item["apbugall_lookup_expires_at"] <= datetime.now(timezone.utc)

    if result and result.get("_failed"):
        async with pool.acquire() as conn:
            await conn.execute("""
                UPDATE titles SET
                    apbugall_lookup_next_at=CASE WHEN $1 THEN NULL ELSE NOW() + INTERVAL '1 day' END,
                    apbugall_status=CASE
                        WHEN $1 AND apbugall_status <> 'done' THEN 'failed'
                        ELSE apbugall_status
                    END,
                    is_fully_scanned=CASE WHEN $1 THEN (
                        tmdb_status IN ('done', 'ignored', 'failed')
                        AND kp_status IN ('done', 'not_found', 'ignored', 'failed')
                        AND introdb_status IN ('done', 'not_found', 'ignored', 'failed')
                        AND shikimori_status IN ('done', 'ignored', 'failed')
                        AND myanimelist_status IN ('done', 'ignored', 'failed')
                    ) ELSE FALSE END
                WHERE id=$2 AND media_type=$3
            """, expired, item["id"], item["media_type"])
        return False

    if not result:
        async with pool.acquire() as conn:
            await conn.execute("""
                UPDATE titles SET
                    apbugall_status=CASE
                        WHEN apbugall_status='done' THEN 'done'
                        ELSE 'not_found'
                    END,
                    apbugall_lookup_next_at=CASE WHEN $1 THEN NULL ELSE NOW() + INTERVAL '1 day' END,
                    is_fully_scanned=CASE WHEN $1 THEN (
                        tmdb_status IN ('done', 'ignored', 'failed')
                        AND kp_status IN ('done', 'not_found', 'ignored', 'failed')
                        AND introdb_status IN ('done', 'not_found', 'ignored', 'failed')
                        AND shikimori_status IN ('done', 'ignored', 'failed')
                        AND myanimelist_status IN ('done', 'ignored', 'failed')
                    ) ELSE FALSE END
                WHERE id=$2 AND media_type=$3
            """, expired, item["id"], item["media_type"])
        return False

    root = result.get("data") or {}
    ids = root.get("ids") or {}
    new_imdb_id = str(ids.get("imdb")) if ids.get("imdb") else None
    try:
        new_kp_id = int(ids.get("kp")) if ids.get("kp") else None
    except (TypeError, ValueError):
        new_kp_id = None
    try:
        card_tmdb_id = int(ids.get("tmdb")) if ids.get("tmdb") else None
    except (TypeError, ValueError):
        card_tmdb_id = None

    conflict_reason = None
    if card_tmdb_id is not None and card_tmdb_id != item["id"]:
        conflict_reason = f"alloha_tmdb_mismatch:{card_tmdb_id}!={item['id']}"
    elif item["imdb_id"] and new_imdb_id and item["imdb_id"].casefold() != new_imdb_id.casefold():
        conflict_reason = f"alloha_imdb_mismatch:{item['imdb_id']}!={new_imdb_id}"
    if conflict_reason:
        logger.warning(
            "⚠️ Apbugall refresh: %s/%s — кандидат отклонён (%s)",
            item["media_type"], item["id"], conflict_reason,
        )
        async with pool.acquire() as conn:
            await conn.execute("""
                UPDATE titles SET
                    apbugall_status='conflict',
                    mapping_status=CASE WHEN kp_id IS NULL THEN 'conflict' ELSE mapping_status END,
                    mapping_conflict=CASE WHEN kp_id IS NULL THEN $3 ELSE mapping_conflict END,
                    mapping_checked_at=CASE WHEN kp_id IS NULL THEN NOW() ELSE mapping_checked_at END
                WHERE id=$1 AND media_type=$2
            """, item["id"], item["media_type"], conflict_reason[:500])
        return False

    if item["kp_id"] is not None and new_kp_id is not None and new_kp_id != item["kp_id"]:
        logger.warning(
            "⚠️ Apbugall refresh: %s/%s уже имеет KP %s, провайдер предложил %s — оставляем существующий",
            item["media_type"], item["id"], item["kp_id"], new_kp_id,
        )
        new_kp_id = None

    try:
        kp_rating = float((root.get("rating") or {}).get("kp")) if (root.get("rating") or {}).get("kp") else None
    except (TypeError, ValueError):
        kp_rating = None
    try:
        imdb_rating = float((root.get("rating") or {}).get("imdb")) if (root.get("rating") or {}).get("imdb") else None
    except (TypeError, ValueError):
        imdb_rating = None
    apb_poster = valid_image_url(root.get("poster"))

    translations = root.get("translations") or []
    voiceovers = [
        translation.get("name")
        for translation in translations
        if isinstance(translation, dict) and translation.get("name")
    ]
    final_kp_id = item["kp_id"] or new_kp_id
    ids_complete = bool(item["imdb_id"] and final_kp_id)
    kp_changed = bool(new_kp_id and item["kp_id"] is None)

    async with pool.acquire() as conn:
        await conn.execute("""
            UPDATE titles SET
                kp_id=COALESCE(kp_id, $1),
                imdb_id=COALESCE(imdb_id, $2),
                rating_kp=COALESCE(rating_kp, $3),
                rating_imdb=COALESCE(rating_imdb, $4),
                apbugall_poster_path=CASE WHEN $5::text IS NOT NULL THEN $5::text ELSE apbugall_poster_path END,
                voiceovers=$6::jsonb,
                alloha_voiceovers_checked_at=NOW(),
                apbugall_status='done',
                kp_status=CASE WHEN $7 THEN 'pending' ELSE kp_status END,
                mapping_status=CASE WHEN $7 THEN 'unverified' ELSE mapping_status END,
                mapping_conflict=CASE WHEN $7 THEN NULL ELSE mapping_conflict END,
                mapping_checked_at=CASE WHEN $7 THEN NULL ELSE mapping_checked_at END,
                introdb_status=CASE WHEN $7 THEN 'pending' ELSE introdb_status END,
                introdb_updated_at=CASE WHEN $7 THEN NOW() ELSE introdb_updated_at END,
                apbugall_lookup_next_at=CASE WHEN $8 OR $9 THEN NULL ELSE NOW() + INTERVAL '1 day' END,
                is_fully_scanned=CASE WHEN $7 OR (NOT $8 AND NOT $9) THEN FALSE ELSE (
                    tmdb_status IN ('done', 'ignored', 'failed')
                    AND kp_status IN ('done', 'not_found', 'ignored', 'failed')
                    AND introdb_status IN ('done', 'not_found', 'ignored', 'failed')
                    AND shikimori_status IN ('done', 'ignored', 'failed')
                    AND myanimelist_status IN ('done', 'ignored', 'failed')
                ) END,
                updated_at=NOW()
            WHERE id=$10 AND media_type=$11
        """, new_kp_id, new_imdb_id, kp_rating, imdb_rating, apb_poster,
             json.dumps(voiceovers), kp_changed, ids_complete, expired,
             item["id"], item["media_type"])

    return bool(kp_changed)


async def refresh_missing_apbugall_ids(pool: asyncpg.Pool, session: aiohttp.ClientSession) -> int:
    logger.info("🆔 [4/7] Повторный поиск отсутствующих IMDb/KP ID последних добавлений Apbugall...")
    async with pool.acquire() as conn:
        items = await conn.fetch("""
            SELECT id, media_type, imdb_id, kp_id, shikimori_status,
                   apbugall_lookup_expires_at
            FROM titles
            WHERE tmdb_status='done'
              AND apbugall_catalog_seen_at IS NOT NULL
              AND apbugall_lookup_started_at IS NOT NULL
              AND apbugall_lookup_expires_at IS NOT NULL
              AND apbugall_lookup_next_at <= NOW()
              AND (imdb_id IS NULL OR kp_id IS NULL)
            ORDER BY apbugall_lookup_next_at, id
            LIMIT $1
        """, APBUGALL_LOOKUP_BATCH_SIZE)

    found = 0
    for index, item in enumerate(items, 1):
        try:
            found += int(await refresh_single_apbugall_id(pool, session, item))
        except Exception:
            logger.exception(
                "Ошибка поиска ID в Apbugall для TMDB %s/%s",
                item["media_type"],
                item["id"],
            )
        if index < len(items):
            await asyncio.sleep(0.5)

    logger.info("  └─ ✅ Проверено: %s; получен хотя бы один новый ID: %s.", len(items), found)
    if found:
        await enrich_all_pending_kp_items(pool, session)
    return found


async def process_single_ongoing_tv(pool: asyncpg.Pool, session: aiohttp.ClientSession, sem: asyncio.Semaphore, show_info: dict, idx: int, total: int) -> int:
    async with sem:
        tmdb_id = show_info["id"]
        title = show_info["title_ru"] or show_info["original_title"] or f"ID {tmdb_id}"
        
        try:
            url = f"{TMDB_API_BASE}/tv/{tmdb_id}"
            data_ru = await fetch_json(session, url, params={"api_key": TMDB_API_KEY, "language": "ru-RU"}, proxy=TMDB_PROXY)

            if not data_ru:
                return 0

            status = data_ru.get("status")
            seasons = data_ru.get("seasons") or []

            async with pool.acquire() as conn:
                await conn.execute("""
                    UPDATE titles SET 
                        status = $1,
                        rating_tmdb = COALESCE($2, rating_tmdb),
                        votes_tmdb = COALESCE($3, votes_tmdb),
                        updated_at = NOW()
                    WHERE id = $4 AND media_type = 'tv';
                """, status, data_ru.get("vote_average"), data_ru.get("vote_count"), tmdb_id)

                db_seasons = await conn.fetch("""
                    SELECT s.season_number, s.episode_count,
                           count(e.id) FILTER (
                             WHERE e.overview_ru IS NULL OR btrim(e.overview_ru) = ''
                           ) AS no_ru
                    FROM seasons s LEFT JOIN episodes e ON e.season_id = s.id
                    WHERE s.tmdb_id = $1 AND s.media_type = 'tv'
                    GROUP BY s.season_number, s.episode_count
                """, tmdb_id)
            db_season_map = {r["season_number"]: (r["episode_count"] or 0) for r in db_seasons}
            # Seasons whose episodes still miss a Russian overview: TMDB often
            # gets the translation after the episodes, so ask them again.
            db_season_no_ru = {r["season_number"] for r in db_seasons if r["no_ru"]}

            added = 0
            seasons_to_check = [s for s in seasons if s.get("season_number") and s.get("season_number") > 0][-2:]
            for s in seasons_to_check:
                s_num = s.get("season_number")
                if s_num is None or not isinstance(s_num, int) or s_num < 0 or s_num > 2_147_483_647:
                    continue
                tmdb_ep_count = s.get("episode_count") or 0
                
                # Skip fetching season if DB already has this season with the same (or greater) episode count
                if (
                    s_num in db_season_map
                    and db_season_map[s_num] >= tmdb_ep_count
                    and tmdb_ep_count > 0
                    and s_num not in db_season_no_ru
                ):
                    continue

                s_url = f"{TMDB_API_BASE}/tv/{tmdb_id}/season/{s_num}"
                s_data_ru = await fetch_json(session, s_url, params={"api_key": TMDB_API_KEY, "language": "ru-RU"}, proxy=TMDB_PROXY)
                if not s_data_ru:
                    continue
                s_data_en = await fetch_json(session, s_url, params={"api_key": TMDB_API_KEY, "language": "en-US"}, proxy=TMDB_PROXY)

                s_name_ru = s_data_ru.get("name")
                s_overview_ru = s_data_ru.get("overview")
                s_name_en = s_data_en.get("name") if s_data_en else s_name_ru
                s_overview_en = s_data_en.get("overview") if s_data_en else ""
                s_poster = f"{TMDB_IMAGE_BASE}{s_data_ru['poster_path']}" if s_data_ru.get("poster_path") else None

                async with pool.acquire() as conn:
                    season_db_id = await conn.fetchval("""
                        INSERT INTO seasons (tmdb_id, media_type, season_number, name_ru, name_en, overview_ru, overview_en, episode_count, air_date, poster_path)
                        VALUES ($1, 'tv', $2, $3, $4, $5, $6, $7, $8, $9)
                        ON CONFLICT (tmdb_id, season_number) DO UPDATE SET
                            name_ru=EXCLUDED.name_ru, name_en=EXCLUDED.name_en, overview_ru=EXCLUDED.overview_ru,
                            overview_en=EXCLUDED.overview_en, episode_count=EXCLUDED.episode_count,
                            air_date=EXCLUDED.air_date, poster_path=EXCLUDED.poster_path
                        RETURNING id
                    """, tmdb_id, s_num, s_name_ru, s_name_en, s_overview_ru, s_overview_en,
                         len(s_data_ru.get("episodes", [])), s_data_ru.get("air_date"), s_poster)

                    episodes_en_map = {e["episode_number"]: e for e in s_data_en.get("episodes", [])} if s_data_en else {}
                    for ep_ru in s_data_ru.get("episodes", []):
                        ep_num = ep_ru.get("episode_number")
                        if ep_num is None or not isinstance(ep_num, int) or ep_num < 0 or ep_num > 2_147_483_647:
                            continue
                        ep_en = episodes_en_map.get(ep_num)
                        ep_name_ru = ep_ru.get("name")
                        ep_overview_ru = ep_ru.get("overview")
                        ep_name_en = ep_en.get("name") if ep_en else ep_name_ru
                        ep_overview_en = ep_en.get("overview") if ep_en else ""
                        ep_still = f"{TMDB_IMAGE_BASE}{ep_ru['still_path']}" if ep_ru.get("still_path") else None
                        ep_runtime = ep_ru.get("runtime")
                        if ep_runtime is not None and (not isinstance(ep_runtime, int) or ep_runtime < 0 or ep_runtime > 2_147_483_647):
                            ep_runtime = None

                        was_inserted = await conn.fetchval("""
                            INSERT INTO episodes (season_id, episode_number, name_ru, name_en, overview_ru, overview_en, air_date, rating_tmdb, runtime, still_path)
                            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                            ON CONFLICT (season_id, episode_number) DO UPDATE SET
                                name_ru=EXCLUDED.name_ru, name_en=EXCLUDED.name_en, overview_ru=EXCLUDED.overview_ru,
                                overview_en=EXCLUDED.overview_en, air_date=EXCLUDED.air_date, rating_tmdb=EXCLUDED.rating_tmdb,
                                runtime=EXCLUDED.runtime, still_path=COALESCE(EXCLUDED.still_path, episodes.still_path)
                            WHERE (episodes.name_ru, episodes.name_en, episodes.overview_ru, episodes.overview_en,
                                   episodes.air_date, episodes.rating_tmdb, episodes.runtime)
                                  IS DISTINCT FROM
                                  (EXCLUDED.name_ru, EXCLUDED.name_en, EXCLUDED.overview_ru, EXCLUDED.overview_en,
                                   EXCLUDED.air_date, EXCLUDED.rating_tmdb, EXCLUDED.runtime)
                               OR episodes.still_path IS DISTINCT FROM COALESCE(EXCLUDED.still_path, episodes.still_path)
                            RETURNING (xmax = 0)
                        """, season_db_id, ep_num, ep_name_ru, ep_name_en, ep_overview_ru, ep_overview_en,
                             ep_ru.get("air_date"), ep_ru.get("vote_average"), ep_runtime, ep_still)

                        if was_inserted:
                            added += 1

                        # Сохранение приглашенных актеров (guest_stars) серии
                        for guest in ep_ru.get("guest_stars", []):
                            g_id = guest.get("id")
                            if not g_id or not isinstance(g_id, int) or g_id < 0 or g_id > 2_147_483_647:
                                continue
                            g_name = guest.get("name")
                            g_orig = guest.get("original_name") or g_name
                            g_pic = f"{TMDB_IMAGE_BASE}{guest['profile_path']}" if guest.get("profile_path") else None

                            if is_cyrillic(g_name):
                                g_ru = g_name
                                g_en = g_orig if not is_cyrillic(g_orig) else None
                            else:
                                g_ru = None
                                g_en = g_name

                            await conn.execute("""
                                INSERT INTO cast_crew (id, name_en, name_ru, profile_path)
                                VALUES ($1, $2, $3, $4)
                                ON CONFLICT (id) DO UPDATE SET 
                                    name_en=COALESCE(EXCLUDED.name_en, cast_crew.name_en), 
                                    name_ru=COALESCE(cast_crew.name_ru, EXCLUDED.name_ru),
                                    profile_path=COALESCE(EXCLUDED.profile_path, cast_crew.profile_path)
                                WHERE cast_crew.name_en IS DISTINCT FROM COALESCE(EXCLUDED.name_en, cast_crew.name_en)
                                   OR cast_crew.name_ru IS DISTINCT FROM COALESCE(cast_crew.name_ru, EXCLUDED.name_ru)
                                   OR cast_crew.profile_path IS DISTINCT FROM COALESCE(EXCLUDED.profile_path, cast_crew.profile_path)
                            """, g_id, g_en, g_ru, g_pic)

            if idx % 10 == 0 or added > 0:
                logger.info(f"    [{idx}/{total}] Сериал '{title}': новых серий +{added}")
            return added
        except Exception as err:
            logger.warning(f"Ошибка при обработке сериала {tmdb_id} ('{title}'): {err}")
            return 0


async def fetch_recent_tmdb_tv_changes(
    session: aiohttp.ClientSession,
    lookback_days: int = 2,
) -> set[int]:
    """Return every TV ID changed in TMDB during the safety window."""
    today = datetime.now(timezone.utc).date()
    params = {
        "api_key": TMDB_API_KEY,
        "start_date": str(today - timedelta(days=lookback_days)),
        "end_date": str(today),
        "page": 1,
    }
    url = f"{TMDB_API_BASE}/tv/changes"
    first_page = await fetch_json(session, url, params=params, proxy=TMDB_PROXY)
    if not first_page:
        logger.warning(
            "  └─ TMDB /tv/changes недоступен; продолжаем страховочную ротацию."
        )
        return set()

    changed_ids = {
        int(item["id"])
        for item in first_page.get("results", [])
        if item.get("id") is not None
    }
    total_pages = min(max(int(first_page.get("total_pages") or 1), 1), 1000)

    sem = asyncio.Semaphore(8)

    async def fetch_page(page: int) -> list:
        async with sem:
            page_data = await fetch_json(
                session,
                url,
                params={**params, "page": page},
                proxy=TMDB_PROXY,
            )
            return (page_data or {}).get("results", [])

    if total_pages > 1:
        page_results = await asyncio.gather(
            *(fetch_page(page) for page in range(2, total_pages + 1))
        )
        for results in page_results:
            changed_ids.update(
                int(item["id"])
                for item in results
                if item.get("id") is not None
            )

    logger.info(
        "  └─ TMDB changes за %s дня: %s изменившихся TV ID (%s страниц).",
        lookback_days,
        len(changed_ids),
        total_pages,
    )
    return changed_ids


async def refresh_ongoing_tv_shows(pool: asyncpg.Pool, session: aiohttp.ClientSession) -> int:
    logger.info("📺 [2/7] Обновление TMDB-статусов, сезонов, серий и описаний онгоингов...")

    changed_ids = await fetch_recent_tmdb_tv_changes(session)
    async with pool.acquire() as conn:
        changed_shows = []
        if changed_ids:
            changed_shows = await conn.fetch("""
                SELECT id, title_ru, original_title
                FROM titles
                WHERE id = ANY($1::integer[])
                  AND media_type = 'tv'
                  AND tmdb_status = 'done'
                  AND (
                    status IN ('Returning Series', 'In Production', 'Ongoing')
                    -- ended lately: TMDB edits (translations) still come
                    OR EXISTS (
                      SELECT 1 FROM seasons s
                      WHERE s.tmdb_id = titles.id AND s.media_type = 'tv'
                        AND s.season_number > 0
                        AND s.air_date >= to_char(CURRENT_DATE - 365, 'YYYY-MM-DD')
                    )
                  )
            """, list(changed_ids))

        rotating_shows = await conn.fetch("""
            SELECT id, title_ru, original_title
            FROM titles
            WHERE media_type = 'tv' 
              AND status IN ('Returning Series', 'In Production', 'Ongoing')
              AND tmdb_status = 'done'
            -- Rotate through the complete active catalog.  Ordering only by
            -- popularity permanently skipped older/less popular series.
            ORDER BY updated_at ASC NULLS FIRST, popularity DESC NULLS LAST
            LIMIT $1;
        """, ONGOING_BATCH_SIZE)
        recent_ended = await conn.fetch("""
            SELECT id, title_ru, original_title
            FROM titles t
            WHERE media_type = 'tv'
              AND tmdb_status = 'done'
              AND COALESCE(status, '') NOT IN ('Returning Series', 'In Production', 'Ongoing')
              AND EXISTS (
                SELECT 1 FROM seasons s JOIN episodes e ON e.season_id = s.id
                WHERE s.tmdb_id = t.id AND s.media_type = 'tv' AND s.season_number > 0
                  AND s.air_date >= to_char(CURRENT_DATE - 365, 'YYYY-MM-DD')
                  AND (e.overview_ru IS NULL OR btrim(e.overview_ru) = '')
              )
            ORDER BY updated_at ASC NULLS FIRST, popularity DESC NULLS LAST
            LIMIT $1;
        """, RECENT_ENDED_BATCH_SIZE) if RECENT_ENDED_BATCH_SIZE else []

    # Changed titles are always first and are not constrained by the rotation
    # batch size.  The dict also removes overlap between both queues.
    ongoing_by_id = {
        show["id"]: show for show in [*changed_shows, *rotating_shows, *recent_ended]
    }
    ongoing_shows = list(ongoing_by_id.values())

    if not ongoing_shows:
        logger.info("  └─ Активных онгоингов для обновления не найдено.")
        return 0

    logger.info(
        "  └─ Выбрано %s онгоингов: %s изменились в TMDB, плюс страховочная "
        "ротация до %s записей. Проверяем новые серии...",
        len(ongoing_shows),
        len(changed_shows),
        ONGOING_BATCH_SIZE,
    )
    sem = asyncio.Semaphore(5)
    tasks = [process_single_ongoing_tv(pool, session, sem, show, idx + 1, len(ongoing_shows)) for idx, show in enumerate(ongoing_shows)]
    results = await asyncio.gather(*tasks)

    total_added = sum(results)
    logger.info(f"  └─ ✅ Проверено {len(ongoing_shows)} онгоингов. Добавлено {total_added} новых серий.")
    return total_added

# ---------------- STEP 4B: KINOPOISK ENRICHMENT FOR FRESH KP IDs ----------------

async def fetch_daily_kp_json(
    pool: asyncpg.Pool,
    session: aiohttp.ClientSession,
    path: str,
    kp_id: int,
):
    global _kp_next_request_at
    if not KP_API_KEY:
        return None, 0

    headers = {"X-API-KEY": KP_API_KEY, "Content-Type": "application/json"}

    async with _kp_rate_lock:
        loop = asyncio.get_running_loop()
        now = loop.time()
        wait_for = max(0.0, _kp_next_request_at - now)
        _kp_next_request_at = max(now, _kp_next_request_at) + (1.0 / KP_RPS)
    if wait_for:
        await asyncio.sleep(wait_for)

    try:
        await reserve_kp(pool, priority=True)
    except KpBudgetExhausted:
        logger.info("KP budget exhausted; skipping %s for KP ID %s", path, kp_id)
        return None, 429

    params = {"filmId": kp_id} if path.endswith("/staff") else None
    try:
        async with session.get(
            f"{KP_API_BASE}{path}", headers=headers, params=params, timeout=15
        ) as response:
            if response.status == 200:
                return await response.json(), response.status
            elif response.status == 404:
                return None, 404
            else:
                logger.warning(
                    "Kinopoisk API %s для KP ID %s вернул HTTP %s",
                    path, kp_id, response.status,
                )
                return None, response.status
    except Exception as error:
        logger.warning("Ошибка Kinopoisk API %s для KP ID %s: %s", path, kp_id, error)
        return None, 0


async def mark_kp_conflict(pool, tmdb_id, media_type, reason: str, kp_id=None):
    """Reject an unverified KP mapping and hide its KP-derived fields."""
    async with pool.acquire() as conn:
        await conn.execute("""
            UPDATE titles SET
                kp_id=NULL,
                kp_status='conflict',
                mapping_status='conflict',
                mapping_conflict=$3,
                mapping_checked_at=NOW(),
                rating_kp=NULL,
                votes_kp=NULL,
                rating_imdb=NULL,
                votes_imdb=NULL,
                cover_url=NULL,
                logo_url=NULL,
                kp_images='{}'::jsonb,
                short_description_ru=NULL,
                rating_critics=NULL,
                votes_critics=NULL,
                is_fully_scanned=FALSE,
                updated_at=NOW()
            WHERE id=$1 AND media_type=$2
              AND ($4::bigint IS NULL OR kp_id = $4)
        """, tmdb_id, media_type, reason[:500], kp_id)


async def enrich_single_new_kp_item(pool, session, item, index, total, semaphore):
    async with semaphore:
        kp_id = int(item["kp_id"])
        if item["id"] >= 0 and item.get("tmdb_status") not in ("done", "ignored"):
            # TMDB data is not ready yet; validating a KP candidate against
            # provider-only fields would be unsafe.  It will be retried after
            # the TMDB stage succeeds.
            return False
        details, status_code = await fetch_daily_kp_json(
            pool, session, f"/api/v2.2/films/{kp_id}", kp_id
        )
        if not isinstance(details, dict):
            if status_code == 404:
                await mark_kp_conflict(pool, item["id"], item["media_type"], "kp_404", kp_id)
            return False

        # KP-only rows (negative technical ids) have no independent TMDB
        # anchor, so only the content type can be checked.  TMDB-backed rows
        # are validated by IMDb/year/title before any KP field is written.
        if item["id"] >= 0:
            ok, reason = validate_kp_details(
                details,
                item["media_type"],
                item.get("imdb_id"),
                item.get("year"),
                item.get("title_ru"),
                item.get("original_title"),
                runtime=item.get("runtime"),
            )
        else:
            type_ok = kp_type_matches(item["media_type"], details.get("type"))
            ok, reason = type_ok, None if type_ok else "kp_type_mismatch"
        if not ok:
            logger.warning(
                "⚠️ KP mapping rejected for %s/%s: kp=%s (%s)",
                item["media_type"], item["id"], kp_id, reason,
            )
            await mark_kp_conflict(pool, item["id"], item["media_type"], reason or "kp_validation_failed", kp_id)
            return False

        staff = None
        if item["id"] >= 0:
            staff, _ = await fetch_daily_kp_json(pool, session, "/api/v1/staff", kp_id)
        age_raw = details.get("ratingAgeLimits")
        age_rating = (
            age_raw.replace("age", "") + "+"
            if isinstance(age_raw, str) and age_raw.startswith("age")
            else None
        )
        kp_images = json.dumps(clean_image_map({
            "poster": details.get("posterUrl"),
            "poster_preview": details.get("posterUrlPreview"),
            "cover": details.get("coverUrl"),
            "logo": details.get("logoUrl"),
        }))
        kp_cover = valid_image_url(details.get("coverUrl"))
        kp_logo = valid_image_url(details.get("logoUrl"))

        # KP-only карточки не проходили TMDB-обогащение, поэтому переносим
        # базовые поля из ответа Kinopoisk, которых нет в кратком каталоге.
        kp_genres = ", ".join(
            value.get("genre") for value in (details.get("genres") or [])
            if isinstance(value, dict) and value.get("genre")
        ) or None
        kp_countries = ", ".join(
            value.get("country") for value in (details.get("countries") or [])
            if isinstance(value, dict) and value.get("country")
        ) or None
        kp_release_date = details.get("premiereWorld") or details.get("premiereRu")
        if not isinstance(kp_release_date, str) or not re.match(r"^\d{4}-\d{2}-\d{2}$", kp_release_date):
            kp_release_date = None
        kp_year = details.get("year") if isinstance(details.get("year"), int) else None
        kp_imdb = details.get("imdbId") if isinstance(details.get("imdbId"), str) and re.match(r"^tt\d{5,12}$", details.get("imdbId")) else None
        kp_short_description = _russian_text(details.get("shortDescription"))
        kp_tagline = _russian_text(details.get("slogan"))
        kp_overview = _russian_text(details.get("description"))

        async with pool.acquire() as conn:
            async with conn.transaction():
                if item["id"] < 0:
                    await conn.execute("""
                        UPDATE titles SET
                            title_ru=COALESCE(title_ru, $1), title_en=COALESCE(title_en, $2),
                            original_title=COALESCE(original_title, $3), year=COALESCE(year, $4),
                            release_date=COALESCE(release_date, $5), runtime=COALESCE(runtime, $6),
                            genres_ru=COALESCE(genres_ru, $7), countries_ru=COALESCE(countries_ru, $8),
                            imdb_id=COALESCE(NULLIF(imdb_id, ''), $11),
                            kp_year=COALESCE(kp_year, $12::smallint),
                            kp_release_date=COALESCE(kp_release_date, $13::date),
                            kp_rating_checked_at=NOW()
                        WHERE id=$9 AND media_type=$10
                    """, details.get("nameRu"), details.get("nameEn"),
                         details.get("nameOriginal") or details.get("nameEn"), details.get("year"),
                         kp_release_date, details.get("filmLength"), kp_genres, kp_countries,
                         item["id"], item["media_type"], kp_imdb, kp_year, kp_release_date)
                await conn.execute("""
                    UPDATE titles SET
                        rating_kp=COALESCE($1, rating_kp),
                        votes_kp=COALESCE($2, votes_kp),
                        rating_imdb=COALESCE($3, rating_imdb),
                        votes_imdb=COALESCE($4, votes_imdb),
                        cover_url=CASE WHEN $5::text IS NOT NULL THEN $5::text ELSE cover_url END,
                        logo_url=CASE WHEN $6::text IS NOT NULL THEN $6::text ELSE logo_url END,
                        short_description_ru=COALESCE($7, short_description_ru),
                        tagline_ru=COALESCE($8, tagline_ru),
                        age_rating=COALESCE($9, age_rating),
                        kp_images=CASE WHEN $10::jsonb <> '{}'::jsonb THEN $10::jsonb ELSE kp_images END,
                        rating_critics=COALESCE($11, rating_critics),
                        votes_critics=COALESCE($12, votes_critics),
                        overview_ru=COALESCE(NULLIF(overview_ru, ''), $13),
                        imdb_id=COALESCE(NULLIF(imdb_id, ''), $16),
                        kp_year=COALESCE(kp_year, $17::smallint),
                        kp_release_date=COALESCE(kp_release_date, $18::date),
                        kp_rating_checked_at=NOW(),
                        kp_status='done',
                        mapping_status='verified',
                        mapping_conflict=NULL,
                        mapping_checked_at=NOW(),
                        is_fully_scanned=(
                            tmdb_status IN ('done', 'ignored', 'failed')
                            AND apbugall_status IN ('done', 'not_found', 'ignored', 'failed')
                            AND introdb_status IN ('done', 'not_found', 'ignored', 'failed')
                            AND shikimori_status IN ('done', 'ignored', 'failed')
                            AND myanimelist_status IN ('done', 'ignored', 'failed')
                        ),
                        updated_at=NOW()
                    WHERE id=$14 AND media_type=$15
                """, details.get("ratingKinopoisk"), details.get("ratingKinopoiskVoteCount"),
                     details.get("ratingImdb"), details.get("ratingImdbVoteCount"),
                     kp_cover, kp_logo,
                     kp_short_description, kp_tagline, age_rating,
                     kp_images, details.get("ratingFilmCritics"), details.get("ratingFilmCriticsVoteCount"),
                     kp_overview, item["id"], item["media_type"],
                     kp_imdb, kp_year, kp_release_date)

                if isinstance(staff, list):
                    cast_rows = await conn.fetch("""
                        SELECT c.id, c.name_en
                        FROM cast_crew c
                        JOIN movie_cast mc ON mc.person_id=c.id
                        WHERE mc.movie_id=$1 AND mc.media_type=$2 AND c.name_en IS NOT NULL
                    """, item["id"], item["media_type"])
                    cast_by_name = {
                        row["name_en"].strip().lower(): row["id"]
                        for row in cast_rows if row["name_en"]
                    }
                    names_ru: dict[int, str] = {}
                    for member in staff:
                        if not isinstance(member, dict):
                            continue
                        name_en, name_ru = member.get("nameEn"), member.get("nameRu")
                        person_id = (
                            cast_by_name.get(name_en.strip().lower())
                            if isinstance(name_en, str) else None
                        )
                        if person_id and name_ru:
                            names_ru.setdefault(person_id, name_ru)
                    # titles are enriched in parallel and share people: rows locked in one order (by id), or two
                    # titles' transactions can wait on each other (deadlock)
                    for person_id in sorted(names_ru):
                        await conn.execute(
                            "UPDATE cast_crew SET name_ru=COALESCE(name_ru,$1) WHERE id=$2",
                            names_ru[person_id], person_id,
                        )

        if index % 10 == 0 or index == total:
            logger.info("    [KP %s/%s] обработан Kinopoisk ID %s", index, total, kp_id)
        return True


async def enrich_new_kp_items(pool, session, items) -> int:
    if not items:
        logger.info("  └─ Новых KP ID для обогащения через Kinopoisk не найдено.")
        return 0
    logger.info("🟦 Обогащение %s свежих KP ID через Kinopoisk API...", len(items))
    semaphore = asyncio.Semaphore(5)
    results = await asyncio.gather(*(
        enrich_single_new_kp_item(pool, session, item, index, len(items), semaphore)
        for index, item in enumerate(items, 1)
    ))
    success = sum(results)
    logger.info("  └─ ✅ Kinopoisk: обработано успешно %s из %s ID.", success, len(items))
    return success


async def enrich_all_pending_kp_items(pool, session, only_kp_only: bool = False) -> int:
    if not KP_API_KEY:
        logger.info("  └─ KP_API_KEY не настроен; обогащение Kinopoisk пропущено.")
        return 0

    async with pool.acquire() as conn:
        kp_items = await conn.fetch("""
            SELECT id, media_type, kp_id, imdb_id, year, runtime, title_ru, original_title, tmdb_status
            FROM titles
            WHERE kp_id IS NOT NULL
              AND kp_status = 'pending'
              AND ($1::boolean = FALSE OR id < 0)
              AND (id < 0 OR tmdb_status IN ('done', 'ignored'))
            ORDER BY apbugall_catalog_seen_at DESC NULLS LAST, id
        """, only_kp_only)

    if not kp_items:
        logger.info("  └─ Новых KP ID со статусом 'pending' для обогащения не найдено.")
        return 0

    return await enrich_new_kp_items(pool, session, kp_items)


# ---------------- STEP 4: INTRODB REFRESH FOR NEW EPISODES ----------------

async def sync_new_introdb_timestamps(pool: asyncpg.Pool, session: aiohttp.ClientSession) -> int:
    if not ENABLE_INTRODB_SYNC:
        logger.info("⏱ [5/7] Фоновая синхронизация IntroDB отключена (ENABLE_INTRODB_SYNC=false). Запросы идут только через Lazy Cache.")
        return 0

    logger.info("⏱ [5/7] Запрос таймингов пропуска заставок (IntroDB) для новых серий...")

    async with pool.acquire() as conn:
        episodes_to_check = await conn.fetch("""
            SELECT e.id as ep_id, s.tmdb_id, s.season_number, e.episode_number, i.imdb_id
            FROM episodes e
            JOIN seasons s ON e.season_id = s.id
            JOIN titles i ON s.tmdb_id = i.id AND s.media_type = i.media_type
            WHERE e.introdb_status = 'pending'
              AND NOT EXISTS (
                  SELECT 1 FROM skip_timestamps st 
                  WHERE st.tmdb_id = s.tmdb_id 
                    AND st.media_type = 'tv' 
                    AND st.season_number = s.season_number 
                    AND st.episode_number = e.episode_number
              )
            LIMIT 300;
        """)

    if not episodes_to_check:
        logger.info("  └─ Нет новых невыясненных серий для проверки в IntroDB.")
        return 0

    logger.info(f"  └─ Выбрано {len(episodes_to_check)} новых серий. Запрашиваем тайминги заставок...")
    updated_intro = 0

    keys = INTRODB_API_KEYS if INTRODB_API_KEYS else ([INTRODB_API_KEY] if INTRODB_API_KEY else [])
    updated_intro = 0

    for idx, ep in enumerate(episodes_to_check, 1):
        current_key = await available_key(pool, "introdb", keys) if keys else None
        if keys and current_key is None:
            logger.warning("  └─ Все ключи IntroDB на cooldown, синхронизация остановлена.")
            break

        if not await media_available(pool, "introdb", ep["tmdb_id"], ep["season_number"], ep["episode_number"]):
            logger.warning(f"  └─ Лимит на эпизод {ep['episode_number']} исчерпан, серия пропущена.")
            continue

        reservation = await reserve_request(
            pool, "introdb", True, INTRODB_DAILY_LIMIT, INTRODB_BACKGROUND_LIMIT
        )
        if reservation != "ok":
            logger.warning(f"  └─ Дневной бюджет IntroDB исчерпан ({reservation}), синхронизация остановлена.")
            break

        await acquire_token(pool, "introdb")

        headers = {"Accept": "application/json", "details": "true"}
        if current_key:
            headers["Authorization"] = f"Bearer {current_key}"
            headers["api-key"] = current_key

        url = f"{INTRODB_API_BASE}/v3/media"
        params = {
            "tmdb_id": ep["tmdb_id"],
            "season": ep["season_number"],
            "episode": ep["episode_number"],
            "details": "true",
        }
        data, http_status, response_headers = await fetch_json_meta(session, url, params=params, headers=headers)
        if response_headers is not None:
            await record_response(pool, "introdb", response_headers)
            await record_media_response(
                pool, "introdb", ep["tmdb_id"], ep["season_number"], ep["episode_number"], response_headers
            )

        if http_status == 429:
            wait = retry_after_from_headers(response_headers, 60.0)
            await mark_key_exhausted(pool, "introdb", current_key, wait)
            logger.warning(f"  └─ IntroDB 429, ключ на {wait:.0f}s, серия {ep['episode_number']} пропущена.")
            continue

        if not data and ep["imdb_id"]:
            fallback_reservation = await reserve_request(
                pool, "introdb", True, INTRODB_DAILY_LIMIT, INTRODB_BACKGROUND_LIMIT
            )
            if fallback_reservation != "ok":
                logger.warning(f"  └─ Дневной бюджет IntroDB исчерпан на IMDb-fallback ({fallback_reservation}).")
                break
            await acquire_token(pool, "introdb")
            fallback_params = {
                "imdb_id": ep["imdb_id"],
                "season": ep["season_number"],
                "episode": ep["episode_number"],
                "details": "true",
            }
            data, http_status, response_headers = await fetch_json_meta(
                session, url, params=fallback_params, headers=headers
            )
            if response_headers is not None:
                await record_response(pool, "introdb", response_headers)
                await record_media_response(
                    pool, "introdb", ep["tmdb_id"], ep["season_number"], ep["episode_number"], response_headers
                )
            if http_status == 429:
                wait = retry_after_from_headers(response_headers, 60.0)
                await mark_key_exhausted(pool, "introdb", current_key, wait)
                logger.warning(f"  └─ IntroDB 429 на IMDb-fallback, ключ на {wait:.0f}s.")
                continue

        if http_status == 200 and data:
            await clear_key_cooldown(pool, "introdb", current_key)

        parsed = build_introdb_markers(data if isinstance(data, dict) else None)
        markers = markers_for_sql(parsed)
        flags = parsed["flags"]
        intro_start, intro_end, recap_start, recap_end, credits_start, credits_end, preview_start, preview_end = markers
        duration_ms = parsed.get("group_duration_ms")
        episode_status = "done" if parsed["status"] == "done" and (
            parsed["markers"] is not None or any(flags.values())
        ) else "not_found"

        async with pool.acquire() as conn:
            if episode_status == "done":
                await conn.execute("""
                    INSERT INTO skip_timestamps (
                        tmdb_id, media_type, season_number, episode_number,
                        intro_start, intro_end, recap_start, recap_end,
                        credits_start, credits_end, preview_start, preview_end,
                        duration_ms, source, updated_at, variants, no_intro, no_recap, no_credits, no_preview
                    )
                    VALUES ($1, 'tv', $2, $3, $4, $5, $6, $7, $8, $9, $10, $11,
                            $12, 'theintrodb', NOW(), $13::jsonb, $14, $15, $16, $17)
                    ON CONFLICT (tmdb_id, media_type, season_number, episode_number) DO UPDATE SET
                        intro_start=EXCLUDED.intro_start, intro_end=EXCLUDED.intro_end,
                        recap_start=EXCLUDED.recap_start, recap_end=EXCLUDED.recap_end,
                        credits_start=EXCLUDED.credits_start, credits_end=EXCLUDED.credits_end,
                        preview_start=EXCLUDED.preview_start, preview_end=EXCLUDED.preview_end,
                        duration_ms=EXCLUDED.duration_ms,
                        source='theintrodb', updated_at=NOW(), variants=EXCLUDED.variants,
                        no_intro=EXCLUDED.no_intro, no_recap=EXCLUDED.no_recap,
                        no_credits=EXCLUDED.no_credits, no_preview=EXCLUDED.no_preview;
                """, ep["tmdb_id"], ep["season_number"], ep["episode_number"],
                     intro_start, intro_end, recap_start, recap_end,
                     credits_start, credits_end, preview_start, preview_end, duration_ms,
                     json.dumps(parsed["variants"]), flags["no_intro"], flags["no_recap"],
                     flags["no_credits"], flags["no_preview"])
                updated_intro += 1

            await conn.execute("UPDATE episodes SET introdb_status = $1, introdb_updated_at = NOW() WHERE id = $2", episode_status, ep["ep_id"])

        if idx % 50 == 0:
            logger.info(f"    [{idx}/{len(episodes_to_check)}] Обработано серий в IntroDB, найдено таймингов: {updated_intro}")

    logger.info(f"  └─ ✅ Найдено и сохранено таймингов IntroDB для {updated_intro} серий.")
    return updated_intro

# ---------------- STEP 5: ENRICH NEW ANIME ----------------

ANIME_MATCH_THRESHOLD = float(os.environ["ANIME_MATCH_THRESHOLD"])


def anime_kind_rank(media_type: str, kind: str) -> int:
    """Return 2 for an exact kind, 1 for a compatible variant, 0 otherwise.

    TMDB stores OVAs/ONAs as TV and TV specials as movies, so a compatible
    variant is allowed.  It must not beat an exact kind with the same title.
    """
    normalized = (kind or "").lower()
    if media_type == "tv":
        if normalized == "tv":
            return 2
        return 1 if normalized in ("tv_special", "ova", "ona", "special") else 0
    if normalized == "movie":
        return 2
    return 1 if normalized in ("ova", "ona", "special", "tv_special") else 0


def anime_candidate_matches(candidate_year: Optional[int], candidate_kind: str, year: Optional[int], media_type: str) -> bool:
    if anime_kind_rank(media_type, candidate_kind) == 0:
        return False
    if year and candidate_year and abs(candidate_year - year) > 1:
        return False
    return True


def year_from_date(value: Optional[str]) -> Optional[int]:
    if not value or len(value) < 4:
        return None
    try:
        return int(value[:4])
    except (TypeError, ValueError):
        return None


def anime_candidate_titles(payload: Dict[str, Any]) -> List[str]:
    titles: List[str] = []
    for key in ("name", "russian", "title"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            titles.append(value.strip())
    for key in ("english", "japanese", "synonyms"):
        value = payload.get(key)
        if isinstance(value, list):
            titles.extend(item.strip() for item in value if isinstance(item, str) and item.strip())
    alternative = payload.get("alternative_titles")
    if isinstance(alternative, dict):
        for key in ("en", "ja", "synonyms"):
            value = alternative.get(key)
            if isinstance(value, str) and value.strip():
                titles.append(value.strip())
            elif isinstance(value, list):
                titles.extend(item.strip() for item in value if isinstance(item, str) and item.strip())
    return list(dict.fromkeys(titles))


def anime_title_score(item: Dict[str, Any], candidate_titles: List[str]) -> float:
    local_titles = [
        value.strip()
        for value in (item.get("title_ru"), item.get("title_en"), item.get("original_title"))
        if isinstance(value, str) and value.strip()
    ]
    best = 0.0
    for left in local_titles:
        left_norm = normalize_title(left)
        for right in candidate_titles:
            right_norm = normalize_title(right)
            score = title_similarity(left, right)
            if (
                len(left_norm) >= 5
                and len(right_norm) >= 5
                and (left_norm in right_norm or right_norm in left_norm)
            ):
                score = max(score, 0.92)
            best = max(best, score)
    return best


def anime_candidate_score(
    item: Dict[str, Any],
    candidate_titles: List[str],
    candidate_year: Optional[int],
    candidate_kind: str,
) -> Optional[tuple[float, float, int, int]]:
    kind_rank = anime_kind_rank(item["media_type"], candidate_kind)
    if kind_rank == 0:
        return None
    local_year = item.get("year")
    if local_year and not candidate_year:
        # A title search hit without a year is usually a sequel, recap or an
        # announced entry with the same name.  Do not guess.
        return None
    if local_year and candidate_year and abs(int(local_year) - int(candidate_year)) > 1:
        return None
    title_score = anime_title_score(item, candidate_titles)
    if title_score < ANIME_MATCH_THRESHOLD:
        return None
    year_bonus = 0.0
    year_delta = 99
    if local_year and candidate_year:
        year_delta = abs(int(local_year) - int(candidate_year))
        year_bonus = 0.1 if year_delta == 0 else 0.02
    score = title_score + 0.05 * kind_rank + year_bonus
    return score, title_score, kind_rank, year_delta


def best_anime_candidate(candidates: List[Dict[str, Any]]) -> Optional[int]:
    scored: Dict[int, Dict[str, Any]] = {}
    for candidate in candidates:
        try:
            anime_id = int(candidate["id"])
        except (KeyError, TypeError, ValueError):
            continue
        result = anime_candidate_score(
            candidate["item"],
            candidate.get("titles") or [],
            candidate.get("year"),
            candidate.get("kind") or "",
        )
        if not result:
            continue
        score, title_score, kind_rank, year_delta = result
        entry = {
            **candidate,
            "id": anime_id,
            "score": score,
            "title_score": title_score,
            "kind_rank": kind_rank,
            "year_diff": year_delta,
        }
        existing = scored.get(anime_id)
        if not existing or entry["score"] > existing["score"]:
            scored[anime_id] = entry
    if not scored:
        return None
    ranked = sorted(
        scored.values(),
        key=lambda entry: (
            entry["score"],
            entry["title_score"],
            entry["kind_rank"],
            -entry["year_diff"],
        ),
        reverse=True,
    )
    best = ranked[0]
    if best["title_score"] < ANIME_MATCH_THRESHOLD:
        return None
    if len(ranked) > 1:
        second = ranked[1]
        if (
            abs(second["score"] - best["score"]) < 0.05
            and second["title_score"] == best["title_score"]
            and second["kind_rank"] == best["kind_rank"]
            and second["year_diff"] == best["year_diff"]
        ):
            return None
    return int(best["id"])


async def fetch_shikimori_search(session: aiohttp.ClientSession, query: str) -> Optional[list]:
    url = f"{SHIKIMORI_API_BASE}/api/animes"
    headers = {"User-Agent": "MovieDBDailyUpdater/1.0"}
    data = await fetch_json(session, url, params={"search": query, "limit": 10}, headers=headers)
    return data if isinstance(data, list) else None


async def fetch_shikimori_details(session: aiohttp.ClientSession, shikimori_id: int) -> Optional[dict]:
    url = f"{SHIKIMORI_API_BASE}/api/animes/{shikimori_id}"
    headers = {"User-Agent": "MovieDBDailyUpdater/1.0"}
    data = await fetch_json(session, url, headers=headers)
    return data if isinstance(data, dict) else None


async def fetch_mal_search(session: aiohttp.ClientSession, query: str) -> Optional[list]:
    url = f"{MAL_API_BASE}/v2/anime"
    headers = {
        "User-Agent": "MovieDBDailyUpdater/1.0",
        "X-MAL-CLIENT-ID": MAL_CLIENT_ID,
    }
    data = await fetch_json(
        session,
        url,
        params={
            "q": query,
            "limit": 10,
            "fields": "start_date,media_type,title,alternative_titles",
        },
        headers=headers,
    )
    return data.get("data") if isinstance(data, dict) and isinstance(data.get("data"), list) else None


async def fetch_mal_details(session: aiohttp.ClientSession, mal_id: int) -> Optional[dict]:
    url = f"{MAL_API_BASE}/v2/anime/{mal_id}"
    headers = {
        "User-Agent": "MovieDBDailyUpdater/1.0",
        "X-MAL-CLIENT-ID": MAL_CLIENT_ID,
    }
    fields = (
        "id,title,main_picture,alternative_titles,start_date,end_date,synopsis,"
        "mean,rank,popularity,num_episodes,status,genres,studios"
    )
    data = await fetch_json(session, url, params={"fields": fields}, headers=headers)
    return data if isinstance(data, dict) else None


async def find_shikimori_id(
    session: aiohttp.ClientSession,
    item: Dict[str, Any],
    queries: List[str],
) -> Optional[int]:
    candidates: List[Dict[str, Any]] = []
    mal_id = item.get("myanimelist_id")
    if mal_id:
        # Shikimori ids often equal MAL ids; when they do, the details carry
        # the authoritative myanimelist_id and are a strong anchor.
        details = await fetch_shikimori_details(session, int(mal_id))
        if details and details.get("myanimelist_id") == int(mal_id):
            candidates.append({
                "id": mal_id,
                "titles": anime_candidate_titles(details),
                "year": year_from_date(details.get("aired_on")),
                "kind": details.get("kind") or "",
                "item": item,
            })
    for query in queries:
        results = await fetch_shikimori_search(session, query)
        for candidate in results or []:
            candidates.append({
                "id": candidate.get("id"),
                "titles": anime_candidate_titles(candidate),
                "year": year_from_date(candidate.get("aired_on")),
                "kind": candidate.get("kind") or "",
                "item": item,
            })
        await asyncio.sleep(0.5)
    return best_anime_candidate(candidates)


async def find_mal_id(
    session: aiohttp.ClientSession,
    item: Dict[str, Any],
    queries: List[str],
) -> Optional[int]:
    candidates: List[Dict[str, Any]] = []
    shikimori_id = item.get("shikimori_id")
    if shikimori_id:
        details = await fetch_shikimori_details(session, int(shikimori_id))
        try:
            mal_id = int(details.get("myanimelist_id")) if details else None
        except (TypeError, ValueError):
            mal_id = None
        if mal_id:
            candidates.append({
                "id": mal_id,
                "titles": anime_candidate_titles(details),
                "year": year_from_date(details.get("aired_on")),
                "kind": details.get("kind") or "",
                "item": item,
            })
    for query in queries:
        results = await fetch_mal_search(session, query)
        for result in results or []:
            candidate = result.get("node") or {}
            candidates.append({
                "id": candidate.get("id"),
                "titles": anime_candidate_titles(candidate),
                "year": year_from_date(candidate.get("start_date")),
                "kind": candidate.get("media_type") or "",
                "item": item,
            })
        await asyncio.sleep(0.5)
    return best_anime_candidate(candidates)


async def enrich_single_anime(pool: asyncpg.Pool, session: aiohttp.ClientSession, item) -> bool:
    tmdb_id = item["id"]
    media_type = item["media_type"]
    queries = list(dict.fromkeys(
        value.strip()
        for value in (item["title_ru"], item["original_title"], item["title_en"])
        if value and value.strip()
    ))

    shikimori_id = item["shikimori_id"]
    mal_id = item["myanimelist_id"]
    existing_shikimori_done = item["shikimori_status"] == "done"
    existing_mal_done = item["myanimelist_status"] == "done"
    shikimori_details = None
    mal_details = None

    if not shikimori_id and queries:
        shikimori_id = await find_shikimori_id(session, item, queries)
    if shikimori_id and not existing_shikimori_done:
        shikimori_details = await fetch_shikimori_details(session, int(shikimori_id))
        if shikimori_details and not mal_id:
            try:
                mal_id = int(shikimori_details.get("myanimelist_id"))
            except (TypeError, ValueError):
                mal_id = None

    # MAL ищем независимо: новый тайтл может появиться в MAL раньше, чем в Shikimori.
    if not mal_id and queries:
        mal_id = await find_mal_id(session, item, queries)
    if mal_id and not existing_mal_done:
        mal_details = await fetch_mal_details(session, int(mal_id))

    rating_shikimori = None
    genres_ru = ""
    studios = ""
    screenshots = []
    videos = []
    description_ru = None
    if shikimori_details:
        try:
            rating_shikimori = float(shikimori_details.get("score")) if shikimori_details.get("score") else None
        except (TypeError, ValueError):
            rating_shikimori = None
        genres_ru = ", ".join(
            genre["russian"] for genre in shikimori_details.get("genres", []) if genre.get("russian")
        )
        studios = ", ".join(
            studio["name"] for studio in shikimori_details.get("studios", []) if studio.get("name")
        )
        screenshots = [
            {
                "original": f"{SHIKIMORI_API_BASE}{shot['original']}",
                "preview": f"{SHIKIMORI_API_BASE}{shot['preview']}",
            }
            for shot in shikimori_details.get("screenshots", [])
            if shot.get("original") and shot.get("preview")
        ]
        videos = [
            {"url": video.get("url"), "name": video.get("name"), "hosting": video.get("hosting")}
            for video in shikimori_details.get("videos", [])
            if video.get("url")
        ]
        description_ru = strip_bbcode(shikimori_details.get("description"))
        russian_title = shikimori_details.get("russian")
    else:
        russian_title = None

    rating_mal = None
    description_en = None
    if mal_details:
        try:
            rating_mal = float(mal_details.get("mean")) if mal_details.get("mean") else None
        except (TypeError, ValueError):
            rating_mal = None
        description_en = mal_details.get("synopsis")

    expired = item["anime_lookup_expires_at"] <= datetime.now(timezone.utc)
    shikimori_status = "done" if existing_shikimori_done or shikimori_details else ("failed" if expired else "pending")
    mal_status = "done" if existing_mal_done or mal_details else ("failed" if expired else "pending")
    complete = shikimori_status == "done" and mal_status == "done"
    validated = bool(shikimori_details or mal_details)

    async with pool.acquire() as conn:
        await conn.execute("""
            UPDATE titles SET
                shikimori_id=COALESCE($1, shikimori_id),
                myanimelist_id=COALESCE($2, myanimelist_id),
                rating_shikimori=COALESCE($3, rating_shikimori),
                rating_mal=COALESCE($4, rating_mal),
                anime_genres_ru=COALESCE(NULLIF(anime_genres_ru, ''), NULLIF($5, '')),
                anime_studios=COALESCE(NULLIF(anime_studios, ''), NULLIF($6, '')),
                shikimori_screenshots=CASE WHEN $7::jsonb = '[]'::jsonb THEN shikimori_screenshots ELSE $7::jsonb END,
                shikimori_videos=CASE WHEN $8::jsonb = '[]'::jsonb THEN shikimori_videos ELSE $8::jsonb END,
                overview_ru=COALESCE(NULLIF(overview_ru, ''), $9),
                overview_en=COALESCE(NULLIF(overview_en, ''), $10),
                title_ru=COALESCE(NULLIF(title_ru, ''), NULLIF($17, '')),
                shikimori_status=$11,
                myanimelist_status=$12,
                anime_id_checked_at=CASE WHEN $18 THEN NOW() ELSE anime_id_checked_at END,
                anime_lookup_next_at=CASE
                    WHEN $13 THEN NULL
                    WHEN $14 THEN NOW() + INTERVAL '30 days'
                    ELSE NOW() + INTERVAL '1 day'
                END,
                is_fully_scanned=(
                    tmdb_status IN ('done', 'ignored', 'failed')
                    AND apbugall_status IN ('done', 'not_found', 'ignored', 'failed')
                    AND kp_status IN ('done', 'not_found', 'ignored', 'failed')
                    AND introdb_status IN ('done', 'not_found', 'ignored', 'failed')
                    AND $11::varchar(20) IN ('done', 'ignored', 'failed')
                    AND $12::varchar(20) IN ('done', 'ignored', 'failed')
                ),
                updated_at=NOW()
            WHERE id=$15 AND media_type=$16
        """, shikimori_id, mal_id, rating_shikimori, rating_mal, genres_ru, studios,
             json.dumps(screenshots), json.dumps(videos), description_ru, description_en,
             shikimori_status, mal_status, complete, expired, tmdb_id, media_type,
             _russian_text(russian_title), validated)

    return bool(shikimori_details or mal_details)


async def enrich_new_anime(pool: asyncpg.Pool, session: aiohttp.ClientSession) -> int:
    logger.info("🍥 [6/7] Поиск ID и обогащение новых аниме через Shikimori и MyAnimeList...")
    async with pool.acquire() as conn:
        items = await conn.fetch("""
            SELECT id, media_type, title_ru, original_title, title_en, year,
                   shikimori_id, myanimelist_id, shikimori_status, myanimelist_status,
                   anime_lookup_expires_at
            FROM titles
            WHERE tmdb_status = 'done'
              AND anime_lookup_started_at IS NOT NULL
              AND anime_lookup_expires_at IS NOT NULL
              AND anime_lookup_next_at <= NOW()
              AND (
                    shikimori_status <> 'done'
                 OR myanimelist_status <> 'done'
                 OR shikimori_id IS NULL
                 OR myanimelist_id IS NULL
              )
            ORDER BY anime_lookup_next_at, id
            LIMIT $1
        """, ANIME_LOOKUP_BATCH_SIZE)

    enriched = 0
    for index, item in enumerate(items, 1):
        try:
            enriched += int(await enrich_single_anime(pool, session, item))
        except Exception:
            logger.exception(
                "Ошибка аниме-обогащения для TMDB %s/%s",
                item["media_type"],
                item["id"],
            )
        if index < len(items):
            await asyncio.sleep(0.5)

    logger.info(
        "  └─ ✅ Проверено аниме: %s; данные найдены хотя бы в одном сервисе: %s.",
        len(items),
        enriched,
    )
    return enriched


async def enrich_shikimori_russian(pool: asyncpg.Pool, session: aiohttp.ClientSession, limit: int = 200) -> int:
    logger.info("🇷🇺 [7b] Обогащение аниме и сезонов русскими названиями и описаниями через Shikimori...")
    headers = {"User-Agent": "MovieDBDailyUpdater/1.0"}
    enriched_titles = 0
    enriched_seasons = 0

    # 1. Обогащение тайтлов (titles)
    async with pool.acquire() as conn:
        items = await conn.fetch("""
            SELECT id, media_type, myanimelist_id, shikimori_id, title_ru,
                   title_en, original_title, year, overview_ru
            FROM titles
            WHERE (myanimelist_id IS NOT NULL OR shikimori_id IS NOT NULL)
              AND (
                overview_ru IS NULL OR overview_ru = ''
                OR title_ru IS NULL OR title_ru = ''
              )
            ORDER BY popularity DESC NULLS LAST, id
            LIMIT $1
        """, limit)

    for item in items:
        trusted_shikimori_id = item["shikimori_id"]
        target_id = trusted_shikimori_id or item["myanimelist_id"]
        if not target_id:
            continue
        try:
            url = f"{SHIKIMORI_API_BASE}/api/animes/{target_id}"
            details = await fetch_json(session, url, headers=headers)
            if not details or not isinstance(details, dict):
                continue
            if not trusted_shikimori_id:
                # Here the request was made by MAL id.  It may point to a
                # different Shikimori entry, so use it only when the official
                # details confirm the same myanimelist_id and title/year/kind.
                try:
                    same_mal = int(details.get("myanimelist_id")) == int(item["myanimelist_id"])
                except (TypeError, ValueError):
                    same_mal = False
                if not same_mal:
                    continue
                if not anime_candidate_score(
                    item,
                    anime_candidate_titles(details),
                    year_from_date(details.get("aired_on")),
                    details.get("kind") or "",
                ):
                    continue

            desc_ru = _russian_text(strip_bbcode(details.get("description")))
            name_ru = _russian_text(details.get("russian"))
            score = None
            try:
                score = float(details.get("score")) if details.get("score") else None
            except (TypeError, ValueError):
                pass
            genres_ru = ", ".join(
                g["russian"] for g in details.get("genres", [])
                if g.get("russian") and _has_cyrillic(g["russian"])
            )
            studios = ", ".join(s["name"] for s in details.get("studios", []) if s.get("name"))

            async with pool.acquire() as conn:
                await conn.execute("""
                    UPDATE titles SET
                        shikimori_id = COALESCE(shikimori_id, $9),
                        title_ru = COALESCE(NULLIF(title_ru, ''), NULLIF($2, '')),
                        overview_ru = COALESCE(NULLIF(overview_ru, ''), NULLIF($3, '')),
                        rating_shikimori = COALESCE(rating_shikimori, $4),
                        anime_genres_ru = COALESCE(NULLIF(anime_genres_ru, ''), NULLIF($5, '')),
                        anime_studios = COALESCE(NULLIF(anime_studios, ''), NULLIF($6, '')),
                        shikimori_status = CASE
                            WHEN $9 IS NOT NULL THEN 'done'
                            ELSE shikimori_status
                        END,
                        updated_at = NOW()
                    WHERE id = $7 AND media_type = $8
                """, target_id, name_ru, desc_ru, score, genres_ru, studios,
                     item["id"], item["media_type"], trusted_shikimori_id)
            enriched_titles += 1
            await asyncio.sleep(0.2)
        except Exception as exc:
            logger.debug("Ошибка обогащения Shikimori для ID %s: %s", target_id, exc)

    # 2. Обогащение описаний и названий сезонов аниме (seasons) через Shikimori
    async with pool.acquire() as conn:
        season_rows = await conn.fetch("""
            SELECT s.id as season_id, s.tmdb_id, s.season_number, s.name_ru, s.overview_ru, m.mal_id
            FROM seasons s
            JOIN anime_mappings m ON m.tmdb_id = s.tmdb_id AND m.media_type = 'tv' AND m.season_number = s.season_number
            WHERE (s.overview_ru IS NULL OR s.overview_ru = '')
              AND m.mal_id IS NOT NULL
            ORDER BY s.tmdb_id, s.season_number
            LIMIT $1
        """, limit)

    if season_rows:
        logger.info("  ├─ Найдено %s сезонов аниме без русских описаний. Обогащаем через Shikimori...", len(season_rows))
        for s_row in season_rows:
            mal_id = s_row["mal_id"]
            if not mal_id:
                continue
            try:
                url = f"{SHIKIMORI_API_BASE}/api/animes/{mal_id}"
                details = await fetch_json(session, url, headers=headers)
                if not details or not isinstance(details, dict):
                    continue
                # anime_mappings stores a MAL id, not a Shikimori id.  Fetching
                # /api/animes/{mal_id} is only safe when Shikimori confirms the
                # same myanimelist_id; otherwise it is a different entry.
                if str(details.get("myanimelist_id")) != str(mal_id):
                    continue

                desc_ru = strip_bbcode(details.get("description"))
                name_ru = details.get("russian")

                if desc_ru or name_ru:
                    async with pool.acquire() as conn:
                        await conn.execute("""
                            UPDATE seasons SET
                                overview_ru = COALESCE(NULLIF(overview_ru, ''), NULLIF($1, '')),
                                name_ru = CASE
                                    WHEN name_ru IS NULL OR name_ru = '' OR name_ru ~ '^Сезон [0-9]+$'
                                    THEN COALESCE(NULLIF($2, ''), name_ru)
                                    ELSE name_ru
                                END
                            WHERE id = $3
                        """, desc_ru, name_ru, s_row["season_id"])
                    enriched_seasons += 1
                await asyncio.sleep(0.2)
            except Exception as exc:
                logger.debug("Ошибка обогащения сезона Shikimori для MAL ID %s: %s", mal_id, exc)

    logger.info(
        "  └─ ✅ Shikimori: обогащено %s тайтлов и %s сезонов русскими данными.",
        enriched_titles,
        enriched_seasons,
    )
    return enriched_titles + enriched_seasons


def _parse_safe_int(val: Any) -> Optional[int]:
    if val is None or isinstance(val, (dict, list, bool)):
        return None
    try:
        parsed = int(val)
        return parsed if parsed > 0 else None
    except (TypeError, ValueError):
        return None


def _parse_safe_offset(val: Any) -> int:
    if val is None or isinstance(val, (dict, list, bool)):
        return 0
    try:
        return int(val)
    except (TypeError, ValueError):
        return 0


async def sync_anime_mappings(pool: asyncpg.Pool, session: aiohttp.ClientSession) -> int:
    logger.info("⛩️ [7/8] Синхронизация маппингов аниме TMDB ⟷ MAL (AniBridge + Fribb)...")
    records_map = {}

    # 1. Загрузка AniBridge mappings (точный расчет смещений серий по сезонам)
    try:
        async with session.get(ANIBRIDGE_MAPPINGS_URL, timeout=aiohttp.ClientTimeout(total=90)) as resp:
            if resp.status == 200:
                ab_data = await resp.json(content_type=None)
                if isinstance(ab_data, dict):
                    ab_data.pop("$meta", None)
                    for key, targets in ab_data.items():
                        if not isinstance(targets, dict):
                            continue
                        if key.startswith("tmdb_show:"):
                            parts = key.split(":")
                            tmdb_id = _parse_safe_int(parts[1])
                            season_str = parts[2] if len(parts) > 2 else ""
                            season_number = _parse_safe_int(season_str[1:]) if season_str.startswith("s") else None
                            if not tmdb_id:
                                continue

                            mal_id = None
                            anilist_id = None
                            anidb_id = None
                            tvdb_id = None
                            episode_offset = 0
                            for tgt_key, ep_map in targets.items():
                                tgt_prefix = tgt_key.split(":")[0]
                                if tgt_prefix == "mal":
                                    mal_id = _parse_safe_int(tgt_key.split(":")[1])
                                    if isinstance(ep_map, dict) and ep_map:
                                        src_range = list(ep_map.keys())[0]
                                        tgt_range = ep_map[src_range]
                                        try:
                                            src_start = int(src_range.split("-")[0])
                                            tgt_start = int(tgt_range.split("-")[0])
                                            episode_offset = max(0, src_start - tgt_start)
                                        except Exception:
                                            pass
                                elif tgt_prefix == "anilist":
                                    anilist_id = _parse_safe_int(tgt_key.split(":")[1])
                                elif tgt_prefix == "anidb":
                                    anidb_id = _parse_safe_int(tgt_key.split(":")[1])
                                elif tgt_prefix == "tvdb_show":
                                    tvdb_id = _parse_safe_int(tgt_key.split(":")[1])

                            if mal_id:
                                records_map[(mal_id, tmdb_id, "tv", season_number)] = (
                                    tmdb_id, "tv", season_number, episode_offset, mal_id, anidb_id, anilist_id, None, tvdb_id
                                )

                        elif key.startswith("tmdb_movie:"):
                            parts = key.split(":")
                            tmdb_id = _parse_safe_int(parts[1])
                            if not tmdb_id:
                                continue
                            mal_id = None
                            anilist_id = None
                            anidb_id = None
                            tvdb_id = None
                            for tgt_key in targets.keys():
                                tgt_prefix = tgt_key.split(":")[0]
                                if tgt_prefix == "mal":
                                    mal_id = _parse_safe_int(tgt_key.split(":")[1])
                                elif tgt_prefix == "anilist":
                                    anilist_id = _parse_safe_int(tgt_key.split(":")[1])
                                elif tgt_prefix == "anidb":
                                    anidb_id = _parse_safe_int(tgt_key.split(":")[1])
                                elif tgt_prefix == "tvdb_movie":
                                    tvdb_id = _parse_safe_int(tgt_key.split(":")[1])
                            if mal_id:
                                records_map[(mal_id, tmdb_id, "movie", None)] = (
                                    tmdb_id, "movie", None, 0, mal_id, anidb_id, anilist_id, None, tvdb_id
                                )
                    logger.info("  ├─ Загружено маппингов из AniBridge: %s", len(records_map))
    except Exception as exc:
        logger.warning("  ├─ Ошибка при загрузке AniBridge mappings: %s", exc)

    # 2. Обогащение и дополнение через Fribb/anime-lists
    try:
        async with session.get(ANIME_MAPPINGS_URL, timeout=aiohttp.ClientTimeout(total=60)) as resp:
            if resp.status == 200:
                raw_data = await resp.json(content_type=None)
                if isinstance(raw_data, list) and len(raw_data) >= 1000:
                    for item in raw_data:
                        if not isinstance(item, dict):
                            continue
                        mal_id = _parse_safe_int(item.get("mal_id"))
                        if not mal_id:
                            continue
                        tmdb = item.get("themoviedb_id")
                        if not tmdb or not isinstance(tmdb, dict):
                            continue

                        anidb_id = _parse_safe_int(item.get("anidb_id"))
                        anilist_id = _parse_safe_int(item.get("anilist_id"))
                        kitsu_id = _parse_safe_int(item.get("kitsu_id"))
                        tvdb_id = _parse_safe_int(item.get("tvdb_id") or item.get("thetvdb_id"))

                        # TV mapping
                        tv_val = tmdb.get("tv")
                        if tv_val is not None:
                            tmdb_id = _parse_safe_int(tv_val)
                            if tmdb_id:
                                season_obj = item.get("season")
                                season_number = None
                                if isinstance(season_obj, dict):
                                    season_number = _parse_safe_int(season_obj.get("tmdb"))
                                elif season_obj is not None:
                                    season_number = _parse_safe_int(season_obj)

                                offset_obj = item.get("episode_offset")
                                episode_offset = 0
                                if isinstance(offset_obj, dict):
                                    episode_offset = _parse_safe_offset(offset_obj.get("tmdb"))
                                elif offset_obj is not None:
                                    episode_offset = _parse_safe_offset(offset_obj)

                                key = (mal_id, tmdb_id, "tv", season_number)
                                if key in records_map:
                                    t_id, m_type, s_num, ep_off, m_id, cur_anidb, cur_anilist, cur_kitsu, cur_tvdb = records_map[key]
                                    records_map[key] = (
                                        t_id, m_type,
                                        s_num if s_num is not None else season_number,
                                        ep_off if ep_off != 0 else episode_offset,
                                        m_id,
                                        cur_anidb or anidb_id,
                                        cur_anilist or anilist_id,
                                        cur_kitsu or kitsu_id,
                                        cur_tvdb or tvdb_id
                                    )
                                else:
                                    records_map[key] = (tmdb_id, "tv", season_number, episode_offset, mal_id, anidb_id, anilist_id, kitsu_id, tvdb_id)

                        # Movie mapping
                        movie_val = tmdb.get("movie")
                        if movie_val is not None:
                            movie_ids = movie_val if isinstance(movie_val, list) else [movie_val]
                            for m_item in movie_ids:
                                m_id = _parse_safe_int(m_item)
                                if m_id:
                                    key = (mal_id, m_id, "movie", None)
                                    if key in records_map:
                                        t_id, m_type, s_num, ep_off, m_id_val, cur_anidb, cur_anilist, cur_kitsu, cur_tvdb = records_map[key]
                                        records_map[key] = (
                                            t_id, m_type, None, 0, m_id_val,
                                            cur_anidb or anidb_id,
                                            cur_anilist or anilist_id,
                                            cur_kitsu or kitsu_id,
                                            cur_tvdb or tvdb_id
                                        )
                                    else:
                                        records_map[key] = (m_id, "movie", None, 0, mal_id, anidb_id, anilist_id, kitsu_id, tvdb_id)
    except Exception as exc:
        logger.warning("  ├─ Ошибка при загрузке Fribb mappings: %s", exc)

    records = list(records_map.values())
    if not records:
        logger.info("  └─ Нет валидных записей маппингов для сохранения.")
        return 0

    chunk_size = 500
    total_saved = 0
    try:
        async with pool.acquire() as conn:
            async with conn.transaction():
                for i in range(0, len(records), chunk_size):
                    chunk = records[i:i + chunk_size]
                    await conn.executemany("""
                        INSERT INTO anime_mappings (
                            tmdb_id, media_type, season_number, episode_offset,
                            mal_id, anidb_id, anilist_id, kitsu_id, tvdb_id, updated_at
                        )
                        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, NOW())
                        ON CONFLICT (mal_id, tmdb_id, media_type, season_number) DO UPDATE SET
                            episode_offset = COALESCE(EXCLUDED.episode_offset, anime_mappings.episode_offset),
                            anidb_id = COALESCE(EXCLUDED.anidb_id, anime_mappings.anidb_id),
                            anilist_id = COALESCE(EXCLUDED.anilist_id, anime_mappings.anilist_id),
                            kitsu_id = COALESCE(EXCLUDED.kitsu_id, anime_mappings.kitsu_id),
                            tvdb_id = COALESCE(EXCLUDED.tvdb_id, anime_mappings.tvdb_id),
                            updated_at = NOW()
                    """, chunk)
                    total_saved += len(chunk)

                # Do not copy MAL ids from anime_mappings blindly.  Fribb and
                # AniBridge occasionally map a TMDB title to a movie, recap or
                # another season.  anime_id_audit validates every id against
                # Shikimori/MAL before writing it.
                backfill_candidates = await conn.fetchval("""
                    SELECT count(*)
                    FROM anime_mappings m
                    JOIN titles i
                      ON i.id = m.tmdb_id AND i.media_type = m.media_type
                    WHERE (m.season_number = 1 OR m.season_number IS NULL)
                      AND i.myanimelist_id IS NULL
                """)

        logger.info(
            "  └─ ✅ Сохранено объединенных маппингов аниме: %s "
            "(кандидатов на MAL-backfill: %s, валидируется anime-id-audit)",
            total_saved,
            int(backfill_candidates or 0),
        )
    except Exception as exc:
        logger.error("Ошибка при сохранении маппингов аниме в БД: %s", exc)
        return 0

    return total_saved


async def sync_anime_fillers(pool: asyncpg.Pool, session: aiohttp.ClientSession) -> int:
    logger.info("🍙 [8b] Синхронизация статусов филлеров аниме (AnimeFillerList)...")
    try:
        url = f"{ANIME_FILLERS_BASE}/shows"
        headers = {"User-Agent": "MovieDBDailyUpdater/1.0"}
        async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=30)) as resp:
            if resp.status != 200:
                logger.warning("Не удалось загрузить каталог шоу с AnimeFillerList (HTTP %s)", resp.status)
                return 0
            html_text = await resp.text()
    except Exception as exc:
        logger.warning("Ошибка при загрузке AnimeFillerList: %s", exc)
        return 0

    shows = re.findall(r'<a href="/shows/([^"]+)">([^<]+)</a>', html_text)
    if not shows:
        logger.warning("На AnimeFillerList не найдено шоу.")
        return 0

    async with pool.acquire() as conn:
        db_rows = await conn.fetch("""
            SELECT DISTINCT m.mal_id, i.title_en, i.original_title, i.title_ru
            FROM anime_mappings m
            JOIN titles i ON i.id = m.tmdb_id AND i.media_type = m.media_type
            WHERE m.mal_id IS NOT NULL
        """)

    title_to_mal = {}
    for r in db_rows:
        mal_id = r["mal_id"]
        for field in ("title_en", "original_title", "title_ru"):
            val = r[field]
            if val:
                norm = re.sub(r'[^a-z0-9]', '', val.lower())
                if norm and norm not in title_to_mal:
                    title_to_mal[norm] = mal_id

    matched_shows = []
    for slug, raw_title in shows:
        clean = re.sub(r'\(.*?\)', '', raw_title).strip()
        norm_clean = re.sub(r'[^a-z0-9]', '', clean.lower())
        norm_raw = re.sub(r'[^a-z0-9]', '', raw_title.lower())
        norm_slug = re.sub(r'[^a-z0-9]', '', slug.replace('-', '').lower())
        parenthetical = re.findall(r'\((.*?)\)', raw_title)
        norm_paren = re.sub(r'[^a-z0-9]', '', parenthetical[0].lower()) if parenthetical else ""

        mal_id = (
            title_to_mal.get(norm_clean)
            or title_to_mal.get(norm_paren)
            or title_to_mal.get(norm_slug)
            or title_to_mal.get(norm_raw)
        )
        if mal_id:
            matched_shows.append((slug, mal_id))

    logger.info("  ├─ Найдено совпадений шоу AnimeFillerList в базе: %s", len(matched_shows))

    chunk_size = 500
    total_fillers_saved = 0
    for slug, mal_id in matched_shows:
        try:
            show_url = f"{ANIME_FILLERS_BASE}/shows/{slug}"
            async with session.get(show_url, headers=headers, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                if resp.status != 200:
                    continue
                show_html = await resp.text()

            trs = re.findall(r'<tr class="([^"]*)"[^>]*id="eps-([^"]*)">(.*?)</tr>', show_html, re.DOTALL)
            if not trs:
                continue

            filler_records = []
            for tr_class, ep_str, tr_inner in trs:
                try:
                    ep_num = int(ep_str)
                except ValueError:
                    continue
                filler_type = "filler"
                if "manga_canon" in tr_class:
                    filler_type = "manga_canon"
                elif "anime_canon" in tr_class:
                    filler_type = "anime_canon"
                elif "mixed" in tr_class:
                    filler_type = "mixed"

                title_m = re.search(r'<td class="Title"><a[^>]*>([^<]+)</a>', tr_inner)
                ep_title = html.unescape(title_m.group(1).strip()) if title_m else None

                date_m = re.search(r'<td class="Date">([^<]*)</td>', tr_inner)
                ep_date_str = date_m.group(1).strip() if date_m else None
                ep_date = None
                if ep_date_str:
                    try:
                        ep_date = datetime.strptime(ep_date_str, "%Y-%m-%d").date()
                    except ValueError:
                        pass

                filler_records.append((mal_id, ep_num, filler_type, slug, ep_title, ep_date))

            if filler_records:
                async with pool.acquire() as conn:
                    for i in range(0, len(filler_records), chunk_size):
                        chunk = filler_records[i:i + chunk_size]
                        await conn.executemany("""
                            INSERT INTO anime_fillers (
                                mal_id, episode_number, filler_type, anime_slug, title, air_date, updated_at
                            )
                            VALUES ($1, $2, $3, $4, $5, $6, NOW())
                            ON CONFLICT (mal_id, episode_number) DO UPDATE SET
                                filler_type = EXCLUDED.filler_type,
                                anime_slug = EXCLUDED.anime_slug,
                                title = COALESCE(EXCLUDED.title, anime_fillers.title),
                                air_date = COALESCE(EXCLUDED.air_date, anime_fillers.air_date),
                                updated_at = NOW()
                        """, chunk)
                        total_fillers_saved += len(chunk)

            await asyncio.sleep(0.1)
        except Exception as exc:
            logger.debug("Ошибка при скачивании филлеров для %s: %s", slug, exc)

    logger.info("  └─ ✅ Сохранено записей филлеров: %s", total_fillers_saved)
    return total_fillers_saved


async def sync_xem_mappings(pool: asyncpg.Pool, session: aiohttp.ClientSession) -> dict:
    logger.info("⛩️ [8/8] Синхронизация по-эпизодных маппингов и релиз-имен TheXEM...")
    headers = {"User-Agent": XEM_USER_AGENT}
    stats = {"names_saved": 0, "episodes_saved": 0, "shows_processed": 0}

    # Step 1: Bulk sync scene names via allNames?origin=tvdb
    try:
        url_all_names = f"{XEM_API_BASE}/allNames?origin=tvdb"
        data_names = await fetch_json(session, url_all_names, headers=headers)
        if data_names and data_names.get("result") == "success" and isinstance(data_names.get("data"), dict):
            names_records = []
            for tvdb_str, n_list in data_names["data"].items():
                t_id = _parse_safe_int(tvdb_str)
                if t_id and isinstance(n_list, list) and n_list:
                    names_records.append((t_id, json.dumps({"all": n_list})))
            if names_records:
                async with pool.acquire() as conn:
                    await conn.executemany("""
                        INSERT INTO xem_series (tvdb_id, names, updated_at)
                        VALUES ($1, $2::jsonb, '1970-01-01'::timestamptz)
                        ON CONFLICT (tvdb_id) DO NOTHING
                    """, names_records)
                stats["names_saved"] = len(names_records)
                logger.info("  └─ Загружены имена сцены TheXEM для %d тайтлов", len(names_records))
    except Exception as exc:
        logger.warning("Ошибка при загрузке allNames TheXEM: %s", exc)

    # Step 2: Query havemap?origin=tvdb
    try:
        url_havemap = f"{XEM_API_BASE}/havemap?origin=tvdb"
        havemap_data = await fetch_json(session, url_havemap, headers=headers)
        if not havemap_data or havemap_data.get("result") != "success" or not isinstance(havemap_data.get("data"), list):
            logger.warning("Не удалось загрузить havemap с TheXEM")
            return stats

        xem_tvdb_ids = set()
        for item in havemap_data["data"]:
            parsed = _parse_safe_int(item)
            if parsed:
                xem_tvdb_ids.add(parsed)

        # Match against our database anime_mappings
        async with pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT tvdb_id, (ARRAY_AGG(anidb_id) FILTER (WHERE anidb_id IS NOT NULL))[1] AS anidb_id
                FROM anime_mappings
                WHERE tvdb_id IS NOT NULL AND media_type = 'tv'
                GROUP BY tvdb_id
            """)
            db_tvdb_map = {r["tvdb_id"]: r["anidb_id"] for r in rows}

        target_ids = [t for t in xem_tvdb_ids if t in db_tvdb_map]
        if not target_ids:
            logger.info("  └─ Нет совпадающих тайтлов для синхронизации эпизодов TheXEM.")
            return stats

        # Select target IDs that need refresh:
        # Prioritize shows never checked, flat names, then oldest updated
        async with pool.acquire() as conn:
            stale_rows = await conn.fetch("""
                SELECT t.tvdb_id
                FROM unnest($1::int[]) AS t(tvdb_id)
                LEFT JOIN xem_series s ON s.tvdb_id = t.tvdb_id
                WHERE s.tvdb_id IS NULL
                   OR s.updated_at < NOW() - INTERVAL '3 days'
                   OR jsonb_typeof(s.names->'all') = 'array'
                ORDER BY
                   CASE WHEN jsonb_typeof(s.names->'all') = 'array' THEN 0 ELSE 1 END,
                   s.updated_at ASC NULLS FIRST
                LIMIT $2
            """, target_ids, XEM_BATCH_LIMIT)
            shows_to_sync = [r["tvdb_id"] for r in stale_rows]

        logger.info(
            "  └─ Выбрано %d тайтлов TheXEM для обновления эпизодов (всего доступно %d, лимит пачки %d)",
            len(shows_to_sync), len(target_ids), XEM_BATCH_LIMIT,
        )

        sem = asyncio.Semaphore(4)

        async def fetch_xem_with_retry(url: str, max_retries: int = 3):
            for attempt in range(max_retries):
                try:
                    async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                        if resp.status == 200:
                            data = await resp.json(content_type=None)
                            if data and data.get("result") == "success":
                                return data.get("data")
                            return None
                        elif resp.status == 429:
                            await asyncio.sleep(1.0 + attempt * 0.5)
                        else:
                            return None
                except Exception:
                    if attempt < max_retries - 1:
                        await asyncio.sleep(0.5)
            return None

        async def sync_single_show(t_id: int):
            show_anidb_id = db_tvdb_map.get(t_id)
            async with sem:
                await asyncio.sleep(0.02)
                # 1. Fetch season names
                names_url = f"{XEM_API_BASE}/names?id={t_id}&origin=tvdb"
                names_data = await fetch_xem_with_retry(names_url)
                season_names_obj = names_data if isinstance(names_data, dict) and names_data else None

                # 2. Fetch episode mappings
                all_url = f"{XEM_API_BASE}/all?id={t_id}&origin=tvdb"
                all_data = await fetch_xem_with_retry(all_url)
                episodes_list = all_data if isinstance(all_data, list) else None

                if season_names_obj is not None:
                    names_json = json.dumps(season_names_obj)
                    async with pool.acquire() as conn:
                        await conn.execute("""
                            INSERT INTO xem_series (tvdb_id, anidb_id, names, updated_at)
                            VALUES ($1, $2, $3::jsonb, NOW())
                            ON CONFLICT (tvdb_id) DO UPDATE SET
                                anidb_id = COALESCE(EXCLUDED.anidb_id, xem_series.anidb_id),
                                names = EXCLUDED.names,
                                updated_at = NOW()
                        """, t_id, show_anidb_id, names_json)
                elif episodes_list is not None:
                    async with pool.acquire() as conn:
                        await conn.execute("""
                            INSERT INTO xem_series (tvdb_id, anidb_id, names, updated_at)
                            VALUES ($1, $2, '{}'::jsonb, NOW())
                            ON CONFLICT (tvdb_id) DO UPDATE SET
                                anidb_id = COALESCE(EXCLUDED.anidb_id, xem_series.anidb_id),
                                updated_at = NOW()
                        """, t_id, show_anidb_id)

                if episodes_list:
                    ep_records = []
                    for ep_item in episodes_list:
                        if not isinstance(ep_item, dict):
                            continue
                        tvdb_ep = ep_item.get("tvdb")
                        if not isinstance(tvdb_ep, dict):
                            continue
                        s_num = _parse_safe_int(tvdb_ep.get("season"))
                        e_num = _parse_safe_int(tvdb_ep.get("episode"))
                        if s_num is None or e_num is None:
                            continue
                        abs_num = _parse_safe_int(tvdb_ep.get("absolute"))

                        scene_ep = ep_item.get("scene") or {}
                        scene_s = _parse_safe_int(scene_ep.get("season")) if isinstance(scene_ep, dict) else None
                        scene_e = _parse_safe_int(scene_ep.get("episode")) if isinstance(scene_ep, dict) else None
                        scene_abs = _parse_safe_int(scene_ep.get("absolute")) if isinstance(scene_ep, dict) else None

                        anidb_ep = ep_item.get("anidb") or {}
                        anidb_s = _parse_safe_int(anidb_ep.get("season")) if isinstance(anidb_ep, dict) else None
                        anidb_e = _parse_safe_int(anidb_ep.get("episode")) if isinstance(anidb_ep, dict) else None
                        anidb_abs = _parse_safe_int(anidb_ep.get("absolute")) if isinstance(anidb_ep, dict) else None

                        ep_records.append((
                            t_id, s_num, e_num, abs_num,
                            scene_s, scene_e, scene_abs,
                            show_anidb_id, anidb_s, anidb_e, anidb_abs
                        ))

                    if ep_records:
                        async with pool.acquire() as conn:
                            await conn.executemany("""
                                INSERT INTO xem_episode_mappings (
                                    tvdb_id, season_number, episode_number, absolute_number,
                                    scene_season, scene_episode, scene_absolute,
                                    anidb_id, anidb_season, anidb_episode, anidb_absolute,
                                    updated_at
                                )
                                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, NOW())
                                ON CONFLICT (tvdb_id, season_number, episode_number) DO UPDATE SET
                                    absolute_number = COALESCE(EXCLUDED.absolute_number, xem_episode_mappings.absolute_number),
                                    scene_season = COALESCE(EXCLUDED.scene_season, xem_episode_mappings.scene_season),
                                    scene_episode = COALESCE(EXCLUDED.scene_episode, xem_episode_mappings.scene_episode),
                                    scene_absolute = COALESCE(EXCLUDED.scene_absolute, xem_episode_mappings.scene_absolute),
                                    anidb_id = COALESCE(EXCLUDED.anidb_id, xem_episode_mappings.anidb_id),
                                    anidb_season = COALESCE(EXCLUDED.anidb_season, xem_episode_mappings.anidb_season),
                                    anidb_episode = COALESCE(EXCLUDED.anidb_episode, xem_episode_mappings.anidb_episode),
                                    anidb_absolute = COALESCE(EXCLUDED.anidb_absolute, xem_episode_mappings.anidb_absolute),
                                    updated_at = NOW()
                            """, ep_records)
                        return len(ep_records)
                return 0

        results = await asyncio.gather(*(sync_single_show(t) for t in shows_to_sync), return_exceptions=True)
        for res in results:
            if isinstance(res, int) and res > 0:
                stats["episodes_saved"] += res
                stats["shows_processed"] += 1

        logger.info(
            "  └─ ✅ TheXEM синхронизация завершена: обработано тайтлов: %d, сохранено эпизодов: %d",
            stats["shows_processed"], stats["episodes_saved"],
        )
    except Exception as exc:
        logger.error("Ошибка при синхронизации эпизодов TheXEM: %s", exc)

    return stats



# ---------------- STEP 6: REFRESH RATINGS FOR RECENT RELEASES ----------------

# A released title keeps moving in TMDB for months: early scores are based on a
# handful of votes.  Rotate the whole first year after release, but spend more
# requests on the first weeks when the score changes fastest.  Ongoing TV is
# excluded here because refresh_ongoing_tv_shows() already rotates every active
# series by updated_at; otherwise those shows would compete for the same quota
# without improving their coverage.
RATING_REFRESH_QUEUE_SQL = """
    WITH candidates AS (
        SELECT id, media_type, popularity, title_ru, original_title, year,
               rating_checked_at, kp_id, kp_status, imdb_id, mapping_status,
               CASE
                   WHEN release_date::date >= CURRENT_DATE - INTERVAL '30 days' THEN 0
                   WHEN release_date::date >= CURRENT_DATE - INTERVAL '90 days' THEN 1
                   ELSE 2
               END AS tier
        FROM titles
        WHERE id > 0
          AND media_type IN ('movie', 'tv')
          AND tmdb_status IN ('done', 'ignored')
          AND release_date >= to_char(CURRENT_DATE - $1::int, 'YYYY-MM-DD')
          AND release_date <= to_char(CURRENT_DATE, 'YYYY-MM-DD')
          AND release_date ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
          AND release_date::date BETWEEN CURRENT_DATE - $1::int AND CURRENT_DATE
          AND NOT (
              media_type = 'tv'
              AND COALESCE(status, '') IN ('Returning Series', 'In Production', 'Post Production', 'Ongoing')
          )
    )
    SELECT id, media_type, title_ru, original_title, year, tier,
           kp_id, kp_status, imdb_id, mapping_status
    FROM candidates
    WHERE rating_checked_at IS NULL
       OR rating_checked_at <= NOW() - CASE tier
            WHEN 0 THEN INTERVAL '1 day'
            WHEN 1 THEN INTERVAL '7 days'
            ELSE INTERVAL '60 days'
          END
    ORDER BY tier, rating_checked_at ASC NULLS FIRST, popularity DESC NULLS LAST, id
    LIMIT $2;
"""

TMDB_RATING_UPDATE_SQL = """
    UPDATE titles SET
        rating_tmdb = $1::real,
        votes_tmdb = COALESCE($2::int, votes_tmdb),
        rating_checked_at = NOW(),
        updated_at = NOW()
    WHERE id = $3 AND media_type = $4
      AND (
          rating_tmdb IS DISTINCT FROM $1::real
          OR ($2::int IS NOT NULL AND votes_tmdb IS DISTINCT FROM $2::int)
      );
"""

KP_RATING_UPDATE_SQL = """
    UPDATE titles SET
        rating_kp = $1::real,
        votes_kp = COALESCE($2::int, votes_kp),
        rating_checked_at = NOW(),
        updated_at = NOW()
    WHERE id = $3 AND media_type = $4
      AND (
          rating_kp IS DISTINCT FROM $1::real
          OR ($2::int IS NOT NULL AND votes_kp IS DISTINCT FROM $2::int)
      );
"""

IMDB_RATING_UPDATE_SQL = """
    UPDATE titles SET
        rating_imdb = $1::real,
        votes_imdb = COALESCE($2::int, votes_imdb),
        rating_checked_at = NOW(),
        updated_at = NOW()
    WHERE id = $3 AND media_type = $4
      AND (
          rating_imdb IS DISTINCT FROM $1::real
          OR ($2::int IS NOT NULL AND votes_imdb IS DISTINCT FROM $2::int)
      );
"""

RATING_CHECKED_ONLY_SQL = """
    UPDATE titles SET rating_checked_at = NOW()
    WHERE id = $1 AND media_type = $2;
"""

EPISODE_RATING_QUEUE_SQL = """
    SELECT s.id AS season_id, s.tmdb_id, s.media_type, s.season_number,
           i.imdb_id, i.title_ru, i.title_en, i.original_title,
           i.imdb_status, i.mapping_status, i.mapping_conflict,
           ARRAY(
             SELECT a.alias
             FROM item_title_aliases a
             WHERE a.tmdb_id = s.tmdb_id AND a.media_type = s.media_type
           ) AS aliases,
           s.air_date, s.imdb_rating_checked_at
    FROM seasons s
    JOIN titles i ON i.id = s.tmdb_id AND i.media_type = s.media_type
    WHERE s.season_number > 0
      AND i.imdb_id ~ '^tt[0-9]{5,12}$'
      AND EXISTS (SELECT 1 FROM episodes e WHERE e.season_id = s.id)
      AND (
          s.imdb_rating_checked_at IS NULL
          OR s.imdb_rating_checked_at <= NOW() - CASE
              WHEN (
                  s.air_date ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
                  AND s.air_date::date >= CURRENT_DATE - 90
              ) OR i.status IN ('Returning Series', 'In Production', 'Post Production')
              THEN INTERVAL '7 days'
              ELSE INTERVAL '90 days'
          END
      )
    ORDER BY
      CASE WHEN (
          s.air_date ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
          AND s.air_date::date >= CURRENT_DATE - 90
      ) OR i.status IN ('Returning Series', 'In Production', 'Post Production')
      THEN 0 ELSE 1 END,
      s.imdb_rating_checked_at ASC NULLS FIRST,
      i.popularity DESC NULLS LAST,
      s.tmdb_id, s.season_number
    LIMIT $1;
"""

EPISODE_IMDB_RATING_UPDATE_SQL = """
    UPDATE episodes e
    SET rating_imdb = incoming.rating
    FROM unnest($1::int[], $2::real[]) AS incoming(episode_number, rating)
    WHERE e.season_id = $3
      AND e.episode_number = incoming.episode_number
      AND e.rating_imdb IS DISTINCT FROM incoming.rating;
"""

SEASON_IMDB_CHECKED_SQL = """
    UPDATE seasons
    SET imdb_rating_checked_at = NOW(),
        imdb_rating_status = $2::text,
        imdb_rating_reject_reason = CASE WHEN $2 = 'rejected' THEN $3::text ELSE NULL END
    WHERE id = $1;
"""


def parse_provider_rating(value: Any) -> Optional[float]:
    try:
        rating = float(value)
    except (TypeError, ValueError):
        return None
    return rating if 0 < rating <= 10 else None


def parse_provider_votes(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        votes = int(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    return votes if votes >= 0 else None


def external_imdb_id(data: Dict[str, Any]) -> str:
    external = data.get("external_ids")
    if isinstance(external, dict):
        value = external.get("imdb_id")
        if value:
            return str(value).strip()
    value = data.get("imdb_id")
    return str(value).strip() if value else ""


async def refresh_recent_release_ratings(pool: asyncpg.Pool, session: aiohttp.ClientSession) -> int:
    logger.info(
        "⭐ [7/7] Обновление рейтингов TMDB/KP/IMDb для вышедших за %s дней (батч %s)...",
        RATING_REFRESH_WINDOW_DAYS,
        RATING_REFRESH_BATCH_SIZE,
    )

    kp_enabled = RATING_REFRESH_KP and bool(KP_API_KEY)
    omdb_enabled = RATING_REFRESH_IMDB and bool(OMDB_API_KEY)
    if RATING_REFRESH_KP and not KP_API_KEY:
        logger.warning("  └─ KP_API_KEY не задан: обновление рейтингов Kinopoisk пропущено.")
    if RATING_REFRESH_IMDB and not OMDB_API_KEY:
        logger.info("  └─ OMDB_API_KEY не задан: IMDb обновляется только из ответов Kinopoisk.")
    if omdb_enabled and not await available_key(pool, "omdb", [OMDB_API_KEY]):
        logger.info("  └─ OMDb: ключ на cooldown (дневной лимит), обновление IMDb пропущено.")
        omdb_enabled = False

    async with pool.acquire() as conn:
        recent_items = await conn.fetch(
            RATING_REFRESH_QUEUE_SQL,
            RATING_REFRESH_WINDOW_DAYS,
            RATING_REFRESH_BATCH_SIZE,
        )

    if not recent_items:
        logger.info("  └─ Очередь рейтингов тайтлов пуста: всё свежее уже проверено.")

    tier_counts = Counter(item["tier"] for item in recent_items)
    kp_items = sum(
        1 for item in recent_items
        if item["kp_id"] and item["kp_status"] == "done"
        and item["mapping_status"] in (None, "verified")
    )
    imdb_items = sum(1 for item in recent_items if item["imdb_id"])
    logger.info(
        "  └─ В очереди %s тайтлов: 0–30д=%s, 31–90д=%s, 91–%sд=%s; с KP ID=%s, с IMDb ID в БД=%s.",
        len(recent_items),
        tier_counts.get(0, 0),
        tier_counts.get(1, 0),
        RATING_REFRESH_WINDOW_DAYS,
        tier_counts.get(2, 0),
        kp_items,
        imdb_items,
    )

    tmdb_sem = asyncio.Semaphore(RATING_REFRESH_CONCURRENCY)
    omdb_sem = asyncio.Semaphore(1)
    omdb_state = {
        "remaining": RATING_REFRESH_OMDB_LIMIT,
        "title_remaining": min(RATING_REFRESH_OMDB_TITLE_LIMIT, RATING_REFRESH_OMDB_LIMIT),
        "season_remaining": min(RATING_REFRESH_OMDB_SEASON_LIMIT, RATING_REFRESH_OMDB_LIMIT),
        "disabled": False,
    }
    kp_state = {"disabled": False}
    stats = Counter()

    async def mark_checked(tmdb_id: int, media_type: str) -> None:
        async with pool.acquire() as conn:
            await conn.execute(RATING_CHECKED_ONLY_SQL, tmdb_id, media_type)

    async def fetch_omdb_rating(imdb_id: str) -> Optional[Dict[str, Any]]:
        if not omdb_enabled or not imdb_id.startswith("tt"):
            return None
        async with omdb_sem:
            if (
                omdb_state["disabled"]
                or omdb_state["remaining"] <= 0
                or omdb_state["title_remaining"] <= 0
            ):
                stats["omdb_skipped"] += 1
                return None
            reservation = await reserve_request(
                pool, "omdb:worker", False, RATING_REFRESH_OMDB_LIMIT, 0,
            )
            if reservation != "ok":
                omdb_state["disabled"] = True
                stats["omdb_skipped"] += 1
                return None
            omdb_state["remaining"] -= 1
            omdb_state["title_remaining"] -= 1
            stats["omdb_requests"] += 1
            await asyncio.sleep(1.0 / RATING_REFRESH_OMDB_RPS)
            data, status, _ = await fetch_json_meta(
                session,
                f"{OMDB_API_BASE}/",
                params={"apikey": OMDB_API_KEY, "i": imdb_id},
            )

        if status in (401, 402, 403, 429):
            await mark_key_exhausted(
                pool, "omdb", OMDB_API_KEY, OMDB_COOLDOWN_MINUTES * 60,
            )
            omdb_state["disabled"] = True
            stats["omdb_failed"] += 1
            return None
        if status != 200 or not isinstance(data, dict):
            stats["omdb_failed"] += 1
            return None
        if str(data.get("Response", "")).lower() == "false":
            error = str(data.get("Error") or "").lower()
            if "limit" in error or "invalid api key" in error or "invalid key" in error:
                await mark_key_exhausted(
                    pool, "omdb", OMDB_API_KEY, OMDB_COOLDOWN_MINUTES * 60,
                )
                omdb_state["disabled"] = True
            stats["omdb_not_found"] += 1
            return None

        rating = parse_provider_rating(data.get("imdbRating"))
        votes = parse_provider_votes(data.get("imdbVotes"))
        if rating is None:
            stats["omdb_not_found"] += 1
            return None
        stats["omdb_ok"] += 1
        return {"rating": rating, "votes": votes}

    async def store_title_alias(item, alias: str) -> None:
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO item_title_aliases (tmdb_id, media_type, alias, source)
                VALUES ($1, $2, $3, 'omdb')
                ON CONFLICT DO NOTHING
                """,
                item["tmdb_id"], item["media_type"], alias,
            )

    async def fetch_omdb_season(item) -> Optional[Dict[str, Any]]:
        if not omdb_enabled or not RATING_REFRESH_IMDB:
            return None
        async with omdb_sem:
            if (
                omdb_state["disabled"]
                or omdb_state["remaining"] <= 0
                or omdb_state["season_remaining"] <= 0
            ):
                stats["omdb_season_skipped"] += 1
                return None
            reservation = await reserve_request(
                pool, "omdb:worker", False, RATING_REFRESH_OMDB_LIMIT, 0,
            )
            if reservation != "ok":
                omdb_state["disabled"] = True
                stats["omdb_season_skipped"] += 1
                return None
            omdb_state["remaining"] -= 1
            omdb_state["season_remaining"] -= 1
            stats["omdb_season_requests"] += 1
            await asyncio.sleep(1.0 / RATING_REFRESH_OMDB_RPS)
            data, status, _ = await fetch_json_meta(
                session,
                f"{OMDB_API_BASE}/",
                params={
                    "apikey": OMDB_API_KEY,
                    "i": item["imdb_id"],
                    "Season": str(item["season_number"]),
                },
            )

        if status in (401, 402, 403, 429):
            await mark_key_exhausted(
                pool, "omdb", OMDB_API_KEY, OMDB_COOLDOWN_MINUTES * 60,
            )
            omdb_state["disabled"] = True
            stats["omdb_season_failed"] += 1
            return None
        if status != 200 or not isinstance(data, dict):
            stats["omdb_season_failed"] += 1
            return None
        if str(data.get("Response", "")).lower() == "false":
            error = str(data.get("Error") or "").lower()
            if "limit" in error or "invalid api key" in error or "invalid key" in error:
                await mark_key_exhausted(
                    pool, "omdb", OMDB_API_KEY, OMDB_COOLDOWN_MINUTES * 60,
                )
                omdb_state["disabled"] = True
                stats["omdb_season_failed"] += 1
                return None
            stats["omdb_season_not_found"] += 1
            return {"status": "not_found", "reason": "response_false"}

        title_candidates = [
            item["title_en"], item["original_title"], item["title_ru"],
            *(item["aliases"] or []),
        ]
        title_candidates = [value for value in title_candidates if value]
        parse_status, ratings, reason = parse_omdb_season(
            data,
            season_number=int(item["season_number"]),
            title_candidates=title_candidates,
        )
        if parse_status == "rejected" and reason == "title_mismatch":
            omdb_title = str(data.get("Title") or "").strip()
            mapping_ok = (
                item["mapping_status"] in (None, "", "verified")
                and not item["mapping_conflict"]
            )
            # IMDb often uses an English title for a non-English series.  For
            # an already verified IMDb ID this is a localization alias, not a
            # wrong mapping; remember it and retry the same payload.
            if (
                omdb_title
                and omdb_title not in title_candidates
                and item["imdb_status"] == "done"
                and mapping_ok
            ):
                await store_title_alias(item, omdb_title)
                parse_status, ratings, reason = parse_omdb_season(
                    data,
                    season_number=int(item["season_number"]),
                    title_candidates=[*title_candidates, omdb_title],
                )
                if parse_status == "ok":
                    stats["omdb_season_aliases"] += 1
                    logger.info(
                        "OMDb alias learned for %s/%s: %r",
                        item["media_type"], item["tmdb_id"], omdb_title,
                    )
        if parse_status == "rejected":
            stats["omdb_season_rejected"] += 1
            return {"status": "rejected", "reason": reason}
        if parse_status == "not_found":
            stats["omdb_season_not_found"] += 1
            return {"status": "not_found", "reason": reason}
        stats["omdb_season_ok"] += 1
        return {"status": "ok", "ratings": ratings}

    async def refresh_episode_ratings():
        if not omdb_enabled or RATING_REFRESH_OMDB_SEASON_LIMIT <= 0:
            return
        async with pool.acquire() as conn:
            season_rows = await conn.fetch(
                EPISODE_RATING_QUEUE_SQL, RATING_REFRESH_OMDB_SEASON_LIMIT
            )
        if not season_rows:
            logger.info("  └─ Очередь рейтингов серий пуста: всё свежее уже проверено.")
            return

        logger.info(
            "  └─ OMDb сезоны: в очереди %s, лимит %s, общий лимит OMDb %s.",
            len(season_rows),
            RATING_REFRESH_OMDB_SEASON_LIMIT,
            RATING_REFRESH_OMDB_LIMIT,
        )
        reject_reasons = Counter()
        for season in season_rows:
            if (
                omdb_state["disabled"]
                or omdb_state["remaining"] <= 0
                or omdb_state["season_remaining"] <= 0
            ):
                break

            payload = await fetch_omdb_season(season)
            if payload is None:
                # Transient OMDb error: leave the checked timestamp untouched.
                continue

            status = payload.get("status") or "not_found"
            reason = payload.get("reason")
            if status == "rejected":
                stats["seasons_rejected"] += 1
                reject_reasons[reason or "unknown"] += 1

            ratings = payload.get("ratings") or {}
            async with pool.acquire() as conn:
                async with conn.transaction():
                    if ratings:
                        episode_numbers = list(ratings.keys())
                        rating_values = [ratings[number] for number in episode_numbers]
                        result = await conn.execute(
                            EPISODE_IMDB_RATING_UPDATE_SQL,
                            episode_numbers,
                            rating_values,
                            season["season_id"],
                        )
                        try:
                            stats["episodes_imdb_updated"] += int(result.split()[-1])
                        except (IndexError, ValueError):
                            pass
                    await conn.execute(
                        SEASON_IMDB_CHECKED_SQL,
                        season["season_id"],
                        status,
                        reason,
                    )
            stats["seasons_checked"] += 1

        if reject_reasons:
            logger.info(
                "  └─ OMDb отклонённые сезоны: %s.",
                ", ".join(
                    f"{reason}={count}" for reason, count in sorted(reject_reasons.items())
                ),
            )

    async def update_single_rating(item):
        tmdb_id = item["id"]
        media_type = item["media_type"]
        url = f"{TMDB_API_BASE}/{media_type}/{tmdb_id}"
        append = "external_ids,release_dates,similar,recommendations" if media_type == "movie" else "external_ids,similar,recommendations"

        async with tmdb_sem:
            data, status, _ = await fetch_json_meta(
                session,
                url,
                params={"api_key": TMDB_API_KEY, "append_to_response": append},
                proxy=TMDB_PROXY,
            )

        if status == 404:
            # A deleted/merged TMDB record will never produce a rating.
            # Mark it checked so it cannot occupy the front of the queue
            # on every run; its normal age-based interval will retry it.
            await mark_checked(tmdb_id, media_type)
            stats["tmdb_not_found"] += 1
            return
        if status != 200 or not isinstance(data, dict):
            # Transient error (timeout, 429, 5xx): leave rating_checked_at
            # untouched so the next daily run retries the title.
            stats["failed"] += 1
            return

        try:
            vote_avg = float(data["vote_average"]) if data.get("vote_average") is not None else None
            vote_cnt = int(data["vote_count"]) if data.get("vote_count") is not None else None
        except (TypeError, ValueError):
            vote_avg = None
            vote_cnt = None
        if vote_avg is None:
            stats["failed"] += 1
            return
        if vote_cnt is not None and vote_cnt < 0:
            vote_cnt = None

        kp_rating = kp_votes = imdb_rating = imdb_votes = None
        kp_id = item["kp_id"]
        kp_status = item["kp_status"]
        mapping_ok = item["mapping_status"] in (None, "verified")

        if (
            kp_enabled
            and kp_id
            and kp_id > 0
            and kp_status == "done"
            and mapping_ok
        ):
            if kp_state["disabled"]:
                stats["kp_skipped"] += 1
            else:
                details, kp_status_code = await fetch_daily_kp_json(
                    pool, session, f"/api/v2.2/films/{int(kp_id)}", int(kp_id)
                )
                if kp_status_code == 429:
                    # A single burst can trip the provider limit.  Retry once
                    # before disabling Kinopoisk refresh for the rest of the run.
                    await asyncio.sleep(2.0)
                    details, kp_status_code = await fetch_daily_kp_json(
                        pool, session, f"/api/v2.2/films/{int(kp_id)}", int(kp_id)
                    )
                if isinstance(details, dict):
                    valid, reason = validate_kp_details(
                        details,
                        media_type,
                        item["imdb_id"],
                        item["year"],
                        item["title_ru"],
                        item["original_title"],
                        runtime=item.get("runtime"),
                    )
                    if not valid:
                        stats["kp_rejected"] += 1
                        logger.debug(
                            "KP rating refresh rejected for %s/%s kp=%s: %s",
                            media_type, tmdb_id, kp_id, reason,
                        )
                    else:
                        kp_rating = parse_provider_rating(details.get("ratingKinopoisk"))
                        kp_votes = parse_provider_votes(details.get("ratingKinopoiskVoteCount"))
                        if RATING_REFRESH_IMDB:
                            imdb_rating = parse_provider_rating(details.get("ratingImdb"))
                            imdb_votes = parse_provider_votes(details.get("ratingImdbVoteCount"))
                        stats["kp_ok"] += 1
                elif kp_status_code == 404:
                    stats["kp_not_found"] += 1
                else:
                    if kp_status_code in (401, 402, 403, 429):
                        kp_state["disabled"] = True
                    stats["kp_failed"] += 1

        omdb_payload = None
        if RATING_REFRESH_IMDB and imdb_rating is None and mapping_ok:
            imdb_id = (item["imdb_id"] or "").strip() or external_imdb_id(data)
            if imdb_id:
                omdb_payload = await fetch_omdb_rating(imdb_id)
                if omdb_payload:
                    imdb_rating = omdb_payload["rating"]
                    imdb_votes = omdb_payload["votes"]

        if kp_rating is None:
            kp_votes = None
        if imdb_rating is None:
            imdb_votes = None

        tmdb_changed = kp_changed = imdb_changed = False
        async with pool.acquire() as conn:
            async with conn.transaction():
                # A zero TMDB vote average means "no rating yet".  Never
                # replace an existing positive score with it, and ignore
                # out-of-range provider values.
                if 0 < vote_avg <= 10:
                    result = await conn.execute(
                        TMDB_RATING_UPDATE_SQL, vote_avg, vote_cnt, tmdb_id, media_type
                    )
                    tmdb_changed = result == "UPDATE 1"

                if kp_rating is not None:
                    result = await conn.execute(
                        KP_RATING_UPDATE_SQL, kp_rating, kp_votes, tmdb_id, media_type
                    )
                    kp_changed = result == "UPDATE 1"

                if imdb_rating is not None:
                    result = await conn.execute(
                        IMDB_RATING_UPDATE_SQL, imdb_rating, imdb_votes, tmdb_id, media_type
                    )
                    imdb_changed = result == "UPDATE 1"

                await update_tmdb_release_dates(conn, tmdb_id, media_type, data)
                await update_tmdb_extras(conn, tmdb_id, media_type, data)
                await update_tmdb_links(conn, tmdb_id, media_type, data)

                if not (tmdb_changed or kp_changed or imdb_changed):
                    await conn.execute(RATING_CHECKED_ONLY_SQL, tmdb_id, media_type)
                    stats["unchanged"] += 1

        if tmdb_changed:
            stats["tmdb_changed"] += 1
        if kp_changed:
            stats["kp_changed"] += 1
        if imdb_changed:
            stats["imdb_changed"] += 1

    async def guarded_update(item):
        try:
            await update_single_rating(item)
        except Exception as exc:  # noqa: BLE001
            stats["failed"] += 1
            logger.warning(
                "Ошибка обновления рейтинга для %s/%s: %s",
                item["media_type"], item["id"], exc,
            )

    await asyncio.gather(*(guarded_update(item) for item in recent_items))

    await refresh_episode_ratings()

    logger.info(
        "  └─ ✅ Рейтинги: TMDB изменено %s, KP изменено %s, IMDb изменено %s; "
        "без изменений %s, TMDB 404 %s, ошибок %s.",
        stats["tmdb_changed"],
        stats["kp_changed"],
        stats["imdb_changed"],
        stats["unchanged"],
        stats["tmdb_not_found"],
        stats["failed"],
    )
    if kp_enabled:
        logger.info(
            "  └─ Kinopoisk: успешно %s, отклонено валидацией %s, 404 %s, ошибок %s, пропущено %s.",
            stats["kp_ok"],
            stats["kp_rejected"],
            stats["kp_not_found"],
            stats["kp_failed"],
            stats["kp_skipped"],
        )
    if omdb_enabled:
        logger.info(
            "  └─ OMDb by-ID: запросов %s, успешно %s, не найдено %s, ошибок %s, пропущено %s "
            "(бюджет тайтлов %s, общий %s/запуск).",
            stats["omdb_requests"],
            stats["omdb_ok"],
            stats["omdb_not_found"],
            stats["omdb_failed"],
            stats["omdb_skipped"],
            RATING_REFRESH_OMDB_TITLE_LIMIT,
            RATING_REFRESH_OMDB_LIMIT,
        )
        logger.info(
            "  └─ OMDb сезоны: запросов %s, ok %s, not found %s, отклонено %s, alias %s, ошибок %s, "
            "пропущено %s; проверено сезонов %s (rejected %s), обновлено серий %s "
            "(бюджет сезонов %s, общий %s/запуск).",
            stats["omdb_season_requests"],
            stats["omdb_season_ok"],
            stats["omdb_season_not_found"],
            stats["omdb_season_rejected"],
            stats["omdb_season_aliases"],
            stats["omdb_season_failed"],
            stats["omdb_season_skipped"],
            stats["seasons_checked"],
            stats["seasons_rejected"],
            stats["episodes_imdb_updated"],
            RATING_REFRESH_OMDB_SEASON_LIMIT,
            RATING_REFRESH_OMDB_LIMIT,
        )
    return stats["tmdb_changed"] + stats["kp_changed"] + stats["imdb_changed"]

# ---------------- MAIN RUNNER ----------------

def validate_configuration():
    missing = [name for name, value in {
        "DB_PASSWORD": DB_PASSWORD,
        "TMDB_API_KEY": TMDB_API_KEY,
        "APBUGALL_TOKEN": APBUGALL_TOKEN,
        "INTRODB_API_KEY": INTRODB_API_KEY,
        "MAL_CLIENT_ID": MAL_CLIENT_ID,
    }.items() if not value]
    if missing:
        raise RuntimeError(f"Missing required environment variables: {', '.join(missing)}")


async def run_update():
    validate_configuration()
    logger.info("=========================================================================")
    logger.info("🚀 ЗАПУСК ЕЖЕДНЕВНОГО СКРИПТА ОБНОВЛЕНИЯ И ДОБАВЛЕНИЯ НОВИНОК")
    logger.info("=========================================================================")
    start_time = time.monotonic()

    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD, database=DB_NAME,
        min_size=2, max_size=10
    )
    if SYNC_ENABLED and SYNC_TARGET_URL and SYNC_API_KEY:
        await ensure_sync_tracking(pool)
    else:
        if SYNC_ENABLED:
            logger.warning("🔁 Синхронизация включена, но SYNC_TARGET_URL/SYNC_API_KEY не заданы; захват изменений отключён.")
        else:
            logger.info("🔁 Синхронизация отключена (SYNC_ENABLED=false); очередь изменений не пополняется.")
        await disable_sync_tracking(pool)

    lock_connection = await pool.acquire()
    try:
        locked = await lock_connection.fetchval(
            "SELECT pg_try_advisory_lock(hashtext($1))", UPDATER_JOB_NAME
        )
        if not locked:
            logger.warning("Другой Daily Update уже выполняется; повторный запуск пропущен.")
            return False

        async with aiohttp.ClientSession() as session:
            # 1. Общие новинки и мировые релизы берём из TMDB
            await discover_new_tmdb_titles(pool, session)

            # 2. До остальных провайдеров обновляем TMDB-статусы, сезоны, серии и описания
            await refresh_ongoing_tv_shows(pool, session)

            # 3. Затем дополняем базу последними публикациями каталога Apbugall
            await sync_recent_apbugall_releases(pool, session)

            # 4. Повторный поиск отсутствующих IMDb/KP ID по TMDB ID
            await refresh_missing_apbugall_ids(pool, session)

            # 5. Обогащение всех свежих KP ID через Kinopoisk API
            await enrich_all_pending_kp_items(pool, session)

            # 6. Тайминги IntroDB
            await sync_new_introdb_timestamps(pool, session)

            # 6b. SkipDB: фоновый API-sync по приоритетной очереди
            if ENABLE_SKIPDB_API_SYNC:
                try:
                    await sync_skipdb_api(pool, session)
                    await record_job_run("skipdb-api-sync", "succeeded")
                except Exception as cause:  # noqa: BLE001
                    await record_job_run("skipdb-api-sync", "failed", str(cause)[:500])
                    logger.warning("SkipDB API sync failed, daily run continues: %s", cause)

            # 6c. AniSkip: недельный CSV-дамп (проверка по SHA-256)
            if ENABLE_ANISKIP_DUMP:
                try:
                    await sync_aniskip_dump(pool, session)
                    await record_job_run("aniskip-dump", "succeeded")
                except Exception as cause:  # noqa: BLE001
                    await record_job_run("aniskip-dump", "failed", str(cause)[:500])
                    logger.warning("AniSkip dump sync failed, daily run continues: %s", cause)

            # 7. ID и полные данные новых аниме (Shikimori RU + MAL EN)
            await enrich_new_anime(pool, session)
            await enrich_shikimori_russian(pool, session)

            # 8. Синхронизация маппингов аниме TMDB ⟷ MAL (AniBridge + Fribb), филлеров и TheXEM
            await sync_anime_mappings(pool, session)
            await sync_anime_fillers(pool, session)
            await sync_xem_mappings(pool, session)

            # 9. Обновление рейтингов новинок последних 60 дней
            await refresh_recent_release_ratings(pool, session)
            await sync_database(pool, session)
    finally:
        await lock_connection.execute(
            "SELECT pg_advisory_unlock(hashtext($1))", UPDATER_JOB_NAME
        )
        await pool.release(lock_connection)
        await pool.close()

    elapsed = time.monotonic() - start_time
    logger.info(f"✨ ЕЖЕДНЕВНОЕ ОБНОВЛЕНИЕ БАЗЫ ЗАВЕРШЕНО ЗА {int(elapsed)} СЕКУНД!")
    logger.info("=========================================================================\n")
    return True


async def run_full_apbugall_only():
    """One-shot backfill; deliberately does not run the daily update pipeline."""
    validate_configuration()
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD, database=DB_NAME,
        min_size=2, max_size=10,
    )
    lock_connection = await pool.acquire()
    try:
        locked = await lock_connection.fetchval(
            "SELECT pg_try_advisory_lock(hashtext($1))", UPDATER_JOB_NAME
        )
        if not locked:
            raise RuntimeError("Daily Update или другой полный импорт уже выполняется")
        async with aiohttp.ClientSession() as session:
            await sync_full_apbugall_catalog(pool, session, APBUGALL_FULL_SCAN_PAGES)
            await enrich_all_pending_kp_items(pool, session, only_kp_only=True)
    finally:
        await lock_connection.execute(
            "SELECT pg_advisory_unlock(hashtext($1))", UPDATER_JOB_NAME
        )
        await pool.release(lock_connection)
        await pool.close()


async def run_kp_only_enrichment():
    """Enrich KP-only rows already imported by a previous catalog scan."""
    validate_configuration()
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD, database=DB_NAME,
        min_size=2, max_size=10,
    )
    lock_connection = await pool.acquire()
    try:
        locked = await lock_connection.fetchval(
            "SELECT pg_try_advisory_lock(hashtext($1))", UPDATER_JOB_NAME
        )
        if not locked:
            raise RuntimeError("Daily Update или другой полный импорт уже выполняется")
        async with aiohttp.ClientSession() as session:
            await enrich_all_pending_kp_items(pool, session, only_kp_only=True)
    finally:
        await lock_connection.execute(
            "SELECT pg_advisory_unlock(hashtext($1))", UPDATER_JOB_NAME
        )
        await pool.release(lock_connection)
        await pool.close()


async def run_pending_kp_enrichment():
    """Enrich every pending KP mapping without running the full daily update."""
    validate_configuration()
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD, database=DB_NAME,
        min_size=2, max_size=10,
    )
    lock_connection = await pool.acquire()
    try:
        locked = await lock_connection.fetchval(
            "SELECT pg_try_advisory_lock(hashtext($1))", UPDATER_JOB_NAME
        )
        if not locked:
            raise RuntimeError("Daily Update или другой полный импорт уже выполняется")
        async with aiohttp.ClientSession() as session:
            await enrich_all_pending_kp_items(pool, session, only_kp_only=False)
    finally:
        await lock_connection.execute(
            "SELECT pg_advisory_unlock(hashtext($1))", UPDATER_JOB_NAME
        )
        await pool.release(lock_connection)
        await pool.close()


async def run_sync_only():
    if not SYNC_ENABLED:
        logger.info("🔁 Синхронизация отключена (SYNC_ENABLED=false).")
        return
    if not SYNC_API_KEY:
        logger.info("🔁 Синхронизация пропущена: SYNC_API_KEY не задан или пуст.")
        return
    if not SYNC_TARGET_URL:
        logger.info("🔁 Синхронизация пропущена: SYNC_TARGET_URL не задан или пуст.")
        return
    if not DB_PASSWORD:
        raise RuntimeError("DB_PASSWORD is required for --sync")
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD, database=DB_NAME,
        min_size=2, max_size=10,
    )
    try:
        async with aiohttp.ClientSession() as session:
            await sync_database(pool, session)
    finally:
        await pool.close()


async def run_anime_mappings_only():
    validate_configuration()
    logger.info("Запуск изолированной синхронизации маппингов аниме (AniBridge + Fribb + TheXEM + Fillers)...")
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD, database=DB_NAME,
        min_size=2, max_size=5
    )
    try:
        async with aiohttp.ClientSession() as session:
            await sync_anime_mappings(pool, session)
            await sync_anime_fillers(pool, session)
            await sync_xem_mappings(pool, session)
    finally:
        await pool.close()


async def run_fillers_sync_only():
    validate_configuration()
    logger.info("Запуск изолированной синхронизации филлеров AnimeFillerList...")
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD, database=DB_NAME,
        min_size=2, max_size=5
    )
    try:
        async with aiohttp.ClientSession() as session:
            await sync_anime_fillers(pool, session)
    finally:
        await pool.close()


async def run_shikimori_enrich_only():
    validate_configuration()
    logger.info("Запуск изолированного обогащения Shikimori (RU)...")
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD, database=DB_NAME,
        min_size=2, max_size=5
    )
    try:
        async with aiohttp.ClientSession() as session:
            await enrich_shikimori_russian(pool, session, limit=500)
    finally:
        await pool.close()


async def run_xem_sync_only():
    validate_configuration()
    logger.info("Запуск изолированной синхронизации TheXEM маппингов...")
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD, database=DB_NAME,
        min_size=2, max_size=5
    )
    try:
        async with aiohttp.ClientSession() as session:
            await sync_xem_mappings(pool, session)
    finally:
        await pool.close()


async def run_skipdb_seed_only():
    validate_configuration()
    logger.info("Запуск первичного импорта полного дампа SkipDB...")
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD, database=DB_NAME,
        min_size=2, max_size=5
    )
    try:
        async with aiohttp.ClientSession() as session:
            await seed_skipdb_dump(pool, session)
    finally:
        await pool.close()


async def run_skipdb_sync_only():
    validate_configuration()
    logger.info("Запуск фонового API-sync SkipDB...")
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD, database=DB_NAME,
        min_size=2, max_size=5
    )
    try:
        async with aiohttp.ClientSession() as session:
            await sync_skipdb_api(pool, session)
    finally:
        await pool.close()


async def run_aniskip_dump_only():
    validate_configuration()
    logger.info("Запуск импорта дампа AniSkip...")
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD, database=DB_NAME,
        min_size=2, max_size=5
    )
    try:
        async with aiohttp.ClientSession() as session:
            await sync_aniskip_dump(pool, session)
    finally:
        await pool.close()


def scheduler_settings():
    try:
        scheduler_zone = ZoneInfo(UPDATER_TIMEZONE)
    except ZoneInfoNotFoundError as cause:
        raise RuntimeError(f"Unknown UPDATER_TIMEZONE: {UPDATER_TIMEZONE}") from cause
    try:
        hour, minute = (int(part) for part in UPDATER_RUN_AT.split(":", 1))
        if not 0 <= hour <= 23 or not 0 <= minute <= 59:
            raise ValueError
    except ValueError as cause:
        raise RuntimeError("UPDATER_RUN_AT must use 24-hour HH:MM format") from cause
    return scheduler_zone, hour, minute


async def already_succeeded_today(run_date):
    connection = await asyncpg.connect(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
    )
    try:
        return await connection.fetchval(
            """SELECT EXISTS (
                 SELECT 1 FROM scheduled_job_runs
                 WHERE job_name=$1 AND run_date=$2 AND status='succeeded'
               )""",
            UPDATER_JOB_NAME, run_date,
        )
    finally:
        await connection.close()


async def save_run_status(run_date, status, error_message=None):
    connection = await asyncpg.connect(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
    )
    try:
        await connection.execute(
            """INSERT INTO scheduled_job_runs
                 (job_name,run_date,status,started_at,finished_at,error_message)
               VALUES ($1,$2,$3,NOW(),CASE WHEN $3='running' THEN NULL ELSE NOW() END,$4)
               ON CONFLICT (job_name,run_date) DO UPDATE SET
                 status=EXCLUDED.status,
                 started_at=CASE WHEN EXCLUDED.status='running' THEN NOW() ELSE scheduled_job_runs.started_at END,
                 finished_at=EXCLUDED.finished_at,
                 error_message=EXCLUDED.error_message""",
            UPDATER_JOB_NAME, run_date, status, error_message,
        )
    finally:
        await connection.close()


async def record_job_run(job_name: str, status: str, error_message: Optional[str] = None):
    """Records an auxiliary import/sync step without failing the daily job."""
    connection = await asyncpg.connect(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD, database=DB_NAME
    )
    try:
        await connection.execute(
            """INSERT INTO scheduled_job_runs
                 (job_name,run_date,status,started_at,finished_at,error_message)
               VALUES ($1, CURRENT_DATE, $2, NOW(),
                       CASE WHEN $2='running' THEN NULL ELSE NOW() END, $3)
               ON CONFLICT (job_name,run_date) DO UPDATE SET
                 status=EXCLUDED.status,
                 started_at=CASE WHEN EXCLUDED.status='running' THEN NOW() ELSE scheduled_job_runs.started_at END,
                 finished_at=EXCLUDED.finished_at,
                 error_message=EXCLUDED.error_message""",
            job_name, status, error_message,
        )
    finally:
        await connection.close()


async def daemon():
    validate_configuration()
    scheduler_zone, hour, minute = scheduler_settings()
    logger.info(
        "Daily Update scheduler active: %s at %s (%s)",
        UPDATER_RUN_AT, UPDATER_TIMEZONE, UPDATER_JOB_NAME,
    )
    daily_retry_count = 0
    last_attempt_date = None

    while True:
        now = datetime.now(scheduler_zone)
        today = now.date()
        if today != last_attempt_date:
            last_attempt_date = today
            daily_retry_count = 0

        scheduled_today = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if now >= scheduled_today and not await already_succeeded_today(today):
            if daily_retry_count >= 2:
                logger.error(
                    "Достигнут лимит попыток (2) на сегодня (%s); ожидание следующего дня.",
                    today,
                )
            else:
                daily_retry_count += 1
                await save_run_status(today, "running")
                try:
                    completed = await run_update()
                    if completed:
                        await save_run_status(today, "succeeded")
                        daily_retry_count = 0
                except Exception as cause:
                    logger.exception("Daily Update failed (попытка %s); повтор через %s мин.", daily_retry_count, UPDATER_RETRY_MINUTES)
                    await save_run_status(today, "failed", str(cause)[:2000])
                    if daily_retry_count < 2:
                        await asyncio.sleep(max(1, UPDATER_RETRY_MINUTES) * 60)
                        continue

        now = datetime.now(scheduler_zone)
        next_run = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if next_run <= now:
            next_run += timedelta(days=1)
        delay = max(1, (next_run.astimezone(timezone.utc) - datetime.now(timezone.utc)).total_seconds())
        logger.info("Следующий Daily Update: %s", next_run.isoformat())
        await asyncio.sleep(delay)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Daily database updater")
    parser.add_argument("--daemon", action="store_true", help="Run every day inside the Docker service")
    parser.add_argument("--once", action="store_true", help="Run once and exit")
    parser.add_argument("--full-apbugall-only", action="store_true", help="One-shot Apbugall backfill; skip all daily-update steps")
    parser.add_argument("--enrich-kp-only", action="store_true", help="Enrich already imported KP-only records without rescanning the catalog")
    parser.add_argument("--enrich-pending-kp-only", action="store_true", help="Validate and enrich all pending KP mappings without a full update")
    parser.add_argument("--sync-anime-mappings-only", action="store_true", help="Sync TMDB <-> MAL anime mappings from AniBridge and Fribb")
    parser.add_argument("--sync-fillers-only", action="store_true", help="Sync only anime filler status from AnimeFillerList")
    parser.add_argument("--enrich-shikimori-only", action="store_true", help="Enrich missing Russian titles and descriptions from Shikimori")
    parser.add_argument("--sync-xem-only", action="store_true", help="Sync only TheXEM scene and episode mappings")
    parser.add_argument("--skipdb-seed", action="store_true", help="Import the full approved SkipDB dump once")
    parser.add_argument("--skipdb-sync-only", action="store_true", help="Run only the SkipDB API sync queue")
    parser.add_argument("--aniskip-dump-only", action="store_true", help="Import the public AniSkip CSV dump")
    parser.add_argument("--sync", action="store_true", help="Synchronize the current database with SYNC_TARGET_URL")
    arguments = parser.parse_args()
    if arguments.sync:
        asyncio.run(run_sync_only())
    elif arguments.skipdb_seed:
        asyncio.run(run_skipdb_seed_only())
    elif arguments.skipdb_sync_only:
        asyncio.run(run_skipdb_sync_only())
    elif arguments.aniskip_dump_only:
        asyncio.run(run_aniskip_dump_only())
    elif arguments.sync_anime_mappings_only:
        asyncio.run(run_anime_mappings_only())
    elif arguments.sync_fillers_only:
        asyncio.run(run_fillers_sync_only())
    elif arguments.enrich_shikimori_only:
        asyncio.run(run_shikimori_enrich_only())
    elif arguments.sync_xem_only:
        asyncio.run(run_xem_sync_only())
    elif arguments.full_apbugall_only:
        asyncio.run(run_full_apbugall_only())
    elif arguments.enrich_kp_only:
        asyncio.run(run_kp_only_enrichment())
    elif arguments.enrich_pending_kp_only:
        asyncio.run(run_pending_kp_enrichment())
    else:
        asyncio.run(daemon() if arguments.daemon and not arguments.once else run_update())
