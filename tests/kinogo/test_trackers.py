from __future__ import annotations

import asyncio
import json
import unittest

from kinogo.crawl import Crawl, Pace, WalkState, page_sig, rest_for, skip_cursor
from kinogo.trackers.base import Gated, HTTPError, Release, Resting, atoi, expand_cats, forums_for, parse_size
from kinogo.trackers.bitru import Bitru
from kinogo.trackers.magnet import bare_magnet, magnet_hash
from kinogo.trackers.rutor import CATS as RUTOR_CATS
from kinogo.trackers.rutor import rows as rutor_rows
from kinogo.trackers.rutor import rutor_date
from kinogo.trackers.selezen import cards
from kinogo.trackers.session import Page, Session, decode
from kinogo.trackers.tracker import Tracker


class Helpers(unittest.TestCase):
    def test_parse_size(self) -> None:
        self.assertEqual(parse_size("1.37 GB"), int(1.37 * (1 << 30)))
        self.assertEqual(parse_size("1,5 ГБ"), int(1.5 * (1 << 30)))
        self.assertEqual(parse_size("734 MB"), 734 << 20)
        self.assertEqual(parse_size("4.5\xa0TB"), int(4.5 * (1 << 40)))
        self.assertEqual(parse_size("123456"), 123456)
        self.assertEqual(parse_size("nothing"), 0)

    def test_atoi(self) -> None:
        self.assertEqual(atoi("  12 "), 12)
        self.assertEqual(atoi("Сиды: 5"), 5)
        self.assertEqual(atoi("1 234"), 1234)
        self.assertEqual(atoi(""), 0)

    def test_dates(self) -> None:
        d = rutor_date("25 Ноя 26")
        self.assertEqual((d.year, d.month, d.day), (2026, 11, 25))
        self.assertIsNone(rutor_date("вчера"))

    def test_magnet(self) -> None:
        h = "0123456789abcdef0123456789abcdef01234567"
        m = f"magnet:?xt=urn:btih:{h.upper()}&dn=Film+2026&tr=http://t.example/announce?passkey=secret"
        self.assertEqual(magnet_hash(m), h)
        bare = bare_magnet(m)
        self.assertNotIn("passkey", bare)
        self.assertNotIn("tr=", bare)
        self.assertIn("dn=Film+2026", bare)
        b32 = "magnet:?xt=urn:btih:AERUKZ4JVPG66AJDIVTYTK6N54ASGRLH"
        self.assertEqual(magnet_hash(b32), "0123456789abcdef0123456789abcdef01234567")
        self.assertEqual(bare_magnet("http://x"), "")

    def test_cats(self) -> None:
        self.assertEqual(forums_for(RUTOR_CATS, [2000])[:3], ["1", "5", "17"])
        self.assertIn(2045, expand_cats([2000]))
        self.assertNotIn(5045, expand_cats([2000]))

    def test_decode(self) -> None:
        self.assertEqual(decode("Привет".encode("cp1251"), "text/html; charset=windows-1251"), "Привет")
        body = b'<meta charset="windows-1251">' + "Дюна".encode("cp1251")
        self.assertIn("Дюна", decode(body, "text/html"))

    def test_encode_cp1251(self) -> None:
        s = Session("t", "https://example.org/", charset="windows-1251")
        self.assertEqual(s.encode({"nm": "Дюна"}), "nm=%C4%FE%ED%E0")
        self.assertEqual(s.url("forum/tracker.php"), "https://example.org/forum/tracker.php")


RUTOR_PAGE = """<table><tr class="gai"><td>25&nbsp;Ноя&nbsp;26</td><td>
<a href="magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567&tr=x">m</a>
<a href="/torrent/1001/film">Дюна / Dune (2026) WEB-DL 2160p</a></td><td align="right">1</td>
<td align="right">58.20&nbsp;GB</td><td align="center"><span class="green">12</span> <span class="red">3</span></td></tr>
<tr><td>no magnet</td></tr></table>"""


class Parsers(unittest.TestCase):
    def test_rutor_rows(self) -> None:
        s = Session("rutor", "https://rutor.info/")
        rels = rutor_rows(s, Page("https://rutor.info/browse/0/1/0/0", 200, RUTOR_PAGE), "1")
        self.assertEqual(len(rels), 1)
        r = rels[0]
        self.assertEqual((r.ref, r.cat, r.seeders, r.leechers), ("1001", "1", 12, 3))
        self.assertEqual(r.details, "https://rutor.info/torrent/1001/film")
        self.assertEqual(r.infohash, "0123456789ABCDEF0123456789ABCDEF01234567")
        self.assertGreater(r.size, 50 << 30)
        self.assertEqual(r.date.year, 2026)

    def test_selezen_cards(self) -> None:
        body = (
            '<div class="card h-100 overflow-hidden"><a href="https://open.selezen.org/13262-film.html">'
            '<h4 class="card-title">Сериал [S02] 1080p</h4></a><span class="bx bx-calendar"></span> 27.11.2026 21:11'
            ' <i class="bx bx-chevrons-up"></i> 1 204 <i class="bx bx-chevrons-down"></i> 7'
            ' <i class="bx bx-save"></i> 90 <span class="bx bx-download"></span> 1.53 Gb<'
        )
        (r,) = cards(body)
        self.assertEqual((r.ref, r.cat, r.seeders, r.leechers, r.grabs), ("13262", "tv-hd", 1204, 7, 90))
        self.assertEqual(r.date.hour, 21)
        self.assertGreater(r.size, 1 << 30)

    def test_bitru_releases(self) -> None:
        answer = {
            "result": {
                "before_date": 1764000000,
                "items": [
                    {
                        "item": {
                            "torrent": {"id": "77", "size": "1073741824", "added": 1764000100, "seeders": "5",
                                        "leechers": 1},
                            "info": {"name": "Плетёный муж", "year": "2026"},
                            "template": {
                                "category": "movie", "orig_name": "Wicker", "other": "SDR, 8-bit | x",
                                "translation": "Любительский", "translation_author": "&quot;Студия&quot;",
                                "video": {"resolution": "3840x2160", "quality": "WEB-DL"},
                                "kinopoisk": {"link": "https://www.kinopoisk.ru/film/123/"},
                                "imdb": {"link": "https://www.imdb.com/title/tt0001/"},
                            },
                        }
                    }
                ],
            }
        }
        s = Session("bitru", "https://bitru.org/")
        (r,) = Bitru().releases(s, answer)
        self.assertEqual(
            r.title, 'Плетёный муж / Wicker (2026) WEB-DL 2160p SDR, 8-bit | Любительский: "Студия"'
        )
        self.assertEqual((r.cat, r.size, r.seeders, r.extra["kp"], r.extra["imdb"]), ("movie", 1 << 30, 5, "123", "tt0001"))
        self.assertEqual(Bitru().skip("1764000000"), str(1764000000 - 86400))


