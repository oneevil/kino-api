"""PornoLab: a RuTracker clone (TorrentPier), an account, cp1251, tagged adult. Its gate in front of the site (a
Turnstile page, its pl_gate cookie lasts about two hours) is passed by the solver's /gate; without a solver, in a
browser: the admin gives the browser's cookie and User-Agent."""

from __future__ import annotations

from .base import Info, LoggedOut, Release, atoi, clean, forums_for, query_param
from .cats.pornolab import CATS
from .forum import attr, text, tp_forum_page, ts_int, ts_time
from .login import tp_login
from .session import Page, Session


def logged_in(p: Page) -> bool:
    return 'id="logged-in-username"' in p.text or p.doc.select_one('a[onclick*="logout"]') is not None


class PornoLab:
    info = Info(
        id="pornolab", name="PornoLab", site="https://pornolab.cc/", type="semi-private", cats=CATS,
        charset="windows-1251", site_cats=True, tags=("adult",), gate_cookie="pl_gate",
        gate_clear=("plg_no",),  # left from an expired pl_gate, it keeps the gate up whatever pl_gate comes after it
    )

    async def login(self, s: Session) -> None:
        acc = s.account
        await tp_login(s, "forum/login.php",
                       {"login_username": acc.username, "login_password": acc.password, "login": "Вход"}, logged_in)

    async def search(self, s: Session, text_: str, cats: list[str]) -> list[Release]:
        v: list[tuple[str, str]] = [("nm", text_)] if text_ else []
        v += [("o", "1"), ("s", "2")]  # registration date, descending
        v += [("f[]", c) for c in cats]
        p = await s.get("forum/tracker.php", s.encode(v))
        if not logged_in(p):
            raise LoggedOut()
        out = []
        for row in p.doc.select("table#tor-tbl > tbody > tr"):
            if row.select_one("a.tr-dl") is None:
                continue
            a = row.select_one("a.tLink")
            topic = query_param(attr(a, "href"), "t")
            if not topic:
                continue
            out.append(
                Release(
                    title=clean(text(a)),
                    ref=topic,
                    details=s.url("forum/viewtopic.php?t=" + topic),
                    cat=query_param(attr(row.select_one("a.f"), "href"), "f"),
                    size=ts_int(row.select_one("td:nth-of-type(6)")),
                    seeders=atoi(text(row.select_one("td.seedmed > b"))),
                    leechers=atoi(text(row.select_one("td.leechmed > b"))),
                    grabs=atoi(text(row.select_one("td:nth-of-type(9)"))),
                    date=ts_time(row.select_one("td:nth-of-type(11)")),
                )
            )
        return out

    def listings(self, cats: list[int]) -> list[str]:
        return forums_for(CATS, cats)

    async def list(self, s: Session, forum: str, cursor: str) -> tuple[list[Release], str]:
        return await tp_forum_page(s, "forum/viewforum.php", forum, cursor, logged_in)
