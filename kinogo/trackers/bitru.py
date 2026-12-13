"""Bitru: its JSON API (api.php), no account. Limit: 5 requests a second per IP or a ban for a day: the session runs
at most 2 at a time and the walk a few a minute. The archive is walked by date: before_date=X gives items older
than X, the answer's before_date is the oldest on the page (the next cursor)."""

from __future__ import annotations

import html
import json
import re

from .base import Cat, Info, Release, clean, forums_for, unix_msk
from .index import search_text
from .magnet import torrent_hash
from .session import Session

CATS = (Cat("movie", 2000, "Кино"), Cat("serial", 5000, "Сериалы"), Cat("video", 5050, "Видео (шоу, концерты, док.)"))

_res_height = re.compile(r"[xх×](\d{3,4})")
_imdb = re.compile(r"tt\d+")
_kp = re.compile(r"/(?:film|series)/(\d+)")
_word = re.compile(r"\w+")


def _num(v) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


class Bitru:
    info = Info(id="bitru", name="Bitru", site="https://bitru.org/", type="public", cats=CATS, site_cats=True)

    async def api(self, s: Session, params: dict) -> dict:
        params.setdefault("category", ["movie", "serial", "video"])
        body = await s.post_raw("api.php", {"get": "torrents", "json": json.dumps(params, ensure_ascii=False)})
        try:
            r = json.loads(body)
        except ValueError as error:
            raise RuntimeError(f"api: {error} ({body[:100]!r})") from error
        err = r.get("error") or ""
        # nothing found comes as an error
        if err and err not in ("torrent not found", "no result"):
            raise RuntimeError(f"api: {err}")
        return r

    def releases(self, s: Session, r: dict) -> list[Release]:
        out = []
        result = r.get("result") or {}
        for it in result.get("items") or []:
            i = it.get("item") or {}
            tor, info, t = i.get("torrent") or {}, i.get("info") or {}, i.get("template") or {}
            tid, name = str(tor.get("id") or ""), info.get("name") or ""
            if not tid or not name:
                continue
            un = html.unescape  # the API's text comes with HTML entities (&quot;)
            name, orig, other = un(name), un(t.get("orig_name") or ""), un(t.get("other") or "")
            translation, author = un(t.get("translation") or ""), un(t.get("translation_author") or "")
            year = str(info.get("year") or "")
            video = t.get("video") or {}
            quality, resolution = video.get("quality") or "", video.get("resolution") or ""
            # "Плетёный муж / Wicker (2026) WEB-DL 2160p SDR, 8-bit | Любительский (многоголосый): Dragon Money Studio"
            title = name
            if orig and orig.lower() != name.lower():
                title += " / " + orig
            if year:
                title += f" ({year})"
            if quality:
                title += " " + quality
            m = _res_height.search(resolution)
            if m:
                title += f" {m.group(1)}p"
            if other:
                title += " " + other.split("|")[0].strip()
            voice = f"{translation}: {author}".strip(": ")
            if voice:
                title += " | " + voice
            kp = _kp.search((t.get("kinopoisk") or {}).get("link") or "")
            imdb = _imdb.search((t.get("imdb") or {}).get("link") or "")
            extra = {
                "orig": orig, "year": year, "quality": quality, "resolution": resolution, "voice": voice,
                "imdb": imdb.group() if imdb else "", "kp": kp.group(1) if kp else "",
            }
            out.append(
                Release(
                    title=clean(title),
                    ref=tid,
                    details=s.url("details.php?id=" + tid),
                    cat=t.get("category") or "",
                    size=_num(tor.get("size")),
                    seeders=_num(tor.get("seeders")),
                    leechers=_num(tor.get("leechers")),
                    date=unix_msk(_num(tor.get("added"))),
                    extra={k: v for k, v in extra.items() if v},
                )
            )
        return out

    async def search(self, s: Session, text_: str, cats: list[str]) -> list[Release]:
        params: dict = {"limit": 100}
        if text_:
            params["search"] = text_[:100]
        if cats:
            params["category"] = cats
        rels = self.releases(s, await self.api(s, params))
        if not text_:
            return rels
        # its search matches descriptions too: kept only when the title has the query's words
        words = _word.findall(search_text(text_))
        return [r for r in rels if all(w in search_text(r.title) for w in words)]

    async def hash_of(self, s: Session, ref: str) -> str:
        """A release's info hash, from its .torrent (api.php?download)."""
        if not ref.isdigit():
            return ""
        return torrent_hash(await s.fetch("api.php", "download=" + ref))

    def listings(self, cats: list[int]) -> list[str]:
        return ["all"] if forums_for(CATS, cats) else []  # one date-ordered stream for the video categories

    async def list(self, s: Session, listing: str, cursor: str) -> tuple[list[Release], str]:
        params: dict = {"limit": 100}
        if cursor:
            params["before_date"] = cursor  # older than
        r = await self.api(s, params)
        rels = self.releases(s, r)
        nxt = str((r.get("result") or {}).get("before_date") or "")
        if not rels or not nxt or nxt == cursor:
            nxt = ""
        return rels, nxt

    def skip(self, cursor: str) -> str:
        """Past a page that keeps failing: its cursor is a time, so a day older."""
        try:
            n = int(cursor)
        except ValueError:
            return ""
        return str(n - 86400) if n > 86400 else ""