class MemKV:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.events: list[tuple[str, str, str, dict]] = []

    async def event(self, source, target, kind, data=None) -> None:
        self.events.append((source, target, kind, data or {}))

    async def get(self, key):
        v = self.data.get(key)
        return None if v is None else json.loads(v)

    async def set(self, key, value) -> None:
        self.data[key] = json.dumps(value)

    async def delete(self, key) -> None:
        self.data.pop(key, None)


class MemIndex:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], Release] = {}

    async def upsert_new(self, tracker, rels, walk=False):
        dropped = getattr(self, "missed", {})
        rels = [r for r in rels if dropped.get((tracker, r.ref)) != "gone from the tracker"]
        rels = [r for r in rels if r.ref and r.title]
        added = [r for r in rels if (tracker, r.ref) not in self.rows]
        for r in rels:
            self.rows[(tracker, r.ref)] = r
        self.walked = getattr(self, "walked", {})
        self.walked.update({(tracker, r.ref): walk for r in added})  # how each new row came: first_seen's rule
        return added

    async def prune(self, tracker, group, keep):
        gone = [k for k in self.rows if k[0] == tracker and k[1].startswith(group) and k[1] not in keep]
        for k in gone:
            self.rows.pop(k)
        return len(gone)

    async def known(self, tracker, refs):
        return sum(1 for r in refs if (tracker, r) in self.rows)

    async def has(self, tracker):
        return any(t == tracker for t, _ in self.rows)

    # the hash step: rows without infohash, the last added first (as first_seen DESC)
    async def next_unhashed(self, tracker):
        self.missed = getattr(self, "missed", {})
        for (t, ref), r in reversed(list(self.rows.items())):
            if t == tracker and not r.infohash and (t, ref) not in self.missed:
                return ref
        return None

    async def set_hash(self, tracker, ref, h):
        self.rows[(tracker, ref)].infohash = h

    async def hash_miss(self, tracker, ref, why):
        self.missed = getattr(self, "missed", {})
        self.missed[(tracker, ref)] = why
        if why == "gone from the tracker":  # the tracker says it is no more: dropped
            self.rows.pop((tracker, ref), None)


class FakeDriver:
    """Two sections of three pages each; a page may be made to fail."""

    def __init__(self) -> None:
        from kinogo.trackers.base import Cat, Info

        self.info = Info(id="fake", name="Fake", site="https://fake.example/", type="public",
                         cats=(Cat("a", 2000), Cat("b", 5000)))
        self.fail: dict[tuple[str, str], BaseException] = {}
        self.asked: list[tuple[str, str]] = []

    def listings(self, cats):
        return forums_for(self.info.cats, cats)

    async def list(self, s, listing, cursor):
        self.asked.append((listing, cursor))
        if (listing, cursor) in self.fail:
            raise self.fail[(listing, cursor)]
        page = int(cursor or 0)
        rels = [Release(title=f"{listing}{page}-{i}", ref=f"{listing}{page}-{i}", cat=listing) for i in range(3)]
        return rels, (str(page + 1) if page < 2 else "")

    async def search(self, s, text, cats):
        return [Release(title="new", ref="n1", cat="a")]


def crawl_with(driver: FakeDriver) -> tuple[Crawl, Tracker, MemKV, MemIndex]:
    kv, index = MemKV(), MemIndex()
    c = Crawl(kv, index)  # type: ignore[arg-type]
    t = Tracker(driver, {}, index=index, store=kv, flaresolverr="", index_cats=[2000, 5000])  # type: ignore[arg-type]
    c.trackers = {"fake": t}
    return c, t, kv, index


