#!/usr/bin/env python3
"""Catalog sync export/import worker.

Source role (``CATALOG_SYNC_ROLE=export``)
    Reads ``catalog_sync_outbox``, writes gzipped change files plus a manifest
    into ``CATALOG_SYNC_EXPORT_DIR`` and acknowledges the exported outbox rows.

Target role (``CATALOG_SYNC_ROLE=import``)
    Polls the source URL from ``CATALOG_SYNC_SOURCE_URL`` on its own schedule,
    verifies the manifest, downloads every not-yet-applied file, applies it to
    the local database and records it in ``catalog_sync_applied``.

Only catalog tables are synced.  Users, API keys, response caches, provider
quotas and metrics stay local to each database.
"""

from __future__ import annotations

import argparse
import asyncio
import gzip
import hashlib
import json
import logging
import os
import re
import signal
import sys
import time
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping
from urllib.parse import quote
from zoneinfo import ZoneInfo

import aiohttp
import asyncpg

LOG = logging.getLogger("catalog-sync")

DEFAULT_TABLES: tuple[str, ...] = (
    "titles",
    "seasons",
    "episodes",
    "cast_crew",
    "movie_cast",
    "title_kp_rich",
    "item_title_aliases",
    "title_tmdb_links",
    "kp_collections",
    "kp_external_ids",
    "kp_season_cards",
    "kp_persons",
    "aniskip_segments",
    "skip_timestamps",
    "skip_timestamp_cuts",
    "skip_timestamp_providers",
    "anime_mappings",
    "anime_fillers",
    "xem_series",
    "xem_episode_mappings",
    "imdb_id_aliases",
)

# A target may lag behind local migrations that do not affect synced data.
# Everything else can change synced-table behaviour (trigger, unique index,
# default, NOT NULL) and must be applied before importing catalog changes.
DATA_UNRELATED_MIGRATIONS = frozenset({"124", "127", "129", "130"})

# Additive columns and their migration are omitted from the legacy manifest
# schema.  Targets that have not applied the migration keep validating and
# importing the old table shape; newer targets accept payloads both with and
# without the optional keys and never null out local values from old files.
OPTIONAL_MIGRATIONS = frozenset({"128"})
OPTIONAL_SYNC_COLUMNS: dict[str, frozenset[str]] = {
    "titles": frozenset({
        "tmdb_collection",
        "production_companies",
        "networks",
        "spoken_languages",
        "original_language",
        "keywords",
        "creators",
    }),
}

# Technical tables must never be configured for catalog sync, even if an
# operator supplies an explicit CATALOG_SYNC_TABLES list.
TECHNICAL_SYNC_TABLES = frozenset({
    "users", "user_api_keys", "user_sessions", "telegram_login_challenges",
    "auth_rate_limits", "api_key_rate_limits", "ip_rate_limits",
    "api_response_cache", "api_metrics_hourly", "provider_usage",
    "provider_usage_media", "provider_request_budget", "provider_token_buckets",
    "provider_rate_limits", "provider_key_state", "enrichment_cache",
    "scheduled_job_runs", "catalog_sync_outbox", "catalog_sync_applied",
    "catalog_sync_state", "database_sync_changes", "recommendation_cache",
    "recommendation_person_cache", "recommendation_features", "catalog_stats",
    "api_migrations", "external_dump_state", "imdb_dataset_state",
    "skipdb_segments", "skipdb_sync_state", "stg_imdb_akas",
    "stg_imdb_covered_seasons", "stg_imdb_episodes", "stg_imdb_ratings",
    # trackers' sessions and accounts (kg_kv), the panel's and KinoGo's journals, the raw tracks queue, mail tokens
    "kg_kv", "kg_panel_audit", "kg_events", "probe_inbox", "email_action_tokens",
    "kg.seed_log", "kg.probe_log", "kg.rel_submit_log", "kg.hash_miss",
})

# Optional per-table column exclusions.  Empty by default: the source is the
# catalog authority, including posters, ratings and images.  A target that
# wants to own a column locally can list it in CATALOG_SYNC_EXCLUDED_COLUMNS.
DEFAULT_EXCLUDED_COLUMNS: dict[str, tuple[str, ...]] = {}

EXPORT_LOCK = "kino:catalog-sync:export"
IMPORT_LOCK = "kino:catalog-sync:import"
# A full mirror re-hash is cheap for a normal 30-day window.  Above this
# threshold the fast path still checks every size and hashes the newest file;
# an explicit full verification can be run in a maintenance window.
MIRROR_FULL_SHA_MAX_BYTES = 1024 * 1024 * 1024

# Columns that may need a transient value when a non-PK unique key is swapped
# inside one import batch.  The importer only runs this on 23505, never on the
# hot path.  Partial unique indexes cannot be deferred, and the source workers
# use the corresponding ON CONFLICT arbiters, so deferrable constraints are not
# an option.
SCRATCH_COLUMNS: dict[str, tuple[str, ...]] = {
    "titles": ("kp_id", "rating_kp", "votes_kp", "imdb_id", "rating_imdb", "votes_imdb"),
    "episodes": ("episode_number",),
    "seasons": ("season_number",),
    "anime_mappings": ("season_number",),
    "anime_fillers": ("episode_number",),
    "xem_episode_mappings": ("season_number", "episode_number"),
    "skip_timestamps": ("season_number", "episode_number"),
    "skip_timestamp_providers": ("season_number", "episode_number"),
    "skip_timestamp_cuts": ("season_number", "episode_number"),
    "kp_season_cards": ("season_number",),
}

# Full secondary unique keys that can be held by a different primary key.
# The normal scratch pass only touches rows whose PK is in the incoming batch;
# a source merge (for example, a negative placeholder merged into a real item)
# can leave the old unique value on a different target row.  Clear/move that
# value first, then the normal upsert can claim it.
UNIQUE_CONFLICT_KEYS: dict[str, tuple[str, ...]] = {
    "episodes": ("season_id", "episode_number"),
    "seasons": ("tmdb_id", "season_number"),
    "anime_mappings": ("mal_id", "tmdb_id", "media_type", "season_number"),
    "anime_fillers": ("mal_id", "episode_number"),
    "xem_episode_mappings": ("tvdb_id", "season_number", "episode_number"),
    "skip_timestamps": ("tmdb_id", "media_type", "season_number", "episode_number"),
    "skip_timestamp_providers": (
        "tmdb_id", "media_type", "season_number", "episode_number", "provider",
    ),
    "skip_timestamp_cuts": (
        "tmdb_id", "media_type", "season_number", "episode_number", "provider", "duration_ms",
    ),
}

TABLE_NAME_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
FILE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
RUN_AT_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")

TableMeta = dict[str, Any]


