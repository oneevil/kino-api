#!/usr/bin/env python3
"""Move KP ids from hidden Apbugall technical rows to the best TMDB row.

A negative row ``id = -kp_id`` is an Apbugall artifact.  When a positive TMDB
row with the same type/title/year exists and has no KP id, the negative row is
not useful: move its KP id, images and description to the positive card and
mark the negative as a duplicate.  Dry-run by default.

Before that, every negative row is looked up on TMDB (by its IMDb id, else by
title + year) and the found card is remembered in kp_tmdb_links.  Such pairs
are merged first, so a title spelled differently on TMDB ("Молодожены" /
"Молодожёны", no Russian title at all) no longer blocks the merge.  A found
card missing from the catalog is queued as pending for the daily updater.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import os
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiohttp
import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from imdb_dataset import next_run_at  # noqa: E402
from kp_audit_worker import fetch_kp  # noqa: E402
from mapping_validation import normalize_title, titles_match, validate_kp_details  # noqa: E402
from provider_quota import (  # noqa: E402
    KP_LOCK_NAME,
    KpBudgetExhausted,
    acquire_provider_lock,
    release_provider_lock,
)
from merge_kp_duplicates import merge_one  # noqa: E402

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]

RUN_AT = os.environ["KP_ORPHAN_RUN_AT"]
TIMEZONE = os.environ["KP_ORPHAN_TIMEZONE"]
DAILY_LIMIT = max(1, int(os.environ["KP_ORPHAN_LIMIT"]))
DAILY_REPORT = os.environ["KP_ORPHAN_REPORT"]

TMDB_API_KEY = (os.environ.get("TMDB_API_KEY") or "").strip()
TMDB_API_BASE = (os.environ.get("TMDB_API_BASE") or "https://api.themoviedb.org/3").rstrip("/")
TMDB_PROXY = (os.environ.get("TMDB_PROXY") or "").strip() or None
TMDB_LIMIT = max(0, int(os.environ.get("KP_ORPHAN_TMDB_LIMIT") or 6000))
TMDB_RPS = max(1.0, float(os.environ.get("KP_ORPHAN_TMDB_RPS") or 10))
TMDB_RECHECK_DAYS = max(1, int(os.environ.get("KP_ORPHAN_TMDB_RECHECK_DAYS") or 14))

# Kinopoisk-only rows to look up on TMDB: never checked first (fresh KP
# imports), then misses whose last check is old enough.
LINK_ROWS_SQL = """
SELECT t.id, t.media_type, t.kp_id, t.imdb_id, t.title_ru, t.original_title,
       t.title_en, t.year
FROM titles t
LEFT JOIN kp_tmdb_links l ON l.kp_id = t.kp_id
WHERE t.id < 0 AND t.kp_id IS NOT NULL AND t.id = -t.kp_id
  AND (t.mapping_conflict IS NULL OR t.mapping_conflict NOT LIKE 'kp_invalid:%')
  AND (l.kp_id IS NULL
       OR (l.tmdb_id IS NULL AND l.checked_at < NOW() - make_interval(days => $2)))
ORDER BY (l.kp_id IS NULL) DESC, l.checked_at, t.kp_id DESC
LIMIT $1
"""

LINK_UPSERT_SQL = """
INSERT INTO kp_tmdb_links (kp_id, media_type, tmdb_id, how, checked_at)
VALUES ($1, $2, $3, $4, NOW())
ON CONFLICT (kp_id) DO UPDATE SET
  media_type = EXCLUDED.media_type, tmdb_id = EXCLUDED.tmdb_id,
  how = EXCLUDED.how, checked_at = NOW()
