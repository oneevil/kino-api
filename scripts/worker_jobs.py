#!/usr/bin/env python3
"""Описание фоновых воркеров для ``worker_gate.py``.

Здесь хранится только инфраструктурная часть: какой скрипт запускать, какие
аргументы передавать, в какие переменные раскладывать расписание и как
называются основные опции. Пользовательские значения живут в
``config/kino.yml``.
"""

from __future__ import annotations

from typing import Any

JOBS: dict[str, dict[str, Any]] = {
    "daily-updater": {
        "script": "scripts/daily_updater.py",
        "args": ["--daemon"],
        "run_at_env": "UPDATER_RUN_AT",
        "timezone_env": "UPDATER_TIMEZONE",
        "retry_env": "UPDATER_RETRY_MINUTES",
        "default_enabled_env": "ENABLE_DAILY_UPDATER",
        "requires": ["tmdb", "kinopoisk", "omdb", "alloha"],
        "options": {},
    },
    "catalog-stats": {
        "script": "scripts/catalog_stats_refresh.py",
        "args": ["--daemon"],
        "interval_env": "CATALOG_STATS_INTERVAL_SECONDS",
        "interval_unit": "seconds",
        "default_enabled": True,
        "requires": [],
        "options": {},
    },
    "metadata-worker": {
        "script": "scripts/metadata_worker.py",
        "args": ["--daemon"],
        "run_at_env": "METADATA_WORKER_RUN_AT",
        "timezone_env": "METADATA_WORKER_TIMEZONE",
        "requires": ["tmdb"],
        "options": {
            "batch": "METADATA_WORKER_BATCH",
            "concurrency": "METADATA_WORKER_CONCURRENCY",
            "rps": "METADATA_WORKER_RPS",
            "version": "METADATA_WORKER_VERSION",
            "refresh_days": "METADATA_WORKER_REFRESH_DAYS",
            "not_found_days": "METADATA_WORKER_NOT_FOUND_DAYS",
            "cast_limit": "METADATA_WORKER_CAST_LIMIT",
            "credits": "METADATA_WORKER_CREDITS",
        },
    },
    "people-enrichment": {
        "script": "scripts/people_enrichment.py",
        "args": ["--daemon"],
        "run_at_env": "PEOPLE_RUN_AT",
        "timezone_env": "PEOPLE_TIMEZONE",
        "requires": ["tmdb"],
        "options": {
            "limit": "PEOPLE_LIMIT",
            "concurrency": "PEOPLE_CONCURRENCY",
            "rps": "PEOPLE_RPS",
            "recheck_days": "PEOPLE_RECHECK_DAYS",
            "max_runtime_minutes": "PEOPLE_MAX_RUNTIME_MINUTES",
        },
    },
    "imdb-dataset-worker": {
        "script": "scripts/imdb_dataset_worker.py",
        "args": ["--daemon", "--title-ratings"],
        "run_at_env": "IMDB_DATASET_RUN_AT",
        "timezone_env": "IMDB_DATASET_TIMEZONE",
        "requires": ["imdb"],
        "options": {
            "akas_interval_days": "IMDB_DATASET_AKAS_INTERVAL_DAYS",
            "batch_size": "IMDB_DATASET_BATCH_SIZE",
            "catch_up_minutes": "IMDB_DATASET_CATCH_UP_MINUTES",
            "keep_files": "IMDB_DATASET_KEEP_FILES",
            "title_ratings": "IMDB_DATASET_TITLE_RATINGS_ENABLED",
        },
    },
    "kp-description-worker": {
        "script": "scripts/kp_description_worker.py",
        "args": ["--daemon"],
        "run_at_env": "KP_DESCRIPTION_RUN_AT",
        "timezone_env": "KP_DESCRIPTION_TIMEZONE",
        "weekday_env": "KP_DESCRIPTION_WEEKDAY",
        "requires": ["kinopoisk"],
        "options": {
            "limit": "KP_DESCRIPTION_LIMIT",
            "rps": "KP_DESCRIPTION_RPS",
        },
    },
    "kp-audit-worker": {
        "script": "scripts/kp_audit_worker.py",
        "args": ["--daemon"],
        "run_at_env": "KP_AUDIT_RUN_AT",
        "timezone_env": "KP_AUDIT_TIMEZONE",
        "requires": ["kinopoisk"],
        "options": {
            "limit": "KP_AUDIT_LIMIT",
            "rps": "KP_AUDIT_RPS",
            "concurrency": "KP_AUDIT_CONCURRENCY",
        },
    },
    "kp-orphan-merge": {
        "script": "scripts/merge_kp_orphans.py",
        "args": ["--daemon"],
        "run_at_env": "KP_ORPHAN_RUN_AT",
        "timezone_env": "KP_ORPHAN_TIMEZONE",
        "requires": ["kinopoisk"],
        "options": {"limit": "KP_ORPHAN_LIMIT"},
    },
    "kp-ignored-backfill": {
        "script": "scripts/kp_ignored_backfill.py",
        "args": ["--daemon"],
        "run_at_env": "KP_BACKFILL_RUN_AT",
        "timezone_env": "KP_BACKFILL_TIMEZONE",
        "requires": ["kinopoisk"],
        "options": {
            "limit": "KP_BACKFILL_LIMIT",
            "min_year": "KP_BACKFILL_MIN_YEAR",
            "country": "KP_BACKFILL_COUNTRY",
            "exclude_country": "KP_BACKFILL_EXCLUDE_COUNTRY",
            "min_popularity": "KP_BACKFILL_MIN_POPULARITY",
        },
    },
    "kp-imdb-bulk": {
        "script": "scripts/kp_imdb_bulk.py",
        "args": ["--daemon"],
        "run_at_env": "KP_IMDB_BULK_RUN_AT",
        "timezone_env": "KP_IMDB_BULK_TIMEZONE",
        "requires": ["kinopoisk", "imdb"],
        "options": {},
    },
    "kp-stills-sync": {
        "script": "scripts/kp_stills_sync.py",
        "args": ["--daemon"],
        "run_at_env": "KP_STILLS_RUN_AT",
        "timezone_env": "KP_STILLS_TIMEZONE",
        "requires": ["kinopoisk"],
        "options": {
            "limit": "KP_STILLS_LIMIT",
            "recheck_days": "KP_STILLS_RECHECK_DAYS",
        },
    },
    "kp-seasons-sync": {
        "script": "scripts/kp_seasons_sync.py",
        "args": ["--daemon"],
        "run_at_env": "KP_SEASONS_RUN_AT",
        "timezone_env": "KP_SEASONS_TIMEZONE",
        "requires": ["kinopoisk"],
        "options": {
            "limit": "KP_SEASONS_LIMIT",
            "recheck_days": "KP_SEASONS_RECHECK_DAYS",
        },
    },
    "tmdb-alias-backfill": {
        "script": "scripts/tmdb_alias_backfill.py",
        "args": ["--daemon"],
        "run_at_env": "TMDB_ALIAS_RUN_AT",
        "timezone_env": "TMDB_ALIAS_TIMEZONE",
        "requires": ["tmdb"],
        "options": {
            "limit": "TMDB_ALIAS_LIMIT",
            "recheck_days": "TMDB_ALIAS_RECHECK_DAYS",
            "rps": "TMDB_ALIAS_RPS",
        },
    },
    "anime-metadata-worker": {
        "script": "scripts/anime_metadata_worker.py",
        "args": ["--daemon"],
        "interval_env": "ANIME_WORKER_INTERVAL_SECONDS",
        "interval_unit": "seconds",
        "requires": ["anime"],
        "options": {
            "id_batch": "ANIME_ID_BATCH",
            "rating_batch": "ANIME_RATING_BATCH",
        },
    },
    "tmdb-links-pages": {
        "script": "scripts/tmdb_links_pages.py",
        "args": ["--daemon"],
        "run_at_env": "TMDB_LINKS_RUN_AT",
        "timezone_env": "TMDB_LINKS_TIMEZONE",
        "requires": ["tmdb"],
        "options": {
            "limit": "TMDB_LINKS_LIMIT",
            "missing_limit": "TMDB_LINKS_MISSING_LIMIT",
            "backfill_missing": "TMDB_LINKS_BACKFILL_MISSING",
            "rps": "TMDB_LINKS_RPS",
            "pages": "TMDB_LINKS_PAGES",
            "max_ids": "TMDB_LINKS_MAX_IDS",
            "min_popularity": "TMDB_LINKS_MIN_POPULARITY",
        },
    },
    "tmdb-collections": {
        "script": "scripts/tmdb_collections_sync.py",
        "args": ["--daemon"],
        "run_at_env": "TMDB_COLLECTIONS_RUN_AT",
        "timezone_env": "TMDB_COLLECTIONS_TIMEZONE",
        "requires": ["tmdb"],
        "options": {
            "limit": "TMDB_COLLECTIONS_LIMIT",
            "rps": "TMDB_COLLECTIONS_RPS",
            "recheck_days": "TMDB_COLLECTIONS_RECHECK_DAYS",
        },
    },
    "kp-rich-sync": {
        "script": "scripts/kp_rich_sync.py",
        "args": ["--daemon"],
        "run_at_env": "KP_RICH_RUN_AT",
        "timezone_env": "KP_RICH_TIMEZONE",
        "requires": ["kinopoisk"],
        "options": {
            "limit": "KP_RICH_LIMIT",
            "rps": "KP_RICH_RPS",
            "actor_limit": "KP_RICH_ACTOR_LIMIT",
            "daily_limit": "KP_RICH_DAILY_LIMIT",
            "max_runtime_minutes": "KP_RICH_MAX_RUNTIME_MINUTES",
            "concurrency": "KP_RICH_CONCURRENCY",
        },
    },
    "episode-backfill": {
        "script": "scripts/backfill_missing_episodes.py",
        "args": ["--daemon"],
        "run_at_env": "EPISODE_BACKFILL_RUN_AT",
        "timezone_env": "EPISODE_BACKFILL_TIMEZONE",
        "requires": ["tmdb"],
        "options": {
            "limit": "EPISODE_BACKFILL_LIMIT",
            "concurrency": "EPISODE_BACKFILL_CONCURRENCY",
            "rps": "EPISODE_BACKFILL_RPS",
            "recheck_days": "EPISODE_BACKFILL_RECHECK_DAYS",
        },
    },
    "kp-collection-ids": {
        "script": "scripts/kp_collection_ids_audit.py",
        "args": ["--daemon"],
        "run_at_env": "KP_COLLECTION_IDS_RUN_AT",
        "timezone_env": "KP_COLLECTION_IDS_TIMEZONE",
        "requires": ["kinopoisk"],
        "options": {
            "limit": "KP_COLLECTION_IDS_LIMIT",
            "rps": "KP_COLLECTION_IDS_RPS",
            "recheck_days": "KP_COLLECTION_IDS_RECHECK_DAYS",
            "daily_limit": "KP_COLLECTION_IDS_DAILY_LIMIT",
        },
    },
    "kp-collections": {
        "script": "scripts/kp_collections_sync.py",
        "args": ["--daemon"],
        "run_at_env": "KP_COLLECTIONS_RUN_AT",
        "timezone_env": "KP_COLLECTIONS_TIMEZONE",
        "requires": ["kinopoisk"],
        "options": {
            "rps": "KP_COLLECTIONS_RPS",
            "timeout": "KP_COLLECTIONS_TIMEOUT",
            "retries": "KP_COLLECTIONS_RETRIES",
        },
    },
    "alloha-kp-fallback": {
        "script": "scripts/alloha_kp_fallback.py",
        "args": ["--daemon"],
        "run_at_env": "ALLOHA_FALLBACK_RUN_AT",
        "timezone_env": "ALLOHA_FALLBACK_TIMEZONE",
        "requires": ["alloha"],
        "options": {
            "limit": "ALLOHA_FALLBACK_LIMIT",
            "rps": "ALLOHA_FALLBACK_RPS",
            "recheck_days": "ALLOHA_FALLBACK_RECHECK_DAYS",
        },
    },
    "alloha-kp-validate": {
        "script": "scripts/validate_kp_alloha.py",
        "args": ["--daemon", "--report", "/audit/alloha_kp_validate_daily.csv"],
        "run_at_env": "ALLOHA_VALIDATE_RUN_AT",
        "timezone_env": "ALLOHA_VALIDATE_TIMEZONE",
        "requires": ["alloha", "kinopoisk"],
        "options": {
            "limit": "ALLOHA_VALIDATE_LIMIT",
            "rps": "ALLOHA_VALIDATE_RPS",
        },
    },
    "alloha-catalog": {
        "script": "scripts/alloha_bulk_import.py",
        "args": ["--daemon", "--report", "/audit/alloha_catalog_weekly.csv"],
        "run_at_env": "ALLOHA_RUN_AT",
        "timezone_env": "ALLOHA_TIMEZONE",
        "weekday_env": "ALLOHA_WEEKDAY",
        "requires": ["alloha"],
        "options": {},
    },
    "imdb-dataset-resolver": {
        "script": "scripts/resolve_imdb_ids.py",
        "args": ["--daemon"],
        "run_at_env": "IMDB_DATASET_RESOLVER_RUN_AT",
        "timezone_env": "IMDB_DATASET_RESOLVER_TIMEZONE",
        "weekday_env": "IMDB_DATASET_RESOLVER_WEEKDAY",
        "requires": ["imdb"],
        "options": {
            "daily_schedule": "IMDB_DATASET_RESOLVER_DAILY_RUN_AT",
            "daily_limit": "IMDB_DATASET_RESOLVER_DAILY_LIMIT",
            "min_year": "IMDB_DATASET_RESOLVER_MIN_YEAR",
            "country": "IMDB_DATASET_RESOLVER_COUNTRY",
            "popular_limit": "IMDB_DATASET_RESOLVER_POPULAR_LIMIT",
            "recheck_days": "IMDB_DATASET_RESOLVER_RECHECK_DAYS",
        },
    },
    "imdb-graphql-audit": {
        "script": "scripts/imdb_graphql_audit.py",
        "args": ["--daemon"],
        "run_at_env": "IMDB_GRAPHQL_AUDIT_RUN_AT",
        "timezone_env": "IMDB_GRAPHQL_AUDIT_TIMEZONE",
        "weekday_env": "IMDB_GRAPHQL_AUDIT_WEEKDAY",
        "requires": ["imdb"],
        "options": {
            "daily_schedule": "IMDB_GRAPHQL_AUDIT_DAILY_RUN_AT",
            "limit": "IMDB_GRAPHQL_AUDIT_LIMIT",
            "daily_limit": "IMDB_GRAPHQL_AUDIT_DAILY_LIMIT",
            "all_limit": "IMDB_GRAPHQL_AUDIT_ALL_LIMIT",
            "min_year": "IMDB_GRAPHQL_AUDIT_MIN_YEAR",
        },
    },
    "alloha-tmdb-backfill": {
        "script": "scripts/alloha_tmdb_backfill.py",
        "args": ["--daemon"],
        "run_at_env": "ALLOHA_TMDB_RUN_AT",
        "timezone_env": "ALLOHA_TMDB_TIMEZONE",
        "requires": ["alloha", "tmdb"],
        "options": {
            "limit": "ALLOHA_TMDB_LIMIT",
            "rps": "ALLOHA_TMDB_RPS",
            "recheck_days": "ALLOHA_TMDB_RECHECK_DAYS",
        },
    },
    "tmdb-reconcile": {
        "script": "scripts/reconcile_tmdb_ids.py",
        "args": ["--daemon", "--apply", "--allow-type-move"],
        "run_at_env": "TMDB_RECONCILE_RUN_AT",
        "timezone_env": "TMDB_RECONCILE_TIMEZONE",
        "requires": ["tmdb"],
        "options": {
            "limit": "TMDB_RECONCILE_LIMIT",
            "budget": "TMDB_RECONCILE_BUDGET",
        },
    },
    "catalog-sync-export": {
        "script": "scripts/catalog_sync_worker.py",
        "args": ["--role", "export", "--daemon"],
        "run_at_env": "CATALOG_SYNC_EXPORT_RUN_AT",
        "timezone_env": "CATALOG_SYNC_TIMEZONE",
        "source": "catalog_sync",
        "source_roles": ["export"],
        "requires": [],
        "options": {},
    },
    "catalog-sync-import": {
        "script": "scripts/catalog_sync_worker.py",
        "args": ["--role", "import", "--daemon"],
        "interval_env": "CATALOG_SYNC_IMPORT_INTERVAL_MINUTES",
        "interval_unit": "minutes",
        "timezone_env": "CATALOG_SYNC_TIMEZONE",
        "source": "catalog_sync",
        "source_roles": ["import"],
        "requires": [],
        "options": {},
    },
    "introdb-worker": {
        "script": "scripts/introdb_worker.py",
        "args": ["--daemon"],
        "default_enabled_env": "ENABLE_INTRODB_WORKER",
        "requires_env_true": "ENABLE_INTRODB_WORKER",
        "requires": ["introdb"],
        "options": {},
    },
}


def job(name: str) -> dict[str, Any]:
    try:
        return JOBS[name]
    except KeyError as error:
        raise SystemExit(f"unknown worker job: {name}") from error


for _name, _job in JOBS.items():
    _job.setdefault("name", _name)