def quote_ident(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("identifier must be a non-empty string")
    return '"' + value.replace('"', '""') + '"'


def validate_table_name(value: str) -> str:
    if not TABLE_NAME_RE.match(value):
        raise ValueError(f"invalid table name: {value!r}")
    return value


def parse_tables(value: str | None) -> tuple[str, ...]:
    raw = value if value is not None and value.strip() else ",".join(DEFAULT_TABLES)
    tables = tuple(dict.fromkeys(validate_table_name(part.strip()) for part in raw.split(",") if part.strip()))
    technical = sorted(set(tables) & TECHNICAL_SYNC_TABLES)
    if technical:
        raise ValueError("technical tables cannot be synced: " + ", ".join(technical))
    if not tables:
        raise ValueError("at least one sync table is required")
    return tables


def parse_excluded(value: str | None) -> dict[str, frozenset[str]]:
    if not value or not value.strip():
        return {table: frozenset(columns) for table, columns in DEFAULT_EXCLUDED_COLUMNS.items()}
    payload = json.loads(value)
    if not isinstance(payload, dict):
        raise ValueError("excluded columns must be a JSON object")
    result: dict[str, frozenset[str]] = {}
    for table, columns in payload.items():
        table_name = validate_table_name(str(table))
        if not isinstance(columns, list) or any(not isinstance(column, str) for column in columns):
            raise ValueError(f"excluded columns for {table_name} must be a list of strings")
        result[table_name] = frozenset(columns)
    return result


TABLE_POLICIES = {"source_wins", "target_wins", "newer_wins", "ignore"}


def parse_table_policies(value: str | None) -> dict[str, str]:
    if not value or not value.strip():
        return {}
    payload = json.loads(value)
    if not isinstance(payload, dict):
        raise ValueError("CATALOG_SYNC_TABLE_POLICIES must be a JSON object")
    result: dict[str, str] = {}
    for table, policy in payload.items():
        table_name = validate_table_name(str(table))
        normalized = str(policy).strip().lower()
        if normalized not in TABLE_POLICIES:
            raise ValueError(f"unknown sync policy for {table_name}: {policy!r}")
        result[table_name] = normalized
    return result


def env_flag(name: str) -> bool:
    value = os.environ[name].strip().lower()
    return value in {"1", "true", "yes", "on"}


def pg_flag(value: Any) -> bool:
    """asyncpg returns PostgreSQL ``char`` flags as bytes (b"\\x00") or spaces."""
    if isinstance(value, (bytes, bytearray)):
        return any(byte not in (0, 32) for byte in value)
    return bool((value or "").strip())


def pg_char(value: Any) -> str:
    if isinstance(value, (bytes, bytearray)):
        return value.decode("ascii", "ignore").strip("\x00 ")
    return str(value or "").strip()


def parse_run_at(value: str) -> tuple[int, int]:
    match = RUN_AT_RE.match(value.strip())
    if not match:
        raise ValueError("run time must be HH:MM")
    return int(match.group(1)), int(match.group(2))


def parse_run_times(value: str) -> tuple[tuple[int, int], ...]:
    """Parse one or more comma-separated HH:MM times."""
    times = []
    for part in str(value).split(","):
        if not part.strip():
            continue
        times.append(parse_run_at(part))
    if not times:
        raise ValueError("at least one run time is required")
    return tuple(sorted(set(times)))


def next_run_at(now: datetime, run_at: str, timezone_name: str) -> datetime:
    hour, minute = parse_run_at(run_at)
    zone = ZoneInfo(timezone_name)
    local_now = now.astimezone(zone)
    candidate = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= local_now:
        candidate += timedelta(days=1)
    return candidate.astimezone(timezone.utc)


def next_run_at_any(now: datetime, run_at: str, timezone_name: str) -> datetime:
    """Return the nearest future time from a comma-separated schedule."""
    zone = ZoneInfo(timezone_name)
    local_now = now.astimezone(zone)
    candidates = []
    for hour, minute in parse_run_times(run_at):
        candidate = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate <= local_now:
            candidate += timedelta(days=1)
        candidates.append(candidate)
    return min(candidates).astimezone(timezone.utc)


def parse_base_date(value: str | None) -> datetime | None:
    text = (value or "").strip()
    if not text:
        return None
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def validate_first_import(applied: Iterable[str], files: Iterable[Mapping[str, Any]], base_date: str | None) -> None:
    """A target with no applied files must declare its real seed date."""
    if tuple(applied):
        return
    if not tuple(files):
        return
    baseline = parse_base_date(base_date)
    if baseline is None or baseline <= datetime(1970, 1, 1, tzinfo=timezone.utc):
        raise RuntimeError(
            "target has no applied sync files; set CATALOG_SYNC_BASE_DATE to the seed dump date "
            "(not the 1970 placeholder) before the first import"
        )


def validate_base_date(manifest: Mapping[str, Any], base_date: str | None, max_gap_hours: float) -> None:
    """A target seeded before the oldest retained file cannot be brought up to date."""
    baseline = parse_base_date(base_date)
    if baseline is None:
        return
    files = manifest.get("files") or []
    if not files:
        return
    oldest = min(
        datetime.fromisoformat(str(entry["created_at"])).astimezone(timezone.utc)
        for entry in files
        if entry.get("created_at")
    )
    if oldest - baseline > timedelta(hours=max_gap_hours):
        raise RuntimeError(
            "target base is older than the retained sync files; re-seed the target from a fresh dump "
            f"(base {baseline.isoformat()}, oldest retained file {oldest.isoformat()})"
        )


def validate_applied_history(rows: Iterable[Mapping[str, Any]], base_date: str | None, max_gap_hours: float) -> None:
    """A running target must have started applying files next to its seed date."""
    baseline = parse_base_date(base_date)
    if baseline is None:
        return
    dates = [
        row["source_created_at"]
        for row in rows
        if row.get("source_created_at") is not None
    ]
    if not dates:
        return
    earliest = min(dates)
    if earliest.tzinfo is None:
        earliest = earliest.replace(tzinfo=timezone.utc)
    if earliest - baseline > timedelta(hours=max_gap_hours):
        raise RuntimeError(
            "target sync history starts later than its seed date; re-seed the target from a fresh dump "
            f"(base {baseline.isoformat()}, earliest applied file {earliest.isoformat()})"
        )


def local_dsn() -> str:
    explicit = os.environ["CATALOG_SYNC_LOCAL_DATABASE_URL"].strip()
    if explicit:
        return explicit
    user = os.environ["DB_USER"]
    password = os.environ["DB_PASSWORD"]
    host = os.environ["DB_HOST"]
    port = os.environ["DB_PORT"]
    name = os.environ["DB_NAME"]
    if not password:
        raise RuntimeError("DB_PASSWORD is required")
    return f"postgresql://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}/{quote(name, safe='')}"


def migration_number(name: Any) -> str:
    """Return the numeric prefix of an ``api_migrations`` name."""
    match = re.match(r"\s*(\d+)", str(name))
    return match.group(1) if match else str(name)


def check_missing_migrations(
    source_migrations: Iterable[str],
    local_migrations: Iterable[str],
) -> list[str]:
    """Fail on migrations that can change synced-table behaviour.

    Only ``DATA_UNRELATED_MIGRATIONS`` may be absent on a target.  The old
    behaviour allowed every missing migration as long as columns and primary
    keys matched, which silently skipped triggers, unique indexes and defaults.
    A new migration must be added here explicitly if it really cannot affect
    catalog data.
    """
    missing = sorted(set(source_migrations) - set(local_migrations))
    if not missing:
        return []
    blocking = [
        name for name in missing
        if migration_number(name) not in DATA_UNRELATED_MIGRATIONS
    ]
    if blocking:
        raise RuntimeError(
            "target database is missing data-related migrations; apply them "
            "before catalog sync: " + ", ".join(blocking)
        )
    LOG.warning(
        "target database is missing data-unrelated migrations; continuing: %s",
        ", ".join(missing),
    )
    return missing


def manifest_migrations(migrations: Iterable[str]) -> list[str]:
    return [
        name for name in migrations
        if migration_number(name) not in OPTIONAL_MIGRATIONS
    ]


def sync_columns(table: str, info: Mapping[str, Any]) -> list[dict[str, Any]]:
    optional = OPTIONAL_SYNC_COLUMNS.get(table, frozenset())
    return [
        column for column in info["columns"]
        if column["name"] not in optional
    ]


def schema_snapshot(meta: Mapping[str, TableMeta], migrations: Iterable[str]) -> dict[str, Any]:
    return {
        "migrations": manifest_migrations(migrations),
        "tables": schema_tables(meta),
    }


def validate_manifest_schema(
    manifest: Mapping[str, Any],
    meta: Mapping[str, TableMeta],
    local_migrations: Iterable[str],
    tables: Iterable[str],
) -> None:
    schema = manifest.get("schema")
    if not isinstance(schema, dict):
        raise RuntimeError("sync manifest has no schema")
    source_migrations = set(schema.get("migrations") or [])
    check_missing_migrations(source_migrations, local_migrations)
    remote_tables = schema.get("tables")
    if not isinstance(remote_tables, dict):
        raise RuntimeError("sync manifest has no table schema")
    local_names = set(tables)
    remote_names = set(remote_tables)
    if remote_names != local_names:
        missing = sorted(remote_names - local_names)
        extra = sorted(local_names - remote_names)
        details = []
        if missing:
            details.append("manifest tables missing from CATALOG_SYNC_TABLES: " + ", ".join(missing))
        if extra:
            details.append("CATALOG_SYNC_TABLES tables missing from manifest: " + ", ".join(extra))
        raise RuntimeError("; ".join(details))
    for table in tables:
        remote = remote_tables.get(table)
        if not isinstance(remote, dict):
            raise RuntimeError(f"sync manifest is missing table {table}")
        local_columns = [
            [column["name"], column["data_type"], bool(column["generated"])]
            for column in sync_columns(table, meta[table])
        ]
        if remote.get("columns") != local_columns:
            raise RuntimeError(f"sync schema mismatch for {table}; apply the same migrations on both databases")
        if remote.get("primary_key") != list(meta[table]["primary_key"]):
            raise RuntimeError(f"sync primary key mismatch for {table}")


def schema_tables(meta: Mapping[str, TableMeta]) -> dict[str, Any]:
    return {
        table: {
            "columns": [
                [column["name"], column["data_type"], bool(column["generated"])]
                for column in sync_columns(table, info)
            ],
            "primary_key": list(info["primary_key"]),
        }
        for table, info in meta.items()
    }


def schema_digest(meta: Mapping[str, TableMeta]) -> str:
    """Stable hash of the synced table shapes, comparable on source and target."""
    payload = json.dumps(
        {"tables": schema_tables(meta)},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def version_schema_matches(
    version: Mapping[str, Any],
    meta: Mapping[str, TableMeta],
    local_migrations: Iterable[str],
) -> tuple[bool, str]:
    """Cheap check used before downloading the full manifest."""
    source_migrations = set(version.get("migrations") or [])
    check_missing_migrations(source_migrations, local_migrations)
    if version.get("schema_hash") != schema_digest(meta):
        return False, "sync schema mismatch; fetch the manifest for details"
    return True, ""


def version_matches_local(
    version: Mapping[str, Any],
    latest: Mapping[str, Any] | None = None,
    last_seq: int | None = None,
    source_id: str | None = None,
) -> bool:
    """True when the target already applied the newest published sequence.

    The legacy sha256 comparison is kept for an old source that has no
    latest_seq.  A relay still verifies its local mirror separately in
    ``mirror_is_current``.
    """
    remote_source = version.get("source_id")
    if remote_source and source_id and str(remote_source) != str(source_id):
        return False
    latest_seq = version.get("latest_seq")
    if latest_seq is not None:
        return last_seq is not None and int(last_seq) == int(latest_seq)
    remote = version.get("latest")
    if remote is None:
        return True
    if latest is None:
        return False
    return bool(remote.get("sha256")) and remote.get("sha256") == latest.get("sha256")


def latest_applied(rows: Iterable[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    ordered = sorted(
        rows,
        key=lambda row: row.get("source_created_at") or row.get("applied_at"),
        reverse=True,
    )
    return ordered[0] if ordered else None


def parse_version_payload(raw: bytes) -> Mapping[str, Any]:
    version = json.loads(raw)
    if not isinstance(version, dict) or version.get("version") != 1:
        raise RuntimeError("unsupported catalog sync version payload")
    if not isinstance(version.get("migrations", []), list):
        raise RuntimeError("catalog sync version payload has invalid migrations")
    return version


def mirror_entry_ok(path: Path, entry: Mapping[str, Any], verify_sha: bool) -> bool:
    try:
        stat = path.stat()
    except (OSError, TypeError, ValueError):
        return False
    if not path.is_file() or stat.st_size != int(entry.get("bytes", -1)):
        return False
    if verify_sha:
        try:
            return sha256_file(path) == entry.get("sha256")
        except OSError:
            return False
    return True


def mirror_is_current(export_dir: str | Path, version: Mapping[str, Any]) -> bool:
    """A relay may skip the manifest only when its local mirror is complete."""
    try:
        manifest = read_manifest(export_dir)
    except (OSError, ValueError, RuntimeError):
        return False
    if manifest.get("source_id") != version.get("source_id"):
        return False
    if version.get("schema_hash") and manifest.get("schema_hash") != version.get("schema_hash"):
        return False
    if manifest.get("latest_seq") != version.get("latest_seq"):
        return False
    # The mirror may deliberately have a newer min_seq than the source when a
    # fresh seed already contains the oldest retained files.
    files = manifest.get("files") or []
    remote = version.get("latest")
    if version.get("latest_seq") is None:
        if remote is None:
            return not files
        if not files or files[-1].get("sha256") != remote.get("sha256"):
            return False
    directory = Path(export_dir) / "files"
    total = sum(int(entry.get("bytes", 0) or 0) for entry in files if isinstance(entry, dict))
    verify_all_sha = total <= MIRROR_FULL_SHA_MAX_BYTES
    latest_seq = version.get("latest_seq")
    for entry in files:
        if not isinstance(entry, dict):
            return False
        verify_sha = verify_all_sha or entry.get("export_seq") == latest_seq
        if not mirror_entry_ok(directory / str(entry.get("name")), entry, verify_sha):
            return False
    return True


def topological_order(meta: Mapping[str, TableMeta]) -> list[str]:
    dependencies = {table: set(info["dependencies"]) for table, info in meta.items()}
    order: list[str] = []
    visited: set[str] = set()
    visiting: set[str] = set()

    def visit(table: str) -> None:
        if table in visited:
            return
        if table in visiting:
            raise RuntimeError(f"cyclic foreign keys are not supported by sync: {table}")
        visiting.add(table)
        for dependency in dependencies.get(table, ()):  # pragma: no branch - small set
            visit(dependency)
        visiting.remove(table)
        visited.add(table)
        order.append(table)

    for table in meta:
        visit(table)
    return order


def validate_foreign_keys(rows: Iterable[Mapping[str, Any]]) -> None:
    """Reject FK shapes whose delete/create order cannot be made safe by id order.

    ON DELETE CASCADE lets a parent delete remove its children first.  A
    nullable FK cannot be ordered by outbox id: a child may be created with
    NULL, then the parent, then the child is linked in a later update.
    """
    for row in rows:
        if pg_char(row.get("confdeltype")) != "c":
            raise RuntimeError(
                f"sync foreign key {row.get('conname')} on {row.get('child')} is not ON DELETE CASCADE; "
                "catalog sync needs cascading deletes"
            )
        if row.get("condeferrable"):
            raise RuntimeError(
                f"sync foreign key {row.get('conname')} on {row.get('child')} is deferrable; "
                "catalog sync cannot order a child inserted before its parent"
            )
        if not row.get("all_not_null"):
            raise RuntimeError(
                f"sync foreign key {row.get('conname')} on {row.get('child')} has a nullable column; "
                "catalog sync cannot order a child created before its parent"
            )


async def load_meta(conn: asyncpg.Connection, tables: Iterable[str]) -> dict[str, TableMeta]:
    table_list = list(tables)
    column_rows = await conn.fetch(
        """
        SELECT c.relname AS table_name,
               a.attname AS column_name,
               format_type(a.atttypid, a.atttypmod) AS data_type,
               a.attidentity AS identity_kind,
               a.attgenerated AS generated_kind,
               a.attnum
          FROM pg_class c
          JOIN pg_namespace n ON n.oid = c.relnamespace
          JOIN pg_attribute a ON a.attrelid = c.oid
         WHERE n.nspname = 'public'
           AND c.relkind IN ('r', 'p')
           AND c.relname = ANY($1::text[])
           AND a.attnum > 0
           AND NOT a.attisdropped
         ORDER BY c.relname, a.attnum
        """,
        table_list,
    )
    key_rows = await conn.fetch(
        """
        SELECT c.relname AS table_name, a.attname AS column_name, k.ord
          FROM pg_class c
          JOIN pg_namespace n ON n.oid = c.relnamespace
          JOIN pg_index i ON i.indrelid = c.oid AND i.indisprimary
          JOIN unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord) ON TRUE
          JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = k.attnum
         WHERE n.nspname = 'public'
           AND c.relname = ANY($1::text[])
         ORDER BY c.relname, k.ord
        """,
        table_list,
    )
    foreign_rows = await conn.fetch(
        """
        SELECT child.relname AS child,
               parent.relname AS parent,
               con.conname,
               con.confdeltype,
               con.condeferrable,
               bool_and(a.attnotnull) AS all_not_null
          FROM pg_constraint con
          JOIN pg_class child ON child.oid = con.conrelid
          JOIN pg_class parent ON parent.oid = con.confrelid
          JOIN pg_namespace n ON n.oid = child.relnamespace
          JOIN unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord) ON TRUE
          JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
         WHERE con.contype = 'f'
           AND n.nspname = 'public'
           AND child.relname = ANY($1::text[])
           AND parent.relname = ANY($1::text[])
         GROUP BY child.relname, parent.relname, con.conname, con.confdeltype, con.condeferrable
        """,
        table_list,
    )

    meta: dict[str, TableMeta] = {}
    for table in table_list:
        meta[table] = {"columns": [], "primary_key": [], "dependencies": set()}
    for row in column_rows:
        table = row["table_name"]
        if table not in meta:
            continue
        meta[table]["columns"].append(
            {
                "name": row["column_name"],
                "data_type": row["data_type"],
                "identity": pg_flag(row["identity_kind"]),
                "generated": pg_flag(row["generated_kind"]),
            }
        )
    for row in key_rows:
        table = row["table_name"]
        if table in meta:
            meta[table]["primary_key"].append(row["column_name"])
    for row in foreign_rows:
        child = row["child"]
        parent = row["parent"]
        if child in meta and parent in meta:
            meta[child]["dependencies"].add(parent)
    validate_foreign_keys(foreign_rows)

    missing = [table for table in table_list if not meta[table]["columns"]]
    if missing:
        raise RuntimeError(f"sync tables are missing on the server: {', '.join(missing)}")
    missing_keys = [table for table in table_list if not meta[table]["primary_key"]]
    if missing_keys:
        raise RuntimeError(f"sync tables have no primary key: {', '.join(missing_keys)}")
    for info in meta.values():
        info["column_types"] = {column["name"]: column["data_type"] for column in info["columns"]}
    return meta


def build_delete(meta: TableMeta, table: str, keys: list[Mapping[str, Any]]) -> tuple[str, str]:
    primary_key = meta["primary_key"]
    conditions = " AND ".join(
        f"t.{quote_ident(name)} = k.{quote_ident(name)}" for name in primary_key
    )
    # jsonb_populate_recordset reuses the real row type, so enum, domain and
    # composite primary-key columns are cast by PostgreSQL instead of by us.
    sql = (
        f"DELETE FROM public.{quote_ident(table)} AS t "
        f"USING jsonb_populate_recordset(NULL::public.{quote_ident(table)}, $1::jsonb) AS k "
        f"WHERE {conditions}"
    )
    return sql, json.dumps(keys, ensure_ascii=False, separators=(",", ":"))


def build_upsert(
    meta: TableMeta,
    table: str,
    rows: list[Mapping[str, Any]],
    excluded: frozenset[str],
    policy: str = "source_wins",
) -> tuple[str, str]:
    columns = [column for column in meta["columns"] if not column["generated"]]
    optional = OPTIONAL_SYNC_COLUMNS.get(table, frozenset())
    if optional and rows:
        # Mixed exports can appear around a migration.  Only write an optional
        # column when every row in this batch carries the key; old files then
        # never overwrite newer target values with NULL.
        present = {
            name for name in optional
            if all(name in row for row in rows)
        }
        columns = [
            column for column in columns
            if column["name"] not in optional or column["name"] in present
        ]
    column_names = [column["name"] for column in columns]
    column_sql = ", ".join(quote_ident(name) for name in column_names)
    identity = any(column["identity"] for column in columns)
    override = " OVERRIDING SYSTEM VALUE" if identity else ""
    primary_key = meta["primary_key"]
    updates = [
        name
        for name in column_names
        if name not in primary_key and name not in excluded
    ]
    if policy in {"target_wins", "ignore"}:
        updates = []
    if policy == "newer_wins" and "updated_at" not in meta["column_types"]:
        raise RuntimeError(f"newer_wins requires an updated_at column on {table}")
    conflict = f"ON CONFLICT ({', '.join(quote_ident(name) for name in primary_key)}) DO "
    if updates:
        conflict += "UPDATE SET " + ", ".join(
            f"{quote_ident(name)} = EXCLUDED.{quote_ident(name)}" for name in updates
        )
        if policy == "newer_wins":
            conflict += (
                ' WHERE EXCLUDED."updated_at" IS NOT NULL'
                ' AND (t."updated_at" IS NULL OR EXCLUDED."updated_at" > t."updated_at")'
            )
    else:
        conflict += "NOTHING"
    sql = (
        f"INSERT INTO public.{quote_ident(table)} AS t ({column_sql}){override} "
        f"SELECT {column_sql} FROM jsonb_populate_recordset(NULL::public.{quote_ident(table)}, $1::jsonb) "
        f"{conflict}"
    )
    return sql, json.dumps(rows, ensure_ascii=False, separators=(",", ":"))


def build_conflict_clear(
    table: str,
    rows: list[Mapping[str, Any]],
    excluded: frozenset[str] = frozenset(),
) -> tuple[str, ...]:
    """Release secondary unique keys held by a row with a different PK.

    ``build_scratch_update`` only moves rows whose primary key is in the
    incoming batch.  A source merge can transfer a unique value (for example
    ``kp_id``) from a negative placeholder to a real row, while the placeholder
    itself is updated in a later file.  The target would still have the old
    value on the placeholder and the real row's upsert would hit the unique
    index.

    For ``titles`` the stale holder is a source-owned duplicate marker,
    so only its key columns are cleared.  For the other catalog tables a
    conflicting row outside the payload is target-only drift under
    ``source_wins``; it is deleted (with FK cascades) instead of being moved to
    a permanent negative sentinel.
    """
    if not rows:
        return ()
    columns = SCRATCH_COLUMNS.get(table)
    if not columns:
        return ()
    blocked = sorted(set(columns) & set(excluded))
    if blocked:
        raise RuntimeError(
            f"unique conflict on {table}: scratch columns are excluded from sync: "
            + ", ".join(blocked)
        )
    source = f"jsonb_populate_recordset(NULL::public.{quote_ident(table)}, $1::jsonb)"
    if table == "titles":
        kp_columns = ("kp_id", "rating_kp", "votes_kp")
        imdb_columns = ("imdb_id", "rating_imdb", "votes_imdb", "omdb_ratings")
        kp_assignments = ", ".join(f"{quote_ident(name)} = NULL" for name in kp_columns)
        imdb_assignments = ", ".join(f"{quote_ident(name)} = NULL" for name in imdb_columns)
        return (
            f"UPDATE public.{quote_ident(table)} AS t SET {kp_assignments} "
            f"FROM {source} AS v "
            'WHERE t."kp_id" IS NOT NULL AND v."kp_id" IS NOT NULL '
            'AND t."kp_id" = v."kp_id"',
            f"UPDATE public.{quote_ident(table)} AS t SET {imdb_assignments} "
            f"FROM {source} AS v "
            'WHERE t."imdb_id" IS NOT NULL AND t."imdb_id" <> \'\' '
            'AND v."imdb_id" IS NOT NULL AND v."imdb_id" <> \'\' '
            'AND t."imdb_id" = v."imdb_id"',
        )
    keys = UNIQUE_CONFLICT_KEYS.get(table)
    if not keys:
        return ()
    match = " AND ".join(
        f"t2.{quote_ident(name)} IS NOT DISTINCT FROM v.{quote_ident(name)}"
        for name in keys
    )
    return (
        f"DELETE FROM public.{quote_ident(table)} AS t "
        "WHERE t.id IN ("
        "SELECT t2.id "
        f"FROM public.{quote_ident(table)} AS t2 "
        f"WHERE EXISTS (SELECT 1 FROM {source} AS v WHERE {match}) "
        f"AND NOT EXISTS (SELECT 1 FROM {source} AS b WHERE b.id = t2.id)"
        ")",
    )


def build_scratch_update(
    meta: TableMeta,
    table: str,
    rows: list[Mapping[str, Any]],
    excluded: frozenset[str],
    policy: str = "source_wins",
) -> str:
    """Move only the batch's unique-key values aside before a retry.

    This is used exclusively after a 23505 from ``ON CONFLICT (primary key)``.
    Partial unique indexes cannot be deferred and the source workers use these
    same unique columns as ON CONFLICT arbiters, so the import must resolve the
    conflict inside its own transaction.
    """
    columns = SCRATCH_COLUMNS.get(table)
    if not columns:
        raise RuntimeError(
            f"unique conflict on {table}: no scratch strategy; re-seed the target"
        )
    blocked = sorted(set(columns) & set(excluded))
    if blocked:
        raise RuntimeError(
            f"unique conflict on {table}: scratch columns are excluded from sync: "
            + ", ".join(blocked)
        )
    primary_key = meta["primary_key"]
    match = " AND ".join(
        f"t.{quote_ident(name)} = v.{quote_ident(name)}" for name in primary_key
    )
    if table == "titles":
        assignments = ", ".join(f"{quote_ident(name)} = NULL" for name in columns)
        source = "jsonb_populate_recordset(NULL::public.%s, $1::jsonb)" % quote_ident(table)
    else:
        # kp_season_cards has CHECK (season_number > 0); the other numeric
        # unique keys have no positive CHECK and safely accept negative values.
        base = 1000000000 if table == "kp_season_cards" else -1000000
        assignments = ", ".join(
            f"{quote_ident(name)} = {base} - v.rn" for name in columns
        )
        source = (
            "(SELECT *, row_number() OVER () AS rn "
            "FROM jsonb_populate_recordset(NULL::public.%s, $1::jsonb))"
            % quote_ident(table)
        )
    condition = ""
    if policy == "newer_wins":
        condition = (
            " AND v.updated_at IS NOT NULL"
            " AND (t.updated_at IS NULL OR v.updated_at > t.updated_at)"
        )
    return (
        f"UPDATE public.{quote_ident(table)} AS t SET {assignments} "
        f"FROM {source} AS v WHERE {match}{condition}"
    )


def conflict_clear_allowed(policy: str) -> bool:
    """Only source_wins may rewrite/delete target rows on a unique conflict."""
    return policy == "source_wins"


async def apply_upsert(
    target: asyncpg.Connection,
    meta: Mapping[str, TableMeta],
    table: str,
    rows: list[dict[str, Any]],
    excluded: frozenset[str],
    policy: str,
) -> None:
    """Try the normal upsert; on 23505 release conflicting keys and retry once."""
    sql, payload = build_upsert(meta[table], table, rows, excluded, policy)
    try:
        async with target.transaction():
            await target.execute(sql, payload)
        return
    except Exception as exc:
        if getattr(exc, "sqlstate", None) != "23505":
            raise
        if not conflict_clear_allowed(policy):
            raise RuntimeError(
                f"unique conflict on {table} with {policy}; resolve the target or use source_wins"
            ) from exc
        LOG.warning("unique conflict on %s; retrying with the scratch pass", table)
    conflict_sqls = build_conflict_clear(table, rows, excluded)
    scratch_sql = build_scratch_update(meta[table], table, rows, excluded, policy)
    async with target.transaction():
        for conflict_sql in conflict_sqls:
            result = await target.execute(conflict_sql, payload)
            if conflict_sql.lstrip().startswith("DELETE") and result != "DELETE 0":
                LOG.warning(
                    "catalog sync removed target-only conflicting rows from %s: %s",
                    table, result,
                )
        await target.execute(scratch_sql, payload)
        await target.execute(sql, payload)


def group_batch(rows: Iterable[Mapping[str, Any]]) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]], list[tuple[int, int]]]:
    upserts: dict[str, list[dict[str, Any]]] = defaultdict(list)
    deletes: dict[str, list[dict[str, Any]]] = defaultdict(list)
    revisions: list[tuple[int, int]] = []
    for row in rows:
        revisions.append((int(row["id"]), int(row.get("revision") or 0)))
        table = row["table_name"]
        if row["operation"] == "delete":
            deletes[table].append(json.loads(row["key_data"]))
        else:
            if row["row_data"] is None:
                raise RuntimeError(f"upsert row for {table} has no row_data")
            upserts[table].append(json.loads(row["row_data"]))
    return upserts, deletes, revisions


async def read_batch(conn: asyncpg.Connection, tables: Iterable[str], batch_size: int) -> list[Mapping[str, Any]]:
    return await conn.fetch(
        """
        SELECT id, revision, table_name, operation, key_data, row_data
          FROM catalog_sync_outbox
         WHERE table_name = ANY($1::text[])
         ORDER BY id
         LIMIT $2
        """,
        list(tables),
        batch_size,
    )


async def apply_batch(
    target: asyncpg.Connection,
    meta: Mapping[str, TableMeta],
    order: list[str],
    upserts: Mapping[str, list[dict[str, Any]]],
    deletes: Mapping[str, list[dict[str, Any]]],
    excluded: Mapping[str, frozenset[str]],
    policies: Mapping[str, str],
) -> int:
    operations = 0
    async with target.transaction():
        await target.execute(
            "SELECT set_config('kino.catalog_sync_applying', 'true', true), "
            "set_config('kino.sync_applying', 'true', true)"
        )
        for table in order:
            policy = policies.get(table, "source_wins")
            if policy == "ignore":
                continue
            rows = upserts.get(table)
            if not rows:
                continue
            await apply_upsert(
                target, meta, table, rows, excluded.get(table, frozenset()), policy,
            )
            operations += len(rows)
        for table in reversed(order):
            policy = policies.get(table, "source_wins")
            if policy in {"target_wins", "newer_wins", "ignore"}:
                continue
            keys = deletes.get(table)
            if not keys:
                continue
            sql, payload = build_delete(meta[table], table, keys)
            await target.execute(sql, payload)
            operations += len(keys)
    return operations


async def validate_no_scratch_values(target: asyncpg.Connection) -> None:
    """Fail the import if a previous conflict left a negative scratch key."""
    checks: list[str] = []
    for table, columns in SCRATCH_COLUMNS.items():
        if table in {"titles", "kp_season_cards"}:
            continue
        for column in columns:
            checks.append(
                f"SELECT '{table}.{column}' AS area, count(*) AS rows "
                f"FROM public.{quote_ident(table)} "
                f"WHERE {quote_ident(column)} <= -1000000000"
            )
    if not checks:
        return
    rows = await target.fetch(
        f"SELECT area, rows FROM ({' UNION ALL '.join(checks)}) s WHERE rows > 0"
    )
    if rows:
        details = ", ".join(f"{row['area']}={row['rows']}" for row in rows)
        raise RuntimeError(
            "catalog sync left scratch values on the target; clean them before retrying: "
            + details
        )


def policy_warnings(meta: Mapping[str, TableMeta], policies: Mapping[str, str]) -> list[str]:
    """Flag parent/child policy combinations that make deletes ambiguous."""
    warnings: list[str] = []
    for child, info in meta.items():
        child_policy = policies.get(child, "source_wins")
        for parent in info["dependencies"]:
            parent_policy = policies.get(parent, "source_wins")
            if parent_policy == "source_wins" and child_policy != "source_wins":
                warnings.append(
                    f"{child} uses {child_policy} but its parent {parent} uses source_wins; "
                    "a source delete may cascade into the child table or fail on a foreign key"
                )
            if parent_policy != "source_wins" and child_policy == "source_wins":
                warnings.append(
                    f"{parent} uses {parent_policy} but its child {child} uses source_wins; "
                    "source deletes can remove child rows while the parent is kept locally"
                )
    return warnings


def _json_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def chunk_rows_by_size(rows: list[Mapping[str, Any]], max_bytes: int) -> list[list[Mapping[str, Any]]]:
    """Split a table's rows so one file stays below the configured raw JSON size."""
    if not rows:
        return []
    if max_bytes <= 0:
        return [rows]
    chunks: list[list[Mapping[str, Any]]] = []
    current: list[Mapping[str, Any]] = []
    current_size = 2  # JSON array brackets
    for row in rows:
        row_size = _json_size(row)
        if current and current_size + row_size + 1 > max_bytes:
            chunks.append(current)
            current = []
            current_size = 2
        current.append(row)
        current_size += row_size + 1
    if current:
        chunks.append(current)
    return chunks


def build_export_units(
    order: list[str],
    upserts: Mapping[str, list[dict[str, Any]]],
    deletes: Mapping[str, list[dict[str, Any]]],
    max_bytes: int,
) -> list[tuple[str, str, list[dict[str, Any]]]]:
    """Return (table, operation, rows) units in FK-safe order.

    Upserts go parents first, deletes go children first.  Every unit becomes a
    separate file, so a large batch can never put a child before its parent.
    """
    units: list[tuple[str, str, list[dict[str, Any]]]] = []
    # Deletes free unique keys before the insert half of a delete+recreate.
    for table in reversed(order):
        for chunk in chunk_rows_by_size(list(deletes.get(table) or []), max_bytes):
            units.append((table, "deletes", chunk))
    for table in order:
        for chunk in chunk_rows_by_size(list(upserts.get(table) or []), max_bytes):
            units.append((table, "upserts", chunk))
    return units


async def acknowledge(conn: asyncpg.Connection, revisions: Iterable[tuple[int, int]]) -> None:
    pairs = list(revisions)
    if not pairs:
        return
    await conn.execute(
        """
        DELETE FROM catalog_sync_outbox o
         USING unnest($1::bigint[], $2::bigint[]) AS x(id, revision)
         WHERE o.id = x.id AND o.revision = x.revision
        """,
        [pair[0] for pair in pairs],
        [pair[1] for pair in pairs],
    )


# ---------------------------------------------------------------------------
# Source: export files and a manifest
# ---------------------------------------------------------------------------


def manifest_path(export_dir: str | Path) -> Path:
    return Path(export_dir) / "manifest.json"


def read_manifest(export_dir: str | Path) -> dict[str, Any]:
    path = manifest_path(export_dir)
    if not path.exists():
        return {"version": 1, "files": []}
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("version") != 1:
        raise RuntimeError("unsupported catalog sync manifest")
    payload.setdefault("files", [])
    if not isinstance(payload["files"], list):
        raise RuntimeError("catalog sync manifest files must be a list")
    return payload


def write_bytes_atomic(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".tmp-{os.getpid()}-{uuid.uuid4().hex[:6]}")
    with open(temporary, "wb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def build_served_manifest(
    manifest: Mapping[str, Any],
    applied_names: Iterable[str],
    base_seq: int = 0,
) -> dict[str, Any]:
    applied = set(applied_names)
    files = [
        entry
        for entry in manifest.get("files", [])
        if isinstance(entry, dict) and entry.get("name") in applied
    ]
    seqs = [
        int(entry["export_seq"])
        for entry in files
        if entry.get("export_seq") is not None
    ]
    if seqs:
        latest_seq = max(seqs)
        min_seq = min(seqs)
    else:
        latest_seq = max(0, int(base_seq or 0))
        min_seq = latest_seq + 1
    return {
        "version": 1,
        "generated_at": manifest.get("generated_at"),
        "source_id": manifest.get("source_id"),
        "schema": manifest.get("schema"),
        "schema_hash": manifest.get("schema_hash"),
        "latest_seq": latest_seq,
        "min_seq": min_seq,
        "files": files,
    }


def write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".tmp-{os.getpid()}-{uuid.uuid4().hex[:6]}")
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def write_gzip_atomic(path: Path, payload: Mapping[str, Any]) -> tuple[int, str]:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    compressed = gzip.compress(raw, compresslevel=6)
    temporary = path.with_name(path.name + f".tmp-{os.getpid()}-{uuid.uuid4().hex[:6]}")
    with open(temporary, "wb") as handle:
        handle.write(compressed)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    return len(compressed), hashlib.sha256(compressed).hexdigest()


