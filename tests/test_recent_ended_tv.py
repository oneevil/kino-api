"""The daily updater keeps refreshing series that ended lately (late TMDB translations of episodes)."""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class RecentEndedTvTests(unittest.TestCase):
    def setUp(self) -> None:
        self.source = " ".join((ROOT / "scripts" / "daily_updater.py").read_text(encoding="utf-8").split())

    def test_changed_series_include_those_ended_within_a_year(self) -> None:
        self.assertIn("status IN ('Returning Series', 'In Production', 'Ongoing') -- ended lately", self.source)
        self.assertIn("s.air_date >= to_char(CURRENT_DATE - 365, 'YYYY-MM-DD')", self.source)

    def test_ended_series_missing_russian_episode_overviews_rotate(self) -> None:
        self.assertIn("AND (e.overview_ru IS NULL OR btrim(e.overview_ru) = '')", self.source)
        self.assertIn("[*changed_shows, *rotating_shows, *recent_ended]", self.source)
        self.assertIn("RECENT_ENDED_BATCH_SIZE) if RECENT_ENDED_BATCH_SIZE else []", self.source)

    def test_seasons_missing_russian_overviews_are_fetched_again(self) -> None:
        self.assertIn("db_season_no_ru = {r[\"season_number\"] for r in db_seasons if r[\"no_ru\"]}", self.source)
        self.assertIn("and s_num not in db_season_no_ru", self.source)


if __name__ == "__main__":
    unittest.main()
