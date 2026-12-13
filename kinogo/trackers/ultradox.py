"""Ultradox: a DataLife Engine site, public, UTF-8. ultradox.vip answers 307 to a numbered mirror (001.ultradox.love);
its nginx lets in only visitors that come from a search engine (a Google Referer; its own address gets 503).

A section (serial-hd/, hd/, rufilm/…, page/<n>/ from 2) lists 18 releases a page, one row each: date
"10-12-2026, 15:12", title, the newest torrent's magnet with no info hash in it (but its exact size, xl, and file
name), size, Kinopoisk and IMDb ids. A release's page (index.php?newsid=<id>) holds its torrents, a film's qualities
or a series' current one, each with its full magnet.

A release here is one torrent: ref "<news id>-<exact size>", known from a list row and from a magnet alike. The hash
step reads the release's page: every torrent on it is kept with its hash, and the rows of that page no longer on it
(a series' torrent replaced by a bigger one) are dropped. Search finds pages (no torrents): their first few are read."""

from __future__ import annotations

import html
import re
from datetime import datetime, timedelta
from urllib.parse import unquote

from .base import MSK, Cat, Gone, HTTPError, Info, Release, atoi, clean, forums_for
from .magnet import magnet_hash
from .session import Session

CATS = (
    Cat("serial-hd", 5000, "Сериалы"), Cat("hd", 2000, "HDRip / BDRip"), Cat("rufilm", 2000, "Наше кино"),
    Cat("webrips", 2000, "WEB-DL"), Cat("camrip", 2000, "CAMRip / TS"), Cat("anime", 5070, "Аниме"),
)
SECTIONS = ("serial-hd", "hd", "rufilm", "webrips", "camrip", "anime")
# a release page's section in its address -> the list it is in
_SECTION_OF = {"serial-hd": "serial-hd", "serialhd": "serial-hd", "nerufilm": "hd", "hd": "hd", "rufilm": "rufilm",
               "webrips": "webrips", "camrip": "camrip", "anime": "anime"}
SEARCH_PAGES = 5  # release pages read for a search

_row_split = re.compile(r'<tr>\s*<td class="torrent-table-date">')
_row_date = re.compile(r"^\s*([^<]+?)\s*</td>")
_row_href = re.compile(r'<td class="torrent-table-href">\s*<a[^>]+href="(/([a-z-]+)/(\d+)-[^"#]*\.html)"[^>]*>(.*?)</a', re.S)
_row_magnet = re.compile(r'href="(magnet:\?xt=urn:btih:[^"]*)"')
_kp = re.compile(r'data-clipboard-text="https://www\.kinopoisk\.ru/film/(\d+)')
_imdb = re.compile(r'data-clipboard-text="https://www\.imdb\.com/title/(tt\d+)')
_tags = re.compile(r"<[^>]+>")
_xl = re.compile(r"[?&]xl=(\d+)")
_dn = re.compile(r"[?&]dn=([^&]+)")
_date = re.compile(r"(\d{2})-(\d{2})-(\d{4}),?\s*(\d{2}):(\d{2})")
_when = re.compile(r"(сегодня|вчера),?\s*(\d{2}):(\d{2})", re.I)
_page_torrent = re.compile(r'<div id="torrent_(\d+)_info" class="torrent">(.*?)(?=<div id="torrent_\d+_info"|</section>)', re.S)
_h1 = re.compile(r"<h1[^>]*>([^<]+)")
_canonical = re.compile(r'<link rel="canonical" href="([^"]+)"')
_res = re.compile(r"(?<![0-9A-Za-z])([0-9O]{3,4})[pр](?![0-9A-Za-z])")
_src = re.compile(r"(?<![A-Za-z])(BDRemux|Remux|BDRip|WEB-DLRip|WEB-DL|WEBRip|HDRip|HDTVRip|DVDRip|CAMRip|TS)(?![A-Za-z])", re.I)
_news = re.compile(r'href="(?:https?://[^/"]+)?/([a-z-]+)/(\d+)-[^"]*\.html"')


def ud_date(s: str, now: datetime | None = None) -> datetime | None:
    """ "10-12-2026, 15:12", "Сегодня, 15:12", "Вчера, 09:00"."""
    if m := _date.search(s):
        d, mo, y, h, mi = (int(x) for x in m.groups())
        try:
            return datetime(y, mo, d, h, mi, tzinfo=MSK)
        except ValueError:
            return None
    if m := _when.search(s):
        today = (now or datetime.now(MSK)).astimezone(MSK).replace(hour=0, minute=0, second=0, microsecond=0)
        day = today if m.group(1).lower() == "сегодня" else today - timedelta(days=1)
        return day.replace(hour=int(m.group(2)), minute=int(m.group(3)))
    return None


def quality(name: str) -> str:
    """A torrent file's source and resolution, as a title's tag: "WEB-DL 1080p" ("Novosti.S01.WEB-DL.1080p.torrent";
    the site writes 1080p as 1O8Op at times)."""
    parts = []
    if m := _src.search(name):
        parts.append(m.group(1))
    if m := _res.search(name):
        parts.append(m.group(1).replace("O", "0") + "p")
    return " ".join(parts)


