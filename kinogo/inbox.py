"""The tracks KinoGo servers handed in (probe_inbox, as they came): read with our parser (kinogo.probes), published
to the tracks' tables (kg.probes_publish), deleted from the queue. A few rows a page (a body is up to 4 MB), pages
while there are any, then a pause. A row that cannot be read, or whose values the database refuses, is dropped all
the same: it would never go, and the rows after it must."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import sys

from .db import connect
from .probes import read

log = logging.getLogger("inbox")

ROWS = 10  # a page's rows: 40 MB at most
IDLE = 60  # seconds between looks when the queue is empty


def bad_data(error: BaseException) -> bool:
    """A row's values were refused (SQLSTATE class 22 data exception, 23 constraint, or they would not encode), not
    the database failing: such a row is dropped instead of stalling the queue."""
    if isinstance(error, (ValueError, TypeError, OverflowError)):  # the values failed to encode on our side
        return True
    state = str(getattr(error, "sqlstate", "") or "")
    return state[:2] in ("22", "23")


def parse(row) -> tuple[dict, str] | None:
    """A row read by our parser; None: not fit, or the parser failed on it (it would fail every time)."""
    try:
        return read(row["body"])
    except Exception as error:  # noqa: BLE001 - a body is another server's data: nothing in it may stop the queue
        log.warning("inbox: row %s unreadable: %s", row["id"], error)
        return None


async def commit(pool, items: list[tuple]) -> int:
    """Publish the rows' probes, log them for the panel and delete them from the queue, in one transaction; the
    probes published. items: (row, read result or None)."""
    probes, refs, log_rows = [], {}, []
    for r, got in items:
        if got is None:
            log_rows.append((r["user_id"], r["at"], "", False))
            continue
        p, ref = got
        probes.append(p)
        if ref:
            refs[ref] = p["hash"]
        log_rows.append((r["user_id"], r["at"], p["hash"], True))
    done = 0
    async with pool.acquire() as conn:
        async with conn.transaction():
            hashes = [h for _, _, h, ok in log_rows if ok]
            known = {x["hash"] for x in await conn.fetch("SELECT hash FROM probes WHERE hash = ANY($1::text[])", hashes)}
            if probes:
                done = await conn.fetchval(
                    "SELECT kg.probes_publish($1::jsonb, $2::jsonb)",
                    json.dumps(probes, ensure_ascii=False, allow_nan=False),
                    json.dumps(refs),
                )
            # the panel's log: each row once (a hash sent twice in a page is fresh only the first time)
            seen: set[str] = set()
            entries = []
            for user, at, h, ok in log_rows:
                entries.append((user, at, h, ok, ok and h not in known and h not in seen))
                seen.add(h)
            await conn.executemany(
                "INSERT INTO kg.probe_log (user_id, at, hash, ok, fresh) VALUES ($1, $2, $3, $4, $5)", entries
            )
            await conn.execute("DELETE FROM kg.probe_log WHERE at < now() - interval '7 days'")
            # the rows read, by their ids (a row with a smaller id committed after the read is not lost)
            await conn.execute("DELETE FROM probe_inbox WHERE id = ANY($1::bigint[])", [r["id"] for r, _ in items])
    return done or 0


async def page(pool, stubborn: bool = False) -> tuple[int, int]:
    """One page: (rows read, probes published). A page the database refuses is published row by row, and a row it
    refuses on its own is dropped (logged as not fit): one bad row never stalls the queue.
    stubborn: the same page failed FAIL_LIMIT times in a row for another reason (a statement timeout on a huge
    body, say): it goes row by row at once, and a row that fails on its own for any reason is dropped."""
    rows = await pool.fetch("SELECT id, user_id, at, body::text AS body FROM probe_inbox ORDER BY id LIMIT $1", ROWS)
    if not rows:
        return 0, 0
    items = [(r, parse(r)) for r in rows]
    if not stubborn:
        try:
            return len(rows), await commit(pool, items)
        except Exception as error:  # noqa: BLE001 - sorted below: a refused value or the database failing
            if not bad_data(error):
                raise PageFailed(rows[0]["id"], error) from error
            log.warning("inbox: the page was refused (%s), publishing row by row", error)
    else:
        log.warning("inbox: page at row %s keeps failing, publishing row by row", rows[0]["id"])
    done = 0
    for r, got in items:
        try:
            done += await commit(pool, [(r, got)])
        except Exception as error:  # noqa: BLE001
            if got is None or not (bad_data(error) or stubborn):
                raise PageFailed(rows[0]["id"], error) from error
            log.warning("inbox: row %s dropped: %s", r["id"], error)
            try:
                await commit(pool, [(r, None)])
            except Exception as again:  # noqa: BLE001 - the database failing: the row stays in the queue
                raise PageFailed(rows[0]["id"], again) from again
    return len(rows), done


class PageFailed(Exception):
    """A page failed for a reason other than refused values: first is its first row's id."""

    def __init__(self, first: int, error: BaseException) -> None:
        super().__init__(str(error))
        self.first = first


FAIL_LIMIT = 3  # the same page failing this many times in a row: gone through row by row (stubborn)
BACKOFF_MAX = 600  # seconds: the longest pause after failures


async def run(stop: asyncio.Event) -> None:
    pool = await connect(max_size=2)
    failing_at, fails = None, 0  # the page that failed last (its first row) and how many times in a row
    try:
        while not stop.is_set():
            pause = IDLE
            try:
                n, done = await page(pool, stubborn=fails >= FAIL_LIMIT)
            except Exception as error:  # the database failing: the queue is kept, read again after the pause
                first = getattr(error, "first", None)
                fails = fails + 1 if first is not None and first == failing_at else 1
                failing_at = first
                pause = min(IDLE * 2 ** (fails - 1), BACKOFF_MAX)
                log.warning("inbox: %s (%d time(s) in a row; next look in %d s)", error, fails, pause)
                n = 0
            else:
                failing_at, fails = None, 0
                if n:
                    log.info("inbox: %d read, %d published", n, done)
            if n == ROWS:
                continue
            try:
                await asyncio.wait_for(stop.wait(), pause)
            except asyncio.TimeoutError:
                pass
    finally:
        await pool.close()


def main() -> int:
    logging.basicConfig(
        level=os.environ.get("KINOGO_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s [%(name)s] %(levelname)s %(message)s",
        stream=sys.stderr,
    )

    async def go() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        await run(stop)

    asyncio.run(go())
    return 0


if __name__ == "__main__":
    sys.exit(main())
