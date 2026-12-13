"""The private trackers' drivers on saved pages. The pages are the trackers' own (with their users' names): they stay
out of this public repository — KINOGO_TESTDATA names the folder that has them (<id>.html.gz), else these skip."""

from __future__ import annotations

import asyncio
import gzip
import os
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from kinogo.trackers import DRIVERS
from kinogo.trackers.kinozal import kinozal_date
from kinogo.trackers.session import Session
from kinogo.trackers.tracker import DEFAULT_INDEX_CATS

DATA = os.environ.get("KINOGO_TESTDATA", "")


def fixture(test: unittest.TestCase, name: str) -> bytes:
    f = Path(DATA) / f"{name}.html.gz"
    if not DATA or not f.exists():
        test.skipTest(f"no saved page {name}")
    return gzip.decompress(f.read_bytes())


class Fake(Session):
    """A session answered by saved pages, by path; what was asked noted."""

    def __init__(self, tracker_id: str, pages: dict[str, bytes]) -> None:
        drv = DRIVERS[tracker_id]
        super().__init__(tracker_id, drv.info.site, charset=drv.info.charset)
        self.pages = pages
        self.asked: dict[str, str] = {}

    async def _do(self, method, url, data, headers):
        u = urlsplit(url)
        self.asked[u.path] = data if data is not None else u.query
        for prefix, body in self.pages.items():
            if u.path == prefix or (prefix.endswith("/") and u.path.startswith(prefix)):
                return 200, {"Content-Type": "text/html"}, body, url
        return 404, {}, b"not found", url


def run(coro):
    return asyncio.run(coro)


class ForumListings(unittest.TestCase):
    def test_listings(self) -> None:
        for tid, forum, path, query in (
            ("tapochek", "122", "/viewforum.php", "f=122&start=50"),
            ("teamhd", "29", "/browse", "cat=29&incldead=1&page=1"),
        ):
            with self.subTest(tid):
                drv = DRIVERS[tid]
                self.assertTrue(drv.listings(DEFAULT_INDEX_CATS))
                s = Fake(tid, {path: fixture(self, tid + "-forum")})
                rels, nxt = run(drv.list(s, forum, "1"))
                self.assertEqual(s.asked[path], query)
                self.assertGreaterEqual(len(rels), 20)
                self.assertEqual(nxt, "2")
                for r in rels:
                    self.assertTrue(r.title and atoi_ok(r.ref) and r.details and r.size > 0 and r.cat, r)
                self.assertTrue(any(r.seeders > 0 for r in rels))

    def test_other_scopes(self) -> None:
        self.assertTrue(DRIVERS["rutracker"].listings(DEFAULT_INDEX_CATS))
        self.assertTrue(DRIVERS["pornolab"].listings([6000]))
        self.assertEqual(DRIVERS["lostfilm"].listings(DEFAULT_INDEX_CATS), ["series"])
        kz = DRIVERS["kinozal"].listings(DEFAULT_INDEX_CATS)
        self.assertEqual(kz[0].split("|")[0], "1002")
        self.assertIn("1001|2010|1", kz)


def atoi_ok(s: str) -> bool:
    return s.isdigit() and int(s) > 0


class TeamHD(unittest.TestCase):
    def test_search(self) -> None:
        page = fixture(self, "teamhd")
        s = Fake("teamhd", {"/browse": page})
        rels = run(DRIVERS["teamhd"].search(s, "Дюна 2021", []))
        self.assertGreaterEqual(len(rels), 20)
        self.assertNotIn("2021", s.asked["/browse"])
        for r in rels:
            self.assertTrue(r.title and r.ref and r.details and r.size > 0 and r.date and r.cat, r)
        fl = [r.extra.get("fl") for r in rels]
        self.assertEqual((fl.count("gold"), fl.count("silver")), (6, 7))
        whole = page.decode("utf-8", "replace").replace(
            "<body", '<div>Включен фрилич до 01.12.2026</div><body', 1).encode()
        rels = run(DRIVERS["teamhd"].search(Fake("teamhd", {"/browse": whole}), "Дюна", []))
        self.assertTrue(rels and all(r.extra.get("fl") == "gold" for r in rels))


class LostFilm(unittest.TestCase):
    def test_walk(self) -> None:
        pages = {"/ajaxik.php": "lostfilm-serials", "/series/1899/seasons": "lostfilm-walk-seasons",
                 "/v_search.php": "lostfilm-walk-vsearch", "/V/": "lostfilm-walk-release"}
        s = Fake("lostfilm", {p: fixture(self, n) for p, n in pages.items()})
        import kinogo.trackers.lostfilm as lf
        lf.STEP = 0
        rels, nxt = run(DRIVERS["lostfilm"].list(s, "series", "201"))
        self.assertIn("act=serial", s.asked["/ajaxik.php"])
        self.assertIn("o=200", s.asked["/ajaxik.php"])
        self.assertEqual(s.asked["/v_search.php"], "c=715&s=1&e=999")
        self.assertEqual((len(rels), nxt), (3, "202"))
        for r in rels:
            self.assertIn("1899 / 1899 - S01 -", r.title)
            self.assertTrue(r.ref.startswith("715-1-999-") and r.size > 0 and r.date, r)

    def test_429(self) -> None:
        s = Fake("lostfilm", {"/ajaxik.php": fixture(self, "lostfilm-serials"),
                              "/series/1899/seasons": fixture(self, "lostfilm-walk-seasons")})

        async def busy(method, url, data, headers):
            if "/v_search.php" in url:
                return 429, {}, b"", url
            return await Fake._do(s, method, url, data, headers)

        s._do = busy  # type: ignore[method-assign]
        from kinogo.trackers.base import HTTPError
        with self.assertRaises(HTTPError):
            run(DRIVERS["lostfilm"].list(s, "series", "201"))


class Gate(unittest.TestCase):
    def test_pornolab_gate(self) -> None:
        """PornoLab's browser check is told as such, not taken for a 429 (which would pause the walk for nothing)."""
        from kinogo.trackers.base import Gated

        s = Fake("pornolab", {})

        async def gated(method, url, data, headers):
            return 429, {}, b"<title>check</title>", "https://pornolab.cc/forum/challenge.php?back=/forum/index.php"

        s._do = gated  # type: ignore[method-assign]
        with self.assertRaises(Gated):
            run(DRIVERS["pornolab"].list(s, "1450", "0"))


class Dates(unittest.TestCase):
    def test_kinozal(self) -> None:
        from datetime import datetime
        from kinogo.trackers.base import MSK
        now = datetime(2026, 12, 13, 10, 0, tzinfo=MSK)
        self.assertEqual(kinozal_date("25.11.2026 в 12:34", now), datetime(2026, 11, 25, 12, 34, tzinfo=MSK))
        self.assertEqual(kinozal_date("вчера в 01:02", now), datetime(2026, 12, 12, 1, 2, tzinfo=MSK))
        self.assertEqual(kinozal_date("сегодня в 09:15", now), datetime(2026, 12, 13, 9, 15, tzinfo=MSK))
        self.assertIsNone(kinozal_date("давно", now))


if __name__ == "__main__":
    unittest.main()