def cleanup_exports(manifest: dict[str, Any], export_dir: str | Path, retention_days: int) -> list[Path]:
    """Drop expired entries from the manifest and return files safe to delete.

    The manifest is written before these paths are unlinked.  Files listed in
    an older manifest are kept for an extra day, so a target that already
    fetched that manifest can still download them.
    """
    if retention_days <= 0:
        return []
    files_dir = Path(export_dir) / "files"
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=retention_days)
    delete_cutoff = cutoff - timedelta(hours=24)
    kept: list[dict[str, Any]] = []
    expired: list[Path] = []
    deleted_names: set[str] = set()
    for entry in manifest.get("files", []):
        try:
            created = datetime.fromisoformat(str(entry.get("created_at")))
        except ValueError:
            created = cutoff
        path = files_dir / str(entry.get("name", ""))
        if created < cutoff:
            deleted_names.add(path.name)
            if created < delete_cutoff:
                expired.append(path)
        else:
            kept.append(entry)
    manifest["files"] = kept
    for path in files_dir.glob("catalog-*.json.gz"):
        if path.name in deleted_names or path.name in {entry.get("name") for entry in kept}:
            continue
        try:
            if datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc) < delete_cutoff:
                expired.append(path)
        except OSError:
            continue
    return expired


def fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