"""

PAIRS_SQL = """
WITH negatives AS (
  SELECT id, media_type, title_ru, year, kp_id
  FROM titles
  WHERE id < 0 AND kp_id IS NOT NULL AND id = -kp_id
    AND (mapping_conflict IS NULL OR mapping_conflict NOT LIKE 'kp_invalid:%')
),
linked AS (
  SELECT n.id AS negative_id, n.media_type, n.title_ru, n.year, n.kp_id,
         p.id AS positive_id, 'link' AS via,
         row_number() OVER (PARTITION BY p.id, p.media_type ORDER BY n.id) AS rn
  FROM negatives n
  JOIN kp_tmdb_links l
    ON l.kp_id = n.kp_id AND l.media_type = n.media_type AND l.tmdb_id IS NOT NULL
  JOIN titles p
    ON p.id = l.tmdb_id AND p.media_type = n.media_type
   AND p.kp_id IS NULL AND p.tmdb_status = 'done'
),
positives AS (
  SELECT id, media_type, title_ru, year, imdb_id, popularity
  FROM titles
  WHERE id > 0 AND kp_id IS NULL AND tmdb_status = 'done'
),
pairs AS (
  SELECT n.id AS negative_id, n.media_type, n.title_ru, n.year, n.kp_id,
         p.id AS positive_id,
         row_number() OVER (
           PARTITION BY n.id, n.media_type
           ORDER BY (p.imdb_id IS NOT NULL) DESC, COALESCE(p.popularity, 0) DESC, p.id
         ) AS rn
  FROM negatives n
  JOIN positives p
    ON p.media_type = n.media_type
   AND p.year IS NOT NULL AND n.year IS NOT NULL AND p.year = n.year
   AND lower(btrim(p.title_ru)) = lower(btrim(n.title_ru))
)
SELECT negative_id, media_type, title_ru, year, kp_id, positive_id, via
FROM (
  SELECT negative_id, media_type, title_ru, year, kp_id, positive_id, via, 0 AS pri
  FROM linked WHERE rn = 1
  UNION ALL
  SELECT negative_id, media_type, title_ru, year, kp_id, positive_id, 'title' AS via, 1 AS pri
  FROM pairs
  WHERE rn = 1
    AND NOT EXISTS (SELECT 1 FROM linked x WHERE x.negative_id = pairs.negative_id
                    AND x.media_type = pairs.media_type)
) chosen
ORDER BY pri, negative_id LIMIT $1
"""


def _norm(value: Any) -> str:
    return normalize_title(str(value or "").replace("ё", "е").replace("Ё", "Е"))


def tmdb_year(data: Dict[str, Any], media_type: str) -> Optional[int]:
    value = str(data.get("release_date" if media_type == "movie" else "first_air_date") or "")
    return int(value[:4]) if value[:4].isdigit() else None


def tmdb_names(data: Dict[str, Any], media_type: str) -> List[str]:
    keys = ("title", "original_title") if media_type == "movie" else ("name", "original_name")
    return [str(data.get(key)) for key in keys if data.get(key)]


def row_names(row: Dict[str, Any]) -> set:
    names = {_norm(row.get(key)) for key in ("title_ru", "original_title", "title_en")}
    names.discard("")
    return names


def imdb_year_ok(row: Dict[str, Any], data: Dict[str, Any], media_type: str) -> bool:
    """An IMDb hit is taken when the years agree (±1), or ±2 with a title match:
    Kinopoisk sometimes gives the IMDb id of another edition."""
    year, other = row.get("year"), tmdb_year(data, media_type)
    if not year or not other:
        return True
    diff = abs(int(year) - other)
    if diff <= 1:
        return True
    if diff > 2:
        return False
    return any(
        titles_match(mine, theirs)
        for mine in (row.get("title_ru"), row.get("original_title"), row.get("title_en"))
        for theirs in tmdb_names(data, media_type)
    )


def search_matches(row: Dict[str, Any], results: List[Dict[str, Any]], media_type: str) -> Dict[int, Dict[str, Any]]:
    """TMDB search results with the same title (normalized) and the same year."""
    names = row_names(row)
    found: Dict[int, Dict[str, Any]] = {}
    for item in results or []:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        theirs = {_norm(name) for name in tmdb_names(item, media_type)}
        if names & theirs and tmdb_year(item, media_type) == row.get("year"):
            found[int(item["id"])] = item
    return found


class Tmdb:
    def __init__(self, session: aiohttp.ClientSession, rps: float) -> None:
        self.session = session
        self.gap = 1.0 / rps
        self.lock = asyncio.Lock()
        self.next_at = 0.0
        self.calls = 0

    async def get(self, path: str, **params: Any) -> Optional[Dict[str, Any]]:
        for attempt in range(4):
            async with self.lock:
                loop = asyncio.get_running_loop()
                wait = max(0.0, self.next_at - loop.time())
                self.next_at = max(loop.time(), self.next_at) + self.gap
            if wait:
                await asyncio.sleep(wait)
            self.calls += 1
            try:
                async with self.session.get(
                    TMDB_API_BASE + path,
                    params={"api_key": TMDB_API_KEY, "language": "ru-RU", **params},
                    proxy=TMDB_PROXY,
                    timeout=aiohttp.ClientTimeout(total=20),
                ) as response:
                    if response.status == 429:
                        await asyncio.sleep(2 + attempt * 2)
                        continue
                    if response.status != 200:
                        return None
                    return await response.json()
            except Exception:  # noqa: BLE001 - network errors: retry, then give up
                await asyncio.sleep(1 + attempt)
        return None


async def lookup_tmdb(tmdb: Tmdb, row: Dict[str, Any]) -> tuple[Optional[int], str]:
    """Find the TMDB card of a Kinopoisk-only row: (tmdb_id, how)."""
    media_type = row["media_type"]
    imdb_id = str(row.get("imdb_id") or "").strip()
    if imdb_id:
        data = await tmdb.get(f"/find/{imdb_id}", external_source="imdb_id")
        hits = (data or {}).get(f"{media_type}_results") or []
        if len(hits) == 1:
            if imdb_year_ok(row, hits[0], media_type):
                return int(hits[0]["id"]), "imdb"
            return None, "year"
    if not row_names(row) or not row.get("year"):
        return None, "none"
    year_key = "year" if media_type == "movie" else "first_air_date_year"
    found: Dict[int, Dict[str, Any]] = {}
    tried: List[str] = []
    for query in (row.get("title_ru"), row.get("original_title")):
        query = str(query or "").strip()
        if not query or _norm(query) in tried:
            continue
        tried.append(_norm(query))
        data = await tmdb.get(f"/search/{media_type}", query=query, **{year_key: row["year"]})
        found.update(search_matches(row, (data or {}).get("results") or [], media_type))
        if len(found) == 1:
            break
    if len(found) == 1:
        return next(iter(found)), "search"
    return None, "many" if found else "none"


async def link_tmdb(pool: asyncpg.Pool, apply: bool, limit: int) -> Dict[str, int]:
    """Look Kinopoisk-only rows up on TMDB and remember the pairs.

    A found TMDB card that is not in the catalog yet is queued as pending; the
    daily updater fills it and a later merge run picks the pair up.
    """
    counts: Dict[str, int] = {}
    if not TMDB_API_KEY or limit < 1:
        return counts
    rows = [dict(row) for row in await pool.fetch(LINK_ROWS_SQL, limit, TMDB_RECHECK_DAYS)]
    print(f"tmdb lookup: {len(rows)} Kinopoisk-only rows", flush=True)
    semaphore = asyncio.Semaphore(10)
    async with aiohttp.ClientSession() as session:
        tmdb = Tmdb(session, TMDB_RPS)

        async def one(row: Dict[str, Any]) -> None:
            async with semaphore:
                tmdb_id, how = await lookup_tmdb(tmdb, row)
            media_type = row["media_type"]
            state = how
            if tmdb_id:
                positive = await pool.fetchrow(
                    "SELECT kp_id FROM titles WHERE id=$1 AND media_type=$2", tmdb_id, media_type,
                )
                if positive is None:
                    state = f"{how}:queued"
                    if apply:
                        await pool.execute(
                            "INSERT INTO titles (id, media_type, tmdb_status) VALUES ($1, $2, 'pending') "
                            "ON CONFLICT (id, media_type) DO NOTHING",
                            tmdb_id, media_type,
                        )
                elif positive["kp_id"] is not None and positive["kp_id"] != row["kp_id"]:
                    # The TMDB card already carries another Kinopoisk id.
                    tmdb_id, how, state = None, "other_kp", "other_kp"
                else:
                    state = f"{how}:in_catalog"
            counts[state] = counts.get(state, 0) + 1
            if apply:
                await pool.execute(LINK_UPSERT_SQL, row["kp_id"], media_type, tmdb_id, how)

        await asyncio.gather(*(one(row) for row in rows))
        print(f"tmdb lookup: {counts} ({tmdb.calls} TMDB requests)", flush=True)
    return counts

FIELDS = ["negative_id", "media_type", "title_ru", "year", "kp_id", "positive_id", "action", "reason"]


async def run(args: argparse.Namespace) -> int:
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD,
        database=DB_NAME, min_size=1, max_size=2,
        server_settings={"application_name": "merge-kp-orphans"},
    )
    handle = None
    writer = None
    if args.report:
        handle = open(args.report, "w", newline="", encoding="utf-8")
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        handle.flush()
    counts: Dict[str, int] = {}
    session = None
    lock_connection = None
    try:
        # TMDB only: done before taking the Kinopoisk lock so a long first
        # pass does not make other Kinopoisk jobs skip their day.
        await link_tmdb(pool, args.apply, getattr(args, "tmdb_limit", TMDB_LIMIT))
        lock_connection = await acquire_provider_lock(pool, KP_LOCK_NAME)
        if lock_connection is None:
            print("another KP job is running; skipping orphan merge", flush=True)
            return 0
        pairs = [dict(row) for row in await pool.fetch(PAIRS_SQL, args.limit)]
        print(f"candidates: {len(pairs)}", flush=True)
        session = aiohttp.ClientSession()
        for pair in pairs:
            media_type = pair["media_type"]
            positive = await pool.fetchrow(
                """
                SELECT id, media_type, title_ru, title_en, original_title, year, runtime,
                       imdb_id, kp_id, kp_status, mapping_status, mapping_conflict
                FROM titles WHERE id=$1 AND media_type=$2
                """, pair["positive_id"], media_type,
            )
            negative = await pool.fetchrow(
                """
                SELECT id, media_type, title_ru, title_en, original_title, year,
                       kp_id, kp_status, mapping_status, mapping_conflict
                FROM titles WHERE id=$1 AND media_type=$2
                """, pair["negative_id"], media_type,
            )
            if not positive or not negative:
                result = "row_missing"
            elif negative["id"] != -int(negative["kp_id"] or 0):
                result = "not_technical_negative"
            elif positive["kp_id"] is not None:
                result = "positive_has_kp"
            else:
                try:
                    details, _ = await fetch_kp(
                        session, int(negative["kp_id"]), pool
                    )
                except KpBudgetExhausted as error:
                    print(f"KP budget exhausted: {error}", flush=True)
                    break
                if not details:
                    result = "kp_missing"
                else:
                    ok, reason = validate_kp_details(
                        details,
                        media_type,
                        positive["imdb_id"],
                        positive["year"],
                        positive["title_ru"],
                        positive["original_title"],
                        runtime=positive.get("runtime"),
                        # A TMDB lookup pair is not proven by the title
                        # query: an IMDb hit must still agree on title/year.
                        require_title_year=pair["via"] == "link",
                    )
                    if not ok and pair["via"] == "link":
                        result = f"link_invalid:{reason}"
                        if args.apply:
                            # Drop the pair, keep the row: it is looked up
                            # again after the recheck period.
                            await pool.execute(
                                "UPDATE kp_tmdb_links SET tmdb_id=NULL, how=$2, checked_at=NOW() "
                                "WHERE kp_id=$1",
                                int(negative["kp_id"]),
                                result[:80],
                            )
                    elif not ok:
                        result = f"kp_invalid:{reason}"
                        if args.apply:
                            # Remember the rejection so the same permanent
                            # mismatch is not re-fetched every day.
                            await pool.execute(
                                "UPDATE titles SET mapping_conflict=$3 "
                                "WHERE id=$1 AND media_type=$2",
                                negative["id"],
                                media_type,
                                result,
                            )
                    else:
                        candidate = dict(positive)
                        # The DB-driven query already proves ownership.
                        # merge_one's flag is a safety check for report-driven
                        # calls; set it only in memory, not in the database.
                        candidate["mapping_conflict"] = "duplicate_kp"
                        result = await merge_one(pool, candidate, dict(negative), args.apply)
            counts[result] = counts.get(result, 0) + 1
            row = {
                "negative_id": pair["negative_id"],
                "media_type": media_type,
                "title_ru": pair["title_ru"] or "",
                "year": pair["year"] or "",
                "kp_id": pair["kp_id"],
                "positive_id": pair["positive_id"],
                "action": result,
                "reason": pair["via"],
            }
            if writer and handle:
                writer.writerow(row)
                handle.flush()
            print(
                f"{pair['negative_id']}/{media_type} kp={pair['kp_id']} -> "
                f"{pair['positive_id']} {result}",
                flush=True,
            )
        print("result:", counts, flush=True)
        return 0
    finally:
        if session:
            await session.close()
        if handle:
            handle.close()
        if lock_connection is not None:
            await release_provider_lock(pool, lock_connection, KP_LOCK_NAME)
        await pool.close()


async def daemon() -> int:
    while True:
        now = datetime.now(timezone.utc)
        next_at = next_run_at(now, RUN_AT, TIMEZONE)
        print(f"next orphan merge: {next_at.isoformat()} ({RUN_AT} {TIMEZONE})", flush=True)
        await asyncio.sleep(max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds()))
        try:
            await run(argparse.Namespace(
                limit=DAILY_LIMIT, apply=True, report=DAILY_REPORT,
            ))
        except Exception:  # noqa: BLE001
            traceback.print_exc()


def main() -> None:
    parser = argparse.ArgumentParser(description="Merge hidden Apbugall rows into TMDB cards")
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--report", default="")
    parser.add_argument("--tmdb-limit", type=int, default=TMDB_LIMIT,
                        help="Kinopoisk-only rows to look up on TMDB first (0 = skip)")
    parser.add_argument("--daemon", action="store_true")
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit must be positive")
    if args.daemon:
        sys.exit(asyncio.run(daemon()))
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
