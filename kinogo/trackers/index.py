"""Our copy of the trackers' catalogs: the releases table, filled by the walk.

What a source does not know does not erase what we know: an empty magnet, category, size or date keeps the stored
one (search pages of some sites lack categories, forum listings lack dates). Nothing private goes in: a magnet is
kept bare (its info hash and name), its info hash in a column of its own.
"""

from __future__ import annotations

import json
import time

import asyncpg

from .base import Release
from .magnet import bare_magnet, magnet_hash

CHUNK = 500  # rows a statement
NO_HASH = "no hash on the page"  # kg.hash_miss's why: the page has none yet (asked again in 30 days)
GONE = "gone from the tracker"  # kg.hash_miss's why for a release dropped: the tracker says it is no more
OLD = 2 * 86400  # a release dated on its tracker before this is not new, though new to the table

_UPSERT = """INSERT INTO releases
  (tracker, ref, title, search, details, magnet, infohash, cat, size, seeders, leechers, grabs, date, extra,
   first_seen, updated)
SELECT * FROM unnest($1::text[], $2::text[], $3::text[], $4::text[], $5::text[], $6::text[], $7::text[], $8::text[],
  $9::bigint[], $10::int[], $11::int[], $12::int[], $13::bigint[], $14::text[], $15::bigint[], $16::bigint[])
  AS u(tracker, ref, title, search, details, magnet, infohash, cat, size, seeders, leechers, grabs, date, extra,
       first_seen, updated)
-- a release dropped for having no hash on its page stays out for DROP_DAYS (then it may come again and be asked anew)
WHERE NOT EXISTS (SELECT 1 FROM kg.hash_miss m WHERE m.tracker = u.tracker AND m.ref = u.ref
                    AND m.why = '""" + GONE + """' AND m.at > now() - interval '30 days')
ON CONFLICT (tracker, ref) DO UPDATE SET
  title    = excluded.title,
  search   = excluded.search,
  details  = CASE WHEN excluded.details  <> '' THEN excluded.details  ELSE releases.details  END,
  magnet   = CASE WHEN excluded.magnet   <> '' THEN excluded.magnet   ELSE releases.magnet   END,
  infohash = CASE WHEN excluded.infohash <> '' THEN excluded.infohash ELSE releases.infohash END,
  cat      = CASE WHEN excluded.cat      <> '' THEN excluded.cat      ELSE releases.cat      END,
  size     = CASE WHEN excluded.size > 0 THEN excluded.size ELSE releases.size END,
  seeders  = excluded.seeders,
  leechers = excluded.leechers,
  grabs    = GREATEST(excluded.grabs, releases.grabs),
  date     = CASE WHEN excluded.date > 0 THEN excluded.date ELSE releases.date END,
  -- a source's extra merged into the kept one key by key (one giving only some keys keeps the others)
  extra    = CASE WHEN excluded.extra = '' THEN releases.extra
    WHEN releases.extra IS JSON OBJECT AND excluded.extra IS JSON OBJECT
      THEN (releases.extra::jsonb || excluded.extra::jsonb)::text
    ELSE excluded.extra END,
  updated  = excluded.updated
  -- first_seen stays: set once, when the row comes
RETURNING ref, xmax = 0"""


def first_seen(date: int, now: int, walk: bool) -> int:
    """A new row's first_seen: its tracker's date when older than OLD, 0 when the walk brought it undated, else now."""
    if 0 < date < now - OLD:
        return date
    if walk and not date:
        return 0
    return now


def search_text(s: str) -> str:
    """A title normalised for the search column: lower case, ё -> е."""
    return s.lower().replace("ё", "е")