async def acquire_advisory_lock(conn: asyncpg.Connection, name: str) -> bool:
    return bool(await conn.fetchval("SELECT pg_try_advisory_lock(hashtext($1))", name))


async def release_advisory_lock(conn: asyncpg.Connection, name: str) -> None:
    try:
        await conn.execute("SELECT pg_advisory_unlock(hashtext($1))", name)
    except Exception:
        LOG.exception("could not release catalog sync advisory lock %s", name)


async def load_source_state(conn: asyncpg.Connection) -> tuple[str, int]:
    try:
        row = await conn.fetchrow(
            "SELECT source_id::text AS source_id, last_export_seq "
            "FROM catalog_sync_state WHERE singleton"
        )
    except Exception as exc:
        if getattr(exc, "sqlstate", None) != "42P01":
            raise
        raise RuntimeError("catalog_sync_state is missing; apply migration 123") from exc
    if row is not None:
        return str(row["source_id"]), int(row["last_export_seq"])
    source_id = str(uuid.uuid4())
    await conn.execute(
        "INSERT INTO catalog_sync_state (singleton, source_id, last_export_seq) "
        "VALUES (TRUE, $1::uuid, 0) ON CONFLICT (singleton) DO NOTHING",
        source_id,
    )
    row = await conn.fetchrow(
        "SELECT source_id::text AS source_id, last_export_seq "
        "FROM catalog_sync_state WHERE singleton"
    )
    return str(row["source_id"]), int(row["last_export_seq"])


