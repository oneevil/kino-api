"""Torrent.by: public, UTF-8, Belarusian. A section (films/, serials/…) lists 100 releases a page (?page=N from 0), each
row with its magnet (the exact size in it), the date ("Сегодня", "Вчера", "2026-12-11"), size and peers. Search
(search/?search=) gives the same rows with no section. Every page starts with a short table of releases that need
seeding (the same on all pages): it is skipped. The site serves its certificate without the intermediate that signed
it (Let's Encrypt's YE2): our own copy of it is trusted for this site (certs/lencr-y.pem)."""

from __future__ import annotations

import html
import re
from datetime import datetime, timedelta
from urllib.parse import quote

from .base import MSK, Cat, Info, Release, atoi, clean, forums_for, parse_size
from .magnet import magnet_hash
from .session import Session

CATS = (
    Cat("films", 2000, "Зарубежные фильмы"), Cat("movies", 2000, "Наши фильмы"),
    Cat("serials", 5000, "Зарубежные сериалы"), Cat("series", 5000, "Наши сериалы"),
    Cat("cartoons", 2000, "Мультфильмы"), Cat("cartoons", 5000, "Мультфильмы"),
    Cat("anime", 5070, "Аниме"), Cat("tv", 5000, "Телевизор"), Cat("humor", 5000, "Юмор"),
    Cat("sport", 5060, "Спорт"),
)

_row = re.compile(r'<tr class="ttable_col\d">(.*?)</tr>', re.S)
_date = re.compile(r'<td style="white-space:nowrap;text-align:center;">\s*([^<]+?)\s*</td>')
_magnet = re.compile(r'<a class="magnet" href="(magnet:\?xt=urn:btih:[^"]+)"')
_title = re.compile(r'<a name="search_select"[^>]*href="/((\d+)/[^"]*)">([^<]+)</a>')
_size = re.compile(r'<td style="white-space:nowrap;">([\d.,]+\s*[KMGT]?B)</td>')
_seeds = re.compile(r'<font color="green">&uarr;\s*(\d+)')
_peers = re.compile(r'<font color="red">&darr;\s*(\d+)')
_xl = re.compile(r"[?&]xl=(\d+)")
_help = re.compile(r'<h2><a href="/help/">.*?</table>', re.S)


def tby_date(s: str, now: datetime | None = None) -> datetime | None:
    """ "Сегодня", "Вчера", "2026-12-11" (the site's own day: Minsk's, as Moscow's)."""
    s = s.strip().lower()
    today = (now or datetime.now(MSK)).astimezone(MSK).replace(hour=0, minute=0, second=0, microsecond=0)
    if s == "сегодня":
        return today
    if s == "вчера":
        return today - timedelta(days=1)
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", s)
    if not m:
        return None
    try:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=MSK)
    except ValueError:
        return None


def rows(s: Session, body: str, cat: str) -> list[Release]:
    """The releases of a list or search page (the table of releases that need seeding left out)."""
    body = _help.sub("", body, count=1)
    out = []
    for m in _row.finditer(body):
        r_ = m.group(1)
        t = _title.search(r_)
        mag = _magnet.search(r_)
        if not t or not mag:
            continue
        magnet = html.unescape(mag.group(1))
        r = Release(
            title=clean(html.unescape(t.group(3))),
            ref=t.group(2),
            details=s.url(t.group(1)),
            magnet=magnet,
            infohash=magnet_hash(magnet),
            cat=cat,
        )
        x = _xl.search(magnet)
        if x:
            r.size = int(x.group(1))
        elif sz := _size.search(r_):
            r.size = parse_size(sz.group(1))
        if d := _date.search(r_):
            r.date = tby_date(d.group(1))
        if sd := _seeds.search(r_):
            r.seeders = int(sd.group(1))
        if pr := _peers.search(r_):
            r.leechers = int(pr.group(1))
        out.append(r)
    return out


class TorrentBy:
    info = Info(id="torrentby", name="Torrent.by", site="https://torrent.by/", type="public", cats=CATS,
                ca="lencr-y.pem")

    def listings(self, cats: list[int]) -> list[str]:
        return forums_for(CATS, cats)

    async def list(self, s: Session, listing: str, cursor: str) -> tuple[list[Release], str]:
        """<section>/?page=<n> from 0, newest first; a page with no rows ends the section (the pager may run past
        the last one)."""
        page = atoi(cursor)
        p = await s.get(f"{listing}/", f"page={page}" if page else "")
        rels = rows(s, p.text, listing)
        return (rels, str(page + 1)) if rels else ([], "")

    async def search(self, s: Session, text_: str, cats: list[str]) -> list[Release]:
        if not text_:
            # the newest: the first page of each video section (the "today" page names no section: games, music)
            out: list[Release] = []
            for listing in ("films", "movies", "serials", "series", "cartoons", "anime"):
                rels, _ = await self.list(s, listing, "")
                out.extend(rels)
            return out
        p = await s.get("search/", "search=" + quote(text_))
        return rows(s, p.text, "")
