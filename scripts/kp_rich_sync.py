#!/usr/bin/env python3
"""Enrich Kinopoisk-linked titles with rich metadata in one pass.

The worker uses the title details response for every scalar it contains and
then requests only the endpoints that carry the remaining data:

    details, facts, awards, box_office, distributions, relations,
    videos, staff

That is eight requests per movie and seven per TV title instead of one request
per individual field.
``/similars`` is intentionally not requested: the newer ``/relations`` payload
already contains the same ``SIMILAR`` items plus sequels, prequels, spin-offs
and references.

Everything that is already fresh is skipped per family.  TV titles never call
``box_office`` (Kinopoisk returns an empty list for them) and staff is capped.

The worker uses a separate ``kp_rich`` daily budget, so a large backfill does
not eat the shared ``kp`` budget used by the audit, stills and seasons jobs.
It still takes the shared ``kp-api`` advisory lock, so it cannot overlap them.

Usage:
    python3 scripts/kp_rich_sync.py
    python3 scripts/kp_rich_sync.py --ids 27205,1399 --limit 2
    python3 scripts/kp_rich_sync.py --limit 5000 --rps 15
    python3 scripts/kp_rich_sync.py --only facts,awards --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

import aiohttp
import asyncpg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cache_invalidation import invalidate_title_caches  # noqa: E402
from imdb_dataset import next_run_at  # noqa: E402
from provider_quota import (  # noqa: E402
    KP_LOCK_NAME,
    acquire_provider_lock,
    release_provider_lock,
    reserve_request,
)
from text_validation import clean_text, has_cyrillic, russian_text  # noqa: E402

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ["DB_PORT"])
DB_USER = os.environ["DB_USER"]
DB_PASSWORD = os.environ["DB_PASSWORD"]
DB_NAME = os.environ["DB_NAME"]

KP_API_BASE = os.environ["KP_API_BASE"].rstrip("/")
KP_API_KEY = (os.environ["KP_API_KEY"] or "").strip()
KP_RPS = max(0.5, float(os.environ["KP_RICH_RPS"]))
KP_CONCURRENCY = max(1, int(os.environ.get("KP_RICH_CONCURRENCY") or 1))
KP_DAILY_LIMIT = max(1, int(os.environ["KP_RICH_DAILY_LIMIT"]))
DEFAULT_LIMIT = max(1, int(os.environ["KP_RICH_LIMIT"]))
MAX_RUNTIME_MINUTES = max(0, int(os.environ["KP_RICH_MAX_RUNTIME_MINUTES"]))
STAFF_LIMIT = max(1, int(os.environ["KP_RICH_STAFF_LIMIT"]))
ACTOR_LIMIT = max(1, int(os.environ["KP_RICH_ACTOR_LIMIT"]))
VIDEO_LIMIT = max(1, int(os.environ["KP_RICH_VIDEO_LIMIT"]))
RELATION_LIMIT = max(1, int(os.environ["KP_RICH_RELATION_LIMIT"]))
RUN_AT = os.environ["KP_RICH_RUN_AT"]
TIMEZONE = os.environ["KP_RICH_TIMEZONE"]
KP_ID_15M = 15_000_000

RECHECK_DAYS: Dict[str, int] = {
    "details": max(1, int(os.environ["KP_RICH_DETAILS_RECHECK_DAYS"])),
    "facts": max(1, int(os.environ["KP_RICH_FACTS_RECHECK_DAYS"])),
    "awards": max(1, int(os.environ["KP_RICH_AWARDS_RECHECK_DAYS"])),
    "box_office": max(1, int(os.environ["KP_RICH_BOX_RECHECK_DAYS"])),
    "distributions": max(1, int(os.environ["KP_RICH_DISTRIBUTIONS_RECHECK_DAYS"])),
    "relations": max(1, int(os.environ["KP_RICH_RELATIONS_RECHECK_DAYS"])),
    "videos": max(1, int(os.environ["KP_RICH_VIDEOS_RECHECK_DAYS"])),
    "staff": max(1, int(os.environ["KP_RICH_STAFF_RECHECK_DAYS"])),
}
FAMILIES = tuple(RECHECK_DAYS)

AGE_RATINGS = {
    "age18": "18+",
    "age16": "16+",
    "age12": "12+",
    "age6": "6+",
    "age0": "0+",
}
MPAA_RATINGS = {
    "g": "G",
    "pg": "PG",
    "pg13": "PG-13",
    "pg-13": "PG-13",
    "r": "R",
    "nc17": "NC-17",
    "nc-17": "NC-17",
    "x": "X",
    "nr": "NR",
}

TARGETS_SQL = """
SELECT i.id, i.media_type, i.kp_id, i.title_ru, i.popularity,
       i.kp_details_checked_at,
       r.kp_id AS rich_kp_id,
       r.facts_checked_at, r.awards_checked_at, r.box_office_checked_at,
       r.distributions_checked_at, r.relations_checked_at,
       r.videos_checked_at, r.staff_checked_at
FROM titles i
LEFT JOIN title_kp_rich r
  ON r.item_id = i.id AND r.media_type = i.media_type
WHERE i.tmdb_status IN ('done', 'ignored')
  AND i.kp_id IS NOT NULL
  AND i.kp_id > 0
  AND i.kp_id < 15000000
  AND (
    $11::boolean
    OR i.kp_details_checked_at IS NULL
    OR i.kp_details_checked_at < NOW() - make_interval(days => $3::int)
    OR r.item_id IS NULL
    OR r.kp_id IS DISTINCT FROM i.kp_id
    OR r.facts_checked_at IS NULL
    OR r.facts_checked_at < NOW() - make_interval(days => $4::int)
    OR r.awards_checked_at IS NULL
    OR r.awards_checked_at < NOW() - make_interval(days => $5::int)
    OR (
      i.media_type = 'movie'
      AND (r.box_office_checked_at IS NULL
           OR r.box_office_checked_at < NOW() - make_interval(days => $6::int))
    )
    OR r.distributions_checked_at IS NULL
    OR r.distributions_checked_at < NOW() - make_interval(days => $7::int)
    OR r.relations_checked_at IS NULL
    OR r.relations_checked_at < NOW() - make_interval(days => $8::int)
    OR r.videos_checked_at IS NULL
    OR r.videos_checked_at < NOW() - make_interval(days => $9::int)
    OR r.staff_checked_at IS NULL
    OR r.staff_checked_at < NOW() - make_interval(days => $10::int)
  )
  AND (cardinality($1::bigint[]) = 0 OR i.id = ANY($1::bigint[]))