async def read_export_max_id(
    conn: asyncpg.Connection,
    tables: Iterable[str],
    max_rows: int | None,
) -> int:
    table_list = list(tables)
    if max_rows is None:
        value = await conn.fetchval(
            "SELECT COALESCE(max(id), 0) FROM catalog_sync_outbox "
            "WHERE table_name = ANY($1::text[])",
            table_list,
        )
        return int(value or 0)
    value = await conn.fetchval(
        """
        SELECT COALESCE(max(id), 0)
          FROM (
            SELECT id
              FROM catalog_sync_outbox
             WHERE table_name = ANY($1::text[])
             ORDER BY id
             LIMIT $2
          ) s
        """,
        table_list,
        max_rows,
    )
    return int(value or 0)


async def read_outbox_chunk(
    conn: asyncpg.Connection,
    table: str,
    operation: str,
    max_id: int,
    after_id: int,
    batch_size: int,
) -> list[Mapping[str, Any]]:
    return await conn.fetch(
        """
        SELECT id, revision, table_name, operation, key_data, row_data
          FROM catalog_sync_outbox
         WHERE table_name = $1
           AND operation = $2
           AND id > $3
           AND id <= $4
         ORDER BY id
         LIMIT $5
        """,
        table,
        operation,
        after_id,
        max_id,
        batch_size,
    )


def build_export_payload(
    source_id: str,
    export_seq: int,
    prev_seq: int,
    schema_hash: str,
    table: str,
    operation: str,
    rows: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_id": source_id,
        "export_seq": int(export_seq),
        "prev_seq": int(prev_seq),
        "schema_hash": schema_hash,
        "tables": {
            table: {
                "upserts": rows if operation == "upserts" else [],
                "deletes": rows if operation == "deletes" else [],
            }
        },
    }


async def export_once(
    source_dsn: str,
    export_dir: str,
    tables: tuple[str, ...],
    batch_size: int,
    retention_days: int,
    dry_run: bool,
    max_batches: int | None,
    max_file_bytes: int = 0,
) -> dict[str, int]:
    files_dir = Path(export_dir) / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    conn = await asyncpg.connect(source_dsn, command_timeout=180)
    totals = {"files": 0, "rows": 0, "batches": 0}
    locked = False
    try:
        locked = await acquire_advisory_lock(conn, EXPORT_LOCK)
        if not locked:
            LOG.warning("catalog export is already running; skipping this round")
            return totals

        meta = await load_meta(conn, tables)
        order = topological_order(meta)
        migrations = [row["name"] for row in await conn.fetch("SELECT name FROM api_migrations ORDER BY name")]
        source_id, state_seq = await load_source_state(conn)

        manifest = read_manifest(export_dir)
        legacy_manifest = any(
            not isinstance(entry, dict) or entry.get("export_seq") is None
            for entry in manifest.get("files", [])
        )
        if legacy_manifest or (manifest.get("files") and not manifest.get("source_id")):
            LOG.warning("legacy manifest without source_id/export_seq; starting a new export generation")
            manifest = {"version": 1, "files": []}
        elif manifest.get("source_id") and manifest["source_id"] != source_id:
            LOG.warning("catalog source_id changed; starting a new export generation")
            manifest = {"version": 1, "files": []}
        schema = schema_snapshot(meta, migrations)
        schema_hash = schema_digest(meta)
        schema_changed = (
            manifest.get("schema_hash") != schema_hash
            or manifest.get("schema") != schema
        )
        manifest["version"] = 1
        manifest["source_id"] = source_id
        manifest["schema"] = schema
        manifest["schema_hash"] = schema_hash

        max_rows = None if max_batches is None else max(0, batch_size * max_batches)
        if max_batches is not None and max_rows <= 0:
            return totals
        start_seq = max(state_seq, int(manifest.get("latest_seq") or 0))
        next_seq = start_seq
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        entries: list[dict[str, Any]] = []
        revisions: list[tuple[int, int]] = []
        file_index = 0

        # One MVCC snapshot for both passes.  The ack and the export_seq state
        # update run later, in a separate short write transaction: an ack in
        # this read-only snapshot could not see rows changed during the export.
        async with conn.transaction(isolation="repeatable_read", readonly=True):
            max_id = await read_export_max_id(conn, tables, max_rows)
            if dry_run:
                counts = await conn.fetchrow(
                    """
                    SELECT count(*) FILTER (WHERE operation = 'delete') AS deletes,
                           count(*) FILTER (WHERE operation = 'upsert') AS upserts
                      FROM catalog_sync_outbox
                     WHERE table_name = ANY($1::text[])
                       AND id <= $2
                    """,
                    list(tables),
                    max_id,
                )
                LOG.info(
                    "[dry-run] prefix id<=%s deletes=%s upserts=%s",
                    max_id,
                    counts["deletes"],
                    counts["upserts"],
                )
                return totals

            # Deletes first, children before parents.  This frees unique keys
            # before the upserts and makes a delete+recreate in the same prefix
            # safe even when the two rows were captured in different batches.
            if max_id > 0:
                for table in reversed(order):
                    after_id = 0
                    while True:
                        rows = await read_outbox_chunk(
                            conn, table, "delete", max_id, after_id, batch_size,
                        )
                        if not rows:
                            break
                        after_id = int(rows[-1]["id"])
                        revisions.extend(
                            (int(row["id"]), int(row["revision"] or 0)) for row in rows
                        )
                        keys = [json.loads(row["key_data"]) for row in rows]
                        for chunk in chunk_rows_by_size(keys, max_file_bytes):
                            next_seq += 1
                            prev_seq = next_seq - 1
                            payload = build_export_payload(
                                source_id, next_seq, prev_seq, schema_hash,
                                table, "deletes", chunk,
                            )
                            name = (
                                f"catalog-{stamp}-{next_seq}-{file_index}-"
                                f"{uuid.uuid4().hex[:6]}.json.gz"
                            )
                            size, sha256 = write_gzip_atomic(files_dir / name, payload)
                            entries.append({
                                "name": name,
                                "sha256": sha256,
                                "bytes": size,
                                "rows": len(chunk),
                                "tables": {table: len(chunk)},
                                "created_at": datetime.now(timezone.utc).isoformat(),
                                "source_id": source_id,
                                "export_seq": next_seq,
                                "prev_seq": prev_seq,
                                "schema_hash": schema_hash,
                            })
                            totals["files"] += 1
                            totals["rows"] += len(chunk)
                            file_index += 1
                            LOG.info(
                                "exported %s table=%s operation=deletes rows=%s bytes=%s",
                                name, table, len(chunk), size,
                            )

                # Upserts last, parents before children.  Every parent table
                # is fully exported before any child table, so a reparented
                # row does not depend on its numeric outbox id.
                for table in order:
                    after_id = 0
                    while True:
                        rows = await read_outbox_chunk(
                            conn, table, "upsert", max_id, after_id, batch_size,
                        )
                        if not rows:
                            break
                        after_id = int(rows[-1]["id"])
                        revisions.extend(
                            (int(row["id"]), int(row["revision"] or 0)) for row in rows
                        )
                        upserts = [json.loads(row["row_data"]) for row in rows]
                        for chunk in chunk_rows_by_size(upserts, max_file_bytes):
                            next_seq += 1
                            prev_seq = next_seq - 1
                            payload = build_export_payload(
                                source_id, next_seq, prev_seq, schema_hash,
                                table, "upserts", chunk,
                            )
                            name = (
                                f"catalog-{stamp}-{next_seq}-{file_index}-"
                                f"{uuid.uuid4().hex[:6]}.json.gz"
                            )
                            size, sha256 = write_gzip_atomic(files_dir / name, payload)
                            entries.append({
                                "name": name,
                                "sha256": sha256,
                                "bytes": size,
                                "rows": len(chunk),
                                "tables": {table: len(chunk)},
                                "created_at": datetime.now(timezone.utc).isoformat(),
                                "source_id": source_id,
                                "export_seq": next_seq,
                                "prev_seq": prev_seq,
                                "schema_hash": schema_hash,
                            })
                            totals["files"] += 1
                            totals["rows"] += len(chunk)
                            file_index += 1
                            LOG.info(
                                "exported %s table=%s operation=upserts rows=%s bytes=%s",
                                name, table, len(chunk), size,
                            )

        if entries:
            manifest["files"].extend(entries)
        removed = cleanup_exports(manifest, export_dir, retention_days)
        file_seqs = [
            int(entry["export_seq"])
            for entry in manifest.get("files", [])
            if isinstance(entry, dict) and entry.get("export_seq") is not None
        ]
        latest_seq = next_seq
        min_seq = min(file_seqs) if file_seqs else latest_seq + 1
        changed = (
            bool(entries)
            or bool(removed)
            or schema_changed
            or manifest.get("generated_at") is None
            or manifest.get("latest_seq") != latest_seq
            or manifest.get("min_seq") != min_seq
            or manifest.get("source_id") != source_id
        )
        manifest["latest_seq"] = latest_seq
        manifest["min_seq"] = min_seq
        if changed:
            manifest["generated_at"] = datetime.now(timezone.utc).isoformat()
            write_json_atomic(manifest_path(export_dir), manifest)
            fsync_dir(files_dir)
            fsync_dir(Path(export_dir))

        # Publish point is the durable manifest above.  Only now acknowledge
        # the outbox and advance the published sequence.  A crash before this
        # block re-exports the same rows under new seq values.
        async with conn.transaction():
            if revisions:
                await acknowledge(conn, revisions)
            if next_seq > state_seq:
                await conn.execute(
                    "UPDATE catalog_sync_state "
                    "SET last_export_seq = $1, updated_at = NOW() "
                    "WHERE singleton",
                    next_seq,
                )
        for path in removed:
            path.unlink(missing_ok=True)
        totals["batches"] = len(entries)
    finally:
        if locked:
            await release_advisory_lock(conn, EXPORT_LOCK)
        await conn.close()
    return totals


# ---------------------------------------------------------------------------
# Target: pull and apply files
# ---------------------------------------------------------------------------


def source_url(base: str, suffix: str) -> str:
    return base.rstrip("/") + "/" + suffix.lstrip("/")


def retry_after_seconds(value: str | None, fallback: float) -> float:
    """Return a bounded Retry-After delay, falling back to backoff seconds."""
    if value:
        try:
            seconds = float(value)
        except (TypeError, ValueError):
            pass
        else:
            if seconds >= 0:
                return min(seconds, 60.0)
    return min(max(fallback, 1.0), 60.0)


def fetch_delay(last_finished: float | None, interval: float, now: float) -> float:
    """Return how long to wait before the next file fetch."""
    if last_finished is None or interval <= 0:
        return 0.0
    return max(0.0, interval - (now - last_finished))


FETCH_MAX_BYTES = 64 * 1024 * 1024


async def read_capped(response: Any, limit: int) -> bytes:
    """The body read chunk by chunk, stopped as soon as it passes limit (not held whole first)."""
    declared = response.content_length
    if declared is not None and declared > limit:
        raise RuntimeError("source response exceeds the 64 MB safety limit")
    parts: list[bytes] = []
    size = 0
    async for chunk in response.content.iter_chunked(1 << 16):
        size += len(chunk)
        if size > limit:
            raise RuntimeError("source response exceeds the 64 MB safety limit")
        parts.append(chunk)
    return b"".join(parts)


