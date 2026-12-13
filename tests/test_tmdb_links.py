"""Guards for TMDB similar/recommendations link storage and usage."""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class TmdbLinksTests(unittest.TestCase):
    @unittest.skipUnless((ROOT / "migrations" / "108_tmdb_links.sql").exists(), "local migrations are not tracked")
    def test_links_table_keeps_both_tmdb_lists_separate(self) -> None:
        create = (ROOT / "migrations" / "108_tmdb_links.sql").read_text(encoding="utf-8")
        compact = (ROOT / "migrations" / "109_tmdb_links_int_arrays.sql").read_text(encoding="utf-8")
        self.assertIn("CREATE TABLE IF NOT EXISTS title_tmdb_links", create)
        self.assertIn("PRIMARY KEY (item_id, media_type)", create)
        self.assertIn("similar_id_array integer[]", compact)
        self.assertIn("recommendation_id_array integer[]", compact)
        self.assertIn("RENAME COLUMN similar_id_array TO similar_ids", compact)

    def test_metadata_worker_backfills_missing_links(self) -> None:
        source = (ROOT / "scripts" / "metadata_worker.py").read_text(encoding="utf-8")
        self.assertIn("FROM title_tmdb_links l", source)
        self.assertIn('"similar", "recommendations"', source)
        self.assertIn("INSERT INTO title_tmdb_links", source)

    def test_metadata_worker_rechecks_fresh_titles_without_russian_title(self) -> None:
        source = " ".join((ROOT / "scripts" / "metadata_worker.py").read_text(encoding="utf-8").split())
        self.assertIn("i.metadata_checked_at <= NOW() - ($7::int * INTERVAL '1 day')", source)
        self.assertIn("i.release_date >= to_char(CURRENT_DATE - 365, 'YYYY-MM-DD')", source)
        self.assertIn("PRIORITY_POPULARITY, NO_RU_DAYS, )", source)
        self.assertIn("OR i.overview_ru IS NULL OR btrim(i.overview_ru) = ''", source)

    def test_metadata_worker_requests_localized_videos(self) -> None:
        worker = (ROOT / "scripts" / "metadata_worker.py").read_text(encoding="utf-8")
        self.assertIn('"include_video_language": "ru,en,null"', worker)

    def test_details_append_does_not_shrink_longer_backfilled_lists(self) -> None:
        worker = (ROOT / "scripts" / "metadata_worker.py").read_text(encoding="utf-8")
        updater = (ROOT / "scripts" / "daily_updater.py").read_text(encoding="utf-8")
        guard = "cardinality(EXCLUDED.similar_ids) >= cardinality(title_tmdb_links.similar_ids)"
        self.assertIn(guard, worker)
        self.assertIn(guard, updater)
        self.assertIn(
            "cardinality(EXCLUDED.recommendation_ids) >= cardinality(title_tmdb_links.recommendation_ids)",
            worker,
        )
        self.assertIn(
            "cardinality(EXCLUDED.recommendation_ids) >= cardinality(title_tmdb_links.recommendation_ids)",
            updater,
        )

    def test_similar_endpoint_uses_tmdb_similar_with_local_fallback(self) -> None:
        source = (ROOT / "app" / "api" / "v1" / "[...path]" / "route.ts").read_text(encoding="utf-8")
        self.assertIn('kind === "recommendations" ? "recommendation_ids" : "similar_ids"', source)
        self.assertIn("externalLinkPayload", source)


if __name__ == "__main__":
    unittest.main()
