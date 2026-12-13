"""Tests for the rich Kinopoisk metadata worker.

The worker itself needs a live database and API key; these tests cover the pure
parsers, family scheduling and the SQL guards that keep writes idempotent.
"""

from __future__ import annotations

import importlib.util
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for _name in ("aiohttp", "asyncpg"):
    sys.modules.setdefault(_name, types.ModuleType(_name))


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


rich = _load("kp_rich_sync_test", "scripts/kp_rich_sync.py")


class DetailsTests(unittest.TestCase):
    def test_extracts_russian_text_and_scalar_fields(self):
        parsed = rich.parse_details({
            "nameRu": "Начало",
            "nameEn": "Inception",
            "nameOriginal": "Inception",
            "description": "Кобб — профессиональный вор.",
            "shortDescription": "Профессиональные воры внедряются в сон.",
            "slogan": "Your mind is the scene of the crime",
            "editorAnnotation": "Фильм Кристофера Нолана",
            "ratingAgeLimits": "age18",
            "ratingMpaa": "pg13",
            "hasImax": True,
            "has3D": False,
            "startYear": 2009,
            "endYear": 2010,
            "completed": True,
            "reviewsCount": 1692,
            "ratingGoodReview": 85,
            "ratingGoodReviewVoteCount": 1344,
            "ratingRfCritics": 81,
            "ratingRfCriticsVoteCount": 21,
            "kinopoiskHDId": "abc",
            "genres": [{"genre": "фантастика"}, {"genre": "боевик"}],
            "countries": [{"country": "США"}, {"country": "Великобритания"}],
            "posterUrl": "https://example.test/poster.jpg",
            "posterUrlPreview": "https://example.test/poster-small.jpg",
            "coverUrl": "https://example.test/cover.jpg",
            "logoUrl": "https://example.test/logo.png",
            "filmLength": 148,
            "ratingKinopoisk": 8.7,
            "ratingKinopoiskVoteCount": 1139242,
            "ratingImdb": 8.8,
            "ratingImdbVoteCount": 2892755,
            "ratingFilmCritics": 8.4,
            "ratingFilmCriticsVoteCount": 364,
            "year": 2010,
        })
        self.assertEqual(parsed["title_ru"], "Начало")
        self.assertEqual(parsed["title_en"], "Inception")
        self.assertEqual(parsed["overview_ru"], "Кобб — профессиональный вор.")
        self.assertEqual(parsed["short_description_ru"], "Профессиональные воры внедряются в сон.")
        self.assertIsNone(parsed["tagline_ru"])
        self.assertEqual(parsed["editor_annotation"], "Фильм Кристофера Нолана")
        self.assertEqual(parsed["age_rating"], "18+")
        self.assertEqual(parsed["rating_mpaa"], "PG-13")
        self.assertTrue(parsed["has_imax"])
        self.assertFalse(parsed["has_3d"])
        self.assertEqual(parsed["start_year"], 2009)
        self.assertEqual(parsed["end_year"], 2010)
        self.assertTrue(parsed["completed"])
        self.assertEqual(parsed["reviews_count"], 1692)
        self.assertEqual(parsed["rating_good_review"], 85)
        self.assertEqual(parsed["rating_rf_critics"], 81)
        self.assertEqual(parsed["runtime"], 148)
        self.assertEqual(parsed["year"], 2010)
        self.assertEqual(parsed["genres_ru"], "фантастика, боевик")
        self.assertEqual(parsed["countries_ru"], "США, Великобритания")
        self.assertEqual(parsed["poster_url"], "https://example.test/poster.jpg")
        self.assertEqual(parsed["poster_preview"], "https://example.test/poster-small.jpg")
        self.assertEqual(parsed["cover_url"], "https://example.test/cover.jpg")
        self.assertEqual(parsed["logo_url"], "https://example.test/logo.png")

    def test_never_puts_english_or_html_into_russian_fields(self):
        parsed = rich.parse_details({
            "nameRu": "Inception",
            "description": "<b>English description</b>",
            "shortDescription": "Short English",
            "slogan": "English tagline",
            "editorAnnotation": "English note",
        })
        self.assertIsNone(parsed["title_ru"])
        self.assertIsNone(parsed["overview_ru"])
        self.assertIsNone(parsed["short_description_ru"])
        self.assertIsNone(parsed["tagline_ru"])
        self.assertIsNone(parsed["editor_annotation"])

    def test_rejects_impossible_dates_and_numbers(self):
        parsed = rich.parse_details({
            "startYear": 1200,
            "endYear": 2500,
            "filmLength": 0,
            "ratingKinopoisk": 11,
            "ratingImdb": -1,
        })
        self.assertIsNone(parsed["start_year"])
        self.assertIsNone(parsed["end_year"])
        self.assertIsNone(parsed["runtime"])
        self.assertIsNone(parsed["rating_kp"])
        self.assertIsNone(parsed["rating_imdb"])


