"""Tapochek: TorrentPier, an account (a login page with hidden fields), UTF-8. The site wants a gate cookie
(tapochek_april_2026=1), as in Jackett's definition. A release's ref is its .torrent's id, as kino-db kept it."""

from __future__ import annotations

from bs4 import Tag

from .base import Info, LoggedOut, Release, atoi, clean, forums_for, parse_size, query_param
from .cats.tapochek import CATS
from .forum import attr, forum_next, forum_start, text, ts_int, ts_time
from .login import form_login
from .magnet import torrent_hash
from .session import Page, Session


def logged_in(p: Page) -> bool:
    return p.doc.select_one('a[href*="login.php?logout=1"]') is not None


def fl_of(row: Tag) -> str:
    """A gold or a silver icon in the row (images/tor_gold.gif, tor_silver.gif)."""
    if row.select_one('img[src*="tor_gold"]') is not None:
        return "gold"
    if row.select_one('img[src*="tor_silver"]') is not None:
        return "silver"
    return ""


def with_fl(r: Release, fl: str) -> Release:
    r.extra["fl"] = fl
    return r


class Tapochek:
    info = Info(
        id="tapochek", name="Tapochek", site="https://tapochek.net/", type="semi-private", cats=CATS,
        site_cats=True, freeleech=True,
    )

    @staticmethod
    def gate(s: Session) -> None:
        s.set_cookie("tapochek_april_2026", "1")

    async def login(self, s: Session) -> None:
        self.gate(s)
        acc = s.account
        await form_login(s, "login.php", 'form[action$="login.php"]', {
            "login_username": acc.username, "login_password": acc.password, "autologin": "1", "redirect": "index.php",
        }, logged_in)

    async def search(self, s: Session, text_: str, cats: list[str]) -> list[Release]:
        self.gate(s)
        v: list[tuple[str, str]] = [("tm", "-1"), ("sns", "-1"), ("s", "2")]
        v += [("nm", text_), ("o", "10")] if text_ else [("o", "1")]  # seeders, or the newest
        v += [("f[]", c) for c in cats] or [("f[]", "-1")]
        p = await s.get("tracker.php", s.encode(v))
        if not logged_in(p):
            raise LoggedOut()
        out = []
        for row in p.doc.select('tr[id^="tor_"]'):
            dl = query_param(attr(row.select_one('a[href*="download.php?id="]'), "href"), "id")
            a = row.select_one("a.genmed, a.seedmed")
            topic = query_param(attr(a, "href"), "t")
            if not dl or not topic:
                continue
            tds = row.find_all("td", recursive=False)
            out.append(with_fl(
                Release(
                    title=clean(text(a)),
                    ref=dl,
                    details=s.url("viewtopic.php?t=" + topic),
                    cat=query_param(attr(row.select_one("a.gen"), "href"), "f"),
                    size=ts_int(row.select_one("td:nth-of-type(6)")),
                    seeders=atoi(text(row.select_one("td.seedmed"))),
                    leechers=atoi(text(row.select_one("td.leechmed"))),
                    grabs=atoi(text(row.select_one("td:nth-of-type(9)"))),
                    date=ts_time(tds[-1] if tds else None),
                ), fl_of(row)))
        return out

    async def hash_of(self, s: Session, ref: str) -> str:
        """A release's info hash, from its .torrent (download.php)."""
        self.gate(s)
        data = await s.fetch("download.php", "id=" + ref)
        if data[:1] == b"d":
            return torrent_hash(data)
        if b"login.php?logout=1" in data:  # logged in, the release closed to us ("Вы не можете ... скачивать файлы")
            return ""
        raise LoggedOut()

    def listings(self, cats: list[int]) -> list[str]:
        return forums_for(CATS, cats)

    async def list(self, s: Session, forum: str, cursor: str) -> tuple[list[Release], str]:
        """viewforum.php, 50 topics a page; a row's date is the last post's: the table keeps the search's."""
        self.gate(s)
        page, q = forum_start(forum, cursor)
        p = await s.get("viewforum.php", q)
        if not logged_in(p):
            raise LoggedOut()
        out = []
        for row in p.doc.select('tr[id^="tr-"]'):
            a = row.select_one("a.torTopic")
            topic = query_param(attr(a, "href"), "t")
            dl = row.select_one('a[href*="download.php?id="]')
            ref = query_param(attr(dl, "href"), "id")
            if not topic or not ref:  # not a release (rules, announcements)
                continue
            grabs = text(row.select_one('p[title="Скачан"]')).replace(",", "").replace(" ", "")
            out.append(with_fl(
                Release(
                    title=clean(text(a)),
                    ref=ref,
                    details=s.url("viewtopic.php?t=" + topic),
                    cat=forum,
                    size=parse_size(text(dl)),
                    seeders=atoi(text(row.select_one(".seedmed"))),
                    leechers=atoi(text(row.select_one(".leechmed"))),
                    grabs=atoi(grabs),
                ), fl_of(row)))
        return out, forum_next(p, page, len(out))