class Walk(unittest.TestCase):
    def test_walk_once(self) -> None:
        async def go() -> None:
            drv = FakeDriver()
            c, t, kv, index = crawl_with(drv)
            for _ in range(8):
                await c.walk(t)
            self.assertEqual(len(index.rows), 18)  # two sections, three pages, three releases each
            st = WalkState.of(await kv.get("crawl/fake"))
            self.assertTrue(st.finished)
            self.assertEqual(st.seen, ["a", "b"])
            asked = len(drv.asked)
            await c.walk(t)  # walked once: no more requests
            self.assertEqual(len(drv.asked), asked)
            # the journal: the cycle, each section with what it stored, the cycle done
            got = [(k, d.get("section"), d.get("stored")) for _, _, k, d in kv.events]
            self.assertEqual(got, [("cycle", None, None), ("section", "a", 9), ("section", "b", 9),
                                   ("cycle_done", None, 18)])

        asyncio.run(go())

    def test_failing_page_rests_then_skips(self) -> None:
        async def go() -> None:
            drv = FakeDriver()
            drv.fail[("a", "1")] = RuntimeError("broken page")
            c, t, kv, index = crawl_with(drv)
            await c.walk(t)  # page 0
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    await c.walk(t)
            await c.walk(t)
            st = WalkState.of(await kv.get("crawl/fake"))
            # the third failure: the section's first page opens, so this page is skipped
            self.assertEqual((st.cursor, st.fails), ("2", 0))
            kinds = [k for _, _, k, _ in kv.events]
            self.assertEqual(kinds.count("error"), 1)  # a run of failures noted once, and its end
            self.assertIn("skipped", kinds)
            self.assertIn("recovered", kinds)

        asyncio.run(go())

    def test_429_pauses(self) -> None:
        async def go() -> None:
            drv = FakeDriver()
            drv.fail[("a", "")] = HTTPError("/x", 429)
            c, t, kv, _ = crawl_with(drv)
            with self.assertRaises(Resting):
                await c.walk(t)
            self.assertTrue(t.resting())
            self.assertFalse(t.walkable())
            self.assertIn(("trackers", "fake", "pause", {"minutes": 30}), kv.events)
            st = WalkState.of(await kv.get("crawl/fake"))
            self.assertEqual((st.cursor, st.fails), ("", 0))  # the same page after the pause

        asyncio.run(go())

    def test_gated_stops_until_new_cookie(self) -> None:
        async def go() -> None:
            drv = FakeDriver()
            drv.fail[("a", "")] = Gated("browser check")
            c, t, kv, _ = crawl_with(drv)
            with self.assertRaises(Resting):
                await c.walk(t)
            self.assertTrue(t.gated())
            self.assertFalse(t.walkable())
            self.assertEqual([k for _, _, k, _ in kv.events].count("gated"), 1)
            # kept over a restart
            t2 = Tracker(drv, {}, index=c.index, store=kv, flaresolverr="", index_cats=[2000, 5000])  # type: ignore[arg-type]
            await t2.load()
            self.assertTrue(t2.gated())
            # an admin's new cookie lifts it
            t3 = Tracker(drv, {"cookie": "pl_gate=1"}, index=c.index, store=kv, flaresolverr="",  # type: ignore[arg-type]
                         index_cats=[2000, 5000])
            await t3.load()
            self.assertFalse(t3.gated())

        asyncio.run(go())

    def test_slow_pace(self) -> None:
        drv = FakeDriver()
        c, _, _, _ = crawl_with(drv)
        t = Tracker(drv, {"page_minutes": 5, "fresh_minutes": 30}, index=c.index, store=MemKV(), flaresolverr="",  # type: ignore[arg-type]
                    index_cats=[2000, 5000])
        c.trackers = {"fake": t}

        async def go() -> None:
            c.tick(1000.0)
            c.running.clear()
            c.tick(1000.0 + 299)  # a page every 5 min, the fresh one every 30: nothing new before
            self.assertEqual((c.last["walk/fake"], c.last["fresh/fake"]), (1000.0, 1000.0))
            c.running.clear()
            c.tick(1000.0 + 300)
            self.assertEqual((c.last["walk/fake"], c.last["fresh/fake"]), (1300.0, 1000.0))
            for task in list(c.tasks):
                task.cancel()

        asyncio.run(go())

    def test_catch_up(self) -> None:
        async def go() -> None:
            drv = FakeDriver()
            c, t, kv, index = crawl_with(drv)
            index.rows[("fake", "old")] = Release(title="old", ref="old")
            await c.fresh(t)  # its only release is new: more came than a page holds
            self.assertIsNotNone(await kv.get("catchup/fake"))
            await c.walk(t)
            self.assertEqual(drv.asked[-1], ("a", ""))

        asyncio.run(go())

    def test_keeps_only_video(self) -> None:
        drv = FakeDriver()
        _, t, _, _ = crawl_with(drv)
        self.assertTrue(t.keeps("a", "x"))
        self.assertFalse(t.keeps("zzz", "x"))
        self.assertTrue(t.keeps("", "Фильм 2026"))
        self.assertFalse(t.keeps("", "Аудиокнига mp3"))
        self.assertFalse(t.keeps("", "Хью Хауи - Укрытие 3. Пыль (2024) МР3"))  # Cyrillic М and Р
        # games and programs, in a film's section too
        self.assertFalse(t.keeps("a", "Euro Truck Simulator 2 [v 1.61.1.1s + DLCs] (2012) PC | RePack от селезень"))
        self.assertFalse(t.keeps("", "Helic: Action Shooter (2013) PC | Лицензия"))
        self.assertFalse(t.keeps("", "JetBrains RustRover 2025.2 (x64-arm64) Repack by Sitego [2025, En]"))
        # films with the words in them
        self.assertTrue(t.keeps("", "Бюро магических услуг / The Portable Door (2023) BDRip 1080p"))
        self.assertTrue(t.keeps("", "Movie.2020.REPACK.1080p.WEB-DL"))
        self.assertTrue(t.keeps("a", "Прочь / Get Out (2017) BDRip 1080p | D, P | Лицензия"))

    def test_small(self) -> None:
        self.assertEqual(rest_for(3), 15 * 60)
        self.assertEqual(rest_for(30), 6 * 3600)
        self.assertEqual(skip_cursor("4"), "5")
        self.assertEqual(skip_cursor(""), "1")
        self.assertEqual(page_sig([]), "")
        self.assertEqual(Pace.of({"walk_minute": 0}).walk_minute, 6)