async def fetch_bytes(
    session: aiohttp.ClientSession,
    url: str,
    key: str,
    timeout: float,
    max_attempts: int = 6,
) -> bytes | None:
    headers = {"Accept": "*/*"}
    if key:
        headers["X-Sync-Key"] = key
    for attempt in range(1, max_attempts + 1):
        retry_delay: float | None = None
        async with session.get(
            url,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=timeout),
            allow_redirects=False,
        ) as response:
            if response.status == 401:
                raise RuntimeError("source requires a valid CATALOG_SYNC_SOURCE_KEY")
            if response.status == 403:
                raise RuntimeError("source catalog sync server is disabled")
            if response.status == 304:
                raise RuntimeError("source returned an unexpected 304")
            if 300 <= response.status < 400:
                raise RuntimeError(
                    f"source returned a redirect ({response.status}); refusing to forward the sync key"
                )
            if response.status == 404:
                return None
            if response.status == 429:
                if attempt >= max_attempts:
                    raise RuntimeError("source rate limited the catalog sync request")
                retry_delay = retry_after_seconds(
                    response.headers.get("Retry-After"),
                    float(2 ** (attempt - 1)),
                )
            else:
                response.raise_for_status()
                return await read_capped(response, FETCH_MAX_BYTES)
        if retry_delay is not None:
            LOG.warning(
                "source rate limited; retrying in %.1fs (attempt %s/%s)",
                retry_delay, attempt, max_attempts,
            )
            await asyncio.sleep(retry_delay)
    raise RuntimeError("source rate limited the catalog sync request")


def validate_payload(payload: Mapping[str, Any], meta: Mapping[str, TableMeta], tables: Iterable[str]) -> None:
    if payload.get("version") != 1:
        raise RuntimeError("unsupported catalog sync file version")
    data = payload.get("tables")
    if not isinstance(data, dict):
        raise RuntimeError("catalog sync file has no tables")
    unknown = set(data) - set(tables)
    if unknown:
        raise RuntimeError(f"catalog sync file contains unsupported tables: {', '.join(sorted(unknown))}")
    for table, table_data in data.items():
        if not isinstance(table_data, dict):
            raise RuntimeError(f"invalid catalog sync payload for {table}")
        optional = OPTIONAL_SYNC_COLUMNS.get(table, frozenset())
        required = {
            column["name"]
            for column in meta[table]["columns"]
            if not column["generated"] and column["name"] not in optional
        }
        for row in table_data.get("upserts") or []:
            if not isinstance(row, dict):
                raise RuntimeError(f"invalid upsert row for {table}")
            missing = required - set(row)
            if missing:
                raise RuntimeError(f"upsert row for {table} is missing columns: {', '.join(sorted(missing))}")
        for key in table_data.get("deletes") or []:
            if not isinstance(key, dict):
                raise RuntimeError(f"invalid delete key for {table}")
            missing = set(meta[table]["primary_key"]) - set(key)
            if missing:
                raise RuntimeError(f"delete key for {table} is missing columns: {', '.join(sorted(missing))}")


async def sync_sequences(conn: asyncpg.Connection, tables: Iterable[str]) -> None:
    """Keep target-side serial sequences ahead of imported explicit ids."""
    for table in tables:
        table_name = validate_table_name(table)
        has_id = await conn.fetchval(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = $1 AND column_name = 'id'",
            table_name,
        )
        if not has_id:
            continue
        sequence = await conn.fetchval(
            "SELECT pg_get_serial_sequence($1, 'id')",
            f"public.{quote_ident(table_name)}",
        )
        if not sequence:
            continue
        max_id = int(await conn.fetchval(
            f"SELECT COALESCE(max(id), 0) FROM public.{quote_ident(table_name)}"
        ) or 0)
        current = await conn.fetchrow(f"SELECT last_value, is_called FROM {sequence}")
        if current is None:
            continue
        last_value = int(current["last_value"])
        if max_id > last_value:
            await conn.execute(
                "SELECT setval($1::regclass, $2, true)", sequence, max_id
            )
        elif not current["is_called"] and max_id > 0:
            await conn.execute(
                "SELECT setval($1::regclass, $2, true)", sequence, max_id
            )


def plan_pending_files(
    files: Iterable[Mapping[str, Any]],
    applied_names: Iterable[str],
    seed_seq: int,
    last_seq: int,
) -> list[Mapping[str, Any]]:
    """Return files a target must fetch, skipping files already in its seed.

    A newly installed dump contains every change with ``export_seq <=
    seed_seq``.  The public mirror may still contain those old files, so they
    must be ignored even when the target has no ``catalog_sync_applied`` rows
    yet.  Files after the seed must form a contiguous sequence.
    """
    applied = set(applied_names)
    ordered = sorted(files, key=lambda entry: int(entry["export_seq"]))
    fresh_seed = seed_seq > 0
    expected = last_seq
    for entry in ordered:
        seq = int(entry["export_seq"])
        prev = int(entry["prev_seq"])
        if entry.get("name") in applied:
            if seq > last_seq:
                raise RuntimeError("applied file is newer than the manifest; re-seed the target")
            expected = max(expected, seq)
            continue
        if fresh_seed and seq <= seed_seq:
            continue
        if prev != expected:
            raise RuntimeError(
                f"catalog sync sequence gap at {entry.get('name')}: "
                f"prev_seq={prev}, expected={expected}; re-seed the target"
            )
        expected = seq

    return [
        entry
        for entry in ordered
        if entry.get("name") not in applied
        and not (fresh_seed and int(entry["export_seq"]) <= seed_seq)
    ]


