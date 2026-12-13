"""RuTracker: an account, cp1251. Its search (tracker.php, up to 500 results) gives the newest; the walk goes through
the forums (viewforum.php, 50 topics a page). Magnets are not walked: a viewer's KinoGo takes one with its own
account when it plays."""

from __future__ import annotations

from .base import Gone, Info, LoggedOut, Release, atoi, clean, forums_for, query_param
from .cats.rutracker import CATS
from .forum import attr, text, tp_forum_page, ts_int, ts_time
from .login import tp_login
from .magnet import magnet_hash
from .session import Page, Session


def logged_in(p: Page) -> bool:
    return 'id="logged-in-username"' in p.text


class RuTracker:
    info = Info(
        id="rutracker", name="RuTracker.org", site="https://rutracker.org/", type="semi-private", cats=CATS,
        charset="windows-1251", site_cats=True,
    )

    async def login(self, s: Session) -> None:
        acc = s.account
        await tp_login(s, "forum/login.php",
                       {"login_username": acc.username, "login_password": acc.password, "login": "вход"}, logged_in)

    async def search(self, s: Session, text_: str, cats: list[str]) -> list[Release]:
        v: dict[str, str] = {}
        if text_:
            v.update(nm=text_, o="10", s="2")  # seeders, descending
        if cats:
            v["f"] = ",".join(cats)
        p = await s.get("forum/tracker.php", s.encode(v))
        if not logged_in(p):
            raise LoggedOut()
        out = []
        for row in p.doc.select("table#tor-tbl > tbody > tr"):
            if row.select_one("td.tor-size a.tr-dl") is None:  # not yet approved by the moderators
                continue
            a = row.select_one("div.t-title > a.tLink")
            topic = query_param(attr(a, "href"), "t")
            if not topic:
                continue
            seeds = row.select_one("td:nth-of-type(7)")
            out.append(
                Release(
                    title=clean(text(a)),
                    ref=topic,
                    details=s.url("forum/viewtopic.php?t=" + topic),
                    cat=query_param(attr(row.select_one("div.f-name > a"), "href"), "f"),
                    size=ts_int(row.select_one("td.tor-size")),
                    seeders=0 if "дн" in text(seeds) else atoi(text(seeds.find("b") if seeds else None)),
                    leechers=atoi(text(row.select_one("td:nth-of-type(8)"))),
                    grabs=atoi(text(row.select_one("td:nth-of-type(9)"))),
                    date=ts_time(row.select_one("td:nth-of-type(10)")),
                )
            )
        return out

    async def hash_of(self, s: Session, ref: str) -> str:
        """A release's info hash, from the magnet on its topic page ("" none there)."""
        p = await s.get("forum/viewtopic.php", "t=" + ref)
        if not logged_in(p):
            raise LoggedOut()
        if "Тема не найдена" in p.text or "Тема находится в мусорке" in p.text:
            raise Gone()
        for a in p.doc.select('a[href^="magnet:"]'):
            h = magnet_hash(attr(a, "href"))
            if h:
                return h
        return ""

    def listings(self, cats: list[int]) -> list[str]:
        return forums_for(CATS, cats)

    async def list(self, s: Session, forum: str, cursor: str) -> tuple[list[Release], str]:
        return await tp_forum_page(s, "forum/viewforum.php", forum, cursor, logged_in)