class Cookies(unittest.TestCase):
    def test_new_config_cookie_wins(self) -> None:
        from kinogo.trackers.session import Account, Session

        async def go() -> None:
            kv = MemKV()
            await kv.set("trackers/cookies/x", [{"n": "sid", "v": "stale"}, {"n": "other", "v": "1"}])

            async def jar(cookie: str) -> tuple[bool, dict[str, str]]:
                s = Session("x", "https://x.example/", account=Account(cookie=cookie), store=kv)
                fresh = await s.load_cookies()
                return fresh, {c.key: c.value for c in s.jar}

            self.assertEqual(await jar(""), (False, {"sid": "stale", "other": "1"}))
            # an admin's new cookie: it alone, the kept session dropped
            self.assertEqual(await jar("sid=new; gate=1"), (True, {"sid": "new", "gate": "1"}))
            self.assertIsNone(await kv.get("trackers/cookies/x"))
            # the same cookie again (a restart): the session kept since then is used, refreshed by the site
            await kv.set("trackers/cookies/x", [{"n": "sid", "v": "newer"}, {"n": "gate", "v": "1"}])
            self.assertEqual(await jar("sid=new; gate=1"), (False, {"sid": "newer", "gate": "1"}))

        asyncio.run(go())


if __name__ == "__main__":
    unittest.main()


class LostFilmNew(unittest.TestCase):
    PAGE = """<div class="new_episodes">
    <a class="new-movie" href="/series/Black_Snow/season_1/episode_6/" title="Черный снег">
      <div class="title">1 сезон 6 серия</div><div class="date">12.12.2026</div>
      <img src="/Static/Images/1199/Posters/image_s1.jpg" /></a>
    <a class="new-movie" href="/movies/Leon" title="Леон">
      <div class="title">Фильм</div><div class="date">12.12.2026</div>
      <img src="/Static/Images/1206/Posters/image.jpg" /></a>
    </div>"""

    def test_new_episodes(self) -> None:
        from bs4 import BeautifulSoup

        from kinogo.trackers.lostfilm import LostFilm, new_episodes
        from kinogo.trackers.session import Session

        s = Session("lostfilm", "https://www.lostfilm.tv/")
        (e,) = new_episodes(s, BeautifulSoup(self.PAGE, "lxml"))  # the film skipped
        self.assertEqual((e.series, e.season, e.episode, e.code), (1199, 1, 6, "1199-1-6"))
        self.assertEqual((e.title, e.orig), ("Черный снег", "Black Snow"))
        self.assertEqual(e.details, "https://www.lostfilm.tv/series/Black_Snow/season_1/episode_6/")
        self.assertEqual((e.date.year, e.date.month, e.date.day), (2026, 12, 12))
        self.assertTrue(LostFilm.fresh_new_only)

    def test_new_list(self) -> None:
        from bs4 import BeautifulSoup

        from kinogo.trackers.lostfilm import new_episodes
        from kinogo.trackers.session import Session

        page = self.PAGE + """<div class="text-block serials-list"><div class="body"><div class="row">
          <a href="/series/Institute/season_2/episode_5/"><div class="picture-box"><div class="overlay">
          <div class="left-part">2 сезон 5 серия</div><div class="right-part">09.12.2026</div></div>
          <img src="/Static/Images/987/Posters/image_s2.jpg" class="thumb" /></div>
          <div class="body"><div class="name-ru">Институт</div><div class="name-en">Institute</div></div></a>
          <div class="haveseen-btn" data-episode="987002005" data-code="987-2-5"></div></div></div></div>"""
        s = Session("lostfilm", "https://www.lostfilm.tv/")
        (e,) = new_episodes(s, BeautifulSoup(page, "lxml"))  # the list wins over the side widget
        self.assertEqual((e.code, e.title, e.orig, e.date.day), ("987-2-5", "Институт", "Institute", 9))


MEGAPEER_RELEASE = """<html><body><div></div><H1>Женщины и прочие неприятности / Вдовы [1-16 серии из 16] (2014) SATRip</H1>
<a href="magnet:?xt=urn:btih:94cc19d3d9d151593087ae08bec2ef9cd57720ae&amp;dn=x&amp;tr=udp://t:6969/announce">M</a>
<table><tr><td class="heading">Раздают</td><td>7</td></tr>
<tr><td class="heading">Качают</td><td>2</td></tr>
<tr><td class="heading">Категория</td><td>Кино, Видео и TV » <a class="online" href="/cat/5">Наши сериалы</a></td></tr>
<tr><td class="heading">Добавлен</td><td>24 июля 2022 в 17:32:57 (4 года назад)</td></tr>
<tr><td class="heading">Размер</td><td>10.14 GB (10892169216 Bytes)</td></tr></table></body></html>"""