class Index:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self.pool = pool

    async def upsert_new(self, tracker: str, rels: list[Release], walk: bool = False) -> list[Release]:
        """Releases stored; the ones the table had not held before. A new row's first_seen (what the panel's new
        releases go by) is now, but for an old release the walk or a fresh page brought: its tracker's date when
        that is older than OLD; 0 (not known) when the walk of the catalog brought it with no date (new ones come
        by the fresh pages)."""
        by_ref: dict[str, Release] = {}
        for r in rels:
            if r.ref and r.title:
                by_ref[r.ref] = r  # one row a ref: a statement may not update a row twice
        rows = list(by_ref.values())
        now = int(time.time())
        added: list[Release] = []
        for i in range(0, len(rows), CHUNK):
            chunk = rows[i : i + CHUNK]
            cols: list[list] = [[] for _ in range(16)]
            for r in chunk:
                h = r.infohash or magnet_hash(r.magnet)
                date = int(r.date.timestamp()) if r.date else 0
                seen = first_seen(date, now, walk)
                vals = (
                    tracker, r.ref, r.title, search_text(r.title), r.details, bare_magnet(r.magnet), h.lower(),
                    r.cat, r.size, r.seeders, r.leechers, r.grabs,
                    date,
                    json.dumps(r.extra, ensure_ascii=False, sort_keys=True) if r.extra else "",
                    seen, now,
                )
                for col, v in zip(cols, vals):
                    col.append(v)
            result = await self.pool.fetch(_UPSERT, *cols)
            fresh = {row[0] for row in result if row[1]}
            added.extend(r for r in chunk if r.ref in fresh)
        return added

    async def known(self, tracker: str, refs: list[str]) -> int:
        if not refs:
            return 0
        return await self.pool.fetchval(
            "SELECT count(*) FROM releases WHERE tracker = $1 AND ref = ANY($2)", tracker, refs
        )

    # ---- the hash step: releases with no info hash, the newest first ----

    async def next_unhashed(self, tracker: str) -> str | None:
        """The newest release of the tracker with no info hash, but those its page gave none for lately."""
        return await self.pool.fetchval(
            """SELECT r.ref FROM releases r
                WHERE r.tracker = $1 AND r.infohash = ''
                  AND NOT EXISTS (SELECT 1 FROM kg.hash_miss m WHERE m.tracker = r.tracker AND m.ref = r.ref
                                     AND m.at > now() - interval '30 days')
                ORDER BY r.first_seen DESC LIMIT 1""",
            tracker,
        )

    async def set_hash(self, tracker: str, ref: str, h: str) -> None:
        await self.pool.execute(
            """UPDATE releases SET infohash = $3,
                      magnet = CASE WHEN magnet = '' THEN 'magnet:?xt=urn:btih:' || $3 ELSE magnet END
                WHERE tracker = $1 AND ref = $2 AND infohash = ''""",
            tracker, ref, h,
        )
        await self.pool.execute("DELETE FROM kg.hash_miss WHERE tracker = $1 AND ref = $2", tracker, ref)

    async def hash_miss(self, tracker: str, ref: str, why: str) -> None:
        """No hash for the release: its page failing (why: the error) or with none yet (NO_HASH): asked again in 30
        days. The tracker saying it is no more (GONE): no use to a KinoGo server, the row is dropped and the walk
        does not bring it back for 30 days."""
        async with self.pool.acquire() as con, con.transaction():
            await con.execute(
                """INSERT INTO kg.hash_miss (tracker, ref, why) VALUES ($1, $2, $3)
                   ON CONFLICT (tracker, ref) DO UPDATE SET at = now(), why = excluded.why""",
                tracker, ref, why[:200],
            )
            if why == GONE:
                await con.execute("DELETE FROM releases WHERE tracker = $1 AND ref = $2", tracker, ref)

    async def prune(self, tracker: str, group: str, keep: list[str]) -> int:
        """The rows of a page's group (refs starting with group) but the ones it shows now: dropped (how many)."""
        like = group.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        out = await self.pool.execute(
            "DELETE FROM releases WHERE tracker = $1 AND ref LIKE $2 AND NOT (ref = ANY($3::text[]))",
            tracker, like, keep,
        )
        return int(out.split()[-1]) if out else 0

    async def has(self, tracker: str) -> bool:
        return bool(await self.pool.fetchval("SELECT 1 FROM releases WHERE tracker = $1 LIMIT 1", tracker))

    async def counts(self) -> dict[str, int]:
        """Releases a tracker, counted exactly (a scan of the whole table: for a status page now and then)."""
        rows = await self.pool.fetch("SELECT tracker, count(*) FROM releases GROUP BY tracker")
        return {r[0]: r[1] for r in rows}
