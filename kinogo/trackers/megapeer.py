"""MegaPeer: open, no account, cp1251; wants its own address as Referer. Search and category pages share the markup
(tr.table_fon: date, title, size, seeders/leechers).

Its category pages show the newest 500 releases of a section (past page 10 the last page again) and its search 500
results, so the catalog's older releases are reached one by one: the walk's last section, IDS, reads the release
pages from the newest number down (torrent/<n>; a number with no release is a 404, passed)."""

from __future__ import annotations

import re

from datetime import datetime

from .base import MSK, Cat, Gone, HTTPError, Info, Release, atoi, clean, forums_for, info_hash, parse_size, ru_month
from .forum import attr, text
from .rutor import rutor_date
from .session import Page, Session

CATS = (
    Cat("80", 2000, "Зарубежные фильмы"), Cat("79", 2000, "Наши фильмы"),
    Cat("6", 5000, "Зарубежные сериалы"), Cat("5", 5000, "Наши сериалы"),
    Cat("76", 2000, "Мультипликация"), Cat("76", 5000, "Мультипликация"),
    Cat("57", 5000, "Телепередачи / Шоу / Юмор"), Cat("55", 5080, "Документалистика"),
    Cat("89", 3020, "Концерты / Клипы"), Cat("56", 8000, "Обучающее видео"), Cat("58", 8000, "Прочее видео"),
    Cat("21", 5060, "Спорт"), Cat("94", 3000, "Музыка"), Cat("28", 4050, "Игры"), Cat("29", 4000, "Софт"),
    Cat("41", 4040, "Мобильные устройства"), Cat("52", 7000, "Книги / Журналы"), Cat("59", 8000, "Разное"),
)

_id_re = re.compile(r"/torrent/(\d+)")

# the walk's section of the release pages, its cursor "i<number>" (the next page to read; "i" first: the newest number
# from a category's first page)
IDS = "ids"
_cat_re = re.compile(r'class="heading">Категория<.*?href="/cat/(\d+)"', re.S)
_cell_re = r'class="heading">{}</td><td>(.*?)</td>'
_bytes_re = re.compile(r"\((\d+) Bytes\)")
_added_re = re.compile(r"(\d{1,2})\s+(\S+)\s+(\d{4})\s+в\s+(\d{1,2}):(\d{2})")
_h1_re = re.compile(r"<h1>(.*?)</h1>", re.I | re.S)


def is_release(p: Page) -> bool:
    """A torrent/<n> page of a release (a magnet or a size), not a forum topic of that number (FAQ, Changelog, news)."""
    return 'href="magnet:' in p.text or bool(re.search(_cell_re.format("Размер"), p.text, re.S))


def release_page(s: Session, p: Page, ref: str) -> Release | None:
    """A release's own page (torrent/<n>): title, category, size, date, peers, magnet."""
    m = _h1_re.search(p.text)
    title = clean(re.sub(r"<[^>]+>", "", m.group(1))) if m else ""
    if not title or not is_release(p):
        return None
    r = Release(title=title, ref=ref, details=s.url(f"torrent/{ref}"))
    c = _cat_re.search(p.text)
    r.cat = c.group(1) if c else ""
    sz = re.search(_cell_re.format("Размер"), p.text, re.S)
    if sz:
        b = _bytes_re.search(sz.group(1))
        r.size = int(b.group(1)) if b else parse_size(sz.group(1))
    for name, field in (("Раздают", "seeders"), ("Качают", "leechers")):
        v = re.search(_cell_re.format(name), p.text, re.S)
        if v:
            setattr(r, field, atoi(v.group(1)))
    # an updated release (a new episode) shows when it was updated instead of added
    a = re.search(_cell_re.format("Добавлен"), p.text, re.S) or re.search(_cell_re.format("Обновлен"), p.text, re.S)
    d = _added_re.search(a.group(1)) if a else None
    if d and ru_month(d.group(2)):
        try:
            r.date = datetime(int(d.group(3)), ru_month(d.group(2)), int(d.group(1)), int(d.group(4)), int(d.group(5)),
                              tzinfo=MSK)
        except ValueError:
            pass
    for mg in p.doc.select('a[href^="magnet:"]'):
        r.magnet = attr(mg, "href")
        r.infohash = info_hash(r.magnet)
        break
    return r


