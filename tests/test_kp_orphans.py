"""Safety tests for the DB-driven orphan merge candidate query."""

from __future__ import annotations

import importlib.util
import re
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _name in ("aiohttp", "asyncpg"):
    sys.modules.setdefault(_name, types.ModuleType(_name))


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


merge = _load("merge_kp_orphans_test", "scripts/merge_kp_orphans.py")


class OrphanMergeQueryTests(unittest.TestCase):
    def test_query_requires_a_technical_negative_and_empty_positive(self) -> None:
        sql = " ".join(merge.PAIRS_SQL.split())
        self.assertIn("id = -kp_id", sql)
        self.assertIn("kp_id IS NULL AND tmdb_status = 'done'", sql)
        self.assertIn("mapping_conflict NOT LIKE 'kp_invalid:%'", sql)
        self.assertIn("p.year = n.year", sql)
        self.assertNotIn("abs(p.year - n.year)", sql)

    def test_query_is_read_only(self) -> None:
        self.assertFalse(re.search(r"\b(INSERT|UPDATE|DELETE|TRUNCATE|ALTER|DROP)\b", merge.PAIRS_SQL, re.I))

    def test_only_one_positive_is_selected_per_negative(self) -> None:
        sql = " ".join(merge.PAIRS_SQL.split())
        self.assertIn("row_number() OVER", sql)
        self.assertIn("WHERE rn = 1", sql)


    def test_lookup_pairs_go_first_and_once_per_tmdb_card(self) -> None:
        sql = " ".join(merge.PAIRS_SQL.split())
        self.assertIn("JOIN kp_tmdb_links l", sql)
        self.assertIn("l.tmdb_id IS NOT NULL", sql)
        self.assertIn("p.kp_id IS NULL AND p.tmdb_status = 'done'", sql)
        self.assertIn("PARTITION BY p.id, p.media_type", sql)
        self.assertIn("ORDER BY pri, negative_id", sql)


class TmdbLookupTests(unittest.TestCase):
    row = {"title_ru": "Тяжёлый люкс", "original_title": "Тяжёлый люкс", "title_en": "", "year": 2026}

    def test_search_takes_same_title_and_year(self) -> None:
        results = [
            {"id": 337738, "name": "Тяжелый люкс", "original_name": "Тяжёлый люкс", "first_air_date": "2026-11-13"},
            {"id": 1, "name": "Тяжёлый люкс", "first_air_date": "2019-01-01"},
            {"id": 2, "name": "Люкс", "first_air_date": "2026-01-01"},
        ]
        self.assertEqual(list(merge.search_matches(self.row, results, "tv")), [337738])

    def test_search_uses_movie_keys(self) -> None:
        row = {"title_ru": "История ужасов", "original_title": "Horror Story", "year": 2023}
        results = [{"id": 5, "title": "Horror Story", "original_title": "Horror Story", "release_date": "2023-05-01"}]
        self.assertEqual(list(merge.search_matches(row, results, "movie")), [5])
        self.assertEqual(merge.search_matches(row, results, "tv"), {})

    def test_imdb_hit_needs_close_year(self) -> None:
        hit = {"name": "Большая вода", "first_air_date": "2025-03-01"}
        row = {"title_ru": "Большая вода", "year": 2024}
        self.assertTrue(merge.imdb_year_ok(row, hit, "tv"))
        self.assertTrue(merge.imdb_year_ok(dict(row, year=2023), hit, "tv"))
        self.assertFalse(merge.imdb_year_ok(dict(row, title_ru="Совсем другое", year=2023), hit, "tv"))
        self.assertFalse(merge.imdb_year_ok(dict(row, year=2020), hit, "tv"))
        self.assertTrue(merge.imdb_year_ok(dict(row, year=None), hit, "tv"))

    def test_lookup_prefers_imdb_and_falls_back_to_search(self) -> None:
        import asyncio

        class Fake:
            def __init__(self, answers):
                self.answers, self.paths = answers, []

            async def get(self, path, **params):
                self.paths.append(path)
                return self.answers.get(path)

        imdb_row = dict(self.row, media_type="tv", imdb_id="tt52720249")
        fake = Fake({"/find/tt52720249": {"tv_results": [{"id": 337738, "first_air_date": "2026-11-13"}]}})
        self.assertEqual(asyncio.run(merge.lookup_tmdb(fake, imdb_row)), (337738, "imdb"))

        fake = Fake({"/search/tv": {"results": [{"id": 337738, "name": "Тяжёлый люкс", "first_air_date": "2026-11-13"}]}})
        self.assertEqual(asyncio.run(merge.lookup_tmdb(fake, dict(self.row, media_type="tv", imdb_id=""))), (337738, "search"))
        self.assertEqual(fake.paths, ["/search/tv"])

        two = {"results": [
            {"id": 1, "name": "Тяжёлый люкс", "first_air_date": "2026-01-01"},
            {"id": 2, "name": "Тяжёлый люкс", "first_air_date": "2026-02-01"},
        ]}
        fake = Fake({"/search/tv": two})
        self.assertEqual(asyncio.run(merge.lookup_tmdb(fake, dict(self.row, media_type="tv", imdb_id=""))), (None, "many"))


if __name__ == "__main__":
    unittest.main()