async def import_once(
    target_dsn: str,
    base_url: str,
    source_key: str,
    base_date: str | None,
    max_gap_hours: float,
    tables: tuple[str, ...],
    excluded: Mapping[str, frozenset[str]],
    timeout: float,
    dry_run: bool,
    max_files: int | None,
    mirror_enabled: bool,
    export_dir: str,
    retention_days: int,
    policies: Mapping[str, str],
    base_seq: int = 0,
    base_source_id: str | None = None,
    fetch_interval: float = 0.0,
) -> dict[str, int]:
    target = await asyncpg.connect(target_dsn, command_timeout=180)
    totals = {"files": 0, "rows": 0}
    locked = False
    try:
        locked = await acquire_advisory_lock(target, IMPORT_LOCK)
        if not locked:
            LOG.warning("catalog import is already running; skipping this round")
            return totals

        meta = await load_meta(target, tables)
        order = topological_order(meta)
        for warning in policy_warnings(meta, policies):
            LOG.warning("catalog sync policy: %s", warning)
        local_migrations = [row["name"] for row in await target.fetch("SELECT name FROM api_migrations ORDER BY name")]
        applied_table = await target.fetchval("SELECT to_regclass('public.catalog_sync_applied')")
        if applied_table is None:
            raise RuntimeError("catalog_sync_applied is missing; apply migration 119 on the target")
        try:
            applied_rows = await target.fetch(
                "SELECT file_name, sha256, source_id, export_seq, source_created_at, applied_at "
                "FROM catalog_sync_applied"
            )
        except Exception as exc:
            if getattr(exc, "sqlstate", None) != "42703":
                raise
            raise RuntimeError(
                "catalog_sync_applied has no source_id/export_seq; apply migration 123 and re-seed the target"
            ) from exc

        legacy = [row["file_name"] for row in applied_rows if row["export_seq"] is None]
        if legacy:
            raise RuntimeError(
                "catalog_sync_applied contains legacy rows without export_seq; re-seed the target"
            )
        if any(row["source_id"] is None for row in applied_rows):
            raise RuntimeError(
                "catalog_sync_applied contains rows without source_id; re-seed the target"
            )
        source_ids = {str(row["source_id"]) for row in applied_rows}
        if len(source_ids) > 1:
            raise RuntimeError("catalog_sync_applied mixes multiple source_id values; re-seed the target")
        effective_source_id = next(iter(source_ids), None)
        if base_source_id and effective_source_id and effective_source_id != base_source_id:
            raise RuntimeError("target seed source_id differs from CATALOG_SYNC_BASE_SOURCE_ID; re-seed")
        last_seq = max(
            ([int(row["export_seq"]) for row in applied_rows] or [int(base_seq or 0)])
        )
        if applied_rows:
            applied_seqs = sorted(int(row["export_seq"]) for row in applied_rows)
            expected_seq = applied_seqs[0]
            for seq in applied_seqs:
                if seq != expected_seq:
                    raise RuntimeError(
                        "catalog_sync_applied has a sequence hole; re-seed the target"
                    )
                expected_seq += 1
            if int(base_seq or 0) > 0:
                if applied_seqs[0] != int(base_seq) + 1:
                    raise RuntimeError(
                        "applied history does not start after CATALOG_SYNC_BASE_SEQ; re-seed the target"
                    )
            elif applied_seqs[0] != 1:
                raise RuntimeError(
                    "applied history does not start at sequence 1; set CATALOG_SYNC_BASE_SEQ or re-seed"
                )

        if applied_rows:
            # A previous run may have applied the file but failed before the
            # sequence bump.  Re-run it before the fast path can return.
            await sync_sequences(target, tables)

        schema_hash = schema_digest(meta)
        async with aiohttp.ClientSession() as session:
            # Cheap preflight: a target polling every hour must not download a
            # manifest (and certainly not files) when nothing changed.
            version = None
            raw_version = await fetch_bytes(session, source_url(base_url, "version"), source_key, timeout)
            if raw_version is not None:
                version = parse_version_payload(raw_version)
                schema_ok, reason = version_schema_matches(version, meta, local_migrations)
                if version.get("source_id") is None or version.get("latest_seq") is None:
                    schema_ok = False
                    reason = "version has no source_id/latest_seq"
                v_source = str(version.get("source_id") or "") or None
                if v_source and effective_source_id and v_source != effective_source_id:
                    raise RuntimeError("source_id changed; re-seed the target")
                v_latest = version.get("latest_seq")
                v_min = version.get("min_seq")
                if v_latest is not None:
                    if last_seq > int(v_latest):
                        raise RuntimeError(
                            "source is behind the target (latest_seq rollback); re-seed the target"
                        )
                    if int(v_latest) > last_seq and v_min and last_seq + 1 < int(v_min):
                        raise RuntimeError(
                            "target is behind the retained export window; re-seed the target"
                        )
                if schema_ok and version_matches_local(
                    version, latest_applied(applied_rows), last_seq, effective_source_id,
                ):
                    if not mirror_enabled or dry_run or mirror_is_current(export_dir, version):
                        LOG.info(
                            "catalog sync is up to date: latest_seq=%s files=%s",
                            v_latest,
                            version.get("files"),
                        )
                        return totals
                if not schema_ok:
                    LOG.info("version preflight needs the manifest: %s", reason)

            raw_manifest = await fetch_bytes(session, source_url(base_url, "manifest.json"), source_key, timeout)
            if raw_manifest is None:
                raise RuntimeError(
                    "source has no catalog sync manifest; check CATALOG_SYNC_SOURCE_URL and the key"
                )
            manifest = json.loads(raw_manifest)
            if not isinstance(manifest, dict) or manifest.get("version") != 1:
                raise RuntimeError("unsupported catalog sync manifest version")
            validate_manifest_schema(manifest, meta, local_migrations, tables)

            manifest_source = str(manifest.get("source_id") or "") or None
            if not manifest_source:
                raise RuntimeError(
                    "manifest has no source_id/export_seq; upgrade the source and re-seed the target"
                )
            if effective_source_id and manifest_source != effective_source_id:
                raise RuntimeError("source_id changed; re-seed the target")
            if base_source_id and manifest_source != base_source_id:
                raise RuntimeError("source_id differs from CATALOG_SYNC_BASE_SOURCE_ID; re-seed")
            effective_source_id = manifest_source

            latest_seq = int(manifest.get("latest_seq") or 0)
            min_seq = int(manifest.get("min_seq") or 0)
            if last_seq > latest_seq:
                raise RuntimeError(
                    "source is behind the target (latest_seq rollback); re-seed the target"
                )
            if latest_seq > last_seq and min_seq and last_seq + 1 < min_seq:
                raise RuntimeError(
                    "target is behind the retained export window; re-seed the target"
                )

            files = manifest.get("files") or []
            if not isinstance(files, list):
                raise RuntimeError("catalog sync manifest files must be a list")
            for entry in files:
                if not isinstance(entry, dict) or entry.get("export_seq") is None or entry.get("prev_seq") is None:
                    raise RuntimeError("manifest file has no export_seq/prev_seq; re-seed the target")
            files = sorted(files, key=lambda entry: int(entry["export_seq"]))
            validate_first_import((row["file_name"] for row in applied_rows), files, base_date)
            validate_base_date(manifest, base_date, max_gap_hours)
            validate_applied_history(applied_rows, base_date, max_gap_hours)
            applied = {row["file_name"] for row in applied_rows}
            seed_seq = int(base_seq or 0)
            pending = plan_pending_files(files, applied, seed_seq, last_seq)
            mirror_dir = Path(export_dir) / "files"
            if mirror_enabled and not dry_run:
                mirror_dir.mkdir(parents=True, exist_ok=True)
            total_bytes = sum(int(entry.get("bytes", 0) or 0) for entry in files)
            verify_all_sha = total_bytes <= MIRROR_FULL_SHA_MAX_BYTES
            missing_mirror = [
                entry
                for entry in files
                if entry.get("name") in applied
                and mirror_enabled
                and not mirror_entry_ok(
                    mirror_dir / str(entry.get("name")),
                    entry,
                    verify_all_sha or entry.get("export_seq") == latest_seq,
                )
            ]
            to_fetch = pending + missing_mirror
            LOG.info(
                "manifest files=%s pending=%s mirror_missing=%s last_seq=%s latest_seq=%s",
                len(files),
                len(pending),
                len(missing_mirror),
                last_seq,
                latest_seq,
            )
            last_fetch_at: float | None = None
            for entry in to_fetch:
                name = str(entry.get("name") or "")
                already_applied = name in applied
                if not already_applied and max_files is not None and totals["files"] >= max_files:
                    break
                if not FILE_NAME_RE.match(name):
                    raise RuntimeError(f"invalid catalog sync file name: {name!r}")
                if last_fetch_at is not None and fetch_interval > 0:
                    delay = fetch_delay(last_fetch_at, fetch_interval, time.monotonic())
                    if delay > 0:
                        LOG.info("catalog sync fetch throttle: sleeping %.1fs", delay)
                        await asyncio.sleep(delay)
                raw = await fetch_bytes(session, source_url(base_url, f"files/{name}"), source_key, timeout)
                last_fetch_at = time.monotonic()
                if raw is None:
                    raise RuntimeError(f"catalog sync file is missing on the source: {name}")
                if len(raw) != int(entry.get("bytes", len(raw))):
                    raise RuntimeError(f"catalog sync file size mismatch: {name}")
                digest = hashlib.sha256(raw).hexdigest()
                if digest != entry.get("sha256"):
                    raise RuntimeError(f"catalog sync file checksum mismatch: {name}")
                if dry_run:
                    LOG.info("[dry-run] would process %s rows=%s applied=%s", name, entry.get("rows"), already_applied)
                    break
                if mirror_enabled:
                    write_bytes_atomic(mirror_dir / name, raw)
                if already_applied:
                    LOG.info("mirrored already applied file %s", name)
                    continue
                decompressed = gzip.decompress(raw)
                if len(decompressed) > 64 * 1024 * 1024:
                    raise RuntimeError(f"{name}: decompressed payload exceeds the 64 MB safety limit")
                payload = json.loads(decompressed)
                validate_payload(payload, meta, tables)
                file_source = str(payload.get("source_id") or entry.get("source_id") or "") or None
                if file_source != effective_source_id:
                    raise RuntimeError(f"{name}: source_id mismatch; re-seed the target")
                file_seq = int(payload.get("export_seq") or entry["export_seq"])
                file_prev = int(payload.get("prev_seq") if payload.get("prev_seq") is not None else entry["prev_seq"])
                if file_seq != int(entry["export_seq"]) or file_prev != last_seq:
                    raise RuntimeError(f"{name}: export_seq/prev_seq mismatch; re-seed the target")
                file_schema = payload.get("schema_hash") or entry.get("schema_hash")
                if file_schema != schema_hash:
                    raise RuntimeError(
                        f"{name}: file schema differs from the target; re-seed the target"
                    )
                upserts = {table: data.get("upserts", []) for table, data in payload["tables"].items()}
                deletes = {table: data.get("deletes", []) for table, data in payload["tables"].items()}
                operations = await apply_batch(target, meta, order, upserts, deletes, excluded, policies)
                source_created = (
                    datetime.fromisoformat(str(entry["created_at"]))
                    if entry.get("created_at")
                    else None
                )
                await target.execute(
                    "INSERT INTO catalog_sync_applied "
                    "(file_name, sha256, source_id, export_seq, source_created_at) "
                    "VALUES ($1, $2, $3::uuid, $4, $5) "
                    "ON CONFLICT (file_name) DO UPDATE SET "
                    "sha256 = EXCLUDED.sha256, source_id = EXCLUDED.source_id, "
                    "export_seq = EXCLUDED.export_seq, source_created_at = EXCLUDED.source_created_at",
                    name,
                    digest,
                    effective_source_id,
                    file_seq,
                    source_created,
                )
                applied.add(name)
                last_seq = file_seq
                totals["files"] += 1
                totals["rows"] += operations
                LOG.info("applied %s seq=%s operations=%s", name, file_seq, operations)

            if not dry_run:
                await validate_no_scratch_values(target)
            if totals["files"] > 0 and not dry_run:
                await sync_sequences(target, tables)
            if mirror_enabled and not dry_run:
                served = build_served_manifest(manifest, applied, seed_seq)
                removed = cleanup_exports(served, export_dir, retention_days)
                seqs = [
                    int(entry["export_seq"])
                    for entry in served.get("files", [])
                    if isinstance(entry, dict) and entry.get("export_seq") is not None
                ]
                served["latest_seq"] = max(seqs) if seqs else max(0, seed_seq)
                served["min_seq"] = min(seqs) if seqs else served["latest_seq"] + 1
                write_json_atomic(manifest_path(export_dir), served)
                fsync_dir(mirror_dir)
                fsync_dir(Path(export_dir))
                for path in removed:
                    path.unlink(missing_ok=True)
                LOG.info("mirrored manifest files=%s dir=%s", len(served["files"]), export_dir)
    finally:
        if locked:
            await release_advisory_lock(target, IMPORT_LOCK)
        await target.close()
    return totals


# ---------------------------------------------------------------------------
# Scheduling and maintenance actions
# ---------------------------------------------------------------------------


def sleep_until(stop: asyncio.Event, target: datetime) -> None:
    async def wait() -> None:
        while not stop.is_set():
            remaining = (target - datetime.now(timezone.utc)).total_seconds()
            if remaining <= 0:
                return
            try:
                await asyncio.wait_for(stop.wait(), timeout=min(30.0, remaining))
            except asyncio.TimeoutError:
                continue

    return wait()


async def run_export_daemon(args: argparse.Namespace, source_dsn: str, tables: tuple[str, ...]) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # pragma: no cover - Windows
            pass
    first_run = True
    while not stop.is_set():
        if not first_run:
            scheduled = next_run_at_any(datetime.now(timezone.utc), args.export_run_at, args.timezone)
            LOG.info("next catalog export at %s (%s)", scheduled.isoformat(), args.timezone)
            await sleep_until(stop, scheduled)
            if stop.is_set():
                break
        first_run = False
        for attempt in range(1, args.max_retries + 1):
            try:
                totals = await export_once(
                    source_dsn, args.export_dir, tables,
                    args.batch_size, args.retention_days, args.dry_run, args.max_batches,
                    args.max_file_bytes,
                )
                LOG.info("export finished: %s", totals)
                break
            except Exception:
                LOG.exception("export failed (attempt %s/%s)", attempt, args.max_retries)
                if attempt >= args.max_retries:
                    break
                try:
                    await asyncio.wait_for(stop.wait(), timeout=args.retry_minutes * 60)
                except asyncio.TimeoutError:
                    pass


async def run_import_daemon(
    args: argparse.Namespace,
    target_dsn: str,
    base_url: str,
    tables: tuple[str, ...],
    excluded: Mapping[str, frozenset[str]],
    policies: Mapping[str, str],
) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    LOG.info("catalog sync fetch interval: %ss", args.fetch_interval_seconds)
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # pragma: no cover - Windows
            pass
    while not stop.is_set():
        if args.import_interval_minutes > 0:
            next_run = datetime.now(timezone.utc) + timedelta(minutes=args.import_interval_minutes)
            LOG.info(
                "next catalog import in %s minutes (CATALOG_SYNC_IMPORT_RUN_AT is ignored)",
                args.import_interval_minutes,
            )
        else:
            next_run = next_run_at(datetime.now(timezone.utc), args.import_run_at, args.timezone)
            LOG.warning(
                "CATALOG_SYNC_IMPORT_INTERVAL_MINUTES=0; using legacy daily schedule at %s (%s)",
                next_run.isoformat(),
                args.timezone,
            )
        for attempt in range(1, args.max_retries + 1):
            try:
                totals = await import_once(
                    target_dsn, base_url, args.source_key, args.base_date, args.max_gap_hours,
                    tables, excluded, args.http_timeout, args.dry_run, args.max_files,
                    args.mirror, args.export_dir, args.retention_days, policies,
                    args.base_seq, args.base_source_id, args.fetch_interval_seconds,
                )
                LOG.info("import finished: %s", totals)
                break
            except Exception:
                LOG.exception("import failed (attempt %s/%s)", attempt, args.max_retries)
                if attempt >= args.max_retries:
                    break
                try:
                    await asyncio.wait_for(stop.wait(), timeout=args.retry_minutes * 60)
                except asyncio.TimeoutError:
                    pass
        if stop.is_set():
            break
        await sleep_until(stop, next_run)


async def export_status(source_dsn: str, export_dir: str, tables: Iterable[str]) -> None:
    conn = await asyncpg.connect(source_dsn, command_timeout=60)
    try:
        row = await conn.fetchrow(
            """
            SELECT count(*) AS pending,
                   count(*) FILTER (WHERE operation = 'upsert') AS upserts,
                   count(*) FILTER (WHERE operation = 'delete') AS deletes,
                   min(changed_at) AS oldest,
                   max(changed_at) AS newest
              FROM catalog_sync_outbox
             WHERE table_name = ANY($1::text[])
            """,
            list(tables),
        )
        state = await conn.fetchrow(
            "SELECT source_id::text AS source_id, last_export_seq "
            "FROM catalog_sync_state WHERE singleton"
        )
    finally:
        await conn.close()
    manifest = read_manifest(export_dir)
    files = manifest.get("files", [])
    latest = max(
        (entry for entry in files if isinstance(entry, dict)),
        key=lambda entry: int(entry.get("export_seq") or 0),
        default=None,
    )
    print(json.dumps({
        "role": "export",
        "pending": row["pending"],
        "upserts": row["upserts"],
        "deletes": row["deletes"],
        "oldest": row["oldest"].isoformat() if row["oldest"] else None,
        "newest": row["newest"].isoformat() if row["newest"] else None,
        "source_id": state["source_id"] if state else None,
        "last_export_seq": int(state["last_export_seq"]) if state else None,
        "manifest_files": len(files),
        "manifest_latest_seq": manifest.get("latest_seq"),
        "manifest_min_seq": manifest.get("min_seq"),
        "latest_file": latest.get("name") if latest else None,
        "export_dir": str(export_dir),
    }, ensure_ascii=False))