class CollectionParserTests(unittest.TestCase):
    def test_facts_are_plain_text_and_keep_spoilers(self):
        facts = rich.parse_facts({"items": [
            {"text": "<a href=\"/name/1/\">Леонардо</a> был первым.", "type": "FACT", "spoiler": False},
            {"text": "Кобб означает мечту.", "type": "FACT", "spoiler": True},
            {"text": "<b></b>", "type": "FACT"},
            {"text": "Не факт", "type": "BLOOPER"},
            {"text": "<a href=\"/name/1/\">Гордон-Левитт</a>.", "type": "FACT"},
        ]})
        self.assertEqual([fact["text"] for fact in facts], [
            "Леонардо был первым.",
            "Кобб означает мечту.",
            "Не факт",
            "Гордон-Левитт.",
        ])
        self.assertTrue(facts[1]["spoiler"])
        self.assertEqual(facts[2]["type"], "BLOOPER")

    def test_awards_keep_persons_and_win_flag(self):
        awards = rich.parse_awards({"items": [
            {
                "name": "Оскар",
                "nominationName": "Лучший фильм",
                "year": 2011,
                "win": True,
                "imageUrl": "https://example.test/award.jpg",
                "persons": [
                    {"kinopoiskId": 37859, "nameRu": "Леонардо ДиКаприо", "nameEn": "Leonardo DiCaprio"},
                    {"kinopoiskId": None, "nameRu": "bad"},
                ],
            },
            {"name": None, "nominationName": None},
        ]})
        self.assertEqual(len(awards), 1)
        self.assertTrue(awards[0]["win"])
        self.assertEqual(awards[0]["persons"][0]["kinopoiskId"], 37859)
        self.assertEqual(len(awards[0]["persons"]), 1)

    def test_box_office_keeps_only_valid_amounts(self):
        items = rich.parse_box_office({"items": [
            {"type": "BUDGET", "amount": 160000000, "currencyCode": "USD", "name": "US Dollar", "symbol": "$"},
            {"type": "WORLD", "amount": 839786473, "currencyCode": "USD"},
            {"type": "BROKEN", "amount": None},
        ]})
        self.assertEqual([item["type"] for item in items], ["BUDGET", "WORLD"])
        self.assertEqual(items[0]["amount"], 160000000)
        self.assertEqual(rich.box_office_values(items), (160000000, 839786473))
        self.assertEqual(
            rich.box_office_values([
                {"type": "BUDGET", "amount": 100, "currencyCode": "RUB"},
                {"type": "WORLD", "amount": 200, "currencyCode": "EUR"},
            ]),
            (None, None),
        )

    def test_distributions_summary_uses_world_and_russian_dates(self):
        items = rich.parse_distributions({"items": [
            {"type": "WORLD_PREMIER", "subType": None, "date": "2010-07-08", "country": {"country": "Великобритания"}, "companies": []},
            {"type": "COUNTRY_SPECIFIC", "subType": None, "date": "2010-07-22", "country": {"country": "Россия"}, "companies": []},
            {"type": "ALL", "subType": "DVD", "date": "2010-12-07", "country": None, "companies": [{"name": "Юниверсал Пикчерс Рус"}]},
            {"type": "ALL", "subType": "BLURAY", "date": "2010-12-07", "country": None, "companies": [{"name": "Юниверсал Пикчерс Рус"}]},
            {"type": "ALL", "subType": "DIGITAL", "date": "2020-08-13", "country": None, "companies": []},
            {"type": "BROKEN", "date": None, "companies": []},
        ]})
        summary = rich.distribution_summary(items)
        self.assertEqual(summary["world"], "2010-07-08")
        self.assertEqual(summary["russia"], "2010-07-22")
        self.assertEqual(summary["dvd"], "2010-12-07")
        self.assertEqual(summary["bluray"], "2010-12-07")
        self.assertEqual(summary["digital"], "2020-08-13")
        self.assertEqual(
            summary["distributors"],
            [
                {"name": "Юниверсал Пикчерс Рус", "role": "DVD"},
                {"name": "Юниверсал Пикчерс Рус", "role": "BLURAY"},
            ],
        )
        self.assertTrue(rich.has_premiere_values(summary))
        self.assertFalse(rich.has_premiere_values({"world": None, "distributors": None}))

    def test_relations_are_deduplicated_capped_and_uppercased(self):
        payload = {"items": [
            {"kinopoiskId": 299, "nameRu": "Матрица: Перезагрузка", "relationType": "SEQUEL"},
            {"kinopoiskId": 299, "nameRu": "Матрица: Перезагрузка", "relationType": "SEQUEL"},
            {"kinopoiskId": 301, "nameRu": "Матрица", "relationType": "similar"},
        ]}
        items = rich.parse_relations(payload)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[1]["relationType"], "SIMILAR")

    def test_videos_are_capped(self):
        payload = {"items": [
            {"url": f"https://widgets.kinopoisk.ru/discovery/trailer/{index}", "name": f"Трейлер {index}", "site": "KINOPOISK_WIDGET"}
            for index in range(rich.VIDEO_LIMIT + 5)
        ]}
        self.assertEqual(len(rich.parse_videos(payload)), rich.VIDEO_LIMIT)

    def test_staff_is_capped_and_keeps_total(self):
        payload = [
            {"staffId": index, "nameRu": f"Актер {index}", "professionKey": "ACTOR"}
            for index in range(1, rich.STAFF_LIMIT + 10)
        ]
        staff, total = rich.parse_staff(payload)
        self.assertEqual(len(staff), rich.ACTOR_LIMIT)
        self.assertEqual(total, rich.STAFF_LIMIT + 9)

    def test_staff_keeps_crew_roles_before_actors(self):
        payload = [
            {"staffId": index, "nameRu": f"Актер {index}", "professionKey": "ACTOR"}
            for index in range(1, rich.STAFF_LIMIT + 10)
        ]
        payload.extend([
            {"staffId": 9001, "nameRu": "Сценарист", "professionKey": "WRITER"},
            {"staffId": 9002, "nameRu": "Продюсер", "professionKey": "PRODUCER"},
        ])
        staff, total = rich.parse_staff(payload)
        keys = {item["staffId"]: item["professionKey"] for item in staff}
        self.assertEqual(len(staff), rich.ACTOR_LIMIT + 2)
        self.assertEqual(keys[9001], "WRITER")
        self.assertEqual(keys[9002], "PRODUCER")
        self.assertEqual(sum(1 for item in staff if item["professionKey"] == "ACTOR"), rich.ACTOR_LIMIT)
        self.assertEqual(total, rich.STAFF_LIMIT + 11)

    def test_actor_limit_is_40(self):
        self.assertEqual(rich.ACTOR_LIMIT, 40)

    def test_person_parser_keeps_profile_filmography_and_facts(self):
        person = rich.parse_person({
            "personId": 37859,
            "nameRu": "Леонардо ДиКаприо",
            "nameEn": "Leonardo DiCaprio",
            "sex": "Мужской",
            "growth": 183,
            "birthday": "1974-11-11",
            "age": 51,
            "birthplace": "Лос-Анджелес, США",
            "spouses": [{"personId": 1, "name": "Кэмерон Диаз", "children": 2}],
            "hasAwards": 5,
            "profession": "Актер, Продюсер",
            "facts": ["<b>Факт</b>"],
            "films": [{"filmId": 447301, "nameRu": "Начало", "year": 2010, "rating": 8.7}],
        })
        self.assertEqual(person["kp_person_id"], 37859)
        self.assertEqual(person["growth"], 183)
        self.assertEqual(person["birthday"].isoformat(), "1974-11-11")
        self.assertEqual(person["facts"], ["Факт"])
        self.assertEqual(person["films"][0]["filmId"], 447301)


