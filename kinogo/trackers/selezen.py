"""SeleZen: a release group's DataLife Engine site, films and series. Lists and search need no account. A release
is a card: title, date "27.11.2026 21:11", seeders/leechers/grabs, size "1.53 Gb"; the magnet is on its page. The
quality sections (1080p/, 720p/, sd/) are what the walk goes through."""

from __future__ import annotations

import html
import re
from datetime import datetime

from .base import MSK, Cat, Gone, Info, Release, atoi, clean, expand_cats, parse_size
from .magnet import magnet_hash
from .session import Session

_magnet = re.compile(r'href="(magnet:\?xt=urn:btih:[^"]+)"')

# virtual categories: the kind (from the title) and the quality (from the card's sections)
CATS = (
    Cat("film-hd", 2040, "Фильмы HD"), Cat("film-sd", 2030, "Фильмы SD"),
    Cat("tv-hd", 5040, "Сериалы HD"), Cat("tv-sd", 5030, "Сериалы SD"),
)

_card = re.compile(r'<div class="card[^"]*overflow-hidden')
_title = re.compile(r'<a href="(https?://[^"]+/(\d+)-[^"]*\.html)"><h4 class="card-title">([^<]+)</h4>')
_date = re.compile(r'bx-calendar"></span>\s*(\d{2})\.(\d{2})\.(\d{4}) (\d{2}):(\d{2})')
_seeds = re.compile(r'bx-chevrons-up"></i>\s*([\d ]+)')
_peers = re.compile(r'bx-chevrons-down"></i>\s*([\d ]+)')
_grabs = re.compile(r'bx-save"></i>\s*([\d ]+)')
_size = re.compile(r'bx-download"></span>\s*([^<]+)<')
_serial = re.compile(r"\[S\d+\]|\[\d+[xх]\d+|TVShows|сезон|\bсери[ия]", re.I)
_found = re.compile(r"найдено (\d+) ответ")


def cards(body: str) -> list[Release]:
    out = []
    for c in _card.split(body)[1:]:
        t = _title.search(c)
        if not t:
            continue
        title = clean(html.unescape(t.group(3)))
        r = Release(title=title, ref=t.group(2), details=t.group(1))
        m = _date.search(c)
        if m:
            d, mo, y, h, mi = (int(x) for x in m.groups())
            try:
                r.date = datetime(y, mo, d, h, mi, tzinfo=MSK)
            except ValueError:
                pass
        for rx, field in ((_seeds, "seeders"), (_peers, "leechers"), (_grabs, "grabs")):
            m = rx.search(c)
            if m:
                setattr(r, field, atoi(m.group(1)))
        m = _size.search(c)
        if m:
            r.size = parse_size(m.group(1).replace("Gb", "GB", 1))
        kind = "tv" if _serial.search(title) else "film"
        hd = "/1080p/" in c or "/720p/" in c or "1080p" in title or "720p" in title
        r.cat = f"{kind}-{'hd' if hd else 'sd'}"
        out.append(r)
    return out


class Selezen:
    info = Info(id="selezen", name="SeleZen", site="https://open.selezen.org/", type="public", cats=CATS)

    async def hash_of(self, s: Session, ref: str) -> str:
        """A release's info hash, from the magnet on its page (index.php?newsid)."""
        p = await s.get("index.php", "newsid=" + ref)
        m = _magnet.search(p.text)
        if m:
            return magnet_hash(html.unescape(m.group(1)))
        title = re.search(r"<title>([^<]*)", p.text)
        if title and "скачать торрент" in title.group(1).lower():
            raise Gone()  # the release's page, with no torrent to it (taken down, or an announcement)
        raise RuntimeError("not a release's page")

    def listings(self, cats: list[int]) -> list[str]:
        """The quality sections, HD first, then quality/: the whole catalog, with the 4K releases and the old SD ones
        the sd/ section no longer lists."""
        want = expand_cats(cats)
        out = []
        if not want or want & {2040, 5040, 2000, 5000}:
            out += ["1080p/", "720p/"]
        if not want or want & {2030, 5030, 2000, 5000}:
            out.append("sd/")
        if out:
            out.append("quality/")
        return out

    async def list(self, s: Session, listing: str, cursor: str) -> tuple[list[Release], str]:
        """<section>page/<n>/, newest first."""
        page = max(atoi(cursor), 1)
        path = listing if page == 1 else f"{listing}page/{page}/"
        p = await s.get(path)
        rels = cards(p.text)
        nxt = str(page + 1) if rels and f"/page/{page + 1}/" in p.text else ""
        return rels, nxt

    async def search(self, s: Session, text_: str, cats: list[str]) -> list[Release]:
        if not text_:
            out: list[Release] = []
            for listing in ("1080p/", "720p/", "sd/"):
                rels, _ = await self.list(s, listing, "")
                out.extend(rels)
            return out
        out = []
        for page in range(1, 4):  # DataLife Engine's search: 10 a page; up to three pages
            v = {"do": "search", "subaction": "search", "story": text_}
            if page > 1:
                v.update(search_start=str(page), result_from=str((page - 1) * 10 + 1))
            try:
                p = await s.get("index.php", s.encode(v))
            except Exception:
                if page > 1:
                    break
                raise
            out.extend(cards(p.text))
            m = _found.search(p.text)
            if not m or int(m.group(1)) <= page * 10:
                break
        return out