class MegapeerIds(unittest.TestCase):
    def test_release_page(self) -> None:
        from kinogo.trackers.megapeer import release_page

        s = Session("megapeer", "https://megapeer.vip/")
        r = release_page(s, Page("https://megapeer.vip/torrent/154312", 200, MEGAPEER_RELEASE), "154312")
        assert r is not None
        self.assertEqual(r.title, "Женщины и прочие неприятности / Вдовы [1-16 серии из 16] (2014) SATRip")
        self.assertEqual((r.ref, r.cat, r.size, r.seeders, r.leechers), ("154312", "5", 10892169216, 7, 2))
        self.assertEqual(r.details, "https://megapeer.vip/torrent/154312")
        self.assertEqual(r.infohash.lower(), "94cc19d3d9d151593087ae08bec2ef9cd57720ae")
        assert r.date is not None
        self.assertEqual((r.date.year, r.date.month, r.date.day, r.date.hour), (2022, 7, 24, 17))
        updated = MEGAPEER_RELEASE.replace("Добавлен</td><td>24 июля 2022", "Обновлен</td><td>9 декабря 2026")
        r = release_page(s, Page("https://megapeer.vip/torrent/154312", 200, updated), "154312")
        assert r is not None and r.date is not None
        self.assertEqual((r.date.year, r.date.month, r.date.day), (2026, 12, 9))

    def test_forum_topic(self) -> None:
        from kinogo.trackers.base import Gone
        from kinogo.trackers.megapeer import Megapeer, release_page

        topic = "<html><body><H1>Changelog</H1><table><tr><td class=\"heading\">Автор</td><td>x</td></tr></table></body></html>"
        s = Session("megapeer", "https://megapeer.vip/")
        self.assertIsNone(release_page(s, Page("https://megapeer.vip/torrent/197695", 200, topic), "197695"))

        class Fake:
            async def get(self, path: str, query: str = "") -> Page:
                return Page("https://megapeer.vip/" + path, 200, topic)

        with self.assertRaises(Gone):
            asyncio.run(Megapeer().hash_of(Fake(), "197695"))

    def test_walk_by_number(self) -> None:
        from kinogo.trackers.megapeer import IDS, Megapeer

        drv = Megapeer()
        self.assertEqual(drv.listings([2000, 5000])[-1], IDS)
        self.assertEqual(drv.skip("i10"), "i9")
        self.assertEqual(drv.skip("i1"), "")
        self.assertIsNone(drv.skip("3"))  # a category's page: the walk's own rule

        class Fake:
            def url(self, path: str) -> str:
                return "https://megapeer.vip/" + path

            async def get(self, path: str, query: str = "") -> Page:
                if path == "torrent/9":
                    raise HTTPError(path, 404)
                return Page(self.url(path), 200, MEGAPEER_RELEASE)

        async def go() -> None:
            rels, nxt = await drv.list(Fake(), IDS, "i10")
            self.assertEqual(([r.ref for r in rels], nxt), (["10"], "i9"))
            rels, nxt = await drv.list(Fake(), IDS, "i9")  # no release of that number
            self.assertEqual((rels, nxt), ([], "i8"))
            rels, nxt = await drv.list(Fake(), IDS, "i1")
            self.assertEqual(nxt, "")

        asyncio.run(go())


class SelezenSections(unittest.TestCase):
    def test_whole_catalog_last(self) -> None:
        from kinogo.trackers.selezen import Selezen

        self.assertEqual(Selezen().listings([2000, 5000]), ["1080p/", "720p/", "sd/", "quality/"])
        self.assertEqual(Selezen().listings([3000]), [])


class HashStep(unittest.TestCase):
    def test_torrent_hash(self) -> None:
        import hashlib

        from kinogo.trackers.magnet import torrent_hash

        info = b"d6:lengthi5e4:name3:abc12:piece lengthi16384e6:pieces20:" + b"x" * 20 + b"e"
        data = b"d8:announce25:http://t/ann?passkey=abcd13:creation datei1e4:info" + info + b"e"
        self.assertEqual(torrent_hash(data), hashlib.sha1(info).hexdigest())  # the passkey is not in it
        self.assertEqual(torrent_hash(b"<html>login</html>"), "")
        self.assertEqual(torrent_hash(b"d4:spam"), "")

    def test_newest_first_and_misses(self) -> None:
        class HashDriver(FakeDriver):
            def __init__(self) -> None:
                super().__init__()
                self.hashed: list[str] = []

            async def hash_of(self, s, ref):
                self.hashed.append(ref)
                if ref == "gone":
                    raise HTTPError("/t", 404)
                if ref == "broken":
                    raise RuntimeError("page changed")
                return "" if ref == "nomagnet" else "ab" * 20

        async def go() -> None:
            drv = HashDriver()
            c, t, kv, index = crawl_with(drv)
            self.assertTrue(t.hashable())
            for ref in ("old", "gone", "nomagnet", "broken", "new"):
                index.rows[("fake", ref)] = Release(title=ref, ref=ref)
            await c.hashes(t)  # the newest first
            self.assertEqual(index.rows[("fake", "new")].infohash, "ab" * 20)
            for _ in range(3):  # a page failing three times in a row: passed over, asked again later
                with self.assertRaises(RuntimeError):
                    await c.hashes(t)
            self.assertIn(("fake", "broken"), index.missed)
            await c.hashes(t)  # no magnet on the page: noted
            await c.hashes(t)  # a 404: gone, noted, not a tracker failure
            self.assertEqual(set(index.missed), {("fake", "broken"), ("fake", "nomagnet"), ("fake", "gone")})
            # gone (a 404): dropped, and the walk does not bring it back; no hash yet or failing: kept
            self.assertNotIn(("fake", "gone"), index.rows)
            self.assertIn(("fake", "nomagnet"), index.rows)
            self.assertIn(("fake", "broken"), index.rows)
            self.assertEqual(await index.upsert_new("fake", [Release(title="x", ref="gone")]), [])
            await c.hashes(t)
            self.assertEqual(index.rows[("fake", "old")].infohash, "ab" * 20)
            asked = len(drv.hashed)
            await c.hashes(t)  # none left
            self.assertEqual(len(drv.hashed), asked)
            step = await kv.get("trackers/step/hash/fake")
            self.assertEqual((step["seen"], step["new"]), (1, 1))

        asyncio.run(go())


class FirstSeen(unittest.TestCase):
    def test_old_releases_not_new(self):
        from kinogo.trackers.index import OLD, first_seen

        now = 1_800_000_000
        self.assertEqual(first_seen(now - 3600, now, False), now)  # dated lately: new
        self.assertEqual(first_seen(now - OLD - 10, now, False), now - OLD - 10)  # dated long ago: its date
        self.assertEqual(first_seen(now - OLD - 10, now, True), now - OLD - 10)
        self.assertEqual(first_seen(0, now, False), now)  # a fresh page's undated one: new
        self.assertEqual(first_seen(0, now, True), 0)  # the walk's undated one: old, when not known


