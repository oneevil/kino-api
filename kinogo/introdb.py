"""IntroDB's open daily dump: ``python -m kinogo.introdb`` (worker introdb-dump).

IntroDB (introdb.app) publishes its markers as a dump made once a day and asks for it, not its API walked:
``manifest.json`` (generated_at, license, files with sha256), ``segments.csv.gz`` (a film's or an episode's intro,
recap, outro, post-credits: imdb_id, is_movie, season, episode, segment, start_ms, end_ms, confidence,
submission_count, updated_at) and ``segmentless.csv.gz`` (the parts people marked as absent). The manifest is
looked at every INTRODB_DUMP_HOURS; the files are taken only when it is new, checked by their sha256, and laid
into kg.introdb_segments whole (one transaction). kinoapi's introdb_app provider then answers from the table
(lib/introdb-dump.ts) instead of a request to IntroDB's API.

The data is under the ODbL 1.0: «Contains data from IntroDB (introdb.app), available under the ODbL.» A dump under
another license is not taken.
"""

from __future__ import annotations

import asyncio
import csv
import gzip
import hashlib
import io
import json
import logging
import os
import signal
import sys
import time
import urllib.request
from datetime import datetime
from typing import Any

import asyncpg

from .db import KV, connect

log = logging.getLogger("introdb")

BASE = os.environ.get("INTRODB_DUMP_URL", "https://data.introdb.app/latest/").rstrip("/") + "/"
EVERY = max(1, int(os.environ.get("INTRODB_DUMP_HOURS") or "6")) * 3600
KEY = "introdb/dump"
SEGMENTS = {"intro", "recap", "outro", "post-credits"}
MAX_BYTES = 256 << 20
COLUMNS = ["imdb_id", "season", "episode", "segment", "start_ms", "end_ms", "confidence", "submission_count",
           "updated_at"]


def get(name: str, limit: int = MAX_BYTES) -> bytes:
    req = urllib.request.Request(BASE + name, headers={"User-Agent": "kinoapi-introdb-dump"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        body = resp.read(limit + 1)
    if len(body) > limit:
        raise ValueError(f"{name}: over {limit} bytes")
    return body


def _int(value: str | None) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except ValueError:
        return None


def _time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def rows(segments: bytes, segmentless: bytes | None) -> list[tuple[Any, ...]]:
    """The dump's rows as kg.introdb_segments' (a film is season 0, episode 0; an absent part has no start)."""
    out: dict[tuple[str, int, int, str], tuple[Any, ...]] = {}

    def key(row: dict[str, str]) -> tuple[str, int, int, str] | None:
        imdb, segment = (row.get("imdb_id") or "").strip(), (row.get("segment") or "").strip()
        if not imdb.startswith("tt") or segment not in SEGMENTS:
            return None
        movie = row.get("is_movie") == "t"
        season, episode = (0, 0) if movie else (_int(row.get("season")), _int(row.get("episode")))
        if season is None or episode is None or season < 0 or episode < 0:
            return None
        return imdb, season, episode, segment

    for row in csv.DictReader(io.StringIO(gzip.decompress(segments).decode("utf-8"))):
        k = key(row)
        start = _int(row.get("start_ms"))
        if k is None or start is None or start < 0:
            continue
        end = _int(row.get("end_ms"))
        try:
            confidence = float(row["confidence"]) if row.get("confidence") else None
        except ValueError:
            confidence = None
        out[k] = (*k, start, end if end is None or end >= 0 else None, confidence, _int(row.get("submission_count")),
                  _time(row.get("updated_at")))
    if segmentless:
        for row in csv.DictReader(io.StringIO(gzip.decompress(segmentless).decode("utf-8"))):
            k = key(row)
            if k is not None and k not in out:
                out[k] = (*k, None, None, None, None, _time(row.get("updated_at")))
    return list(out.values())


async def once(pool: asyncpg.Pool, kv: KV) -> None:
    manifest = json.loads(get("manifest.json", 1 << 20))
    generated = str(manifest.get("generated_at") or "")
    if not generated:
        raise ValueError("manifest: no generated_at")
    state = await kv.get(KEY) or {}
    if state.get("generated") == generated:
        log.info("dump %s already laid (%s rows)", generated, state.get("rows"))
        return
    license_ = str(manifest.get("license") or "")
    if not license_.startswith("ODbL"):
        raise ValueError(f"manifest: license {license_!r}, not the ODbL: not taken")
    files = {f.get("name"): f for f in manifest.get("files") or []}
    body: dict[str, bytes] = {}
    for name in ("segments.csv.gz", "segmentless.csv.gz"):
        meta = files.get(name)
        if not meta:
            if name == "segments.csv.gz":
                raise ValueError("manifest: no segments.csv.gz")
            continue
        data = get(name)
        if hashlib.sha256(data).hexdigest() != meta.get("sha256"):
            raise ValueError(f"{name}: sha256 differs from the manifest's")
        body[name] = data
    t0 = time.time()
    records = rows(body["segments.csv.gz"], body.get("segmentless.csv.gz"))
    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute("DELETE FROM kg.introdb_segments")
            await conn.copy_records_to_table("introdb_segments", schema_name="kg", records=records, columns=COLUMNS)
    absent = sum(1 for r in records if r[4] is None)
    titles = len({r[0] for r in records})
    await kv.set(KEY, {"generated": generated, "rows": len(records), "absent": absent, "titles": titles,
                       "at": int(time.time())})
    summary = {"generated": generated, "rows": len(records), "absent": absent, "titles": titles,
               "seconds": round(time.time() - t0, 1)}
    log.info("laid IntroDB's dump: %s", json.dumps(summary))
    await kv.event("introdb", "dump", "introdb_dump", summary)


async def run(stop: asyncio.Event) -> None:
    pool = await connect(max_size=2)
    kv = KV(pool)
    log.info("IntroDB's dump from %s, every %d h", BASE, EVERY // 3600)
    try:
        while not stop.is_set():
            try:
                await once(pool, kv)
            except Exception as error:  # their site or our database failing: the same dump next time
                log.warning("dump: %s", error)
                await kv.event("introdb", "dump", "error", {"error": str(error)[:300]})
            try:
                await asyncio.wait_for(stop.wait(), EVERY)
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
