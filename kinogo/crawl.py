"""The trackers' catalog walk, gentle: each tracker's newest releases every quarter of an hour, and its catalog's
sections page by page at a few pages a minute (a full walk takes weeks and goes once: the fresh pages and the
catch-up keep the table current after it; cycle_days set, it starts over that long after it ends, only the newest
pages deep). A 429 pauses a tracker; the same page after the pause.

The catch-up: a fresh page with none of its releases known means more came out than a page holds: the sections are
paged from the newest down to the first known release, in the walk's place (no requests beyond the walk's).

Settings: the ``trackers`` section of config/kino.yml (reread while running); the worker itself is switched on as
``workers.trackers-crawl``. State: kg_kv (crawl/<id>, catchup/<id>, trackers/…), the same shape as kino-db's, so a
walk moved from there goes on where it stood.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import signal
import sys
import time
import traceback
from dataclasses import asdict, dataclass, field
from typing import Any

from .db import KV, connect
from .trackers import DRIVERS
from .trackers.base import IndexFailed, Release, Resting
from .trackers.index import GONE, NO_HASH, Index
from .trackers.tracker import DEFAULT_INDEX_CATS, Tracker

log = logging.getLogger("crawl")

CATCH_UP_PAGES = 20  # a section's pages at most (a quarter of an hour's releases are one or two)
INDEX_REST = 60  # the database failing, not the site: back soon to the same page
STEP_TIMEOUT = 120
CONFIG_EVERY = 15
EVENTS_DAYS = 90  # the panel's journal keeps the walk's events so long


@dataclass
class Pace:
    walk_minute: int = 6  # catalog pages a minute per tracker (a tracker's req_minute over it)
    fresh_minutes: int = 15  # the newest releases every
    cycle_days: int = 0  # a finished walk starts over after; 0 never (the walk goes once)
    repeat_pages: int = 50  # pages a section of the walks after the first full one
    max_pages: int = 0  # pages a section at most (0 all)
    hash_minute: int = 4  # the hash step: release pages a minute per tracker (a tracker's hash_minute over it)

    @classmethod
    def of(cls, raw: Any) -> "Pace":
        p = cls()
        if isinstance(raw, dict):
            for k in asdict(p):
                v = raw.get(k)
                if isinstance(v, int) and v >= 0:
                    setattr(p, k, v)
        p.walk_minute = p.walk_minute or 6
        p.fresh_minutes = p.fresh_minutes or 15
        p.repeat_pages = p.repeat_pages or 50
        p.hash_minute = p.hash_minute or 4
        return p


@dataclass
class WalkState:
    cycle: int = 0  # unix start of the running cycle; 0 idle
    pos: int = 0  # section index
    cursor: str = ""  # position inside the section
    pages: int = 0  # pages done in the section
    fails: int = 0  # failures in a row at cursor
    finished: int = 0  # unix end of the last full cycle
    stored: int = 0  # releases stored in the running cycle
    sections: int = 0  # sections in the cycle
    last: str = ""  # the last page's signature: one repeated is the section's end
    rest: int = 0  # no step before it (unix): the tracker failing
    section: str = ""  # the section at pos, by name: found again when the list moves
    seen: list[str] | None = None  # the sections walked whole in a finished cycle
    sec_stored: int = 0  # releases stored in the section at pos

    @classmethod
    def of(cls, raw: Any) -> "WalkState":
        st = cls()
        if isinstance(raw, dict):
            for k in asdict(st):
                if k in raw and raw[k] is not None:
                    setattr(st, k, raw[k])
        return st


@dataclass
class CatchUpState:
    pos: int = 0
    cursor: str = ""
    pages: int = 0
    stored: int = 0
    since: int = 0
    fails: int = 0
    down: int = 0  # sections dropped on failures in a row: the tracker failing, not a page
    rest: int = 0


def rest_for(fails: int) -> int:
    """The tracker failing on a page and on its section's first: a pause doubling from 15 minutes up to 6 hours."""
    d = 15 * 60
    i = 3
    while i < fails and d < 6 * 3600:
        d *= 2
        i += 1
    return min(d, 6 * 3600)


