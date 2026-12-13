"""TeamHD: private, its login form wants Google's «Я не робот»: the walk goes with a browser's cookie bound to that
browser's User-Agent (both in the tracker's settings); a password alone cannot log in here. A release's ref is its
.torrent's id."""

from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import quote_plus

from bs4 import Tag

from .base import MSK, Info, LoggedOut, Release, atoi, clean, forums_for, parse_size, query_param
from .cats.teamhd import CATS
from .forum import attr, text
from .session import Page, Session

_year = re.compile(r" +(?:19|20)\d{2} *$")
_cat = re.compile(r"/browse/cat(\d+)")
_id = re.compile(r"/details/id(\d+)")


def logged_in(p: Page) -> bool:
    return p.doc.select_one('a[href*="logout.php"]') is not None


def teamhd_date(s: str) -> datetime | None:
    """ "01-08-2022 22:03"."""
    try:
        return datetime.strptime(s.strip(), "%d-%m-%Y %H:%M").replace(tzinfo=MSK)
    except ValueError:
        return None


def fl_of(a: Tag, whole_site: bool) -> str:
    """By the link's colour and title: "Золотая раздача" #f2b101 free, "Серебряная" #828b8b half ("Бронзовая" takes
    only a quarter off: not marked)."""
    style, title = attr(a, "style"), attr(a, "title")
    if whole_site or "#f2b101" in style or "Золотая раздача" in title:
        return "gold"
    if "#828b8b" in style or "Серебряная раздача" in title:
        return "silver"
    return ""


def rows(s: Session, p: Page) -> list[Release]:
    whole_site = "Включен фрилич до" in p.text  # the users' bonuses bought a freeleech for all
    out = []
    for row in p.doc.select("table.browse > tbody > tr"):
        dl = query_param(attr(row.select_one('a[href^="download.php?id="]'), "href"), "id")
        a = row.select_one('a[href^="/details/id"]')
        m = _id.search(attr(a, "href"))
        if not dl or not m:
            continue
        peers = text(row.select_one("td:nth-of-type(4)")).split("|")
        size_td = row.select_one("td:nth-of-type(5)")
        strong = text(size_td.find("strong") if size_td else None)
        c = _cat.search(attr(row.select_one('a[href*="/browse/cat"]'), "href"))
        out.append(
            Release(
                title=clean(text(a)),
                ref=dl,
                details=s.url("details/id" + m.group(1)),
                cat=c.group(1) if c else "",
                size=parse_size(text(size_td).replace(strong, "", 1)),
                seeders=atoi(peers[0]),
                leechers=atoi(peers[1]) if len(peers) > 1 else 0,
                grabs=atoi(strong),
                date=teamhd_date(text(row.select_one("td > div > small"))),
                extra={"fl": fl_of(a, whole_site)},
            )
        )
    return out


class TeamHD:
    info = Info(id="teamhd", name="TeamHD", site="https://teamhd.org/", type="private", cats=CATS, freeleech=True)

    async def search(self, s: Session, text_: str, cats: list[str]) -> list[Release]:
        q = "incldead=1"
        if text_:
            # words joined by % (as Jackett does); a trailing year breaks the site's search
            q += "&search=" + "%25".join(quote_plus(w) for w in _year.sub("", text_).split())
        p = await s.get("browse", q)
        if not logged_in(p):
            raise LoggedOut()
        return rows(s, p)

    def listings(self, cats: list[int]) -> list[str]:
        return forums_for(CATS, cats)

    async def list(self, s: Session, cat: str, cursor: str) -> tuple[list[Release], str]:
        """A section's browse pages (from 0, 25 releases a page, the dead ones too)."""
        page = atoi(cursor)
        p = await s.get("browse", f"cat={cat}&incldead=1&page={page}")
        if not logged_in(p):
            raise LoggedOut()
        out = rows(s, p)
        for r in out:
            r.cat = r.cat or cat
        want = str(page + 1)
        more = out and any(query_param(attr(a, "href"), "page") == want for a in p.doc.select('a[href*="page="]'))
        return out, want if more else ""
