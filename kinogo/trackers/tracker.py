"""A tracker: its driver, its session on our own account, its pauses and health, and what the table keeps of it."""

from __future__ import annotations

import logging
import re
import time
from typing import Any

from .base import CUSTOM_BASE, Gated, Gone, HTTPError, IndexFailed, Lister, LoggedOut, Release, Resting
from .index import Index
from .session import Account, Session

# UHD and HD first: those are what "Watch" wants; then the rest of films and series
DEFAULT_INDEX_CATS = [2045, 5045, 2040, 5040, 2000, 5000]

# a title plainly no film: e-books, audio books, music (MP3 is often typed in Cyrillic: МР3)
_non_video = re.compile(
    r"\b(?:fb2|epub|pdf|djvu|mobi|azw3|[mм][pр]3|flac|ape|alac|m4b)\b|аудиокниг|дискографи|discography",
    re.I,
)
# a game or a program, whatever section it came in (SeleZen guesses a film of any title): "(2024) PC", "/ 2024 / PC",
# "RePack от …", "[v 1.2 + DLCs]"
_game = re.compile(
    r"(?:\(\d{4}(?:-\d{4})?\)|/\s*\d{4}\s*/)\s*(?:\[[^\]]*\]\s*)?PC(?:[\s|/,]|$)|\b(?:RePack|Portable)\s+(?:от|by)\s"
    r"|\[v\s?\d[^\]]*\+\s*DLC",
    re.I,
)

PAUSE_FIRST = 30 * 60
PAUSE_MAX = 6 * 3600
LOGIN_RETRY = 15 * 60


def _minutes(v: Any) -> int:
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


def is_429(error: BaseException | None) -> bool:
    return isinstance(error, HTTPError) and error.status == 429


