"""The tracks KinoGo servers handed in (probe_inbox, as they came): read with our parser (kinogo.probes), published
to the tracks' tables (kg.probes_publish), deleted from the queue. A few rows a page (a body is up to 4 MB), pages
while there are any, then a pause. A row that cannot be read is dropped all the same: it would never read."""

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


async def page(pool) -> tuple[int, int]:
    """One page: (rows read, probes published)."""
    rows = await pool.fetch("SELECT id, user_id, at, body::text AS body FROM probe_inbox ORDER BY id LIMIT $1", ROWS)
    if not rows:
        return 0, 0
    probes, refs, log_rows = [], {}, []
    for r in rows:
        got = read(r["body"])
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
                    json.dumps(probes, ensure_ascii=False),
                    json.dumps(refs),
                )
            # the panel's log: each row once (a hash sent twice in a page is fresh only the first time)
            seen: set[str] = set()
            log = []
            for user, at, h, ok in log_rows:
                log.append((user, at, h, ok, ok and h not in known and h not in seen))
                seen.add(h)
            await conn.executemany(
                "INSERT INTO kg.probe_log (user_id, at, hash, ok, fresh) VALUES ($1, $2, $3, $4, $5)", log
            )
            await conn.execute("DELETE FROM kg.probe_log WHERE at < now() - interval '7 days'")
            # the rows read, by their ids (a row with a smaller id committed after the read is not lost)
            await conn.execute("DELETE FROM probe_inbox WHERE id = ANY($1::bigint[])", [r["id"] for r in rows])
    return len(rows), done or 0


async def run(stop: asyncio.Event) -> None:
    pool = await connect(max_size=2)
    try:
        while not stop.is_set():
            try:
                n, done = await page(pool)
            except Exception as error:  # the database failing: the queue is kept, read again after the pause
                log.warning("inbox: %s", error)
                n = 0
            else:
                if n:
                    log.info("inbox: %d read, %d published", n, done)
            if n == ROWS:
                continue
            try:
                await asyncio.wait_for(stop.wait(), IDLE)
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
