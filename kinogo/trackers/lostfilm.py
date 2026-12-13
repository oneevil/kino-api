"""LostFilm: series only, an account. The walk lists the series catalog (ajaxik.php, newest first, 20 a request): the
cursor is a series' place in it, and a step takes that series' season packs — its /seasons page, then v_search.php's
redirect to the release page (one .torrent per quality) for each season with a pack. Two requests a season, a pause
between seasons. The catalog is ordered by premiere, so a walk again would miss old series' new seasons: the fresh
step reads /new/ instead (the newest episodes) — each new episode's release page, and its season remembered for a
daily look for the season's pack, until one appears or the season goes quiet.

A ref is "<series>-<season>-<episode>-<quality>" (episode 999: a season pack), as kino-db kept it: a KinoGo walks the
chain again to download (the .torrent links carry a hash and expire)."""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from bs4 import Tag

from .base import MSK, Cat, Info, LoggedOut, Release, atoi, clean, parse_size
from .forum import attr, text
from .session import Session

_play = re.compile(r"PlayEpisode\('(\d+?)(\d{3})(\d{3})'\)")
_date = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})")
_desc = re.compile(r"Видео:\s*(.+?)\.\s*Размер:\s*(.+?)\.\s*Перевод")
_replace = re.compile(r'location\.replace\("([^"]+)"\)')

STEP = 1.0  # seconds between a series' seasons

_new_href = re.compile(r"^/series/([^/]+)/season_(\d+)/episode_(\d+)/?$")
_poster_id = re.compile(r"/Images/(\d+)/")
NEW_EPISODES = 10  # new episodes' release pages a fresh step at most (the rest the next step)
PACK_CHECKS = 3  # seasons looked at for a pack a fresh step at most
PACK_EVERY = 86400  # a season's pack looked for once a day
PACK_QUIET = 60 * 86400  # a season with no new episode so long and no pack: forgotten
SEEN_KEEP = 400  # episodes remembered as taken
STATE = "trackers/lostfilm/new"


@dataclass
class NewEpisode:
    series: int
    season: int
    episode: int
    title: str
    orig: str
    details: str
    date: datetime | None

    @property
    def code(self) -> str:
        return f"{self.series}-{self.season}-{self.episode}"


def new_episodes(s: Session, doc: Any) -> list[NewEpisode]:
    """/new/'s list (its pages /new/page_N), newest first; films skipped (the index keeps series). The side widget
    of the newest (a.new-movie, the same on every page) only when the list is not there."""
    out = []
    for row in doc.select("div.serials-list div.row"):
        a = row.select_one('a[href^="/series/"]')
        code = attr(row.select_one("[data-code]"), "data-code").split("-")
        m = _new_href.match(attr(a, "href"))
        if not m or len(code) != 3 or not all(x.isdigit() for x in code):
            continue
        out.append(NewEpisode(
            series=int(code[0]), season=int(code[1]), episode=int(code[2]),
            title=clean(text(row.select_one("div.name-ru"))),
            orig=clean(text(row.select_one("div.name-en"))) or m.group(1).replace("_", " "),
            details=s.url(attr(a, "href").lstrip("/")), date=lf_date(row.select_one("div.right-part")),
        ))
    if out:
        return out
    for a in doc.select("a.new-movie"):
        m = _new_href.match(attr(a, "href"))
        pid = _poster_id.search(attr(a.select_one("img"), "src"))
        if not m or not pid:
            continue
        out.append(NewEpisode(
            series=int(pid.group(1)), season=int(m.group(2)), episode=int(m.group(3)),
            title=clean(attr(a, "title")), orig=m.group(1).replace("_", " "),
            details=s.url(attr(a, "href").lstrip("/")), date=lf_date(a.select_one("div.date")),
        ))
    return out


def lf_date(td: Tag | None) -> datetime | None:
    """ "Ru: 23.05.2017" / "Eng: 22.05.2017": the first (the Russian) date."""
    m = _date.search(text(td))
    if not m:
        return None
    try:
        return datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)), tzinfo=MSK)
    except ValueError:
        return None


@dataclass
class Item:
    key: str
    quality: str
    size: int