ORDER BY (i.id < 0) DESC, i.popularity DESC NULLS LAST, i.id
LIMIT $2
"""

UPSERT_RICH_SQL = """
INSERT INTO title_kp_rich (
  item_id, media_type, kp_id,
  facts, awards, box_office, distributions, relations,
  videos, staff, staff_total,
  facts_checked_at, awards_checked_at, box_office_checked_at,
  distributions_checked_at, relations_checked_at,
  videos_checked_at, staff_checked_at, updated_at
) VALUES (
  $1, $2, $3,
  $4::jsonb, $5::jsonb, $6::jsonb, $7::jsonb, $8::jsonb,
  $9::jsonb, $10::jsonb, $11,
  $12, $13, $14, $15, $16, $17, $18, NOW()
)
ON CONFLICT (item_id, media_type) DO UPDATE SET
  kp_id = EXCLUDED.kp_id,
  facts = COALESCE(EXCLUDED.facts, title_kp_rich.facts),
  awards = COALESCE(EXCLUDED.awards, title_kp_rich.awards),
  box_office = COALESCE(EXCLUDED.box_office, title_kp_rich.box_office),
  distributions = COALESCE(EXCLUDED.distributions, title_kp_rich.distributions),
  relations = COALESCE(EXCLUDED.relations, title_kp_rich.relations),
  videos = COALESCE(EXCLUDED.videos, title_kp_rich.videos),
  staff = COALESCE(EXCLUDED.staff, title_kp_rich.staff),
  staff_total = COALESCE(EXCLUDED.staff_total, title_kp_rich.staff_total),
  facts_checked_at = COALESCE(EXCLUDED.facts_checked_at, title_kp_rich.facts_checked_at),
  awards_checked_at = COALESCE(EXCLUDED.awards_checked_at, title_kp_rich.awards_checked_at),
  box_office_checked_at = COALESCE(EXCLUDED.box_office_checked_at, title_kp_rich.box_office_checked_at),
  distributions_checked_at = COALESCE(EXCLUDED.distributions_checked_at, title_kp_rich.distributions_checked_at),
  relations_checked_at = COALESCE(EXCLUDED.relations_checked_at, title_kp_rich.relations_checked_at),
  videos_checked_at = COALESCE(EXCLUDED.videos_checked_at, title_kp_rich.videos_checked_at),
  staff_checked_at = COALESCE(EXCLUDED.staff_checked_at, title_kp_rich.staff_checked_at),
  updated_at = NOW()
"""

UPDATE_BOX_OFFICE_SQL = """
UPDATE titles
SET budget = COALESCE($3, budget),
    revenue = COALESCE($4, revenue),
    updated_at = CASE
      WHEN budget IS DISTINCT FROM COALESCE($3, budget)
        OR revenue IS DISTINCT FROM COALESCE($4, revenue)
      THEN NOW()
      ELSE updated_at
    END
WHERE id = $1 AND media_type = $2
"""

UPDATE_PREMIERES_SQL = """
UPDATE titles
SET kp_premiere_world = COALESCE($3::date, kp_premiere_world),
    kp_premiere_ru = COALESCE($4::date, kp_premiere_ru),
    kp_premiere_digital = COALESCE($5::date, kp_premiere_digital),
    kp_premiere_dvd = COALESCE($6::date, kp_premiere_dvd),
    kp_premiere_bluray = COALESCE($7::date, kp_premiere_bluray),
    kp_distributors = COALESCE($8::jsonb, kp_distributors),
    updated_at = CASE WHEN ROW(
      kp_premiere_world, kp_premiere_ru, kp_premiere_digital,
      kp_premiere_dvd, kp_premiere_bluray, kp_distributors
    ) IS DISTINCT FROM ROW(
      COALESCE($3::date, kp_premiere_world),
      COALESCE($4::date, kp_premiere_ru),
      COALESCE($5::date, kp_premiere_digital),
      COALESCE($6::date, kp_premiere_dvd),
      COALESCE($7::date, kp_premiere_bluray),
      COALESCE($8::jsonb, kp_distributors)
    ) THEN NOW() ELSE updated_at END
