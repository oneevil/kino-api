"""Catalog walking for forum trackers (TorrentPier and phpBB: RuTracker, PornoLab, Tapochek, NoNaMe Club).
tracker.php stops at 500 results; the forum pages (viewforum.php) go to the end of a section, 50 topics a page. A
forum row has seeders, size and downloads but no registration date: the date comes from the fresh results.
"""

from __future__ import annotations

import re
from typing import Callable

from bs4 import Tag

from .base import LoggedOut, Release, atoi, clean, parse_size, query_param, unix_msk
from .session import Page, Session

_pages_re = re.compile(r"Страница\s*<b>(\d+)</b>\s*из\s*<b>(\d+)</b>")


def forum_start(forum: str, cursor: str) -> tuple[int, str]:
    """A forum page's query: the cursor is the page number."""
    page = atoi(cursor)
    return page, f"f={forum}&start={page * 50}"


def forum_next(p: Page, page: int, found: int) -> str:
    """The next page's cursor («Страница N из M»), "" on the last one or when the page had no releases."""
    m = _pages_re.search(p.text)
    if m and int(m.group(1)) < int(m.group(2)) and found > 0:
        return str(page + 1)
    return ""


def text(el: Tag | None) -> str:
    return el.get_text() if el is not None else ""


def attr(el: Tag | None, name: str) -> str:
    if el is None:
        return ""
    v = el.get(name)
    return v if isinstance(v, str) else (v[0] if v else "")


def ts_int(el: Tag | None) -> int:
    """TorrentPier's sortable cells: data-ts_text (data-sort-value in newer ones), or the hidden <u> number."""
    if el is None:
        return 0
    v = el.get("data-ts_text")
    if not isinstance(v, str):
        v = el.get("data-sort-value")
    if not isinstance(v, str):
        v = text(el.find("u"))
    try:
        return int(v.strip())
    except ValueError:
        return 0


def ts_time(el: Tag | None):
    return unix_msk(ts_int(el))


async def tp_forum_page(
    s: Session, path: str, forum: str, cursor: str, logged_in: Callable[[Page], bool]
) -> tuple[list[Release], str]:
    """One page (50 topics) of a TorrentPier forum."""
    page, q = forum_start(forum, cursor)
    p = await s.get(path, q)
    if not logged_in(p):
        raise LoggedOut()
    out: list[Release] = []
    for row in p.doc.select('tr[id^="tr-"]'):
        a = row.select_one("a.tt-text, a.torTopic")
        topic = query_param(attr(a, "href"), "t")
        size = row.select_one("a.f-dl, a.dl-stub")
        if not topic or size is None:  # not a torrent topic (rules, announcements)
            continue
        grabs = text(row.select_one('p[title="Торрент скачан"]')).replace(",", "").replace(" ", "")
        out.append(
            Release(
                title=clean(text(a)),
                ref=topic,
                details=s.url("forum/viewtopic.php?t=" + topic),
                cat=forum,
                size=parse_size(text(size)),
                seeders=atoi(text(row.select_one(".seedmed"))),
                leechers=atoi(text(row.select_one(".leechmed"))),
                grabs=atoi(grabs),
            )
        )
    return out, forum_next(p, page, len(out))
