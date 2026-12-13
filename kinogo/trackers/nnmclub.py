"""NoNaMe Club: public without an account, cp1251, search is a POST. The walk goes through forum/viewforum.php (a
GET, 50 topics a page); a row's date is the last post's, not the release's: the table keeps the search's one."""

from __future__ import annotations

from urllib.parse import urlsplit

from .base import Gone, HTTPError, Info, Release, atoi, clean, forums_for, parse_size, query_param
from .cats.nonameclub import CATS
from .magnet import magnet_hash, torrent_hash
from .forum import attr, forum_next, forum_start, text, ts_int, ts_time
from .session import Session


class NNMClub:
    info = Info(
        id="noname-club", name="NoNaMe Club", site="https://nnmclub.to/", type="public", cats=CATS,
        charset="windows-1251", site_cats=True,
    )

    async def search(self, s: Session, text_: str, cats: list[str]) -> list[Release]:
        v: list[tuple[str, str]] = [
            ("tm", "-1"), ("shf", "1"), ("sha", "1"), ("ta", "-1"), ("sns", "-1"), ("s", "2"),
            ("nm", text_), ("submit", "Поиск"), ("o", "10" if text_ else "1"),  # seeders, or the newest
        ]
        v += [("f[]", c) for c in cats] or [("f[]", "-1")]
        p = await s.post_form("forum/tracker.php", v)
        out = []
        for row in p.doc.select("table.forumline.tablesorter > tbody > tr"):
            a = row.select_one('a[href^="viewtopic.php?t="]')
            topic = query_param(attr(a, "href"), "t")
            if not topic:
                continue
            out.append(
                Release(
                    title=clean(text(a)),
                    ref=topic,
                    details=s.url("forum/viewtopic.php?t=" + topic),
                    cat=query_param(attr(row.select_one('a[href^="tracker.php?f="]'), "href"), "f"),
                    size=ts_int(row.select_one("td:nth-child(6)")),
                    seeders=atoi(text(row.select_one("td.seedmed"))),
                    leechers=atoi(text(row.select_one("td.leechmed"))),
                    grabs=atoi(text(row.select_one("td:nth-child(9)"))),
                    date=ts_time(row.find_all("td", recursive=False)[-1] if row.find_all("td", recursive=False) else None),
                )
            )
        if not out and "tracker.php" not in p.text:
            raise RuntimeError("unexpected page")
        return out

    async def hash_of(self, s: Session, ref: str) -> str:
        """A release's info hash, from the magnet on its topic page, or from its .torrent (download.php, no account
        needed) where the page shows none (older topics). Neither there (no link to a .torrent, download.php's HTTP 500
        or a file that is no torrent: old topics whose torrent the site dropped) is a release gone: Gone."""
        p = await s.get("forum/viewtopic.php", "t=" + ref)
        if not p.text.strip():
            raise RuntimeError("an empty page")  # the site's hiccup, not a release with no hash
        if "login.php" in urlsplit(p.url).path:
            raise RuntimeError("the topic wants an account")  # we walk NNM with none
        if "Темы, которую вы запросили, не существует" in p.text:
            raise Gone()
        for a in p.doc.select('a[href^="magnet:"]'):
            h = magnet_hash(attr(a, "href"))
            if h:
                return h
        dl = query_param(attr(p.doc.select_one('a[href*="download.php?id="]'), "href"), "id")
        if not dl:
            raise Gone()
        try:
            data = await s.fetch("forum/download.php", "id=" + dl)
        except HTTPError as error:
            if error.status == 500:
                raise Gone() from error
            raise
        h = torrent_hash(data)
        if not h:
            raise Gone()
        return h

    def listings(self, cats: list[int]) -> list[str]:
        return forums_for(CATS, cats)

    async def list(self, s: Session, forum: str, cursor: str) -> tuple[list[Release], str]:
        page, q = forum_start(forum, cursor)
        p = await s.get("forum/viewforum.php", q)
        out = []
        # the title links (a.topicpremod: not yet checked by a moderator, downloadable all the same)
        for a in p.doc.select("a.topictitle, a.topicpremod"):
            topic = query_param(attr(a, "href"), "t")
            row = a.find_parent("tr")
            size = row.select_one('a[href^="download.php?id="]') if row is not None else None
            if not topic or size is None:  # not a release (rules, announcements)
                continue
            out.append(
                Release(
                    title=clean(text(a)),
                    ref=topic,
                    details=s.url("forum/viewtopic.php?t=" + topic),
                    cat=forum,
                    size=parse_size(text(size)),
                    seeders=atoi(text(row.select_one(".seedmed"))),
                    leechers=atoi(text(row.select_one(".leechmed"))),
                )
            )
        if not out and "viewforum.php" not in p.text:
            raise RuntimeError("unexpected page")
        return out, forum_next(p, page, len(out))