class Tracker:
    def __init__(self, driver: Any, cfg: dict[str, Any], *, index: Index, store: Any, flaresolverr: str,
                 index_cats: list[int]) -> None:
        self.drv = driver
        self.info = driver.info
        self.id = self.info.id
        self.cfg = cfg
        self.log = logging.getLogger(f"trackers.{self.id}")
        self.index = index
        self.store = store
        account = Account(
            username=str(cfg.get("username") or ""),
            password=str(cfg.get("password") or ""),
            cookie=str(cfg.get("cookie") or ""),
            user_agent=str(cfg.get("user_agent") or ""),
        )
        self.s = Session(
            self.id, str(cfg.get("site") or self.info.site), charset=self.info.charset, parallel=self.info.parallel,
            account=account, store=store, flaresolverr=flaresolverr, referer=self.info.referer,
            referer_url=self.info.referer_url, ca=self.info.ca, gate_cookie=self.info.gate_cookie,
            gate_clear=self.info.gate_clear, log=self.log,
        )
        cats = cfg.get("index_cats")
        if not cats:
            cats = [6000] if "adult" in self.info.tags else index_cats
        self.index_cats = [int(c) for c in cats]
        self.req_minute = int(cfg.get("req_minute") or 0)
        # slower than a page a minute: minutes between its walk's pages (over req_minute), its fresh page's interval
        self.page_minutes = _minutes(cfg.get("page_minutes"))
        self.fresh_minutes = _minutes(cfg.get("fresh_minutes"))
        # the hash step's requests a minute (0: the walk's hash_minute; below 0: no hash step for it)
        self.hash_minute = int(cfg.get("hash_minute") or 0)
        self.cats: dict[str, list[int]] = {}
        for c in self.info.cats:
            self.cats.setdefault(c.id, []).append(c.newznab)
        self.pause_until = 0.0
        self.pause_for = 0.0
        self.login_at = 0.0
        self.login_blocked = 0.0
        self.login_error = ""
        self.health: dict[str, Any] = {"fails": 0, "errors": 0, "last_ok": 0, "last_error": "", "last_error_at": 0,
                                       "login": "", "gated": "", "gated_at": 0}

    # ---- what it is ----

    def enabled(self) -> bool:
        return bool(self.cfg.get("enabled", True))

    def private(self) -> bool:
        return self.info.type != "public"

    def can_log_in(self) -> bool:
        """A tracker that wants an account walks on ours only when there is something to log in with and its login
        is not blocked after a failure: else every step would fail, page after page skipped."""
        if not self.private():
            return True
        acc = self.s.account
        has = bool(acc.cookie or (acc.username and acc.password) or self.s._saved not in ("", "[]"))
        return has and time.time() >= self.login_blocked

    def resting(self) -> bool:
        return time.time() < self.pause_until

    def gated(self) -> bool:
        """Stopped at the site's browser check: no request until an admin gives a new cookie (each one asked meanwhile
        only tells the site again that a program keeps knocking). With a solver for the site's gate it never stops: the
        solver passes it."""
        return bool(self.health.get("gated")) and not (self.s.flaresolverr and self.s.gate_cookie)

    def walkable(self) -> bool:
        return self.enabled() and not self.resting() and not self.gated() and self.can_log_in()

    def sections(self) -> list[str] | None:
        if not isinstance(self.drv, Lister):
            return None
        return self.drv.listings(self.index_cats)

    # ---- state kept ----

    async def load(self) -> None:
        fresh = await self.s.load_cookies()
        st = await self.store.get(f"trackers/health/{self.id}") or {}
        self.health.update({k: v for k, v in st.items() if k in self.health})
        self.pause_until = float(st.get("pause_until") or 0)
        self.pause_for = float(st.get("pause_for") or 0)
        if fresh:  # a new cookie from an admin: tried at once, not after the pause the old one earned
            self.pause_until = self.pause_for = 0
            self.health["fails"] = 0
            self.health["gated"], self.health["gated_at"] = "", 0
            self.log.info("a new cookie in the settings: the kept session dropped, the pause lifted")
            await self.event("cookie")
            await self.save()

    async def save(self) -> None:
        await self.store.set(
            f"trackers/health/{self.id}",
            {**self.health, "pause_until": self.pause_until, "pause_for": self.pause_for, "name": self.info.name,
             "site": self.s.base, "type": self.info.type},
        )

    async def event(self, kind: str, **data: Any) -> None:
        """A line of the panel's journal about this tracker (the store's, when it keeps one)."""
        ev = getattr(self.store, "event", None)
        if ev is not None:
            await ev("trackers", self.id, kind, data)

    # ---- requests ----

    async def _login(self) -> None:
        now = time.time()
        if now - self.login_at < 30:
            return  # another request has just logged in
        if now < self.login_blocked:
            raise RuntimeError(f"login failed recently: {self.login_error}")
        login = getattr(self.drv, "login", None)
        acc = self.s.account
        if login is None or not acc.username or not acc.password:
            self.login_blocked = now + LOGIN_RETRY
            self.login_error = "the session is gone and there is nothing to log in with"
            self.health["login"] = "failed: " + self.login_error
            raise RuntimeError(self.login_error)
        await self.s.clear_cookies()
        try:
            await login(self.s)
        except Exception as error:  # a wrong password or a captcha won't fix itself: not again for a while
            self.login_blocked = now + LOGIN_RETRY
            self.login_error = str(error)
            self.health["login"] = "failed: " + self.login_error
            self.log.error("login failed: %s", error)
            await self.event("login", error=self.login_error)
            raise
        self.login_at = time.time()
        self.login_error = ""
        self.health["login"] = "ok"
        await self.s.save_cookies()
        self.log.info("logged in")
        await self.event("login")

    async def _with_login(self, fn):
        try:
            return await fn()
        except LoggedOut:
            await self._login()
            return await fn()

    async def _walked(self, fn):
        """A walk's request: a 429 pauses the tracker (Resting), doubling from 30 minutes to 6 hours while it keeps
        answering so; an answer or a failure noted for the panel; the session's cookies kept."""
        try:
            out = await self._with_login(fn)
        except Gated as error:
            if not self.gated():
                self.health["gated"] = str(error)
                self.health["gated_at"] = int(time.time())
                self.log.warning("stopped until a new cookie: %s", error)
                await self.save()
                await self.event("gated")
            raise Resting() from error
        except Exception as error:
            if is_429(error):
                if not self.resting():
                    self.pause_for = PAUSE_FIRST if not self.pause_for else min(self.pause_for * 2, PAUSE_MAX)
                    self.pause_until = time.time() + self.pause_for
                    self.log.warning("too many requests, pausing for %d min", self.pause_for // 60)
                    await self.save()
                    await self.event("pause", minutes=int(self.pause_for // 60))
                raise Resting() from error
            self.health["fails"] += 1
            self.health["errors"] += 1
            self.health["last_error"] = str(error) or type(error).__name__
            self.health["last_error_at"] = int(time.time())
            await self.save()
            if self.health["fails"] == 1:  # the first of a run of failures; its end is noted as recovered
                await self.event("error", error=self.health["last_error"])
            raise
        if self.health["fails"]:
            await self.event("recovered", fails=self.health["fails"])
        if str(self.health.get("login", "")).startswith("failed"):  # the session works after all (a cookie's)
            self.health["login"] = "ok"
            self.login_blocked = 0
        self.pause_for = 0
        self.health["fails"] = 0
        self.health["last_ok"] = int(time.time())
        await self.s.save_cookies()
        await self.save()
        return out

    async def newest(self) -> list[Release]:
        """The newest releases (its search with no words, in the index's categories)."""
        cats = self.site_cats() if self.info.site_cats else []
        return await self._walked(lambda: self.drv.search(self.s, "", cats))

    def hashable(self) -> bool:
        return (hasattr(self.drv, "hash_of") or hasattr(self.drv, "hash_page")) and self.hash_minute >= 0

    async def hash_of(self, ref: str) -> str | None:
        """A release's info hash from the tracker: "" its page has none (not yet: a topic not checked, a release
        closed to us), None the tracker says it is no more (Gone, a 404).

        A driver whose page holds several torrents (Ultradox: a film's qualities, a series' current torrent) has
        hash_page instead: the page's releases, all with their hashes, are kept, and the rows of that page's group
        (refs starting with it) the page no longer shows are dropped: a series' older torrent, replaced."""

        async def one() -> str | None:
            try:
                if not hasattr(self.drv, "hash_page"):
                    return await self.drv.hash_of(self.s, ref)
                rels, group = await self.drv.hash_page(self.s, ref)
                # the page's other torrents were on the tracker already, not just come: stored as the walk stores
                # (no date: first_seen 0), else a film's every quality would show among the new releases
                await self.keep(rels, walk=True)
                if group:
                    try:
                        await self.index.prune(self.id, group, [r.ref for r in rels])
                    except Exception as error:
                        raise IndexFailed(str(error)) from error
                return next((r.infohash for r in rels if r.ref == ref), None)
            except Gone:
                return None
            except HTTPError as error:
                if error.status in (404, 410):
                    return None
                raise

        return await self._walked(one)

    async def page(self, section: str, cursor: str) -> tuple[list[Release], str]:
        return await self._walked(lambda: self.drv.list(self.s, section, cursor))

    def skip(self, cursor: str) -> str | None:
        sk = getattr(self.drv, "skip", None)
        return sk(cursor) if sk else None

    def site_cats(self) -> list[str]:
        """The index's Newznab categories as the tracker's own, for filtering on the site."""
        want = set()
        for c in self.index_cats:
            want.add(c)
            if c < CUSTOM_BASE and c % 1000 == 0:
                want.update(range(c, c + 1000))
        out = {c.id for c in self.info.cats if c.newznab in want}
        return sorted(out, key=lambda x: int(x) if x.isdigit() else 0)

    # ---- what the table keeps ----

    def families(self) -> set[int]:
        return {c // 1000 for c in self.index_cats if c < CUSTOM_BASE}

    def keeps(self, cat: str, title: str) -> bool:
        """Films and series (an adult tracker's: its own sections), not books, music, games or software. A release of
        no known section (RuTor's search names none) is kept unless its title says it is a book or music."""
        if _game.search(title):
            return False
        if not cat:
            return not _non_video.search(title)
        fam = self.families()
        return any(n // 1000 in fam for n in self.cats.get(cat, []))

    async def keep(self, rels: list[Release], walk: bool = False) -> tuple[int, int]:
        """The releases into the table: how many it knew before, how many it got for the first time (walk: the
        catalog's walk brought them, so a new one with no date is an old one: Index.upsert_new)."""
        rels = [r for r in rels if self.keeps(r.cat, r.title)]
        try:
            known = await self.index.known(self.id, [r.ref for r in rels if r.ref])
            added = await self.index.upsert_new(self.id, rels, walk)
        except Exception as error:
            raise IndexFailed(str(error)) from error
        return known, len(added)