TBY_ROW = (
    '<tr class="ttable_col{n}"><td style="white-space:nowrap;text-align:center;">{date}</td>'
    '<td style="white-space:nowrap;"><a class="dwnld" rel="nofollow" href="/d/?id={id}"></a> '
    '<a class="magnet" href="magnet:?xt=urn:btih:{h}&dn=Film&xl={xl}&tr=udp://torrent.by:2710"></a></td>'
    '<td style="width:100%;"><a name="search_select" style="float:left;" href="/{id}/Film-2026">{title}</a></td>'
    '<td style="white-space:nowrap;"></td><td style="white-space:nowrap;">7.40 GB</td>'
    '<td style="white-space:nowrap"><font color="green">&uarr; {se}</font> <font color="red">&darr; 6</font></td></tr>'
)


class TorrentByRows(unittest.TestCase):
    def test_rows(self) -> None:
        from datetime import datetime

        from kinogo.trackers.base import MSK
        from kinogo.trackers.torrentby import TorrentBy, rows, tby_date

        help_ = ('<center><h2><a href="/help/">Раздачи требующие поддержки</a></h2></center>'
                 '<table class="ttable_headinner">' + TBY_ROW.format(n=1, date="Сегодня", id="1", h="a" * 40,
                                                                      xl=10, title="Help", se=0) + '</table>')
        main = ('<table class="ttable_headinner">'
                + TBY_ROW.format(n=1, date="2026-12-11", id="225574", h="45A699A3517224ED14E33238BEF3BB931EDFEC2F",
                                 xl=2541347506, title="Фильм / Film (2026) WEB-DL 720p", se=3)
                + TBY_ROW.format(n=2, date="Вчера", id="225575", h="b" * 40, xl=5, title="Second &amp; more", se=0)
                + '</table>')
        s = Session("torrentby", TorrentBy.info.site)
        got = rows(s, help_ + main, "films")
        self.assertEqual([r.ref for r in got], ["225574", "225575"])  # the help table left out
        r = got[0]
        self.assertEqual((r.title, r.size, r.seeders, r.leechers, r.cat), ("Фильм / Film (2026) WEB-DL 720p",
                                                                           2541347506, 3, 6, "films"))
        self.assertEqual(r.infohash, "45a699a3517224ed14e33238bef3bb931edfec2f")
        self.assertEqual(r.details, "https://torrent.by/225574/Film-2026")
        self.assertEqual((r.date.year, r.date.month, r.date.day), (2026, 12, 11))
        self.assertEqual(got[1].title, "Second & more")
        now = datetime(2026, 12, 14, 1, 0, tzinfo=MSK)
        self.assertEqual(tby_date("Сегодня", now).day, 14)
        self.assertEqual(tby_date("Вчера", now).day, 13)
        self.assertIsNone(tby_date("когда-то", now))
        self.assertEqual(TorrentBy().listings([2000])[:2], ["films", "movies"])
        self.assertEqual(TorrentBy.info.ca, "lencr-y.pem")

    def test_extra_ca(self) -> None:
        from kinogo.trackers.session import trust

        self.assertIsNone(trust(""))
        self.assertIsNotNone(trust("lencr-y.pem"))  # the file is there and parses


UD_ROW = (
    '<tr>\n\t<td class="torrent-table-date">{date}</td>\n\t<td class="torrent-table-date">Фильм</td>\n'
    '\t<td class="torrent-table-href">\n\t\t<a target="_blank" href="/{sec}/{news}-film-2026.html"\n\t\t\t>{title} \n'
    '\t\t\t<span style="font-weight: bold;">(ПМ) [BDRip]</span></a\n\t\t>\n\t</td>\n'
    '\t<td class="torrent-table-magnet"><a target="_blank" href="magnet:?xt=urn:btih:&xl={xl}&dn={dn}&tr=http%3A%2F%2Fu"></a></td>'
    '<td class="torrent-table-download"><a href="/index.php?do=download&id=252180"></a></td>'
    '<td class="torrent-table-size">5.48 Gb</td>'
    '<td class="torrent-table-size"><span data-clipboard-text="https://www.kinopoisk.ru/film/12935331">x</span></td>'
    '<td class="torrent-table-size"><span data-clipboard-text="https://www.imdb.com/title/tt38807532/">y</span></td>\n</tr>\n'
)

UD_TORRENT = (
    '<div id="torrent_{id}_info" class="torrent"><div class="title"><a href="/index.php?do=download&id={id}">'
    '<div class="info_d1">{dn}</div><div class="info_d-size">12.01 Gb</div></a></div>'
    '<div><a href="magnet:?xt=urn:btih:{h}&xl={xl}&dn={dn}&tr=http%3A%2F%2Fu" title="m"></a></div></div>'
)
UD_PAGE = ('<link rel="canonical" href="/serial-hd/57058-novosti-1-sezon.html"><h1>Новости (1 сезон) скачать торрент</h1>'
           '<section class="full-story__torrent">{torrents}</section>')