async def import_status(target_dsn: str, base_url: str, tables: Iterable[str]) -> None:
    conn = await asyncpg.connect(target_dsn, command_timeout=60)
    try:
        applied = await conn.fetchrow(
            "SELECT count(*) AS files, max(applied_at) AS last_applied, "
            "max(export_seq) AS last_seq, max(source_id::text) AS source_id "
            "FROM catalog_sync_applied"
        )
    finally:
        await conn.close()
    print(json.dumps({
        "role": "import",
        "source_url": base_url,
        "applied_files": applied["files"],
        "last_applied": applied["last_applied"].isoformat() if applied["last_applied"] else None,
        "last_seq": int(applied["last_seq"]) if applied["last_seq"] is not None else 0,
        "source_id": applied["source_id"],
        "tables": len(tuple(tables)),
    }, ensure_ascii=False))


async def set_capture(source_dsn: str, enabled: bool, tables: Iterable[str]) -> None:
    conn = await asyncpg.connect(source_dsn, command_timeout=60)
    try:
        if enabled:
            installed = await install_triggers(conn, tables)
            LOG.info("installed %s capture triggers", installed)
        changed = await conn.fetchval("SELECT set_catalog_sync_capture($1)", enabled)
        LOG.info("capture %s, changed=%s", "enabled" if enabled else "disabled", changed)
    finally:
        await conn.close()


def trigger_argument_literals(columns: Iterable[str]) -> str:
    values = []
    for column in columns:
        validate_table_name(column)
        values.append("'" + column.replace("'", "''") + "'")
    return ",".join(values)


async def install_triggers(conn: asyncpg.Connection, tables: Iterable[str]) -> int:
    installed = 0
    for table in tables:
        table_name = validate_table_name(table)
        if await conn.fetchval("SELECT to_regclass($1)", f"public.{quote_ident(table_name)}") is None:
            raise RuntimeError(f"sync table public.{table_name} does not exist")
        primary_key = [
            row["attname"]
            for row in await conn.fetch(
                """
                SELECT a.attname
                  FROM pg_index i
                  JOIN unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord) ON TRUE
                  JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum
                 WHERE i.indrelid = $1::regclass
                   AND i.indisprimary
                 ORDER BY k.ord
                """,
                f"public.{quote_ident(table_name)}",
            )
        ]
        if not primary_key:
            raise RuntimeError(f"sync table public.{table_name} has no primary key")
        exists = await conn.fetchval(
            """
            SELECT 1 FROM pg_trigger
             WHERE tgrelid = $1::regclass
               AND tgname = 'trg_catalog_sync_capture'
               AND NOT tgisinternal
            """,
            f"public.{quote_ident(table_name)}",
        )
        if exists:
            continue
        arguments = trigger_argument_literals(primary_key)
        await conn.execute(
            f"CREATE TRIGGER trg_catalog_sync_capture "
            f"AFTER INSERT OR UPDATE OR DELETE ON public.{quote_ident(table_name)} "
            f"FOR EACH ROW EXECUTE FUNCTION capture_catalog_sync_change({arguments})"
        )
        installed += 1
    return installed


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Catalog sync export/import")
    parser.add_argument("--role", choices=("export", "import"), default=os.environ["CATALOG_SYNC_ROLE"] or None)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--daemon", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--max-batches", type=int, default=None)
    parser.add_argument("--max-files", type=int, default=None)
    parser.add_argument("--batch-size", type=int, default=None)
    parser.add_argument("--max-file-bytes", type=int, default=int(os.environ["CATALOG_SYNC_MAX_FILE_BYTES"]))
    parser.add_argument("--tables", default=None)
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--install-triggers", action="store_true")
    parser.add_argument("--enable-capture", action="store_true")
    parser.add_argument("--disable-capture", action="store_true")
    parser.add_argument("--export-dir", default=os.environ["CATALOG_SYNC_EXPORT_DIR"])
    parser.add_argument("--export-run-at", default=os.environ["CATALOG_SYNC_EXPORT_RUN_AT"], help="Export times, comma-separated HH:MM")
    parser.add_argument("--import-run-at", default=os.environ.get("CATALOG_SYNC_IMPORT_RUN_AT") or "09:15")
    parser.add_argument("--import-interval-minutes", type=int, default=int(os.environ.get("CATALOG_SYNC_IMPORT_INTERVAL_MINUTES") or "60"))
    parser.add_argument("--fetch-interval-seconds", type=float, default=float(os.environ["CATALOG_SYNC_FETCH_INTERVAL_SECONDS"]))
    parser.add_argument("--timezone", default=os.environ["CATALOG_SYNC_TIMEZONE"])
    parser.add_argument("--source-url", default=os.environ["CATALOG_SYNC_SOURCE_URL"])
    parser.add_argument("--source-key", default=os.environ["CATALOG_SYNC_SOURCE_KEY"])
    parser.add_argument("--table-policies", default=os.environ["CATALOG_SYNC_TABLE_POLICIES"])
    parser.add_argument("--base-date", default=os.environ["CATALOG_SYNC_BASE_DATE"])
    parser.add_argument("--base-seq", type=int, default=int(os.environ["CATALOG_SYNC_BASE_SEQ"]))
    parser.add_argument("--base-source-id", default=os.environ["CATALOG_SYNC_BASE_SOURCE_ID"])
    parser.add_argument("--max-gap-hours", type=float, default=float(os.environ["CATALOG_SYNC_MAX_GAP_HOURS"]))
    parser.add_argument("--mirror", action="store_true", default=env_flag("CATALOG_SYNC_MIRROR_ENABLED"))
    parser.add_argument("--retention-days", type=int, default=int(os.environ["CATALOG_SYNC_RETENTION_DAYS"]))
    parser.add_argument("--http-timeout", type=float, default=float(os.environ["CATALOG_SYNC_HTTP_TIMEOUT_SECONDS"]))
    parser.add_argument("--retry-minutes", type=int, default=int(os.environ["CATALOG_SYNC_RETRY_MINUTES"]))
    parser.add_argument("--max-retries", type=int, default=int(os.environ["CATALOG_SYNC_MAX_RETRIES"]))
    parser.add_argument("--log-level", default=os.environ["CATALOG_SYNC_LOG_LEVEL"])
    args = parser.parse_args(argv)
    if not args.daemon and not args.once and not args.status and not any(
        (args.install_triggers, args.enable_capture, args.disable_capture)
    ):
        parser.error("choose --once, --daemon, --status or a maintenance action")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, str(args.log_level).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    tables = parse_tables(args.tables or os.environ["CATALOG_SYNC_TABLES"])
    excluded = parse_excluded(os.environ["CATALOG_SYNC_EXCLUDED_COLUMNS"])
    policies = parse_table_policies(args.table_policies)
    batch_size = int(args.batch_size or os.environ["CATALOG_SYNC_BATCH_SIZE"])
    if batch_size < 1 or batch_size > 5000:
        raise SystemExit("CATALOG_SYNC_BATCH_SIZE must be between 1 and 5000")
    args.batch_size = batch_size
    if args.max_file_bytes < 0:
        raise SystemExit("CATALOG_SYNC_MAX_FILE_BYTES must be zero or positive")
    if args.fetch_interval_seconds < 0:
        raise SystemExit("CATALOG_SYNC_FETCH_INTERVAL_SECONDS must be zero or positive")
    if args.import_interval_minutes < 0:
        raise SystemExit("CATALOG_SYNC_IMPORT_INTERVAL_MINUTES must be zero or positive")
    role = (args.role or "").strip().lower()
    if role not in {"export", "import"}:
        LOG.info("CATALOG_SYNC_ROLE is not set; catalog sync is idle")
        return 0
    args.role = role
    if args.daemon:
        if not env_flag("CATALOG_SYNC_ENABLED"):
            LOG.info("catalog sync is disabled (CATALOG_SYNC_ENABLED=false)")
            return 0
        if role == "export" and not env_flag("CATALOG_SYNC_EXPORT_ENABLED"):
            LOG.info("catalog export daemon is disabled")
            return 0
        if role == "import" and not env_flag("CATALOG_SYNC_IMPORT_ENABLED"):
            LOG.info("catalog import daemon is disabled")
            return 0
    one_off = (
        not args.daemon
        and not args.status
        and not any((args.install_triggers, args.enable_capture, args.disable_capture))
    )
    if one_off:
        if not env_flag("CATALOG_SYNC_ENABLED"):
            LOG.info("catalog sync is disabled; refusing --once")
            return 0
        if role == "export":
            if not env_flag("CATALOG_SYNC_EXPORT_ENABLED"):
                LOG.info("catalog export is disabled; refusing --once")
                return 0
            if env_flag("CATALOG_SYNC_MIRROR_ENABLED"):
                LOG.info("this host is a mirror; refusing a one-off export")
                return 0
            if (os.environ["CATALOG_SYNC_ROLE"] or "").strip().lower() == "import":
                LOG.info("CATALOG_SYNC_ROLE=import; refusing a one-off export")
                return 0
        if role == "import" and not env_flag("CATALOG_SYNC_IMPORT_ENABLED"):
            LOG.info("catalog import is disabled; refusing --once")
            return 0
    if role == "import" and not args.source_url.strip():
        if args.daemon:
            LOG.error("CATALOG_SYNC_SOURCE_URL is not set; import daemon is idle")
            return 0
        raise SystemExit("CATALOG_SYNC_SOURCE_URL is required for the import role")
    dsn = local_dsn()

    if args.role == "export":
        if args.status:
            asyncio.run(export_status(dsn, args.export_dir, tables))
            return 0
        if args.install_triggers or args.enable_capture:
            asyncio.run(set_capture(dsn, True, tables))
            return 0
        if args.disable_capture:
            asyncio.run(set_capture(dsn, False, tables))
            return 0
        if args.daemon:
            if not env_flag("CATALOG_SYNC_EXPORT_ENABLED"):
                LOG.info("catalog export daemon is disabled")
                return 0
            asyncio.run(run_export_daemon(args, dsn, tables))
            return 0
        totals = asyncio.run(
            export_once(dsn, args.export_dir, tables, args.batch_size, args.retention_days, args.dry_run, args.max_batches, args.max_file_bytes)
        )
        print(json.dumps(totals, ensure_ascii=False))
        return 0

    if not args.source_url.strip():
        if args.daemon:
            LOG.error("CATALOG_SYNC_SOURCE_URL is not set; import daemon is idle")
            return 0
        raise SystemExit("CATALOG_SYNC_SOURCE_URL is required for the import role")
    if args.status:
        asyncio.run(import_status(dsn, args.source_url, tables))
        return 0
    if args.install_triggers or args.enable_capture or args.disable_capture:
        raise SystemExit("capture triggers belong to the export role")
    if args.daemon:
        if not env_flag("CATALOG_SYNC_IMPORT_ENABLED"):
            LOG.info("catalog import daemon is disabled")
            return 0
        asyncio.run(run_import_daemon(args, dsn, args.source_url, tables, excluded, policies))
        return 0
    totals = asyncio.run(
        import_once(
            dsn, args.source_url, args.source_key, args.base_date, args.max_gap_hours,
            tables, excluded, args.http_timeout, args.dry_run, args.max_files,
            args.mirror, args.export_dir, args.retention_days, policies,
            args.base_seq, args.base_source_id, args.fetch_interval_seconds,
        )
    )
    print(json.dumps(totals, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
