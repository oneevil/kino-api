"""Unit tests for the new catalog sync worker and its outbox migration."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

sys.modules.setdefault("asyncpg", types.ModuleType("asyncpg"))
sys.modules.setdefault("aiohttp", types.ModuleType("aiohttp"))
_aiohttp_stub = sys.modules["aiohttp"]
if not hasattr(_aiohttp_stub, "ClientTimeout"):
    _aiohttp_stub.ClientTimeout = lambda **kwargs: None

spec = importlib.util.spec_from_file_location("catalog_sync_worker", ROOT / "scripts" / "catalog_sync_worker.py")
assert spec and spec.loader
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)


def meta_for(columns, primary_key):
    return {
        "columns": columns,
        "primary_key": primary_key,
        "dependencies": set(),
        "column_types": {column["name"]: column["data_type"] for column in columns},
    }


class TableListTests(unittest.TestCase):
    def test_default_tables_exclude_technical_data(self) -> None:
        tables = set(worker.parse_tables(None))
        for technical in (
            "users", "user_api_keys", "user_sessions", "api_response_cache",
            "api_metrics_hourly", "provider_usage", "provider_usage_media",
            "auth_rate_limits", "ip_rate_limits", "scheduled_job_runs",
            "database_sync_changes", "catalog_sync_outbox",
        ):
            self.assertNotIn(technical, tables)
        self.assertIn("titles", tables)
        self.assertIn("episodes", tables)
        self.assertIn("title_kp_rich", tables)
        self.assertIn("kp_persons", tables)
        self.assertIn("aniskip_segments", tables)

    def test_custom_tables_are_deduplicated(self) -> None:
        self.assertEqual(worker.parse_tables("titles, episodes,titles"), ("titles", "episodes"))

    def test_invalid_table_name_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            worker.parse_tables("titles; drop table users")

    def test_technical_tables_cannot_be_synced(self) -> None:
        with self.assertRaisesRegex(ValueError, "technical tables"):
            worker.parse_tables("titles,users")
        with self.assertRaisesRegex(ValueError, "technical tables"):
            worker.parse_tables("provider_token_buckets,stg_imdb_ratings")

    def test_excluded_columns_default(self) -> None:
        excluded = worker.parse_excluded(None)
        self.assertEqual(excluded, {})

    def test_excluded_columns_override(self) -> None:
        excluded = worker.parse_excluded('{"titles": ["kp_images"]}')
        self.assertEqual(excluded["titles"], frozenset({"kp_images"}))


class PendingFileTests(unittest.TestCase):
    @staticmethod
    def entry(seq: int, prev: int | None = None) -> dict:
        return {
            "name": f"catalog-{seq}.json.gz",
            "export_seq": seq,
            "prev_seq": seq - 1 if prev is None else prev,
        }

    def test_new_dump_skips_all_files_at_or_below_seed(self) -> None:
        files = [self.entry(seq) for seq in range(1, 6)]
        pending = worker.plan_pending_files(files, [], seed_seq=3, last_seq=3)
        self.assertEqual([entry["export_seq"] for entry in pending], [4, 5])

    def test_new_dump_with_mirror_old_files_does_not_apply_them(self) -> None:
        files = [self.entry(seq) for seq in range(1, 6)]
        pending = worker.plan_pending_files(files, [], seed_seq=5, last_seq=5)
        self.assertEqual(pending, [])

    def test_applied_files_are_not_refetched(self) -> None:
        files = [self.entry(seq) for seq in range(1, 6)]
        pending = worker.plan_pending_files(
            files, ["catalog-4.json.gz"], seed_seq=3, last_seq=4,
        )
        self.assertEqual([entry["export_seq"] for entry in pending], [5])

    def test_gap_after_seed_is_rejected(self) -> None:
        files = [self.entry(1), self.entry(3)]
        with self.assertRaisesRegex(RuntimeError, "sequence gap"):
            worker.plan_pending_files(files, [], seed_seq=1, last_seq=1)


class SqlBuilderTests(unittest.TestCase):
    def test_pg_flag_handles_char_padding(self) -> None:
        self.assertFalse(worker.pg_flag(""))
        self.assertFalse(worker.pg_flag(" "))
        self.assertFalse(worker.pg_flag(None))
        self.assertFalse(worker.pg_flag(b"\x00"))
        self.assertFalse(worker.pg_flag(b" "))
        self.assertTrue(worker.pg_flag("s"))
        self.assertTrue(worker.pg_flag("a"))
        self.assertTrue(worker.pg_flag(b"s"))
        self.assertEqual(worker.pg_char(b"O"), "O")
        self.assertEqual(worker.pg_char(b"\x00"), "")
        self.assertEqual(worker.pg_char("D"), "D")

    def test_quote_ident_escapes_quotes(self) -> None:
        self.assertEqual(worker.quote_ident('a"b'), '"a""b"')

    def test_build_delete_uses_typed_recordset(self) -> None:
        meta = meta_for(
            [
                {"name": "id", "data_type": "integer", "identity": False, "generated": False},
                {"name": "media_type", "data_type": "character varying(10)", "identity": False, "generated": False},
            ],
            ["id", "media_type"],
        )
        sql, payload = worker.build_delete(meta, "titles", [{"id": 550, "media_type": "movie"}])
        self.assertIn('USING jsonb_populate_recordset(NULL::public."titles", $1::jsonb) AS k', sql)
        self.assertIn('t."id" = k."id" AND t."media_type" = k."media_type"', sql)
        self.assertEqual(json.loads(payload), [{"id": 550, "media_type": "movie"}])

    def test_build_conflict_clear_releases_item_unique_keys(self) -> None:
        statements = worker.build_conflict_clear(
            "titles",
            [{"id": 1337055, "media_type": "movie", "kp_id": 6709495, "imdb_id": "tt33035778"}],
            frozenset(),
        )
        self.assertEqual(len(statements), 2)
        sql = "\n".join(statements)
        self.assertIn('UPDATE public."titles" AS t', sql)
        self.assertIn('"kp_id" = NULL', sql)
        self.assertIn('"imdb_id" = NULL', sql)
        self.assertIn('"omdb_ratings" = NULL', sql)
        self.assertIn('t."kp_id" = v."kp_id"', sql)
        self.assertIn('t."imdb_id" = v."imdb_id"', sql)

    def test_build_conflict_clear_deletes_target_only_episode(self) -> None:
        statements = worker.build_conflict_clear(
            "episodes",
            [{"id": 10, "season_id": 20, "episode_number": 3}],
            frozenset(),
        )
        self.assertEqual(len(statements), 1)
        sql = statements[0]
        self.assertIn('DELETE FROM public."episodes" AS t', sql)
        self.assertIn('WHERE t.id IN', sql)
        self.assertIn('t2."season_id" IS NOT DISTINCT FROM v."season_id"', sql)
        self.assertIn('t2."episode_number" IS NOT DISTINCT FROM v."episode_number"', sql)
        self.assertIn('NOT EXISTS (SELECT 1 FROM', sql)
        self.assertNotIn("-1000000000", sql)

    def test_only_source_wins_may_clear_conflicts(self) -> None:
        self.assertTrue(worker.conflict_clear_allowed("source_wins"))
        self.assertFalse(worker.conflict_clear_allowed("target_wins"))
        self.assertFalse(worker.conflict_clear_allowed("newer_wins"))
        self.assertFalse(worker.conflict_clear_allowed("ignore"))

    def test_conflict_clear_rejects_excluded_scratch_columns(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "excluded from sync"):
            worker.build_conflict_clear(
                "titles",
                [{"id": 1, "media_type": "movie", "kp_id": 123}],
                frozenset({"kp_id"}),
            )

    def test_build_conflict_clear_skips_pk_only_tables(self) -> None:
        self.assertEqual(worker.build_conflict_clear(
            "kp_season_cards",
            [{"tmdb_id": 1, "media_type": "tv", "season_number": 1}],
            frozenset(),
        ), ())

    def test_build_scratch_update_supports_skip_timestamps(self) -> None:
        meta = meta_for(
            [
                {"name": "id", "data_type": "integer", "identity": False, "generated": False},
                {"name": "season_number", "data_type": "integer", "identity": False, "generated": False},
                {"name": "episode_number", "data_type": "integer", "identity": False, "generated": False},
            ],
            ["id"],
        )
        sql = worker.build_scratch_update(
            meta,
            "skip_timestamps",
            [{"id": 1, "season_number": 1, "episode_number": 1}],
            frozenset(),
        )
        self.assertIn('"season_number" = -1000000 - v.rn', sql)
        self.assertIn('"episode_number" = -1000000 - v.rn', sql)

    def test_build_upsert_keeps_excluded_columns_out_of_update(self) -> None:
        meta = meta_for(
            [
                {"name": "id", "data_type": "integer", "identity": False, "generated": False},
                {"name": "media_type", "data_type": "text", "identity": False, "generated": False},
                {"name": "title_ru", "data_type": "text", "identity": False, "generated": False},
                {"name": "omdb_ratings", "data_type": "jsonb", "identity": False, "generated": False},
                {"name": "omdb_status", "data_type": "text", "identity": False, "generated": False},
            ],
            ["id", "media_type"],
        )
        sql, payload = worker.build_upsert(
            meta,
            "titles",
            [{"id": 550, "media_type": "movie", "title_ru": "Бойцовский клуб", "omdb_status": "done"}],
            frozenset({"omdb_status"}),
        )
        self.assertIn('INSERT INTO public."titles"', sql)
        self.assertIn('ON CONFLICT ("id", "media_type") DO UPDATE SET', sql)
        self.assertIn('"title_ru" = EXCLUDED."title_ru"', sql)
        self.assertNotIn('"omdb_status" = EXCLUDED."omdb_status"', sql)
        self.assertEqual(json.loads(payload)[0]["title_ru"], "Бойцовский клуб")

    def test_build_upsert_uses_do_nothing_when_only_keys_exist(self) -> None:
        meta = meta_for(
            [
                {"name": "id", "data_type": "integer", "identity": False, "generated": False},
                {"name": "media_type", "data_type": "text", "identity": False, "generated": False},
            ],
            ["id", "media_type"],
        )
        sql, _ = worker.build_upsert(meta, "titles", [{"id": 1, "media_type": "movie"}], frozenset())
        self.assertIn("DO NOTHING", sql)

    def test_scratch_update_titles_nulls_all_six_columns(self) -> None:
        meta = meta_for(
            [
                {"name": "id", "data_type": "integer", "identity": False, "generated": False},
                {"name": "media_type", "data_type": "text", "identity": False, "generated": False},
                {"name": "kp_id", "data_type": "integer", "identity": False, "generated": False},
                {"name": "rating_kp", "data_type": "real", "identity": False, "generated": False},
                {"name": "votes_kp", "data_type": "integer", "identity": False, "generated": False},
                {"name": "imdb_id", "data_type": "text", "identity": False, "generated": False},
                {"name": "rating_imdb", "data_type": "real", "identity": False, "generated": False},
                {"name": "votes_imdb", "data_type": "integer", "identity": False, "generated": False},
            ],
            ["id", "media_type"],
        )
        sql = worker.build_scratch_update(
            meta, "titles", [{"id": 1, "media_type": "movie"}], frozenset(),
        )
        for column in ("kp_id", "rating_kp", "votes_kp", "imdb_id", "rating_imdb", "votes_imdb"):
            self.assertIn(f'"{column}" = NULL', sql)
        self.assertIn('jsonb_populate_recordset(NULL::public."titles"', sql)

    def test_scratch_update_rejects_excluded_columns(self) -> None:
        meta = meta_for(
            [
                {"name": "id", "data_type": "integer", "identity": False, "generated": False},
                {"name": "media_type", "data_type": "text", "identity": False, "generated": False},
                {"name": "kp_id", "data_type": "integer", "identity": False, "generated": False},
            ],
            ["id", "media_type"],
        )
        with self.assertRaisesRegex(RuntimeError, "excluded"):
            worker.build_scratch_update(
                meta, "titles", [{"id": 1, "media_type": "movie"}],
                frozenset({"kp_id"}),
            )

    def test_scratch_update_episodes_uses_temporary_numbers_and_newer_wins(self) -> None:
        meta = meta_for(
            [
                {"name": "id", "data_type": "integer", "identity": False, "generated": False},
                {"name": "season_id", "data_type": "integer", "identity": False, "generated": False},
                {"name": "episode_number", "data_type": "integer", "identity": False, "generated": False},
                {"name": "updated_at", "data_type": "timestamp with time zone", "identity": False, "generated": False},
            ],
            ["id"],
        )
        sql = worker.build_scratch_update(
            meta, "episodes", [{"id": 1, "season_id": 2, "episode_number": 3}],
            frozenset(), policy="newer_wins",
        )
        self.assertIn('"episode_number" = -1000000 - v.rn', sql)
        self.assertIn("v.updated_at", sql)
        self.assertIn("t.updated_at", sql)

    def test_target_wins_does_not_update_existing_rows(self) -> None:
        meta = meta_for(
            [
                {"name": "id", "data_type": "integer", "identity": False, "generated": False},
                {"name": "media_type", "data_type": "text", "identity": False, "generated": False},
                {"name": "title_ru", "data_type": "text", "identity": False, "generated": False},
            ],
            ["id", "media_type"],
        )
        sql, _ = worker.build_upsert(meta, "titles", [{"id": 1, "media_type": "movie", "title_ru": "x"}], frozenset(), "target_wins")
        self.assertIn("DO NOTHING", sql)

    def test_newer_wins_uses_updated_at_guard(self) -> None:
        meta = meta_for(
            [
                {"name": "id", "data_type": "integer", "identity": False, "generated": False},
                {"name": "media_type", "data_type": "text", "identity": False, "generated": False},
                {"name": "title_ru", "data_type": "text", "identity": False, "generated": False},
                {"name": "updated_at", "data_type": "timestamp with time zone", "identity": False, "generated": False},
            ],
            ["id", "media_type"],
        )
        sql, _ = worker.build_upsert(meta, "titles", [{"id": 1, "media_type": "movie", "title_ru": "x"}], frozenset(), "newer_wins")
        self.assertIn('WHERE EXCLUDED."updated_at" IS NOT NULL', sql)
        self.assertIn('t."updated_at" IS NULL OR EXCLUDED."updated_at" > t."updated_at"', sql)

    def test_newer_wins_requires_updated_at(self) -> None:
        meta = meta_for(
            [
                {"name": "id", "data_type": "integer", "identity": False, "generated": False},
                {"name": "title_ru", "data_type": "text", "identity": False, "generated": False},
            ],
            ["id"],
        )
        with self.assertRaisesRegex(RuntimeError, "updated_at"):
            worker.build_upsert(meta, "titles", [{"id": 1}], frozenset(), "newer_wins")

    def test_table_policies_parse(self) -> None:
        self.assertEqual(worker.parse_table_policies(""), {})
        self.assertEqual(
            worker.parse_table_policies('{"titles":"newer_wins","anime_mappings":"ignore"}'),
            {"titles": "newer_wins", "anime_mappings": "ignore"},
        )
        with self.assertRaises(ValueError):
            worker.parse_table_policies('{"titles":"unknown"}')

    def test_policy_warnings_flag_parent_child_mismatch(self) -> None:
        meta = {
            "titles": {**meta_for([], ["id"]), "dependencies": set()},
            "episodes": {**meta_for([], ["id"]), "dependencies": {"titles"}},
        }
        warnings = worker.policy_warnings(meta, {"titles": "newer_wins"})
        self.assertTrue(any("episodes" in warning and "source_wins" in warning for warning in warnings))
        self.assertEqual(worker.policy_warnings(meta, {}), [])
        self.assertEqual(
            worker.policy_warnings(meta, {"titles": "newer_wins", "episodes": "ignore"}),
            [],
        )


class _FakeResponse:
    def __init__(self, status: int, headers=None, body: bytes = b""):
        self.status = status
        self.headers = headers or {}
        self._body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def read(self):
        return self._body

    @property
    def content_length(self):
        return None

    @property
    def content(self):
        body = self._body

        class _Content:
            async def iter_chunked(self, size):
                for i in range(0, len(body), size):
                    yield body[i:i + size]

        return _Content()

    def raise_for_status(self):
        return None


class _FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)

    def get(self, *args, **kwargs):
        return self.responses.pop(0)


class FetchTests(unittest.IsolatedAsyncioTestCase):
    def test_retry_after_seconds(self) -> None:
        self.assertEqual(worker.retry_after_seconds("2", 1), 2.0)
        self.assertEqual(worker.retry_after_seconds(None, 0.5), 1.0)
        self.assertEqual(worker.retry_after_seconds("bad", 2), 2.0)
        self.assertEqual(worker.retry_after_seconds("999", 1), 60.0)

    def test_fetch_delay(self) -> None:
        self.assertEqual(worker.fetch_delay(None, 5, 100), 0.0)
        self.assertEqual(worker.fetch_delay(100, 5, 101), 4.0)
        self.assertEqual(worker.fetch_delay(100, 5, 110), 0.0)
        self.assertEqual(worker.fetch_delay(100, 0, 101), 0.0)

    async def test_fetch_bytes_retries_429(self) -> None:
        session = _FakeSession([
            _FakeResponse(429, {"Retry-After": "0"}),
            _FakeResponse(200, body=b"ok"),
        ])
        raw = await worker.fetch_bytes(session, "http://example.test/file", "key", 1)
        self.assertEqual(raw, b"ok")

    async def test_fetch_bytes_stops_after_429_attempts(self) -> None:
        session = _FakeSession([
            _FakeResponse(429, {"Retry-After": "0"}),
            _FakeResponse(429, {"Retry-After": "0"}),
        ])
        with self.assertRaisesRegex(RuntimeError, "rate limited"):
            await worker.fetch_bytes(
                session, "http://example.test/file", "key", 1, max_attempts=2,
            )


    async def test_fetch_bytes_stops_past_the_cap(self) -> None:
        session = _FakeSession([_FakeResponse(200, body=b"x" * 200_000)])
        old = worker.FETCH_MAX_BYTES
        worker.FETCH_MAX_BYTES = 100_000
        try:
            with self.assertRaisesRegex(RuntimeError, "safety limit"):
                await worker.fetch_bytes(session, "http://example.test/file", "key", 1)
        finally:
            worker.FETCH_MAX_BYTES = old


class VersionTests(unittest.TestCase):
    def _meta(self):
        return {
            "titles": meta_for(
                [
                    {"name": "id", "data_type": "integer", "identity": False, "generated": False},
                    {"name": "media_type", "data_type": "text", "identity": False, "generated": False},
                ],
                ["id", "media_type"],
            )
        }

    def test_schema_digest_is_stable_and_shape_sensitive(self) -> None:
        meta = self._meta()
        first = worker.schema_digest(meta)
        self.assertEqual(first, worker.schema_digest(meta))
        changed = {
            "titles": meta_for(
                [
                    {"name": "id", "data_type": "bigint", "identity": False, "generated": False},
                    {"name": "media_type", "data_type": "text", "identity": False, "generated": False},
                ],
                ["id", "media_type"],
            )
        }
        self.assertNotEqual(first, worker.schema_digest(changed))

    def test_foreign_key_shape_guard(self) -> None:
        worker.validate_foreign_keys([
            {"conname": "ok", "child": "episodes", "confdeltype": b"c", "all_not_null": True}
        ])
        with self.assertRaisesRegex(RuntimeError, "CASCADE"):
            worker.validate_foreign_keys([
                {"conname": "restrict", "child": "episodes", "confdeltype": "r", "all_not_null": True}
            ])
        with self.assertRaisesRegex(RuntimeError, "nullable"):
            worker.validate_foreign_keys([
                {"conname": "nullable", "child": "episodes", "confdeltype": "c", "all_not_null": False}
            ])
        with self.assertRaisesRegex(RuntimeError, "deferrable"):
            worker.validate_foreign_keys([
                {"conname": "deferred", "child": "episodes", "confdeltype": "c", "condeferrable": True, "all_not_null": True}
            ])

    def test_mirror_is_current_checks_size_and_hash(self) -> None:
        import hashlib
        import tempfile
        from pathlib import Path as LocalPath

        with tempfile.TemporaryDirectory() as directory:
            files = LocalPath(directory) / "files"
            files.mkdir()
            payload = b"1234"
            digest = hashlib.sha256(payload).hexdigest()
            (files / "catalog-a.json.gz").write_bytes(payload)
            manifest = {
                "version": 1,
                "files": [{"name": "catalog-a.json.gz", "bytes": len(payload), "sha256": digest}],
            }
            (LocalPath(directory) / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            version = {"latest": {"sha256": digest}}
            self.assertTrue(worker.mirror_is_current(directory, version))
            # same size, different bytes: the fast path must reject it
            (files / "catalog-a.json.gz").write_bytes(b"1243")
            self.assertFalse(worker.mirror_is_current(directory, version))
            (files / "catalog-a.json.gz").write_bytes(b"12")
            self.assertFalse(worker.mirror_is_current(directory, version))
            (files / "catalog-a.json.gz").unlink()
            self.assertFalse(worker.mirror_is_current(directory, version))

    def test_version_schema_matches_hash_and_ignores_data_unrelated_migrations(self) -> None:
        meta = self._meta()
        version = {"schema_hash": worker.schema_digest(meta), "migrations": ["121"]}
        self.assertEqual(worker.version_schema_matches(version, meta, ["121"]), (True, ""))
        # Migration 124 only touches users; a target behind it may still import.
        version["migrations"] = ["121", "124_remove_hardcoded_admin.sql", "127_drop_users_is_admin.sql"]
        self.assertEqual(worker.version_schema_matches(version, meta, ["121"]), (True, ""))
        # Migration 125 changes synced-table trigger behaviour and must block.
        version["migrations"] = ["121", "125_recommendation_sync_guard.sql"]
        with self.assertRaisesRegex(RuntimeError, "missing data-related migrations"):
            worker.version_schema_matches(version, meta, ["121"])
        version["migrations"] = ["121"]
        version["schema_hash"] = "wrong"
        ok, reason = worker.version_schema_matches(version, meta, ["121"])
        self.assertFalse(ok)
        self.assertIn("schema mismatch", reason)

    def test_version_matches_local_newest_file(self) -> None:
        version = {"latest": {"sha256": "abc"}}
        self.assertTrue(worker.version_matches_local(version, {"sha256": "abc"}))
        self.assertFalse(worker.version_matches_local(version, {"sha256": "def"}))
        self.assertFalse(worker.version_matches_local(version, None))
        self.assertTrue(worker.version_matches_local({"latest": None}, None))
        self.assertTrue(worker.version_matches_local({"latest": None}, {"sha256": "abc"}))

    def test_version_matches_local_by_sequence_and_source(self) -> None:
        version = {"source_id": "source-a", "latest_seq": 7}
        self.assertTrue(worker.version_matches_local(version, None, 7, "source-a"))
        self.assertFalse(worker.version_matches_local(version, None, 6, "source-a"))
        self.assertFalse(worker.version_matches_local(version, None, 7, "source-b"))
        self.assertFalse(worker.version_matches_local(version, None, None, "source-a"))


class ChunkingTests(unittest.TestCase):
    def test_cleanup_keeps_expired_files_for_mirror_grace(self) -> None:
        import tempfile
        from pathlib import Path as LocalPath

        with tempfile.TemporaryDirectory() as directory:
            files = LocalPath(directory) / "files"
            files.mkdir()
            old = files / "catalog-old.json.gz"
            older = files / "catalog-older.json.gz"
            old.write_bytes(b"old")
            older.write_bytes(b"older")
            manifest = {
                "files": [
                    {"name": old.name, "created_at": (datetime.now(timezone.utc) - timedelta(days=30, hours=1)).isoformat()},
                    {"name": older.name, "created_at": (datetime.now(timezone.utc) - timedelta(days=33)).isoformat()},
                ]
            }
            removed = worker.cleanup_exports(manifest, directory, 30)
            self.assertEqual(manifest["files"], [])
            self.assertEqual([path.name for path in removed], [older.name])
            self.assertTrue(old.exists())
    def test_chunk_rows_by_size_splits_payloads(self) -> None:
        rows = [{"id": index, "title": "x" * 40} for index in range(5)]
        chunks = worker.chunk_rows_by_size(rows, 90)
        self.assertGreater(len(chunks), 1)
        self.assertEqual(sum(len(chunk) for chunk in chunks), len(rows))
        for chunk in chunks:
            self.assertLessEqual(len(json.dumps(chunk, separators=(",", ":"))), 120)

    def test_export_units_put_deletes_before_upserts_and_children_before_parents(self) -> None:
        meta = {
            "titles": {**meta_for([], ["id"]), "dependencies": set()},
            "episodes": {**meta_for([], ["id"]), "dependencies": {"titles"}},
        }
        order = worker.topological_order(meta)
        units = worker.build_export_units(
            order,
            {"titles": [{"id": 1}], "episodes": [{"id": 10}]},
            {"titles": [{"id": 1}], "episodes": [{"id": 10}]},
            0,
        )
        self.assertEqual([(unit[0], unit[1]) for unit in units], [
            ("episodes", "deletes"),
            ("titles", "deletes"),
            ("titles", "upserts"),
            ("episodes", "upserts"),
        ])


class OrderingTests(unittest.TestCase):
    def test_foreign_key_order_puts_parents_first(self) -> None:
        meta = {
            "titles": {**meta_for([], ["id"]), "dependencies": set()},
            "seasons": {**meta_for([], ["id"]), "dependencies": {"titles"}},
            "episodes": {**meta_for([], ["id"]), "dependencies": {"seasons"}},
            "cast_crew": {**meta_for([], ["id"]), "dependencies": set()},
            "movie_cast": {**meta_for([], ["id"]), "dependencies": {"titles", "cast_crew"}},
        }
        order = worker.topological_order(meta)
        self.assertLess(order.index("titles"), order.index("seasons"))
        self.assertLess(order.index("seasons"), order.index("episodes"))
        self.assertLess(order.index("cast_crew"), order.index("movie_cast"))
        self.assertLess(order.index("titles"), order.index("movie_cast"))

    def test_cycles_are_rejected(self) -> None:
        meta = {
            "a": {**meta_for([], ["id"]), "dependencies": {"b"}},
            "b": {**meta_for([], ["id"]), "dependencies": {"a"}},
        }
        with self.assertRaises(RuntimeError):
            worker.topological_order(meta)


class ScheduleTests(unittest.TestCase):
    def test_next_run_same_day(self) -> None:
        now = datetime(2026, 12, 10, 2, 0, tzinfo=timezone.utc)  # 05:00 Minsk
        nxt = worker.next_run_at(now, "09:00", "Europe/Minsk")
        self.assertEqual(nxt, datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc))

    def test_next_run_tomorrow(self) -> None:
        now = datetime(2026, 12, 10, 8, 0, tzinfo=timezone.utc)  # 11:00 Minsk
        nxt = worker.next_run_at(now, "09:00", "Europe/Minsk")
        self.assertEqual(nxt, datetime(2026, 12, 11, 6, 0, tzinfo=timezone.utc))

    def test_invalid_run_at_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            worker.parse_run_at("9:00 pm")

    def test_parse_multiple_run_times(self) -> None:
        self.assertEqual(worker.parse_run_times("23:30, 09:00,23:30"), ((9, 0), (23, 30)))
        with self.assertRaises(ValueError):
            worker.parse_run_times("")
        with self.assertRaises(ValueError):
            worker.parse_run_times("09:00,25:00")

    def test_next_run_uses_nearest_of_multiple_times(self) -> None:
        now = datetime(2026, 12, 10, 19, 0, tzinfo=timezone.utc)  # 22:00 Minsk
        self.assertEqual(
            worker.next_run_at_any(now, "09:00,23:30", "Europe/Minsk"),
            datetime(2026, 12, 10, 20, 30, tzinfo=timezone.utc),
        )
        after = datetime(2026, 12, 10, 21, 0, tzinfo=timezone.utc)  # 00:00 Minsk
        self.assertEqual(
            worker.next_run_at_any(after, "09:00,23:30", "Europe/Minsk"),
            datetime(2026, 12, 11, 6, 0, tzinfo=timezone.utc),
        )

    def test_base_date_parsing(self) -> None:
        self.assertEqual(
            worker.parse_base_date("2026-12-10"),
            datetime(2026, 12, 10, tzinfo=timezone.utc),
        )
        self.assertIsNone(worker.parse_base_date(""))

    def test_base_date_gap_is_rejected(self) -> None:
        manifest = {"files": [{"created_at": "2026-12-11T09:00:00+00:00"}]}
        worker.validate_base_date(manifest, "2026-12-10T12:00:00Z", 36)
        with self.assertRaisesRegex(RuntimeError, "re-seed"):
            worker.validate_base_date(manifest, "2026-12-09T00:00:00Z", 36)

    def test_base_date_is_optional(self) -> None:
        worker.validate_base_date({"files": [{"created_at": "2026-12-11T09:00:00+00:00"}]}, "", 36)

    def test_first_import_requires_base_date(self) -> None:
        files = [{"name": "catalog-1.json.gz"}]
        with self.assertRaisesRegex(RuntimeError, "BASE_DATE"):
            worker.validate_first_import([], files, "")
        with self.assertRaisesRegex(RuntimeError, "1970"):
            worker.validate_first_import([], files, "1970-01-01T00:00:00Z")
        worker.validate_first_import([], files, "2026-12-10")
        worker.validate_first_import(["catalog-1.json.gz"], files, "")

    def test_running_history_near_base_passes(self) -> None:
        rows = [{"source_created_at": datetime(2026, 12, 10, 12, tzinfo=timezone.utc)}]
        worker.validate_applied_history(rows, "2026-12-10", 36)

    def test_running_history_after_base_is_rejected(self) -> None:
        rows = [{"source_created_at": datetime(2026, 12, 10, 12, tzinfo=timezone.utc)}]
        with self.assertRaisesRegex(RuntimeError, "history starts later"):
            worker.validate_applied_history(rows, "2026-12-01", 36)

    def test_running_history_without_dates_is_ignored(self) -> None:
        worker.validate_applied_history([{"source_created_at": None}], "2026-12-01", 36)


class TriggerArgumentTests(unittest.TestCase):
    def test_trigger_arguments_are_quoted_literals(self) -> None:
        self.assertEqual(worker.trigger_argument_literals(["id", "media_type"]), "'id','media_type'")

    def test_invalid_trigger_column_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            worker.trigger_argument_literals(["id; drop table users"])


class WorkerSourceGuardTests(unittest.TestCase):
    def test_aniskip_refresh_uses_delete_not_truncate(self) -> None:
        source = (ROOT / "scripts" / "skip_sync.py").read_text(encoding="utf-8")
        self.assertIn("DELETE FROM aniskip_segments", source)
        self.assertNotIn("TRUNCATE aniskip_segments", source)

    @unittest.skipUnless((ROOT / "docker-compose.yml").exists(), "local docker-compose.yml is not tracked")
    def test_compose_has_independent_export_and_import_services(self) -> None:
        compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn("catalog-sync-export:", compose)
        self.assertIn("catalog-sync-import:", compose)
        self.assertIn("sync-export", compose)
        self.assertIn("sync-import", compose)
        self.assertIn("CATALOG_SYNC_SERVER_ENABLED", compose)
        self.assertIn("CATALOG_SYNC_EXPORT_ENABLED", compose)
        self.assertIn("CATALOG_SYNC_IMPORT_ENABLED", compose)
        self.assertIn("CATALOG_SYNC_MIRROR_ENABLED", compose)


class BatchTests(unittest.TestCase):
    def test_group_batch_splits_upserts_and_deletes(self) -> None:
        rows = [
            {"id": 1, "revision": 0, "table_name": "titles", "operation": "upsert", "key_data": '{"id":1}', "row_data": '{"id":1}'},
            {"id": 2, "revision": 3, "table_name": "titles", "operation": "delete", "key_data": '{"id":2}', "row_data": None},
        ]
        upserts, deletes, revisions = worker.group_batch(rows)
        self.assertEqual(revisions, [(1, 0), (2, 3)])
        self.assertEqual(len(upserts["titles"]), 1)
        self.assertEqual(deletes["titles"], [{"id": 2}])


class ManifestTests(unittest.TestCase):
    def _meta(self):
        return {
            "titles": meta_for(
                [
                    {"name": "id", "data_type": "integer", "identity": False, "generated": False},
                    {"name": "media_type", "data_type": "text", "identity": False, "generated": False},
                    {"name": "title_ru", "data_type": "text", "identity": False, "generated": False},
                ],
                ["id", "media_type"],
            )
        }

    def test_schema_snapshot_round_trips(self) -> None:
        meta = self._meta()
        snapshot = worker.schema_snapshot(meta, ["118", "119"])
        manifest = {"schema": snapshot}
        worker.validate_manifest_schema(manifest, meta, ["118", "119"], ["titles"])

    def test_target_behind_data_unrelated_migrations_is_allowed(self) -> None:
        meta = self._meta()
        manifest = {"schema": worker.schema_snapshot(meta, ["123", "124"])}
        worker.validate_manifest_schema(manifest, meta, ["123"], ["titles"])

    def test_target_behind_data_related_migration_is_rejected(self) -> None:
        meta = self._meta()
        manifest = {"schema": worker.schema_snapshot(meta, ["124", "125"])}
        with self.assertRaisesRegex(RuntimeError, "missing data-related migrations"):
            worker.validate_manifest_schema(manifest, meta, ["124"], ["titles"])

    def test_column_mismatch_is_rejected(self) -> None:
        meta = self._meta()
        snapshot = worker.schema_snapshot(meta, ["118", "119"])
        snapshot["tables"]["titles"]["columns"][2][1] = "varchar(10)"
        with self.assertRaisesRegex(RuntimeError, "schema mismatch"):
            worker.validate_manifest_schema({"schema": snapshot}, meta, ["118", "119"], ["titles"])

    def test_extra_manifest_table_is_rejected(self) -> None:
        meta = self._meta()
        snapshot = worker.schema_snapshot(meta, ["118", "119"])
        snapshot["tables"]["kp_persons"] = {"columns": [], "primary_key": ["kp_person_id"]}
        with self.assertRaisesRegex(RuntimeError, "missing from CATALOG_SYNC_TABLES"):
            worker.validate_manifest_schema({"schema": snapshot}, meta, ["118", "119"], ["titles"])

    def test_missing_manifest_table_is_rejected(self) -> None:
        meta = self._meta()
        snapshot = worker.schema_snapshot(meta, ["118", "119"])
        with self.assertRaisesRegex(RuntimeError, "missing from manifest"):
            worker.validate_manifest_schema({"schema": snapshot}, meta, ["118", "119"], ["titles", "kp_persons"])

    def test_payload_must_contain_all_columns(self) -> None:
        meta = self._meta()
        payload = {"version": 1, "tables": {"titles": {"upserts": [{"id": 1, "media_type": "movie"}], "deletes": []}}}
        with self.assertRaisesRegex(RuntimeError, "missing columns"):
            worker.validate_payload(payload, meta, ["titles"])

    def test_valid_payload_passes(self) -> None:
        meta = self._meta()
        payload = {
            "version": 1,
            "tables": {
                "titles": {
                    "upserts": [{"id": 1, "media_type": "movie", "title_ru": "Фильм"}],
                    "deletes": [{"id": 2, "media_type": "movie"}],
                }
            },
        }
        worker.validate_payload(payload, meta, ["titles"])

    def test_source_url_join(self) -> None:
        self.assertEqual(
            worker.source_url("https://example.com/api/v1/catalog-sync/", "files/a.json.gz"),
            "https://example.com/api/v1/catalog-sync/files/a.json.gz",
        )

    def test_served_manifest_keeps_only_applied_files(self) -> None:
        manifest = {
            "version": 1,
            "generated_at": "2026-12-10T12:00:00+00:00",
            "schema": {"migrations": ["120"], "tables": {}},
            "files": [{"name": "a"}, {"name": "b"}, {"name": "c"}],
        }
        served = worker.build_served_manifest(manifest, ["a", "c"])
        self.assertEqual([entry["name"] for entry in served["files"]], ["a", "c"])
        self.assertEqual(served["schema"], manifest["schema"])
        self.assertEqual(served["version"], 1)

    def test_served_manifest_uses_seed_base_without_files(self) -> None:
        manifest = {
            "version": 1,
            "source_id": "source-a",
            "schema": {"migrations": ["123"], "tables": {}},
            "schema_hash": "hash",
            "files": [{"name": "a", "export_seq": 7, "prev_seq": 6}],
        }
        served = worker.build_served_manifest(manifest, [], base_seq=7)
        self.assertEqual(served["files"], [])
        self.assertEqual(served["latest_seq"], 7)
        self.assertEqual(served["min_seq"], 8)


class MigrationGuardTests(unittest.TestCase):
    @unittest.skipUnless((ROOT / "migrations").is_dir(), "local migrations are not tracked")
    def test_migrations_only_touch_catalog_tables(self) -> None:
        for name in (
            "118_catalog_sync_outbox.sql",
            "119_catalog_sync_applied.sql",
            "120_catalog_sync_applied_source_date.sql",
            "121_catalog_sync_stable_outbox.sql",
            "122_catalog_sync_fk_not_null.sql",
        ):
            sql = (ROOT / "migrations" / name).read_text(encoding="utf-8")
            self.assertTrue(sql)
            for technical in ("user_api_keys", "api_response_cache", "provider_usage", "api_metrics_hourly"):
                self.assertNotIn(technical, sql)
        outbox = (ROOT / "migrations" / "118_catalog_sync_outbox.sql").read_text(encoding="utf-8")
        self.assertIn("catalog_sync_outbox", outbox)
        self.assertIn("capture_catalog_sync_change", outbox)
        self.assertIn("trg_catalog_sync_capture", outbox)
        applied = (ROOT / "migrations" / "119_catalog_sync_applied.sql").read_text(encoding="utf-8")
        self.assertIn("catalog_sync_applied", applied)
        stable = (ROOT / "migrations" / "121_catalog_sync_stable_outbox.sql").read_text(encoding="utf-8")
        self.assertIn("ADD COLUMN IF NOT EXISTS revision", stable)
        self.assertIn("revision = catalog_sync_outbox.revision + 1", stable)
        self.assertNotIn("id = EXCLUDED.id", stable)
        self.assertIn("block_catalog_sync_truncate", stable)
        self.assertIn("install_catalog_sync_triggers(p_tables TEXT[])", stable)
        not_null = (ROOT / "migrations" / "122_catalog_sync_fk_not_null.sql").read_text(encoding="utf-8")
        self.assertIn("ALTER COLUMN media_type SET NOT NULL", not_null)
        rename = (ROOT / "migrations" / "126_rename_items_minimal_to_titles.sql").read_text(encoding="utf-8")
        self.assertIn("ALTER TABLE public.items_minimal RENAME TO titles", rename)
        self.assertIn("UPDATE public.catalog_sync_outbox", rename)
        self.assertIn("CREATE OR REPLACE VIEW public.mapping_conflicts", rename)

    def test_aniskip_refresh_uses_multiset_diff(self) -> None:
        source = (ROOT / "scripts" / "skip_sync.py").read_text(encoding="utf-8")
        self.assertIn("CREATE TEMP TABLE aniskip_new", source)
        self.assertIn("md5(row_to_json", source)
        self.assertIn("DELETE FROM aniskip_segments", source)
        self.assertIn("row_number() OVER (PARTITION BY", source)
        self.assertNotIn('await conn.execute("DELETE FROM aniskip_segments")', source)

    def test_worker_uses_dedicated_env_prefix(self) -> None:
        source = (ROOT / "scripts" / "catalog_sync_worker.py").read_text(encoding="utf-8")
        self.assertIn("CATALOG_SYNC_SOURCE_URL", source)
        self.assertIn("CATALOG_SYNC_EXPORT_DIR", source)
        self.assertIn("CATALOG_SYNC_ROLE", source)
        self.assertNotIn("SYNC_TARGET_URL", source)


class DeferrableArbiterGuardTests(unittest.TestCase):
    def test_scratch_covers_every_non_pk_unique_table(self) -> None:
        self.assertTrue(
            {
                "titles",
                "episodes",
                "seasons",
                "anime_mappings",
                "anime_fillers",
                "xem_episode_mappings",
                "skip_timestamps",
                "skip_timestamp_providers",
                "skip_timestamp_cuts",
            }
            <= set(worker.SCRATCH_COLUMNS)
        )


if __name__ == "__main__":
    unittest.main()