class LostFilm:
    info = Info(id="lostfilm", name="LostFilm.tv", site="https://www.lostfilm.tv/", type="semi-private",
                cats=(Cat("1", 5000, "TV"),), parallel=4)
    fresh_new_only = True  # its fresh step remembers what it took (the crawl's catch-up is no use here)

    async def login(self, s: Session) -> None:
        try:
            await s.get("my_logout")  # a stale session makes the login answer {"error":1}
        except Exception:
            pass
        p = await s.post_form("ajaxik.php", {"act": "users", "type": "login", "mail": s.account.username,
                                             "pass": s.account.password, "rem": "1"})
        b = p.text
        if '"success":true' in b:
            return
        if '"error":3' in b:
            raise RuntimeError("wrong e-mail or password")
        if any(f'"error":{n}' in b for n in (1, 2, 4)):
            raise RuntimeError("the site asks for a captcha")
        raise RuntimeError("login: " + b[:200])

    async def search(self, s: Session, text_: str, cats: list[str]) -> list[Release]:
        """The newest: /new/'s episodes not taken before, then the packs of the seasons under way that are due."""
        if text_ or s.store is None:
            return []
        st = await s.store.get(STATE) or {}
        seen: list[str] = list(st.get("seen") or [])
        seasons: dict[str, dict] = dict(st.get("seasons") or {})
        now = int(time.time())
        p = await s.get("new/")
        eps = new_episodes(s, p.doc)
        if not eps and "new-movie" in p.text:
            raise RuntimeError("new: the page's episodes not understood")
        out: list[Release] = []
        todo = [e for e in reversed(eps) if e.code not in seen][:NEW_EPISODES]  # oldest first
        for i, e in enumerate(todo):
            if i:
                await asyncio.sleep(STEP)
            for it in await self.release_page(s, e.series, e.season, e.episode):
                out.append(Release(
                    title=f"{e.title} / {e.orig} - S{e.season:02d}E{e.episode:02d} - {it.quality} (LostFilm)",
                    ref=f"{e.series}-{e.season}-{e.episode}-{it.key}", details=e.details, cat="1", size=it.size,
                    seeders=1, date=e.date,
                ))
            seen.append(e.code)
            k = f"{e.series}-{e.season}"
            old = seasons.get(k) or {"checked": now}  # a new season: its pack not before a day
            seasons[k] = {**old, "title": e.title, "orig": e.orig, "details": e.details, "last": now}
        seasons = {k: v for k, v in seasons.items() if now - int(v.get("last") or 0) < PACK_QUIET}
        due = sorted((k for k, v in seasons.items() if now - int(v.get("checked") or 0) >= PACK_EVERY),
                     key=lambda k: int(seasons[k].get("checked") or 0))[:PACK_CHECKS]
        for k in due:
            await asyncio.sleep(STEP)
            v = seasons[k]
            series, season = (int(x) for x in k.split("-"))
            items = await self.release_page(s, series, season, 999)
            for it in items:
                out.append(Release(
                    title=f"{v.get('title', '')} / {v.get('orig', '')} - S{season:02d} - {it.quality} (LostFilm)",
                    ref=f"{series}-{season}-999-{it.key}", details=str(v.get("details") or ""), cat="1",
                    size=it.size, seeders=1, date=datetime.fromtimestamp(now, MSK),
                ))
            if items:
                del seasons[k]
            else:
                v["checked"] = now
        await s.store.set(STATE, {"seen": seen[-SEEN_KEEP:], "seasons": seasons})
        return out

    def listings(self, cats: list[int]) -> list[str]:
        return ["series"] if any(c // 1000 == 5 for c in cats) else []

    async def list(self, s: Session, _: str, cursor: str) -> tuple[list[Release], str]:
        n = atoi(cursor)
        body = await s.post_raw("ajaxik.php", {"act": "serial", "type": "search", "o": str(n - n % 20), "s": "3",
                                               "t": "0"},
                                {"X-Requested-With": "XMLHttpRequest", "Referer": s.url("series/?type=search&s=3&t=0"),
                                 "Origin": s.url("/").rstrip("/")})
        try:
            res = json.loads(body)
        except ValueError:
            res = {}
        if not isinstance(res, dict) or res.get("result") != "ok":
            raise RuntimeError(f"series list: unexpected answer {body[:100]!r}")
        data = res.get("data") or []
        if n % 20 >= len(data):
            return [], ""  # past the last series
        sr = data[n % 20]
        nxt = str(n + 1)
        if n % 20 == len(data) - 1 and len(data) < 20:
            nxt = ""  # the catalog's last series
        return await self.packs(s, sr), nxt

    async def packs(self, s: Session, sr: dict) -> list[Release]:
        link = str(sr.get("link") or "").strip().strip("/")  # the catalog has links with a trailing space
        page = link + "/seasons"
        p = await s.get(page)
        if 'href="/login"' in p.text:
            raise LoggedOut()
        targets = []
        for block in p.doc.select("div.serie-block"):
            btn = block.select_one("div.movie-details-block > div.external-btn")
            if btn is None or "inactive" in (btn.get("class") or []):
                continue
            m = _play.search(attr(btn, "onclick"))
            if m:
                first = block.select_one("table.movie-parts-list > tbody > tr td.delta")
                targets.append((int(m.group(1)), int(m.group(2)), lf_date(first)))
        out: list[Release] = []
        title, orig = str(sr.get("title") or ""), str(sr.get("title_orig") or "")
        for i, (series, season, date) in enumerate(targets[:40]):
            if i:
                await asyncio.sleep(STEP)
            for it in await self.release_page(s, series, season, 999):
                out.append(Release(
                    title=f"{title} / {orig} - S{season:02d} - {it.quality} (LostFilm)",
                    ref=f"{series}-{season}-999-{it.key}",
                    details=s.url(page),
                    cat="1",
                    size=it.size,
                    seeders=1,  # the release page has no peer counts; Jackett reports 1 too
                    date=date,
                ))
        return out

    async def release_page(self, s: Session, series: int, season: int, episode: int) -> list[Item]:
        """v_search.php's redirect followed to the release page; its .torrent files."""
        p = await s.get("v_search.php", f"c={series}&s={season}&e={episode}")
        if p.text.strip() == "log in first":
            raise LoggedOut()
        target = ""
        meta = attr(p.doc.select_one("meta[http-equiv]"), "content")
        if "url=" in meta.lower():
            target = meta[meta.lower().index("url=") + 4:].strip()
        else:
            m = _replace.search(p.text)
            target = m.group(1) if m else ""
        if not target:
            raise RuntimeError("v_search: no redirect")
        rp = await s.get(target)
        out = []
        for i, row in enumerate(rp.doc.select("div.inner-box--item")):
            if not attr(row.select_one("div.inner-box--link a"), "href"):
                continue
            it = Item(key=str(i), quality="", size=0)
            m = _desc.search(clean(text(row.select_one("div.inner-box--desc"))))
            if m:
                it.quality, it.size = m.group(1).strip(), parse_size(m.group(2))
            label = clean(text(row.select_one("div.inner-box--label")))
            if label:
                it.key = label.replace(" ", "").lower()
                it.quality = it.quality or label
            out.append(it)
        return out