def ref_of(news: str, magnet: str) -> str:
    """ "<news id>-<exact size>" ("" without the size)."""
    m = _xl.search(magnet)
    return f"{news}-{m.group(1)}" if m else ""


def _tagged(title: str, magnet: str) -> str:
    """A title with its torrent's quality, unless the title already names it."""
    dn = _dn.search(magnet)
    q = quality(unquote(dn.group(1))) if dn else ""
    res = q.split()[-1] if q else ""
    if res and res.lower() not in title.lower():
        return f"{title} [{res}]"
    return title


def list_rows(s: Session, body: str, listing: str) -> list[Release]:
    """The rows of a section's page (one a release page: its newest torrent, no info hash)."""
    out = []
    for r_ in _row_split.split(body)[1:]:
        h = _row_href.search(r_)
        mag = _row_magnet.search(r_)
        if not h or not mag:
            continue
        magnet = html.unescape(mag.group(1))
        ref = ref_of(h.group(3), magnet)
        if not ref:
            continue
        title = clean(html.unescape(_tags.sub(" ", h.group(4))))
        r = Release(title=_tagged(title, magnet), ref=ref, details=s.url(h.group(1)),
                    cat=_SECTION_OF.get(h.group(2), listing), size=int(ref.split("-")[1]))
        if d := _row_date.search(r_):
            r.date = ud_date(d.group(1))
        extra = {}
        if m := _kp.search(r_):
            extra["kp"] = m.group(1)
        if m := _imdb.search(r_):
            extra["imdb"] = m.group(1)
        r.extra = extra
        out.append(r)
    return out


def page_torrents(s: Session, body: str, news: str) -> list[Release]:
    """A release page's torrents, each with its hash; the title is the page's own with the torrent's quality."""
    h1 = _h1.search(body)
    base = clean(html.unescape(h1.group(1))) if h1 else ""
    base = re.sub(r"\s*скачать торрент.*$", "", base, flags=re.I)
    can = _canonical.search(body)
    path = can.group(1) if can else ""
    sec = re.match(r"(?:https?://[^/]+)?/([a-z-]+)/", path)
    cat = _SECTION_OF.get(sec.group(1), "") if sec else ""
    out = []
    for m in _page_torrent.finditer(body):
        mag = _row_magnet.search(m.group(2))
        if not mag:
            continue
        magnet = html.unescape(mag.group(1))
        h = magnet_hash(magnet)
        ref = ref_of(news, magnet)
        if not h or not ref:
            continue
        out.append(Release(title=_tagged(base, magnet), ref=ref, details=s.url(path) if path else "", magnet=magnet,
                           infohash=h, cat=cat, size=int(ref.split("-")[1])))
    return out


# DLE's answer for a news moved to a section guests cannot read (403): taken down, as far as we can tell.
_guests_closed = re.compile(r"Гости(?:\s|<[^>]*>)+не\s+имеют\s+доступа\s+для\s+просмотра")


class Ultradox:
    info = Info(id="ultradox", name="Ultradox", site="https://ultradox.vip/", type="public", cats=CATS,
                referer_url="https://www.google.com/")

    def listings(self, cats: list[int]) -> list[str]:
        return forums_for(CATS, cats)

    async def list(self, s: Session, listing: str, cursor: str) -> tuple[list[Release], str]:
        """<section>/page/<n>/ from 2, newest first."""
        page = max(atoi(cursor), 1)
        p = await s.get(f"{listing}/" if page == 1 else f"{listing}/page/{page}/")
        rels = list_rows(s, p.text, listing)
        nxt = str(page + 1) if rels and f"/{listing}/page/{page + 1}/" in p.text else ""
        return rels, nxt

    async def hash_page(self, s: Session, ref: str) -> tuple[list[Release], str]:
        """The release page's torrents (the asked one with no title: the list's title, richer, is kept) and the
        group of refs that page holds."""
        news = ref.split("-", 1)[0]
        try:
            p = await s.get("index.php", "newsid=" + news)
        except HTTPError as error:
            page = getattr(error, "page", None)
            if error.status == 403 and page is not None and _guests_closed.search(page.text):
                raise Gone() from error  # moved to a section closed to guests: gone for us
            raise
        rels = page_torrents(s, p.text, news)
        if not rels:
            if _canonical.search(p.text) or _h1.search(p.text):
                raise Gone()  # the release's page with no torrent left on it
            raise RuntimeError("not a release's page")
        for r in rels:
            if r.ref == ref:
                r.title = ""
        return rels, news + "-"

    async def search(self, s: Session, text_: str, cats: list[str]) -> list[Release]:
        if not text_:
            out: list[Release] = []
            for listing in SECTIONS[:4]:
                rels, _ = await self.list(s, listing, "")
                out.extend(rels)
            return out
        p = await s.get("index.php", s.encode({"do": "search", "subaction": "search", "story": text_}))
        seen: list[str] = []
        for m in _news.finditer(p.text):
            if m.group(1) in _SECTION_OF and m.group(2) not in seen:
                seen.append(m.group(2))
        out = []
        for news in seen[:SEARCH_PAGES]:
            page = await s.get("index.php", "newsid=" + news)
            out.extend(page_torrents(s, page.text, news))
        return out