class SchedulingTests(unittest.TestCase):
    def test_tv_never_schedules_box_office(self):
        row = {"media_type": "tv", "kp_details_checked_at": None}
        due = rich.due_families(row)
        self.assertNotIn("box_office", due)
        self.assertIn("staff", due)

    def test_fresh_families_are_skipped_and_only_filters(self):
        now = datetime.now(timezone.utc)
        row = {
            "media_type": "movie",
            "kp_details_checked_at": now,
            "facts_checked_at": now,
            "awards_checked_at": now,
            "box_office_checked_at": now,
            "distributions_checked_at": now,
            "relations_checked_at": now,
            "videos_checked_at": now - timedelta(days=91),
            "staff_checked_at": now,
        }
        self.assertEqual(rich.due_families(row, now=now), ["videos"])
        self.assertEqual(rich.due_families(row, now=now, only={"facts"}), [])
        self.assertEqual(rich.due_families(row, now=now, force=True), list(rich.FAMILIES))
        changed = {**row, "kp_id": 2, "rich_kp_id": 1}
        self.assertEqual(rich.due_families(changed, now=now), list(rich.FAMILIES))

    def test_sql_guards(self):
        targets = " ".join(rich.TARGETS_SQL.split())
        self.assertIn("kp_id < 15000000", targets)
        self.assertIn("tmdb_status IN ('done', 'ignored')", targets)
        self.assertIn("cardinality($1::bigint[])", targets)
        self.assertIn("$11::boolean", targets)
        self.assertIn("r.kp_id IS DISTINCT FROM i.kp_id", targets)
        self.assertIn("ORDER BY (i.id < 0) DESC, i.popularity DESC NULLS LAST", targets)
        self.assertIn("i.media_type = 'movie'", targets)
        upsert = " ".join(rich.UPSERT_RICH_SQL.split())
        self.assertIn("ON CONFLICT (item_id, media_type)", upsert)
        for family in ("facts", "awards", "box_office", "distributions", "relations", "videos", "staff"):
            self.assertIn(f"COALESCE(EXCLUDED.{family}, title_kp_rich.{family})", upsert)
        details = " ".join(rich.UPDATE_DETAILS_SQL.split())
        self.assertIn("COALESCE(NULLIF(overview_ru, ''), $6::text)", details)
        self.assertIn("kp_age_rating = COALESCE($10::text, kp_age_rating)", details)
        self.assertIn("genres_ru = COALESCE(NULLIF(genres_ru, ''), $39::text)", details)
        self.assertIn("kp_images = COALESCE($43::jsonb", details)
        self.assertIn("kp_details_checked_at = NOW()", details)
        box = " ".join(rich.UPDATE_BOX_OFFICE_SQL.split())
        self.assertIn("budget = COALESCE($3, budget)", box)
        self.assertIn("revenue = COALESCE($4, revenue)", box)
        premieres = " ".join(rich.UPDATE_PREMIERES_SQL.split())
        self.assertIn("kp_premiere_world = COALESCE($3::date", premieres)
        self.assertIn("kp_distributors = COALESCE($8::jsonb", premieres)

    def test_rich_updates_invalidate_the_title_cache(self):
        source = (ROOT / "scripts/kp_rich_sync.py").read_text()
        self.assertIn("invalidate_title_caches", source)
        self.assertIn('current["media_type"]', source)
        self.assertIn('current["id"]', source)

    def test_details_params_are_russian_only_and_have_expected_width(self):
        params = rich.details_params(
            {"id": 1, "media_type": "movie"},
            {
                "title_ru": "Начало", "overview_ru": "Описание", "short_description_ru": "Коротко",
                "tagline_ru": None, "rating_mpaa": "PG-13",
            },
            {"world": "2010-07-08", "russia": "2010-07-22", "distributors": [{"name": "Компания", "role": "DVD"}]},
        )
        self.assertEqual(len(params), 43)
        self.assertEqual(params[0], 1)
        self.assertEqual(params[2], "Начало")
        self.assertEqual(params[5], "Описание")
        self.assertIsNone(params[7])
        self.assertEqual(params[23].isoformat(), "2010-07-08")
        self.assertEqual(params[24].isoformat(), "2010-07-22")
        self.assertIn("Компания", params[28])
        self.assertIsNone(params[38])
        self.assertIsNone(params[39])
        self.assertIsNone(params[40])
        self.assertIsNone(params[41])
        self.assertIsNone(params[42])