class UltradoxRows(unittest.TestCase):
    def test_list(self) -> None:
        from kinogo.trackers.ultradox import Ultradox, list_rows, quality

        body = ("<table><tbody>" + UD_ROW.format(date="10-12-2026, 15:12", sec="nerufilm", news="59560",
                                                  title="Бэтмен (2026)", xl=5887913457,
                                                  dn="Batman.2026.Pa.BDRip.1O8Op.mkv.torrent")
                + UD_ROW.format(date="Сегодня, 11:55", sec="serial-hd", news="59508", title="Сериал (1 сезон)",
                                xl=3764752011, dn="Show.S01.720p.Ru.Ultradox.torrent")
                + '</tbody></table><div class="pages"><a href="/hd/page/2/">2</a></div>')
        s = Session("ultradox", Ultradox.info.site)
        got = list_rows(s, body, "hd")
        self.assertEqual([r.ref for r in got], ["59560-5887913457", "59508-3764752011"])
        r = got[0]
        self.assertEqual(r.title, "Бэтмен (2026) (ПМ) [BDRip] [1080p]")  # 1O8Op is 1080p
        self.assertEqual((r.cat, r.size, r.infohash), ("hd", 5887913457, ""))
        self.assertEqual(r.extra, {"kp": "12935331", "imdb": "tt38807532"})
        self.assertEqual(r.details, "https://ultradox.vip/nerufilm/59560-film-2026.html")
        self.assertEqual((r.date.day, r.date.month, r.date.hour), (10, 12, 15))
        self.assertEqual(got[1].cat, "serial-hd")
        self.assertEqual(quality("Novosti.S01.WEB-DL.1080p.torrent"), "WEB-DL 1080p")
        self.assertEqual(Ultradox().listings([5000]), ["serial-hd", "anime"])
        self.assertEqual(Ultradox.info.referer_url, "https://www.google.com/")

    def test_hash_page_keeps_the_page_and_drops_the_replaced(self) -> None:
        from kinogo.trackers.ultradox import Ultradox

        h1, h2 = "8EC4B27159DB530833994A9D7285D37548437401", "BB9F0034B0BA345B68899E9C52943E97ACE8D55D"
        page = UD_PAGE.format(torrents=UD_TORRENT.format(id=1, h=h1, xl=12895440584, dn="Novosti.S01.WEB-DL.1080p.torrent")
                              + UD_TORRENT.format(id=2, h=h2, xl=4410540032, dn="Novosti.S01.WEB-DL.400p.torrent"))

        class FakeSession(Session):
            def __init__(self, body: str) -> None:
                super().__init__("ultradox", Ultradox.info.site)
                self.body = body

            async def get(self, path, query=""):
                self.asked = (path, query)
                return Page(self.url(path), 200, self.body)

        async def go() -> None:
            drv = Ultradox()
            c, t, kv, index = crawl_with(drv)  # type: ignore[arg-type]
            t.s = FakeSession(page)
            index.rows[("fake", "57058-12895440584")] = Release(title="Новости (1 сезон) [+13 серия] [1080p]",
                                                                ref="57058-12895440584", cat="serial-hd")
            index.rows[("fake", "57058-999")] = Release(title="old torrent", ref="57058-999", infohash="c" * 40)
            index.rows[("fake", "570580-1")] = Release(title="another page", ref="570580-1", infohash="d" * 40)
            t.id = "fake"
            await c.hashes(t)
            self.assertEqual(t.s.asked, ("index.php", "newsid=57058"))
            asked = index.rows[("fake", "57058-12895440584")]
            self.assertEqual(asked.infohash, h1.lower())
            self.assertEqual(asked.title, "Новости (1 сезон) [+13 серия] [1080p]")  # the list's title kept
            sib = index.rows[("fake", "57058-4410540032")]
            self.assertEqual((sib.title, sib.infohash, sib.cat), ("Новости (1 сезон) [400p]", h2.lower(), "serial-hd"))
            self.assertTrue(index.walked[("fake", "57058-4410540032")])  # the page's sibling: stored as the walk's, not new
            self.assertNotIn(("fake", "57058-999"), index.rows)  # replaced on the page: dropped
            self.assertIn(("fake", "570580-1"), index.rows)  # another page's: kept

        asyncio.run(go())


    def test_hash_page_gone_when_closed_to_guests(self) -> None:
        from kinogo.trackers.base import Gone, HTTPError
        from kinogo.trackers.ultradox import Ultradox

        class Closed(Session):
            def __init__(self, body: str, status: int = 403) -> None:
                super().__init__("ultradox", Ultradox.info.site)
                self.body, self.status = body, status

            async def get(self, path, query=""):
                err = HTTPError("/" + path, self.status)
                err.page = Page(self.url(path), self.status, self.body)  # type: ignore[attr-defined]
                raise err

        closed = "<b>Внимание! Обнаружена ошибка</b><br>\n\t<b>Гости</b> не имеют доступа для просмотра статей из данного раздела."
        with self.assertRaises(Gone):
            asyncio.run(Ultradox().hash_page(Closed(closed), "3561-3759686146"))
        with self.assertRaises(HTTPError):  # any other 403 stays an error, tried again later
            asyncio.run(Ultradox().hash_page(Closed("<html>Forbidden</html>"), "3561-3759686146"))
        with self.assertRaises(HTTPError):
            asyncio.run(Ultradox().hash_page(Closed(closed, 500), "3561-3759686146"))


class GateSession(Session):
    """PornoLab's gate in front of every page until its cookie is in the jar."""

    def __init__(self, solver: str) -> None:
        super().__init__("pornolab", "https://pornolab.cc/", flaresolverr=solver, gate_cookie="pl_gate",
                         gate_clear=("plg_no",))
        self.asked = 0

    async def _do(self, method, url, data, headers):
        self.asked += 1
        names = {c.key for c in self.jar}
        if "pl_gate" in names and "plg_no" not in names:  # PornoLab's: plg_no keeps the gate up
            return 200, {}, b"<html>forum</html>", url
        if method == "POST":  # nginx's answer to a POST at its static gate page
            return 405, {}, b"<html><center><h1>405 Not Allowed</h1></center><hr><center>nginx</center></html>", url
        return 429, {}, b'<div class="cf-turnstile"></div>', url


