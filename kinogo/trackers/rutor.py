"""RuTor: public, UTF-8. Lists carry magnets. Search results have no category: the walk's listings know them."""

from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import quote

from .base import MSK, Cat, Info, Release, atoi, clean, forums_for, info_hash, parse_size, ru_month
from .forum import attr, text
from .session import Page, Session

CATS = (
    Cat("1", 2000, "Зарубежные фильмы"), Cat("5", 2000, "Наши фильмы"), Cat("17", 2000, "Иностранные релизы"),
    Cat("4", 5000, "Зарубежные сериалы"), Cat("16", 5000, "Наши сериалы"), Cat("6", 5000, "Телевизор"),
    Cat("15", 5000, "Юмор"), Cat("7", 2000, "Мультипликация"), Cat("7", 5000, "Мультипликация"),
    Cat("10", 5070, "Аниме"), Cat("12", 5080, "Научно-популярное"), Cat("13", 5060, "Спорт и Здоровье"),
    Cat("2", 3000, "Музыка"), Cat("8", 4050, "Игры"), Cat("9", 4000, "Софт"), Cat("11", 7000, "Книги"),
    Cat("14", 8000, "Хозяйство и Быт"), Cat("3", 8000, "Другое"),
)

_id_re = re.compile(r"/torrent/(\d+)")
_size_re = re.compile(r"^\s*[\d.]+\xa0(TB|GB|MB|kB|B)\s*$")


def rutor_date(s: str) -> datetime | None:
    """ "25 Ноя 26"."""
    f = s.replace("\xa0", " ").split()
    if len(f) != 3:
        return None
    mon = ru_month(f[1])
    if not mon:
        return None
    try:
        return datetime(2000 + atoi(f[2]), mon, atoi(f[0]), tzinfo=MSK)
    except ValueError:
        return None


def rows(s: Session, p: Page, cat: str) -> list[Release]:
    out = []
    for row in p.doc.find_all("tr"):
        mag = row.select_one('a[href^="magnet:?xt="]')
        if mag is None:
            continue
        a = row.select_one('a[href^="/torrent/"]')
        m = _id_re.search(attr(a, "href"))
        if not m:
            continue
        magnet = attr(mag, "href")
        tds = row.find_all("td")
        r = Release(
            title=clean(text(a)),
            ref=m.group(1),
            details=s.url(attr(a, "href")),
            magnet=magnet,
            infohash=info_hash(magnet),
            seeders=atoi(text(row.select_one("span.green"))),
            leechers=atoi(text(row.select_one("span.red"))),
            date=rutor_date(text(tds[0])) if tds else None,
            cat=cat,
        )
        for td in tds[2:]:
            if _size_re.match(td.get_text()):
                r.size = parse_size(td.get_text())
                break
        out.append(r)
    return out


class Rutor:
    info = Info(id="rutor", name="RuTor", site="https://rutor.info/", type="public", cats=CATS)

    def listings(self, cats: list[int]) -> list[str]:
        return forums_for(CATS, cats)

    async def list(self, s: Session, listing: str, cursor: str) -> tuple[list[Release], str]:
        """/browse/<page>/<category>/0/0, newest first."""
        page = atoi(cursor)
        p = await s.get(f"browse/{page}/{listing}/0/0")
        rels = rows(s, p, listing)
        return (rels, str(page + 1)) if rels else ([], "")

    async def search(self, s: Session, text_: str, cats: list[str]) -> list[Release]:
        # /search/<page>/<category>/<method>/<sort>/<query>: method 100 words in the title, sort 2 seeders
        path = "search/0/0/100/2/" + quote(text_) if text_ else "/"
        p = await s.get(path)
        out = rows(s, p, "")
        if not out and p.doc.select_one('a[href^="/torrent/"]') is None and "rutor" not in p.text:
            raise RuntimeError("unexpected page")
        return out