WHERE id = $1 AND media_type = $2
"""

UPDATE_DETAILS_SQL = """
UPDATE titles SET
  title_ru = COALESCE(NULLIF(title_ru, ''), $3::text),
  title_en = COALESCE(NULLIF(title_en, ''), $4::text),
  original_title = COALESCE(NULLIF(original_title, ''), $5::text),
  overview_ru = COALESCE(NULLIF(overview_ru, ''), $6::text),
  short_description_ru = COALESCE(NULLIF(short_description_ru, ''), $7::text),
  tagline_ru = COALESCE(NULLIF(tagline_ru, ''), $8::text),
  editor_annotation = COALESCE(NULLIF(editor_annotation, ''), $9::text),
  age_rating = CASE
    WHEN age_rating IS NULL OR btrim(age_rating) = '' OR age_rating = 'NR'
      THEN COALESCE($10::text, age_rating)
    ELSE age_rating
  END,
  kp_age_rating = COALESCE($10::text, kp_age_rating),
  rating_mpaa = COALESCE($11::text, rating_mpaa),
  has_imax = COALESCE($12::boolean, has_imax),
  has_3d = COALESCE($13::boolean, has_3d),
  production_status = COALESCE($14::text, production_status),
  start_year = COALESCE($15::smallint, start_year),
  end_year = COALESCE($16::smallint, end_year),
  completed = COALESCE($17::boolean, completed),
  reviews_count = COALESCE($18::integer, reviews_count),
  rating_good_review = COALESCE($19::real, rating_good_review),
  rating_good_review_votes = COALESCE($20::integer, rating_good_review_votes),
  rating_rf_critics = COALESCE($21::real, rating_rf_critics),
  votes_rf_critics = COALESCE($22::integer, votes_rf_critics),
  kp_hd_id = COALESCE(NULLIF($23::text, ''), kp_hd_id),
  kp_premiere_world = COALESCE($24::date, kp_premiere_world),
  kp_premiere_ru = COALESCE($25::date, kp_premiere_ru),
  kp_premiere_digital = COALESCE($26::date, kp_premiere_digital),
  kp_premiere_dvd = COALESCE($27::date, kp_premiere_dvd),
  kp_premiere_bluray = COALESCE($28::date, kp_premiere_bluray),
  kp_distributors = COALESCE($29::jsonb, kp_distributors),
  genres_ru = COALESCE(NULLIF(genres_ru, ''), $39::text),
  countries_ru = COALESCE(NULLIF(countries_ru, ''), $40::text),
  cover_url = COALESCE(NULLIF(cover_url, ''), $41::text),
  logo_url = COALESCE(NULLIF(logo_url, ''), $42::text),
  kp_images = COALESCE($43::jsonb, '{}'::jsonb) || COALESCE(kp_images, '{}'::jsonb),
  runtime = CASE
    WHEN runtime IS NULL OR runtime <= 0 THEN COALESCE($30::integer, runtime)
    ELSE runtime
  END,
  rating_kp = COALESCE($31::real, rating_kp),
  votes_kp = COALESCE($32::integer, votes_kp),
  rating_imdb = COALESCE($33::real, rating_imdb),
  votes_imdb = COALESCE($34::integer, votes_imdb),
  rating_critics = COALESCE($35::real, rating_critics),
  votes_critics = COALESCE($36::integer, votes_critics),
  year = COALESCE(year, $37::integer),
  kp_year = COALESCE(kp_year, $38::smallint),
  kp_details_checked_at = NOW(),
  updated_at = CASE WHEN ROW(
    title_ru, title_en, original_title, overview_ru, short_description_ru,
    tagline_ru, editor_annotation, age_rating, kp_age_rating, rating_mpaa, has_imax, has_3d,
    production_status, start_year, end_year, completed, reviews_count,
    rating_good_review, rating_good_review_votes, rating_rf_critics,
    votes_rf_critics, kp_hd_id, kp_premiere_world, kp_premiere_ru,
    kp_premiere_digital, kp_premiere_dvd, kp_premiere_bluray, kp_distributors,
    genres_ru, countries_ru, cover_url, logo_url, kp_images,
    runtime, rating_kp, votes_kp, rating_imdb, votes_imdb, rating_critics,
    votes_critics, year, kp_year
  ) IS DISTINCT FROM ROW(
    COALESCE(NULLIF(title_ru, ''), $3::text),
    COALESCE(NULLIF(title_en, ''), $4::text),
    COALESCE(NULLIF(original_title, ''), $5::text),
    COALESCE(NULLIF(overview_ru, ''), $6::text),
    COALESCE(NULLIF(short_description_ru, ''), $7::text),
    COALESCE(NULLIF(tagline_ru, ''), $8::text),
    COALESCE(NULLIF(editor_annotation, ''), $9::text),
    CASE
      WHEN age_rating IS NULL OR btrim(age_rating) = '' OR age_rating = 'NR'
        THEN COALESCE($10::text, age_rating)
      ELSE age_rating
    END,
    COALESCE($10::text, kp_age_rating),
    COALESCE($11::text, rating_mpaa),
    COALESCE($12::boolean, has_imax),
    COALESCE($13::boolean, has_3d),
    COALESCE($14::text, production_status),
    COALESCE($15::smallint, start_year),
    COALESCE($16::smallint, end_year),
    COALESCE($17::boolean, completed),
    COALESCE($18::integer, reviews_count),
    COALESCE($19::real, rating_good_review),
    COALESCE($20::integer, rating_good_review_votes),
    COALESCE($21::real, rating_rf_critics),
    COALESCE($22::integer, votes_rf_critics),
    COALESCE(NULLIF($23::text, ''), kp_hd_id),
    COALESCE($24::date, kp_premiere_world),
    COALESCE($25::date, kp_premiere_ru),
    COALESCE($26::date, kp_premiere_digital),
    COALESCE($27::date, kp_premiere_dvd),
    COALESCE($28::date, kp_premiere_bluray),
    COALESCE($29::jsonb, kp_distributors),
    COALESCE(NULLIF(genres_ru, ''), $39::text),
    COALESCE(NULLIF(countries_ru, ''), $40::text),
    COALESCE(NULLIF(cover_url, ''), $41::text),
    COALESCE(NULLIF(logo_url, ''), $42::text),
    COALESCE($43::jsonb, '{}'::jsonb) || COALESCE(kp_images, '{}'::jsonb),
    CASE
      WHEN runtime IS NULL OR runtime <= 0 THEN COALESCE($30::integer, runtime)
      ELSE runtime
    END,
    COALESCE($31::real, rating_kp),
    COALESCE($32::integer, votes_kp),
    COALESCE($33::real, rating_imdb),
    COALESCE($34::integer, votes_imdb),
    COALESCE($35::real, rating_critics),
    COALESCE($36::integer, votes_critics),
    COALESCE(year, $37::integer),
    COALESCE(kp_year, $38::smallint)
  ) THEN NOW() ELSE updated_at END