if __name__ == "__main__":
    unittest.main()


class ConcurrencyTests(unittest.TestCase):
    """KinoGo fork: titles taken by several workers at once, each once, under the same stops."""

    def _run(self, concurrency: int, rows: int, max_requests: int = 0):
        import argparse
        import asyncio
        from unittest import mock

        seen: list = []
        executed: list = []

        class Pool:
            async def fetch(self, *args):
                return [{"id": i, "media_type": "movie", "kp_id": 1000 + i} for i in range(rows)]

            async def execute(self, sql, *args):
                executed.append(args[0])

        async def fetch_json(session, pool, path, key):
            seen.append(path)
            await asyncio.sleep(0)
            return 404, None

        async def invalidate(*args, **kwargs):
            return None

        args = argparse.Namespace(
            only="facts", ids=[], limit=rows, force=False, dry_run=False, rps=10000.0,
            max_runtime_minutes=0, max_requests=max_requests, concurrency=concurrency,
        )
        with mock.patch.object(rich, "fetch_json", fetch_json), \
                mock.patch.object(rich, "invalidate_title_caches", invalidate), \
                mock.patch.object(rich, "due_families", lambda current, only=None, force=False: ["facts"]):
            counts = asyncio.run(rich.run(args, Pool(), None, "key"))
        return counts, seen, executed

    def test_each_title_once(self):
        counts, seen, executed = self._run(concurrency=4, rows=10)
        self.assertEqual(counts["checked"], 10)
        self.assertEqual(counts["updated"], 10)
        self.assertEqual(sorted(seen), sorted(f"api/v2.2/films/{1000 + i}/facts" for i in range(10)))
        self.assertEqual(sorted(executed), list(range(10)))

    def test_one_worker_as_before(self):
        counts, seen, _ = self._run(concurrency=1, rows=5)
        self.assertEqual(seen, [f"api/v2.2/films/{1000 + i}/facts" for i in range(5)])
        self.assertEqual(counts["updated"], 5)

    def test_max_requests_stops_all_workers(self):
        counts, seen, _ = self._run(concurrency=3, rows=20, max_requests=6)
        self.assertLessEqual(counts["requests"], 6 + 3)
        self.assertLess(counts["checked"], 20)