class Gate(unittest.TestCase):
    def setUp(self) -> None:
        import kinogo.trackers.session as session

        self.session = session
        self.real = session.pass_gate
        self.calls: list[tuple[str, str, str]] = []

    def tearDown(self) -> None:
        self.session.pass_gate = self.real

    def test_without_a_solver_the_gate_stops(self) -> None:
        with self.assertRaises(Gated):
            asyncio.run(GateSession("").get("forum/index.php"))

    def test_the_solver_passes_it_once(self) -> None:
        async def fake(solver: str, target: str, cookie: str) -> dict[str, str]:
            self.calls.append((solver, target, cookie))
            return {cookie: "ok"}

        self.session.pass_gate = fake

        async def go() -> None:
            s = GateSession("http://solver:8191")
            p = await s.get("forum/index.php")
            self.assertIn("forum", p.text)
            await s.get("forum/tracker.php")
            self.assertEqual(self.calls, [("http://solver:8191", "https://pornolab.cc/", "pl_gate")])

        asyncio.run(go())

    def test_the_not_passed_mark_is_dropped(self) -> None:
        async def fake(solver: str, target: str, cookie: str) -> dict[str, str]:
            return {cookie: "new"}

        self.session.pass_gate = fake

        async def go() -> None:
            s = GateSession("http://solver:8191")
            s.set_cookie("pl_gate", "old")
            s.set_cookie("plg_no", "1")
            s.set_cookie("bb_data", "session")
            p = await s.get("forum/index.php")
            self.assertIn("forum", p.text)
            self.assertEqual({c.key: c.value for c in s.jar}, {"pl_gate": "new", "bb_data": "session"})

        asyncio.run(go())

    def test_a_gated_post_is_passed_too(self) -> None:
        async def fake(solver: str, target: str, cookie: str) -> dict[str, str]:
            self.calls.append((solver, target, cookie))
            return {cookie: "ok"}

        self.session.pass_gate = fake

        async def go() -> None:
            s = GateSession("http://solver:8191")
            p = await s.post_form("forum/login.php", {"login_username": "u"})
            self.assertIn("forum", p.text)
            self.assertEqual(len(self.calls), 1)

        asyncio.run(go())

    def test_a_login_keeps_the_gate_cookie(self) -> None:
        async def go() -> None:
            s = GateSession("")
            s.set_cookie("pl_gate", "ok")
            s.set_cookie("bb_data", "old session")
            s.set_cookie("cf_clearance", "cf")
            await s.clear_cookies()
            self.assertEqual({c.key: c.value for c in s.jar}, {"pl_gate": "ok", "cf_clearance": "cf"})

        asyncio.run(go())

    def test_a_failed_pass_is_an_error_not_a_stop(self) -> None:
        async def fake(solver: str, target: str, cookie: str) -> dict[str, str]:
            self.calls.append((solver, target, cookie))
            raise RuntimeError("timeout")

        self.session.pass_gate = fake

        async def go() -> None:
            s = GateSession("http://solver:8191")
            for _ in range(2):
                with self.assertRaises(RuntimeError) as e:
                    await s.get("forum/index.php")
                self.assertNotIsInstance(e.exception, Gated)
            self.assertEqual(len(self.calls), 1)  # not asked again for 10 minutes

        asyncio.run(go())

    def test_a_solver_lifts_the_gated_stop(self) -> None:
        from kinogo.trackers.pornolab import PornoLab

        c, t, kv, _ = crawl_with(PornoLab())  # type: ignore[arg-type]
        t.health["gated"] = "browser check"
        self.assertTrue(t.gated())
        t2 = Tracker(PornoLab(), {}, index=c.index, store=kv, flaresolverr="http://solver:8191",  # type: ignore[arg-type]
                     index_cats=[6000])
        t2.health["gated"] = "browser check"
        self.assertFalse(t2.gated())


class NNMHash(unittest.TestCase):
    """NNM's hash: the magnet, else the .torrent; a topic with neither is a release gone."""

    def run_with(self, page: str, fetched: bytes | Exception) -> str:
        from kinogo.trackers.nnmclub import NNMClub

        class FakeSession(Session):
            def __init__(self) -> None:
                super().__init__("noname-club", NNMClub.info.site)

            async def get(self, path, query=""):
                return Page(self.url(path + "?" + query), 200, page)

            async def fetch(self, path, query=""):
                if isinstance(fetched, Exception):
                    raise fetched
                return fetched

        return asyncio.run(NNMClub().hash_of(FakeSession(), "1"))

    def test_magnet(self) -> None:
        h = "a" * 40
        self.assertEqual(self.run_with(f'<a href="magnet:?xt=urn:btih:{h}">m</a>', b""), h)

    def test_torrent(self) -> None:
        torrent = b"d4:infod4:name1:xee"
        self.assertEqual(len(self.run_with('<a href="download.php?id=5">t</a>', torrent)), 40)

    def test_no_torrent_is_gone(self) -> None:
        from kinogo.trackers.base import Gone

        for page, fetched in (('<a href="download.php?id=5">t</a>', HTTPError("/forum/download.php", 500)),
                              ('<a href="download.php?id=5">t</a>', b"<html>no file</html>"),
                              ("<p>a topic with no torrent</p>", b"")):
            with self.assertRaises(Gone):
                self.run_with(page, fetched)

    def test_other_errors_stay_errors(self) -> None:
        with self.assertRaises(HTTPError):
            self.run_with('<a href="download.php?id=5">t</a>', HTTPError("/forum/download.php", 503))
        with self.assertRaises(RuntimeError):
            self.run_with("", b"")