WHERE id = $1 AND media_type = $2
"""


class RichBudgetExhausted(RuntimeError):
    """The separate rich-metadata daily request budget is exhausted."""


class RateLimiter:
    def __init__(self, rps: float) -> None:
        self.interval = 1.0 / max(0.1, float(rps))
        self.next_at = 0.0
        self.lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self.lock:
            now = time.monotonic()
            delay = max(0.0, self.next_at - now)
            self.next_at = max(now, self.next_at) + self.interval
        if delay > 0:
            await asyncio.sleep(delay)


async def reserve_rich(pool: asyncpg.Pool) -> None:
    status = await reserve_request(
        pool, "kp_rich", True, KP_DAILY_LIMIT, KP_DAILY_LIMIT
    )
    if status != "ok":
        raise RichBudgetExhausted(f"kp_rich: {status} ({KP_DAILY_LIMIT}/day)")


def optional_int(value: Any, minimum: int = 0, maximum: Optional[int] = None) -> Optional[int]:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if number < minimum:
        return None
    if maximum is not None and number > maximum:
        return None
    return number


def optional_float(value: Any, minimum: float = 0.0, maximum: Optional[float] = None) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number < minimum:
        return None
    if maximum is not None and number > maximum:
        return None
    return number


def optional_bool(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in ("true", "1", "yes"):
            return True
        if normalized in ("false", "0", "no"):
            return False
    return None


def parse_date(value: Any) -> Optional[date]:
    if not isinstance(value, str):
        return None
    raw = value.strip()[:10]
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def as_date(value: Any) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return parse_date(value)


def normalize_age_rating(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    return AGE_RATINGS.get(value.strip().lower())


def normalize_mpaa(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    return MPAA_RATINGS.get(value.strip().lower())


def english_text(value: Any) -> Optional[str]:
    text = clean_text(value)
    return text if text and not has_cyrillic(text) else None


def valid_url(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    return text


def parse_details(payload: Any) -> Dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    year = optional_int(payload.get("year"), 1800, 2200)
    return {
        "title_ru": russian_text(payload.get("nameRu")),
        "title_en": english_text(payload.get("nameEn")),
        "original_title": clean_text(payload.get("nameOriginal")),
        "overview_ru": russian_text(payload.get("description")),
        "short_description_ru": russian_text(payload.get("shortDescription")),
        "tagline_ru": russian_text(payload.get("slogan")),
        "editor_annotation": russian_text(payload.get("editorAnnotation")),
        "age_rating": normalize_age_rating(payload.get("ratingAgeLimits")),
        "rating_mpaa": normalize_mpaa(payload.get("ratingMpaa")),
        "has_imax": optional_bool(payload.get("hasImax")),
        "has_3d": optional_bool(payload.get("has3D")),
        "production_status": clean_text(payload.get("productionStatus")),
        "start_year": optional_int(payload.get("startYear"), 1800, 2200),
        "end_year": optional_int(payload.get("endYear"), 1800, 2200),
        "completed": optional_bool(payload.get("completed")),
        "reviews_count": optional_int(payload.get("reviewsCount"), 0),
        "rating_good_review": optional_float(payload.get("ratingGoodReview"), 0, 100),
        "rating_good_review_votes": optional_int(payload.get("ratingGoodReviewVoteCount"), 0),
        "rating_rf_critics": optional_float(payload.get("ratingRfCritics"), 0, 100),
        "votes_rf_critics": optional_int(payload.get("ratingRfCriticsVoteCount"), 0),
        "kp_hd_id": clean_text(payload.get("kinopoiskHDId")),
        "genres_ru": ", ".join(
            value for value in (
                russian_text(genre.get("genre"))
                for genre in (payload.get("genres") or [])
                if isinstance(genre, dict)
            ) if value
        ) or None,
        "countries_ru": ", ".join(
            value for value in (
                russian_text(country.get("country"))
                for country in (payload.get("countries") or [])
                if isinstance(country, dict)
            ) if value
        ) or None,
        "cover_url": valid_url(payload.get("coverUrl")),
        "logo_url": valid_url(payload.get("logoUrl")),
        "poster_url": valid_url(payload.get("posterUrl")),
        "poster_preview": valid_url(payload.get("posterUrlPreview")),
        "runtime": optional_int(payload.get("filmLength"), 1, 1000),
        "rating_kp": optional_float(payload.get("ratingKinopoisk"), 0, 10),
        "votes_kp": optional_int(payload.get("ratingKinopoiskVoteCount"), 0),
        "rating_imdb": optional_float(payload.get("ratingImdb"), 0, 10),
        "votes_imdb": optional_int(payload.get("ratingImdbVoteCount"), 0),
        "rating_critics": optional_float(payload.get("ratingFilmCritics"), 0, 10),
        "votes_critics": optional_int(payload.get("ratingFilmCriticsVoteCount"), 0),
        "year": year,
        "kp_year": year,
    }


def clean_fact_text(value: Any) -> Optional[str]:
    text = clean_text(value)
    if not text:
        return None
    return re.sub(r"\s+([.,;:!?])", r"\1", text)


def parse_facts(payload: Any) -> List[Dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    items = payload.get("items")
    if not isinstance(items, list):
        return []
    result: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        text = clean_fact_text(item.get("text"))
        if not text:
            continue
        fact_type = clean_text(item.get("type")) or "FACT"
        result.append({
            "text": text,
            "type": fact_type,
            "spoiler": bool(item.get("spoiler")),
        })
    return result


def parse_awards(payload: Any) -> List[Dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    items = payload.get("items")
    if not isinstance(items, list):
        return []
    result: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = clean_text(item.get("name"))
        nomination = clean_text(item.get("nominationName"))
        if not name and not nomination:
            continue
        persons = []
        for person in item.get("persons") or []:
            if not isinstance(person, dict):
                continue
            person_id = optional_int(person.get("kinopoiskId"), 1)
            if not person_id:
                continue
            persons.append({
                "kinopoiskId": person_id,
                "nameRu": clean_text(person.get("nameRu")),
                "nameEn": english_text(person.get("nameEn")),
                "posterUrl": valid_url(person.get("posterUrl")),
                "webUrl": valid_url(person.get("webUrl")),
            })
        result.append({
            "name": name,
            "nominationName": nomination,
            "year": optional_int(item.get("year"), 1800, 2200),
            "win": bool(item.get("win")),
            "imageUrl": valid_url(item.get("imageUrl")),
            "persons": persons,
        })
    return result


def parse_box_office(payload: Any) -> List[Dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    items = payload.get("items")
    if not isinstance(items, list):
        return []
    result: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        box_type = clean_text(item.get("type"))
        amount = optional_int(item.get("amount"), 0)
        if not box_type or amount is None:
            continue
        result.append({
            "type": box_type.upper(),
            "amount": amount,
            "currencyCode": clean_text(item.get("currencyCode")),
            "name": clean_text(item.get("name")),
            "symbol": clean_text(item.get("symbol")),
        })
    return result


def box_office_values(items: Sequence[Dict[str, Any]]) -> Tuple[Optional[int], Optional[int]]:
    """Return USD budget/world gross so titles keeps comparable units."""
    def amount(box_type: str) -> Optional[int]:
        for item in items:
            if item.get("type") != box_type:
                continue
            if (item.get("currencyCode") or "").upper() != "USD":
                continue
            value = optional_int(item.get("amount"), 1)
            if value:
                return value
        return None
    return amount("BUDGET"), amount("WORLD")


def parse_distributions(payload: Any) -> List[Dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    items = payload.get("items")
    if not isinstance(items, list):
        return []
    result: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        companies = []
        for company in item.get("companies") or []:
            if not isinstance(company, dict):
                continue
            name = clean_text(company.get("name"))
            if name:
                companies.append({"name": name})
        country = item.get("country")
        country_name = clean_text(country.get("country")) if isinstance(country, dict) else None
        distribution_date = parse_date(item.get("date"))
        if not distribution_date and not companies:
            continue
        result.append({
            "type": clean_text(item.get("type")),
            "subType": clean_text(item.get("subType")),
            "date": distribution_date.isoformat() if distribution_date else None,
            "reRelease": bool(item.get("reRelease")),
            "country": country_name,
            "companies": companies,
        })
    return result


def distribution_summary(items: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Derive the five premiere dates and a compact distributor list."""
    def earliest(candidates: Iterable[Dict[str, Any]]) -> Optional[str]:
        dates = [entry["date"] for entry in candidates if entry.get("date")]
        return min(dates) if dates else None

    world = earliest(entry for entry in items if entry.get("type") == "WORLD_PREMIER")
    if not world:
        world = earliest(entry for entry in items if entry.get("type") == "PREMIERE")
    russia = earliest(
        entry for entry in items
        if entry.get("country") == "Россия" and entry.get("type") in ("PREMIERE", "COUNTRY_SPECIFIC")
    )
    digital = earliest(
        entry for entry in items
        if entry.get("subType") == "DIGITAL" or entry.get("type") == "DIGITAL"
    )
    dvd = earliest(entry for entry in items if entry.get("subType") == "DVD")
    bluray = earliest(entry for entry in items if entry.get("subType") == "BLURAY")

    distributors: List[Dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for entry in items:
        role = entry.get("subType") or entry.get("type") or "DISTRIBUTOR"
        for company in entry.get("companies") or []:
            name = company.get("name")
            if not name:
                continue
            key = (name, role)
            if key in seen:
                continue
            seen.add(key)
            distributors.append({"name": name, "role": role})
    return {
        "world": world,
        "russia": russia,
        "digital": digital,
        "dvd": dvd,
        "bluray": bluray,
        "distributors": distributors or None,
    }


def has_premiere_values(summary: Optional[Dict[str, Any]]) -> bool:
    if not summary:
        return False
    return bool(
        any(summary.get(key) for key in ("world", "russia", "digital", "dvd", "bluray"))
        or summary.get("distributors")
    )


def parse_relations(payload: Any) -> List[Dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    items = payload.get("items")
    if not isinstance(items, list):
        return []
    result: List[Dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        related_id = optional_int(item.get("kinopoiskId"), 1)
        relation_type = clean_text(item.get("relationType"))
        if not related_id or not relation_type:
            continue
        key = (related_id, relation_type.upper())
        if key in seen:
            continue
        seen.add(key)
        result.append({
            "kinopoiskId": related_id,
            "nameRu": clean_text(item.get("nameRu")),
            "nameEn": english_text(item.get("nameEn")),
            "nameOriginal": clean_text(item.get("nameOriginal")),
            "posterUrl": valid_url(item.get("posterUrl")),
            "posterUrlPreview": valid_url(item.get("posterUrlPreview")),
            "relationType": relation_type.upper(),
        })
        if len(result) >= RELATION_LIMIT:
            break
    return result


def parse_videos(payload: Any) -> List[Dict[str, Any]]:
    if not isinstance(payload, dict):
        return []
    items = payload.get("items")
    if not isinstance(items, list):
        return []
    result: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        url = valid_url(item.get("url"))
        if not url or url in seen:
            continue
        seen.add(url)
        result.append({
            "url": url,
            "name": clean_text(item.get("name")),
            "site": clean_text(item.get("site")),
        })
        if len(result) >= VIDEO_LIMIT:
            break
    return result


def parse_staff(payload: Any) -> Tuple[List[Dict[str, Any]], int]:
    if not isinstance(payload, list):
        return [], 0
    total = len(payload)
    entries: List[Tuple[int, Dict[str, Any]]] = []
    seen: set[tuple[int, str]] = set()
    for index, item in enumerate(payload):
        if not isinstance(item, dict):
            continue
        staff_id = optional_int(item.get("staffId"), 1)
        if not staff_id:
            continue
        profession_key = clean_text(item.get("professionKey"))
        key = (staff_id, profession_key or "")
        if key in seen:
            continue
        seen.add(key)
        entries.append((index, {
            "staffId": staff_id,
            "nameRu": clean_text(item.get("nameRu")),
            "nameEn": english_text(item.get("nameEn")),
            "description": clean_text(item.get("description")),
            "professionText": clean_text(item.get("professionText")),
            "professionKey": profession_key,
        }))
    # Kinopoisk orders staff with directors first, then a long actor block,
    # then writers/producers. Keep every non-actor role within the staff cap
    # first, fill the rest with at most ACTOR_LIMIT actors, then restore source
    # order.  The staff cap still bounds the total JSON size.
    crew = [entry for entry in entries if entry[1]["professionKey"] != "ACTOR"]
    actors = [entry for entry in entries if entry[1]["professionKey"] == "ACTOR"]
    selected = crew[:STAFF_LIMIT]
    if len(selected) < STAFF_LIMIT:
        selected.extend(actors[:min(ACTOR_LIMIT, STAFF_LIMIT - len(selected))])
    selected.sort(key=lambda entry: entry[0])
    return [entry[1] for entry in selected], total


def parse_person(payload: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(payload, dict):
        return None
    person_id = optional_int(payload.get("personId"), 1)
    if not person_id:
        return None
    facts = [clean_text(value) for value in payload.get("facts") or []]
    facts = [value for value in facts if value]
    spouses = []
    for spouse in payload.get("spouses") or []:
        if not isinstance(spouse, dict):
            continue
        spouses.append({
            "personId": optional_int(spouse.get("personId"), 1),
            "name": clean_text(spouse.get("name")),
            "relation": clean_text(spouse.get("relation")),
            "divorced": bool(spouse.get("divorced")),
            "divorcedReason": clean_text(spouse.get("divorcedReason")),
            "children": optional_int(spouse.get("children"), 0),
            "webUrl": valid_url(spouse.get("webUrl")),
        })
    films = []
    for film in payload.get("films") or []:
        if not isinstance(film, dict):
            continue
        film_id = optional_int(film.get("filmId"), 1)
        if not film_id:
            continue
        films.append({
            "filmId": film_id,
            "nameRu": clean_text(film.get("nameRu")),
            "nameEn": english_text(film.get("nameEn")),
            "year": optional_int(film.get("year"), 1800, 2200),
            "rating": optional_float(film.get("rating"), 0, 10),
            "professionKey": clean_text(film.get("professionKey")),
            "description": clean_text(film.get("description")),
            "general": bool(film.get("general")),
        })
        if len(films) >= 500:
            break
    return {
        "kp_person_id": person_id,
        "name_ru": russian_text(payload.get("nameRu")),
        "name_en": english_text(payload.get("nameEn")),
        "sex": clean_text(payload.get("sex")),
        "web_url": valid_url(payload.get("webUrl")),
        "poster_url": valid_url(payload.get("posterUrl")),
        "growth": optional_int(payload.get("growth"), 50, 300),
        "birthday": parse_date(payload.get("birthday")),
        "death": parse_date(payload.get("death")),
        "age": optional_int(payload.get("age"), 0, 150),
        "birthplace": clean_text(payload.get("birthplace")),
        "deathplace": clean_text(payload.get("deathplace")),
        "spouses": spouses,
        "has_awards": optional_int(payload.get("hasAwards"), 0),
        "profession": clean_text(payload.get("profession")),
        "facts": facts,
        "films": films,
    }


def family_timestamp(row: Dict[str, Any], family: str) -> Optional[datetime]:
    key = "kp_details_checked_at" if family == "details" else f"{family}_checked_at"
    value = row.get(key)
    return value if isinstance(value, datetime) else None


def due_families(
    row: Dict[str, Any],
    *,
    now: Optional[datetime] = None,
    only: Optional[set[str]] = None,
    force: bool = False,
) -> List[str]:
    now = now or datetime.now(timezone.utc)
    due: List[str] = []
    rich_kp_id = row.get("rich_kp_id")
    kp_id = row.get("kp_id")
    kp_changed = rich_kp_id is not None and kp_id is not None and int(rich_kp_id) != int(kp_id)
    for family in FAMILIES:
        if family == "box_office" and row.get("media_type") != "movie":
            continue
        if only is not None and family not in only:
            continue
        checked_at = family_timestamp(row, family)
        if force or kp_changed or checked_at is None or checked_at < now - timedelta(days=RECHECK_DAYS[family]):
            due.append(family)
    return due


def json_value(value: Any) -> Optional[str]:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False)


def details_params(row: Dict[str, Any], details: Dict[str, Any], summary: Optional[Dict[str, Any]]) -> Tuple[Any, ...]:
    summary = summary or {}
    distributors = summary.get("distributors")
    kp_images = {
        "poster": details.get("poster_url"),
        "poster_preview": details.get("poster_preview"),
        "cover": details.get("cover_url"),
        "logo": details.get("logo_url"),
    }
    kp_images = {key: value for key, value in kp_images.items() if value}
    return (
        row["id"], row["media_type"],
        details.get("title_ru"), details.get("title_en"), details.get("original_title"),
        details.get("overview_ru"), details.get("short_description_ru"), details.get("tagline_ru"),
        details.get("editor_annotation"), details.get("age_rating"), details.get("rating_mpaa"),
        details.get("has_imax"), details.get("has_3d"), details.get("production_status"),
        details.get("start_year"), details.get("end_year"), details.get("completed"),
        details.get("reviews_count"), details.get("rating_good_review"),
        details.get("rating_good_review_votes"), details.get("rating_rf_critics"),
        details.get("votes_rf_critics"), details.get("kp_hd_id"),
        as_date(summary.get("world")), as_date(summary.get("russia")), as_date(summary.get("digital")),
        as_date(summary.get("dvd")), as_date(summary.get("bluray")),
        json_value(distributors) if distributors else None,
        details.get("runtime"), details.get("rating_kp"), details.get("votes_kp"),
        details.get("rating_imdb"), details.get("votes_imdb"),
        details.get("rating_critics"), details.get("votes_critics"),
        details.get("year"), details.get("kp_year"),
        details.get("genres_ru"), details.get("countries_ru"),
        details.get("cover_url"), details.get("logo_url"),
        json_value(kp_images) if kp_images else None,
    )


async def fetch_json(
    session: aiohttp.ClientSession,
    pool: asyncpg.Pool,
    path: str,
    key: str,
) -> Tuple[int, Any]:
    await reserve_rich(pool)
    url = f"{KP_API_BASE}/{path.lstrip('/')}"
    try:
        async with session.get(
            url,
            headers={"X-API-KEY": key, "Accept": "application/json"},
            timeout=aiohttp.ClientTimeout(total=30),
        ) as response:
            if response.status == 200:
                return 200, await response.json(content_type=None)
            return response.status, None
    except (aiohttp.ClientError, asyncio.TimeoutError):
        return 0, None


async def run(
    args: argparse.Namespace,
    pool: asyncpg.Pool,
    session: aiohttp.ClientSession,
    key: str,
) -> Dict[str, int]:
    only = {value.strip() for value in args.only.split(",") if value.strip()} if args.only else None
    if only:
        unknown = only - set(FAMILIES)
        if unknown:
            raise ValueError(f"unknown families: {', '.join(sorted(unknown))}")
    rows = await pool.fetch(
        TARGETS_SQL,
        list(args.ids),
        int(args.limit),
        RECHECK_DAYS["details"],
        RECHECK_DAYS["facts"],
        RECHECK_DAYS["awards"],
        RECHECK_DAYS["box_office"],
        RECHECK_DAYS["distributions"],
        RECHECK_DAYS["relations"],
        RECHECK_DAYS["videos"],
        RECHECK_DAYS["staff"],
        bool(args.force),
    )
    print(f"rows: {len(rows)} (limit={args.limit}, dry_run={args.dry_run})", flush=True)
    counts: Dict[str, int] = {
        "checked": 0, "updated": 0, "requests": 0,
        "details": 0, "facts": 0, "awards": 0, "box_office": 0,
        "distributions": 0, "relations": 0, "videos": 0,
        "staff": 0, "empty": 0, "http_400": 0, "http_404": 0,
        "http_429": 0, "http_error": 0, "budget_exhausted": 0, "errors": 0,
    }
    limiter = RateLimiter(args.rps)
    started = time.monotonic()
    max_seconds = args.max_runtime_minutes * 60 if args.max_runtime_minutes else 0

    async def one(row: Any) -> None:
        current = dict(row)
        due = due_families(current, only=only, force=args.force)
        if not due:
            return
        counts["checked"] += 1
        kp_id = int(current["kp_id"])
        checked_at = datetime.now(timezone.utc)
        values: Dict[str, Any] = {family: None for family in FAMILIES}
        checked: Dict[str, Optional[datetime]] = {family: None for family in FAMILIES}
        staff_total: Optional[int] = None
        parsed_details: Dict[str, Any] = {}
        distribution_summary_value: Optional[Dict[str, Any]] = None

        async def request_family(family: str, path: str) -> Optional[Any]:
            if args.max_requests and counts["requests"] >= args.max_requests:
                return None
            await limiter.wait()
            counts["requests"] += 1
            try:
                status, data = await fetch_json(session, pool, path, key)
            except RichBudgetExhausted:
                counts["budget_exhausted"] = 1
                raise
            if status == 200:
                return data
            if status in (400, 404):
                counts[f"http_{status}"] += 1
                # Verified absence: remember it so the same request is not
                # repeated for the whole recheck period.
                counts["empty"] += 1
                return [] if family != "distributions" else []
            if status == 429:
                counts["http_429"] += 1
            else:
                counts["http_error"] += 1
            return None

        try:
            if "details" in due:
                data = await request_family("details", f"api/v2.2/films/{kp_id}")
                if data is None:
                    # Transient failure: keep details unchecked and let the
                    # next run retry it.
                    pass
                else:
                    parsed_details = parse_details(data)
                    values["details"] = parsed_details
                    checked["details"] = checked_at
                    counts["details"] += 1
            if "facts" in due:
                data = await request_family("facts", f"api/v2.2/films/{kp_id}/facts")
                if data is not None:
                    values["facts"] = parse_facts(data)
                    checked["facts"] = checked_at
                    counts["facts"] += 1
            if "awards" in due:
                data = await request_family("awards", f"api/v2.2/films/{kp_id}/awards")
                if data is not None:
                    values["awards"] = parse_awards(data)
                    checked["awards"] = checked_at
                    counts["awards"] += 1
            if "box_office" in due:
                if current.get("media_type") == "movie":
                    data = await request_family("box_office", f"api/v2.2/films/{kp_id}/box_office")
                else:
                    data = []
                if data is not None:
                    values["box_office"] = parse_box_office(data) if data else []
                    checked["box_office"] = checked_at
                    counts["box_office"] += 1
            if "distributions" in due:
                data = await request_family("distributions", f"api/v2.2/films/{kp_id}/distributions")
                if data is not None:
                    distributions = parse_distributions(data)
                    values["distributions"] = distributions
                    distribution_summary_value = distribution_summary(distributions)
                    checked["distributions"] = checked_at
                    counts["distributions"] += 1
            if "relations" in due:
                data = await request_family("relations", f"api/v2.2/films/{kp_id}/relations")
                if data is not None:
                    values["relations"] = parse_relations(data)
                    checked["relations"] = checked_at
                    counts["relations"] += 1
            if "videos" in due:
                data = await request_family("videos", f"api/v2.2/films/{kp_id}/videos")
                if data is not None:
                    values["videos"] = parse_videos(data)
                    checked["videos"] = checked_at
                    counts["videos"] += 1
            if "staff" in due:
                data = await request_family("staff", f"api/v1/staff?filmId={kp_id}")
                if data is not None:
                    staff, staff_total = parse_staff(data)
                    values["staff"] = staff
                    checked["staff"] = checked_at
                    counts["staff"] += 1
        except RichBudgetExhausted:
            raise

        if args.dry_run:
            print(
                f"would_update {current['id']}/{current['media_type']} kp={kp_id} "
                f"due={','.join(due)}",
                flush=True,
            )
            return

        try:
            if values.get("box_office"):
                budget, revenue = box_office_values(values["box_office"])
                if budget or revenue:
                    await pool.execute(
                        UPDATE_BOX_OFFICE_SQL,
                        current["id"], current["media_type"], budget, revenue,
                    )
            if has_premiere_values(distribution_summary_value) and not checked.get("details"):
                summary = distribution_summary_value or {}
                distributors = summary.get("distributors")
                await pool.execute(
                    UPDATE_PREMIERES_SQL,
                    current["id"], current["media_type"],
                    as_date(summary.get("world")), as_date(summary.get("russia")), as_date(summary.get("digital")),
                    as_date(summary.get("dvd")), as_date(summary.get("bluray")),
                    json_value(distributors) if distributors else None,
                )
            if "details" in checked and checked["details"] is not None:
                await pool.execute(
                    UPDATE_DETAILS_SQL,
                    *details_params(current, parsed_details, distribution_summary_value),
                )
            if any(value is not None for value in checked.values()):
                await pool.execute(
                    UPSERT_RICH_SQL,
                    current["id"], current["media_type"], kp_id,
                    json_value(values["facts"]), json_value(values["awards"]),
                    json_value(values["box_office"]), json_value(values["distributions"]),
                    json_value(values["relations"]),
                    json_value(values["videos"]), json_value(values["staff"]),
                    staff_total,
                    checked["facts"], checked["awards"], checked["box_office"],
                    checked["distributions"], checked["relations"],
                    checked["videos"], checked["staff"],
                )
                # Rich changes must be visible immediately even when the base
                # title response is still cached for the hourly TTL.
                await invalidate_title_caches(
                    pool,
                    current["media_type"],
                    current["id"],
                )
            counts["updated"] += 1
            print(
                f"updated {current['id']}/{current['media_type']} kp={kp_id} "
                f"due={','.join(due)} requests={counts['requests']}",
                flush=True,
            )
        except Exception as error:  # noqa: BLE001
            counts["errors"] += 1
            print(f"{current['id']}/{current['media_type']}: {error!r}", flush=True)


    # KinoGo fork: titles taken by `concurrency` workers at once (each writes only its own rows: no lock waits
    # between them); the requests stay under the one shared limiter (rps) and the daily budget
    pending = iter(rows)
    stop = {"why": ""}

    async def worker() -> None:
        for row in pending:  # one shared iterator: each title goes to one worker
            if stop["why"]:
                return
            if max_seconds and time.monotonic() - started >= max_seconds:
                stop["why"] = "max runtime reached; stopping"
                return
            if args.max_requests and counts["requests"] >= args.max_requests:
                stop["why"] = "max requests reached; stopping"
                return
            try:
                await one(row)
            except RichBudgetExhausted:
                stop["why"] = "kp_rich: budget exhausted; stopping"
                return

    await asyncio.gather(*(worker() for _ in range(max(1, int(args.concurrency)))))
    if stop["why"]:
        print(stop["why"], flush=True)

    print(
        "result: " + " ".join(f"{key}={value}" for key, value in counts.items()),
        flush=True,
    )
    return counts


async def run_cycle(args: argparse.Namespace) -> int:
    if not KP_API_KEY:
        print("KP_API_KEY is required", file=sys.stderr, flush=True)
        return 1
    pool = await asyncpg.create_pool(
        host=DB_HOST, port=DB_PORT, user=DB_USER, password=DB_PASSWORD,
        database=DB_NAME, min_size=1, max_size=max(3, int(args.concurrency) + 2),
        server_settings={"application_name": "kp-rich-sync"},
    )
    lock_connection = await acquire_provider_lock(pool, KP_LOCK_NAME)
    if lock_connection is None:
        print("another KP job is running; skipping rich sync", flush=True)
        await pool.close()
        return 0
    timeout = aiohttp.ClientTimeout(total=None, connect=30, sock_read=60)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            await run(args, pool, session, KP_API_KEY)
    finally:
        await release_provider_lock(pool, lock_connection, KP_LOCK_NAME)
        await pool.close()
    return 0


async def daemon(args: argparse.Namespace) -> int:
    while True:
        next_at = next_run_at(datetime.now(timezone.utc), RUN_AT, TIMEZONE)
        print(f"next KP rich sync: {next_at.isoformat()} ({RUN_AT} {TIMEZONE})", flush=True)
        await asyncio.sleep(max(1.0, (next_at - datetime.now(timezone.utc)).total_seconds()))
        try:
            await run_cycle(args)
        except Exception as error:  # noqa: BLE001 - keep the daemon alive
            print(f"KP rich sync failed: {error!r}", flush=True)


def parse_ids(value: str) -> List[int]:
    result = []
    for part in value.replace(" ", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            result.append(int(part))
        except ValueError as error:
            raise ValueError(f"invalid id: {part!r}") from error
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Enrich Kinopoisk-linked titles with rich metadata")
    parser.add_argument("--ids", default="", help="comma-separated TMDB ids")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    parser.add_argument("--rps", type=float, default=KP_RPS)
    parser.add_argument("--concurrency", type=int, default=KP_CONCURRENCY, help="titles fetched at once")
    parser.add_argument("--only", default="", help="comma-separated families: details,facts,...")
    parser.add_argument("--force", action="store_true", help="ignore checked_at timestamps")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--max-requests", type=int, default=0)
    parser.add_argument("--max-runtime-minutes", type=int, default=MAX_RUNTIME_MINUTES)
    parser.add_argument("--daemon", action="store_true", help="Run daily at KP_RICH_RUN_AT")
    args = parser.parse_args()
    try:
        args.ids = parse_ids(args.ids)
    except ValueError as error:
        parser.error(str(error))
    args.rps = max(0.1, float(args.rps))
    args.limit = max(1, int(args.limit))
    if args.daemon:
        return asyncio.run(daemon(args))
    return asyncio.run(run_cycle(args))


if __name__ == "__main__":
    sys.exit(main())
