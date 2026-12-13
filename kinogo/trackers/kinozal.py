"""Kinozal: an account, cp1251, kinozal.me (kinozal.tv is behind Cloudflare's challenge).

The walk lists its summary categories (all films, all series, all cartoons) year by year, newest first: a section
lists 100 pages at most (past them its last page again), a year's a few thousand releases. A dense year (2000 and
later) is listed once more oldest first, the part past its newest 100 pages. A listing:
"<category>|<year>|<order: 0 newest, 1 oldest first>"."""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from .base import MSK, Info, LoggedOut, Release, atoi, clean, parse_size, query_param
from .cats.kinozal import CATS
from .forum import attr, text
from .session import Page, Session


_keywords = re.compile(r"[\W_]+")
_int = re.compile(r"-?\d+")
_date = re.compile(r"(?:(\d{1,2})\.(\d{1,2})\.(\d{4})|сегодня|вчера)\s*в\s*(\d{1,2}):(\d{2})")


def logged_in(p: Page) -> bool:
    return p.doc.select_one('a[href*="logout.php?hash4u="]') is not None


def kinozal_date(s: str, now: datetime | None = None) -> datetime | None:
    """ "25.11.2026 в 12:34", "сегодня в 12:34", "вчера в 01:02"."""
    m = _date.search(s)
    if not m:
        return None
    now = now or datetime.now(MSK)
    day = now
    if m.group(3):
        try:
            day = datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)), tzinfo=MSK)
        except ValueError:
            return None
    elif "вчера" in s:
        day = now - timedelta(days=1)
    try:
        return datetime(day.year, day.month, day.day, int(m.group(4)), int(m.group(5)), tzinfo=MSK)
    except ValueError:
        return None


def rows(s: Session, p: Page) -> list[Release]:
    now = datetime.now(MSK)
    out = []
    for row in p.doc.select("tr:has(td.bt)"):
        a = row.select_one('td.nam a[href*="details.php?"]')
        rid = query_param(attr(a, "href"), "id")
        if not rid:
            continue
        m = _int.search(attr(row.select_one("td.bt img"), "onclick"))
        cls = a.get("class") or []
        fl = "gold" if "r1" in cls else "silver" if "r2" in cls else ""  # r1 free, r2 half, r0 counted
        out.append(
            Release(
                title=clean(text(a)),
                ref=rid,
                details=s.url("details.php?id=" + rid),
                cat=m.group().strip("-") if m else "",
                size=parse_size(text(row.select_one("td:nth-of-type(4)"))),
                seeders=atoi(text(row.select_one("td:nth-of-type(5)"))),
                leechers=atoi(text(row.select_one("td:nth-of-type(6)"))),
                date=kinozal_date(text(row.select_one("td:nth-of-type(7)")), now),
                extra={"fl": fl},
            )
        )
    return out


class Kinozal:
    info = Info(
        id="kinozal", name="Kinozal", site="https://kinozal.me/", type="semi-private", cats=CATS,
        charset="windows-1251", freeleech=True,
    )

    async def login(self, s: Session) -> None:
        p = await s.post_form("takelogin.php", {"username": s.account.username, "password": s.account.password})
        if logged_in(p):
            return
        p = await s.get("my.php")
        if logged_in(p):
            return
        el = p.doc.select_one("div.bx1 div.red")
        raise RuntimeError(clean(el.get_text() if el else "") or "no logged-in marker after login")

    async def search(self, s: Session, text_: str, cats: list[str]) -> list[Release]:
        v = {"c": "0", "g": "0", "v": "0", "d": "0", "w": "0", "f": "0"}
        if text_:
            v.update(s=_keywords.sub(" ", text_).strip(), t="1")  # seeders
        else:
            v["t"] = "0"  # created
        p = await s.get("browse.php", s.encode(v))
        if not logged_in(p):
            raise LoggedOut()
        return rows(s, p)

    def listings(self, cats: list[int]) -> list[str]:
        sections: list[str] = []

        def add(c: str) -> None:
            if c not in sections:
                sections.append(c)

        for c in cats:
            if c // 1000 == 2:
                add("1002")
            elif c == 5070:
                add("1003")
            elif c // 1000 == 5:
                add("1001")
            if c in (2000, 5000):
                add("1003")
        out = []
        top = datetime.now(MSK).year
        for c in sections:
            for y in range(top, 1899, -1):
                out.append(f"{c}|{y}|0")
                if y >= 2000:
                    out.append(f"{c}|{y}|1")
        return out

    async def list(self, s: Session, listing: str, cursor: str) -> tuple[list[Release], str]:
        page = atoi(cursor)
        if page >= 100:  # past the section's last page it gives that page again
            return [], ""
        parts = listing.split("|")
        q = f"c={parts[0]}&page={page}"
        if len(parts) == 3:
            q += f"&d={parts[1]}&t=0&f={parts[2]}"
        p = await s.get("browse.php", q)
        if not logged_in(p):
            raise LoggedOut()
        rels = rows(s, p)
        return (rels, str(page + 1)) if rels else ([], "")