def page_sig(rels: list[Release]) -> str:
    """A page's releases as one string: two pages alike, the same page (a site past its end gives its last again)."""
    if not rels:
        return ""
    h = hashlib.sha1()
    for r in rels:
        h.update((r.ref + "\n").encode())
    return h.hexdigest()[:16]


def skip_cursor(cursor: str) -> str:
    """Past a failing page: the next page number, or the end of the section."""
    if cursor.isdigit():
        return str(int(cursor) + 1)
    return "1" if cursor == "" else ""


class Crawl:
    def __init__(self, kv: KV, index: Index) -> None:
        self.kv = kv
        self.index = index
        self.pace = Pace()
        self.trackers: dict[str, Tracker] = {}
        self.hash_fails: dict[str, tuple[str, int]] = {}  # a tracker's ref failing the hash step, times in a row
        self.cfg_sig = ""
        self.last: dict[str, float] = {}
        self.running: set[str] = set()
        self.tasks: set[asyncio.Task] = set()

    # ---- settings ----

    def settings(self) -> dict[str, Any]:
        from kino_config import load_config  # kinoapi's own reader: ${VAR} filled from the environment

        cfg = load_config()
        section = cfg.section("trackers") if cfg is not None else {}
        return dict(section) if isinstance(section, dict) else {}

    async def configure(self) -> None:
        """The trackers from the config; a tracker whose settings changed is made again (its state is kept)."""
        try:
            section = self.settings()
        except Exception as error:  # a typo in the file keeps the walk on its last settings
            log.warning("config: %s; keeping the previous settings", error)
            return
        sig = repr(sorted(section.items(), key=lambda kv: kv[0]))
        if sig == self.cfg_sig:
            return
        self.cfg_sig = sig
        self.pace = Pace.of(section.get("walk"))
        cats = section.get("index_cats") or DEFAULT_INDEX_CATS
        sites = section.get("sites") or {}
        flare = str(section.get("flaresolverr") or "")
        fresh: dict[str, Tracker] = {}
        for tid, drv in DRIVERS.items():
            tcfg = sites.get(tid)
            if not isinstance(tcfg, dict):
                continue  # only the trackers named in the config are walked
            old = self.trackers.get(tid)
            if old is not None and old.cfg == tcfg and old.s.flaresolverr == flare and old.index_cats == (
                tcfg.get("index_cats") or cats
            ):
                fresh[tid] = old
                continue
            t = Tracker(drv, tcfg, index=self.index, store=self.kv, flaresolverr=flare, index_cats=list(cats))
            await t.load()
            if old is not None:
                await old.s.close()
            fresh[tid] = t
        for tid, old in self.trackers.items():
            if tid not in fresh:
                await old.s.close()
        self.trackers = fresh
        log.info("trackers: %s", ", ".join(f"{t}{'' if x.enabled() else ' (off)'}" for t, x in fresh.items()) or "-")

    # ---- the clock ----

    def due(self, name: str, now: float, stagger: float, every: float, fn) -> None:
        """fn run when every has passed since its last run (the first one after stagger), never twice at once."""
        last = self.last.setdefault(name, now + stagger - every)
        if name in self.running or now - last < every:
            return
        self.last[name] = now
        self.running.add(name)

        async def run() -> None:
            try:
                await asyncio.wait_for(fn(), STEP_TIMEOUT)
            except Resting:
                pass
            except asyncio.CancelledError:
                raise
            except Exception as error:  # a page the parser did not expect fails that step, not the walk
                log.warning("%s: %s", name, error or type(error).__name__)
                if not isinstance(error, (IndexFailed, asyncio.TimeoutError)) and log.isEnabledFor(logging.DEBUG):
                    log.debug("%s", traceback.format_exc())
            finally:
                self.running.discard(name)

        task = asyncio.create_task(run())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def tick(self, now: float) -> None:
        for i, t in enumerate(self.trackers.values()):
            if not t.walkable():
                continue
            stagger = i * 20
            fresh = t.fresh_minutes or self.pace.fresh_minutes
            self.due(f"fresh/{t.id}", now, stagger, fresh * 60, lambda t=t: self.fresh(t))
            if t.sections() is not None:
                every = t.page_minutes * 60 if t.page_minutes else 60 / (t.req_minute or self.pace.walk_minute)
                self.due(f"walk/{t.id}", now, stagger, every, lambda t=t: self.walk(t))
            if t.hashable():
                every = 60 / (t.hash_minute or self.pace.hash_minute)
                self.due(f"hash/{t.id}", now, stagger + 10, every, lambda t=t: self.hashes(t))

    async def note(self, name: str, start: float, seen: int, new: int, err: BaseException | None) -> None:
        """A step's outcome for the panel."""
        d = {"at": int(time.time()), "ms": int((time.monotonic() - start) * 1000), "seen": seen, "new": new}
        if err is not None:
            d["err"] = str(err) or type(err).__name__
        await self.kv.set(f"trackers/step/{name}", d)

    # ---- steps ----

    async def fresh(self, t: Tracker) -> None:
        """The newest releases into the table; none of them known (a table holding the tracker already): the
        catch-up starts."""
        start = time.monotonic()
        had = await self.index.has(t.id)
        try:
            rels = await t.newest()
        except Resting:
            raise
        except Exception as error:
            await self.note(f"fresh/{t.id}", start, 0, 0, error)
            raise
        try:
            known, added = await t.keep(rels)
        except IndexFailed as error:
            await self.note(f"fresh/{t.id}", start, len(rels), 0, error)
            raise
        await self.note(f"fresh/{t.id}", start, len(rels), added, None)
        # a driver whose fresh step gives only what it has not given before (LostFilm's): none known is no sign of more
        if t.sections() and had and rels and known == 0 and not getattr(t.drv, "fresh_new_only", False):
            if await self.kv.get(f"catchup/{t.id}") is None:
                await self.kv.set(f"catchup/{t.id}", asdict(CatchUpState(since=int(time.time()))))
                t.log.info("catch-up: more releases than a fresh page, the sections paged down to the known ones")
                await t.event("catchup")

    async def walk(self, t: Tracker) -> None:
        """One step of the catalog walk: one page of one section (the catch-up's when it runs)."""
        sections = t.sections() or []
        if not sections:
            return
        key = f"crawl/{t.id}"
        st = WalkState.of(await self.kv.get(key))
        now = int(time.time())
        if now < st.rest:
            return  # the tracker failing: resting (the catch-up too)
        if await self.catch_up(t, sections):
            return

        async def save() -> None:
            st.section = sections[st.pos] if 0 <= st.pos < len(sections) else ""
            await self.kv.set(key, asdict(st))

        if st.cycle:
            if st.section and st.section in sections:
                i = sections.index(st.section)
                if i != st.pos or st.sections != len(sections):
                    t.log.info("sections changed, the walk goes on at its section %s (was %d, now %d)",
                               st.section, st.pos, i)
                    st.pos, st.sections = i, len(sections)
            elif st.sections != len(sections) or st.section:
                t.log.info("sections changed, the walk starts over (was %d, now %d)", st.sections, len(sections))
                st = WalkState(finished=st.finished, seen=st.seen)
        seen = set(st.seen or [])
        unseen = sum(1 for x in sections if x not in seen)
        if not st.cycle:
            resting = self.pace.cycle_days <= 0 or now - st.finished < self.pace.cycle_days * 86400
            if st.finished and st.seen is None:  # finished before the sections were noted: all of them seen
                st.seen = list(sections)
                await save()
                return
            if st.finished and resting and unseen == 0:
                return
            st = WalkState(cycle=now, finished=st.finished, sections=len(sections), seen=st.seen)
            t.log.info("new cycle: %d sections, %d new", len(sections), unseen)
            await t.event("cycle", sections=len(sections), new=unseen)
        if st.pos >= len(sections):
            t.log.info("cycle done: %d stored in %d h", st.stored, (now - st.cycle) // 3600)
            await t.event("cycle_done", stored=st.stored, hours=(now - st.cycle) // 3600)
            await self.kv.set(key, asdict(WalkState(finished=now, seen=list(sections))))
            return
        section = sections[st.pos]
        # a section a finished walk went through: skipped when the walks go once and only new sections are due
        if st.finished and section in seen and self.pace.cycle_days <= 0:
            st.pos, st.cursor, st.pages, st.last = st.pos + 1, "", 0, ""
            await save()
            return
        start = time.monotonic()
        err: BaseException | None = None
        rels: list[Release] = []
        nxt = ""
        added = 0
        try:
            rels, nxt = await t.page(section, st.cursor)
        except Resting:
            raise  # the same page after the pause, not skipped
        except Exception as error:
            err = error
        if err is None:
            try:
                _, added = await t.keep(rels, walk=True)
            except IndexFailed as error:
                err = error
        await self.note(f"walk/{t.id}", start, len(rels), added, err)
        if isinstance(err, IndexFailed):
            st.rest = int(time.time()) + INDEX_REST  # the database, not the site: the same page soon
            await save()
            raise err
        if err is not None:
            st.fails += 1
            if st.fails < 3:
                await save()
                raise err
            # three times in a row: the tracker failing (down, blocking, its login gone) or this page broken, told
            # by the section's first page: failing too, the walk rests and comes back to this page; it opening, the
            # page is skipped
            if st.cursor:
                try:
                    await t.page(section, "")
                except Exception:
                    st.rest = int(time.time()) + rest_for(st.fails)
                    t.log.warning("the tracker failing at %s/%s, resting %d min: %s", section, st.cursor,
                                  rest_for(st.fails) // 60, err)
                    await t.event("failing", section=section, cursor=st.cursor, minutes=rest_for(st.fails) // 60,
                                  error=str(err) or type(err).__name__)
                    await save()
                    raise err
            elif st.fails < 6:  # the first page itself: the tracker failing more likely than the page
                st.rest = int(time.time()) + rest_for(st.fails)
                await save()
                raise err
            t.log.warning("page skipped: %s/%s: %s", section, st.cursor, err)
            await t.event("skipped", section=section, cursor=st.cursor, error=str(err) or type(err).__name__)
            own = t.skip(st.cursor)
            nxt = own if own is not None else skip_cursor(st.cursor)
        else:
            st.stored += added
            st.sec_stored += added
            sig = page_sig(rels)
            if sig and sig == st.last:
                nxt = ""  # the same page as the one before: the section is over
            else:
                st.last = sig
        st.fails, st.rest = 0, 0
        st.pages += 1
        limit = self.pace.max_pages
        if st.finished and section in seen and (limit == 0 or self.pace.repeat_pages < limit):
            limit = self.pace.repeat_pages  # a walk after a full one: the newest pages of each section
        if not nxt or (limit and st.pages >= limit):
            await t.event("section", section=section, n=st.pos + 1, of=len(sections), pages=st.pages,
                          stored=st.sec_stored)
            st.pos, st.cursor, st.pages, st.last, st.sec_stored = st.pos + 1, "", 0, "", 0
        else:
            st.cursor = nxt
        await save()

    async def hashes(self, t: Tracker) -> None:
        """One release's info hash: the newest release with none, from its page or its .torrent. A page with none
        (gone, no magnet) is noted and asked again in a month; one failing three times in a row so too."""
        try:
            ref = await self.index.next_unhashed(t.id)
        except Exception as error:
            raise IndexFailed(str(error)) from error
        if not ref:
            return
        start = time.monotonic()
        try:
            h = await t.hash_of(ref)
        except Resting:
            raise
        except Exception as error:
            last, n = self.hash_fails.get(t.id, ("", 0))
            n = n + 1 if last == ref else 1
            self.hash_fails[t.id] = (ref, n)
            await self.note(f"hash/{t.id}", start, 1, 0, error)
            if n >= 3:
                self.hash_fails.pop(t.id, None)
                await self.index.hash_miss(t.id, ref, str(error) or type(error).__name__)
            raise
        self.hash_fails.pop(t.id, None)
        if h:
            await self.index.set_hash(t.id, ref, h)
        elif h is None:  # the tracker says it is no more: dropped
            await self.index.hash_miss(t.id, ref, GONE)
        else:
            await self.index.hash_miss(t.id, ref, NO_HASH)
        await self.note(f"hash/{t.id}", start, 1, 1 if h else 0, None)

    async def catch_up(self, t: Tracker, sections: list[str]) -> bool:
        """One page of the catch-up when it runs (True: it did, the walk's step is taken)."""
        key = f"catchup/{t.id}"
        raw = await self.kv.get(key)
        if raw is None:
            return False
        st = CatchUpState(**{k: v for k, v in raw.items() if k in CatchUpState.__dataclass_fields__})
        if st.pos >= len(sections):
            await self.kv.delete(key)
            t.log.info("catch-up done: %d stored in %d min", st.stored, (int(time.time()) - st.since) // 60)
            await t.event("catchup_done", stored=st.stored, minutes=(int(time.time()) - st.since) // 60)
            return True
        if time.time() < st.rest:
            return True
        err: BaseException | None = None
        rels: list[Release] = []
        nxt = ""
        known = added = 0
        try:
            rels, nxt = await t.page(sections[st.pos], st.cursor)
        except Resting:
            raise
        except Exception as error:
            err = error
        if err is None:
            known, added = await t.keep(rels)  # IndexFailed: the same page next time, the section kept
        if err is not None and st.fails < 2:
            st.fails += 1
            await self.kv.set(key, asdict(st))
            raise err
        st.fails = 0
        st.pages += 1
        if err is None:
            st.stored += added
            st.down, st.rest = 0, 0
        else:
            st.down += 1
            st.rest = int(time.time()) + rest_for(st.down + 2)
            t.log.warning("catch-up: page skipped, resting: %s: %s", sections[st.pos], err)
            await t.event("skipped", section=sections[st.pos], catchup=True, error=str(err) or type(err).__name__)
        if err is not None or known > 0 or not nxt or not rels or st.pages >= CATCH_UP_PAGES:
            st.pos, st.cursor, st.pages = st.pos + 1, "", 0
        else:
            st.cursor = nxt
        await self.kv.set(key, asdict(st))
        return True

    # ---- the loop ----

    async def run(self, stop: asyncio.Event) -> None:
        next_config = next_prune = 0.0
        while not stop.is_set():
            now = time.time()
            if now >= next_config:
                await self.configure()
                next_config = now + CONFIG_EVERY
            if now >= next_prune:
                prune = getattr(self.kv, "prune_events", None)
                if prune is not None:
                    await prune(EVENTS_DAYS)
                next_prune = now + 86400
            self.tick(now)
            try:
                await asyncio.wait_for(stop.wait(), 1)
            except asyncio.TimeoutError:
                pass
        for task in list(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        for t in self.trackers.values():
            await t.s.close()


async def once(tracker_id: str, section: str, cursor: str) -> None:
    """One page of a tracker printed, nothing stored: a driver checked by hand (python -m kinogo.crawl --page …)."""
    pool = await connect(max_size=2)
    kv = KV(pool)
    c = Crawl(kv, Index(pool))
    await c.configure()
    t = c.trackers.get(tracker_id)
    if t is None:
        t = Tracker(DRIVERS[tracker_id], {}, index=c.index, store=kv, flaresolverr="", index_cats=DEFAULT_INDEX_CATS)
    try:
        if section == "fresh":
            rels, nxt = await t.newest(), ""
        else:
            rels, nxt = await t.page(section or (t.sections() or [""])[0], cursor)
    finally:
        await t.s.close()
        await pool.close()
    for r in rels[:5]:
        print(r)
    print(f"{len(rels)} releases, next {nxt!r}, sections {len(t.sections() or [])}")


async def main_async() -> int:
    pool = await connect()
    crawl = Crawl(KV(pool), Index(pool))
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    log.info("trackers' walk started")
    try:
        await crawl.run(stop)
    finally:
        await pool.close()
    log.info("trackers' walk stopped")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    logging.basicConfig(
        level=os.environ.get("KINOGO_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s [%(name)s] %(levelname)s %(message)s",
        stream=sys.stderr,
    )
    if args[:1] == ["--page"]:
        rest = args[1:] + ["", "", ""]
        asyncio.run(once(rest[0], rest[1], rest[2]))
        return 0
    return asyncio.run(main_async())


if __name__ == "__main__":
    sys.exit(main())