def rows(s: Session, p: Page, cat: str) -> list[Release]:
    out = []
    for row in p.doc.select("tr.table_fon"):
        a = row.select_one("a.url")
        m = _id_re.search(attr(a, "href"))
        if not m:
            continue
        tds = row.find_all("td")
        out.append(
            Release(
                title=clean(text(a)),
                ref=m.group(1),
                details=s.url(attr(a, "href").lstrip("/")),
                cat=cat,
                # the last right-aligned cell: a release with comments has their count in one before it
                size=parse_size(text((row.select('td[align="right"]') or [None])[-1])),
                seeders=atoi(text(row.select_one('font[color="#008000"]'))),
                leechers=atoi(text(row.select_one('font[color="#8b0000"]'))),
                date=rutor_date(text(tds[0])) if tds else None,  # "26 Авг 26", as RuTor's
            )
        )
    return out


class Megapeer:
    info = Info(
        id="megapeer", name="MegaPeer", site="https://megapeer.vip/", type="public", cats=CATS,
        charset="windows-1251", referer=True,
    )

    async def hash_of(self, s: Session, ref: str) -> str:
        """A release's info hash, from the magnet on its page (torrent/<n>)."""
        p = await s.get(f"torrent/{ref}")
        if "Такой раздачи нет" in p.text or (_h1_re.search(p.text) and not is_release(p)):
            raise Gone()  # no more, or a forum topic the walk once took for a release
        r = release_page(s, p, ref)
        return r.infohash.lower() if r else ""

    def listings(self, cats: list[int]) -> list[str]:
        sections = forums_for(CATS, cats)
        return [*sections, IDS] if sections else sections

    def skip(self, cursor: str) -> str | None:
        """Past a release page that keeps failing: the number below it."""
        if cursor.startswith("i") and cursor[1:].isdigit():
            n = int(cursor[1:]) - 1
            return f"i{n}" if n > 0 else ""
        return None

    async def list_ids(self, s: Session, cursor: str) -> tuple[list[Release], str]:
        if not cursor[1:].isdigit():
            # the start: the newest number, from the films' first page (its releases are kept as they are)
            p = await s.get("browse.php", "cat=80&page=0")
            rels = rows(s, p, "80")
            top = max((int(r.ref) for r in rels if r.ref.isdigit()), default=0)
            return rels, f"i{top}" if top > 0 else ""
        n = int(cursor[1:])
        nxt = f"i{n - 1}" if n > 1 else ""
        try:
            p = await s.get(f"torrent/{n}")
        except HTTPError as error:
            if error.status == 404:
                return [], nxt  # no release of that number (deleted, never was)
            raise
        r = release_page(s, p, str(n))
        return ([r] if r else []), nxt

    async def list(self, s: Session, listing: str, cursor: str) -> tuple[list[Release], str]:
        """browse.php?cat=<id>&page=<n>; the pager tells whether there is a next page. IDS: the release pages."""
        if listing == IDS:
            return await self.list_ids(s, cursor)
        page = atoi(cursor)
        p = await s.get("browse.php", f"cat={listing}&page={page}")
        rels = rows(s, p, listing)
        nxt = str(page + 1) if rels and f'page={page + 1}"' in p.text else ""
        return rels, nxt

    async def search(self, s: Session, text_: str, cats: list[str]) -> list[Release]:
        if not text_:
            # the newest: browse.php without a query is a 404 there, the first page of each category instead
            out: list[Release] = []
            for listing in cats or ["80", "79", "6", "5"]:
                rels, _ = await self.list(s, listing, "0")
                out.extend(rels)
            return out
        query = s.encode({"search": text_, "stype": "0", "sort": "3", "ascdesc": "0"})
        try:
            p = await s.get("browse.php", query)
        except HTTPError as error:
            page = getattr(error, "page", None)
            # nothing found is a 404 there: its own search page, the query on it, no rows
            if error.status == 404 and page is not None and text_ in page.text:
                return []
            raise
        return rows(s, p, "")
