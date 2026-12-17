from __future__ import annotations

import asyncio
import json
import sys
import types
import unittest

_stub = False
try:
    import asyncpg  # noqa: F401
except ImportError:  # kinogo.db imports it; the queue's logic needs none of it
    sys.modules["asyncpg"] = types.ModuleType("asyncpg")
    _stub = True

from kinogo import inbox  # noqa: E402
from kinogo.probes import read  # noqa: E402

if _stub:  # the other tests see the environment as it is
    del sys.modules["asyncpg"]


class Refused(Exception):
    """As asyncpg's DataError: a value the database refuses."""

    sqlstate = "22003"


class Down(Exception):
    """The database failing (no SQLSTATE)."""


def body(h: str, channels=6) -> str:
    return json.dumps({
        "hash": h,
        "probe": {"streams": [{"codec_type": "audio", "codec_name": "ac3", "channels": channels}]},
        "files": [{"id": 1, "path": "a.mkv"}],
    })


class Conn:
    def __init__(self, db):
        self.db = db

    def transaction(self):
        db = self.db

        class T:
            async def __aenter__(self):
                db.pending = {"deleted": [], "published": [], "log": []}

            async def __aexit__(self, exc_type, exc, tb):
                if exc_type is None:
                    db.deleted += db.pending["deleted"]
                    db.published += db.pending["published"]
                    db.log += db.pending["log"]
                return False

        return T()

    async def fetch(self, sql, *args):
        return []

    async def fetchval(self, sql, probes, refs):
        if self.db.down:
            raise Down("connection lost")
        got = json.loads(probes)
        if any(p["hash"] in self.db.refuse for p in got):
            raise Refused("integer out of range")
        if any(p["hash"] in self.db.slow for p in got):
            raise Down("canceling statement due to statement timeout")
        self.db.pending["published"] += [p["hash"] for p in got]
        return len(got)

    async def executemany(self, sql, rows):
        if self.db.down:
            raise Down("connection lost")
        self.db.pending["log"] += rows

    async def execute(self, sql, *args):
        if "probe_inbox" in sql:
            self.db.pending["deleted"] += list(args[0])


class Pool:
    def __init__(self, rows, refuse=(), down=False, slow=()):
        self.rows, self.refuse, self.down, self.slow = rows, set(refuse), down, set(slow)
        self.deleted, self.published, self.log = [], [], []

    async def fetch(self, sql, limit):
        return [r for r in self.rows if r["id"] not in self.deleted][:limit]

    def acquire(self):
        pool = self

        class A:
            async def __aenter__(self):
                return Conn(pool)

            async def __aexit__(self, *a):
                return False

        return A()


def row(i: int, b: str) -> dict:
    return {"id": i, "user_id": 1, "at": 0, "body": b}


class InboxTest(unittest.TestCase):
    def test_a_refused_row_is_dropped_and_the_rest_published(self) -> None:
        good, bad = "a" * 40, "b" * 40
        pool = Pool([row(1, body(good)), row(2, body(bad)), row(3, "{not json")], refuse={bad})
        n, done = asyncio.run(inbox.page(pool))
        self.assertEqual((n, done), (3, 1))
        self.assertEqual(sorted(pool.deleted), [1, 2, 3])
        self.assertEqual(pool.published, [good])
        self.assertEqual([(h, ok) for _, _, h, ok, _ in pool.log if h], [(good, True)])

    def test_the_database_failing_keeps_the_queue(self) -> None:
        pool = Pool([row(1, body("c" * 40))], down=True)
        with self.assertRaises(inbox.PageFailed) as got:
            asyncio.run(inbox.page(pool))
        self.assertEqual(got.exception.first, 1)
        self.assertEqual(pool.deleted, [])
        # stubborn on a database that is down: still nothing lost
        with self.assertRaises(inbox.PageFailed):
            asyncio.run(inbox.page(pool, stubborn=True))
        self.assertEqual(pool.deleted, [])

    def test_a_page_failing_again_and_again_goes_row_by_row(self) -> None:
        good, slow = "e" * 40, "f" * 40
        pool = Pool([row(1, body(good)), row(2, body(slow))], slow={slow})
        with self.assertRaises(inbox.PageFailed):
            asyncio.run(inbox.page(pool))
        n, done = asyncio.run(inbox.page(pool, stubborn=True))
        self.assertEqual((n, done), (2, 1))
        self.assertEqual(sorted(pool.deleted), [1, 2])
        self.assertEqual(pool.published, [good])

    def test_run_turns_stubborn_after_repeated_failures(self) -> None:
        calls = []

        async def fake_page(pool, stubborn=False):
            calls.append(stubborn)
            if len(calls) <= inbox.FAIL_LIMIT:
                raise inbox.PageFailed(7, Down("timeout"))
            stop.set()
            return 1, 1

        async def fake_connect(**kw):
            class P:
                async def close(self):
                    pass
            return P()

        orig = (inbox.page, inbox.connect, inbox.IDLE)
        inbox.page, inbox.connect, inbox.IDLE = fake_page, fake_connect, 0
        try:
            stop = None

            async def go():
                nonlocal stop
                stop = asyncio.Event()
                await inbox.run(stop)

            asyncio.run(go())
        finally:
            inbox.page, inbox.connect, inbox.IDLE = orig
        self.assertEqual(calls, [False] * inbox.FAIL_LIMIT + [True])

    def test_a_parser_crash_is_a_row_not_fit(self) -> None:
        orig = inbox.read

        def boom(b):
            raise RuntimeError("parser bug")

        inbox.read = boom
        try:
            pool = Pool([row(1, body("d" * 40))])
            self.assertEqual(asyncio.run(inbox.page(pool)), (1, 0))
            self.assertEqual(pool.deleted, [1])
        finally:
            inbox.read = orig

    def test_out_of_range_numbers_are_zero(self) -> None:
        h = "e" * 40
        b = json.loads(body(h, channels=10**12))
        b["probe"]["format"] = {"duration": "1e300"}
        b["probe"]["streams"].append({"codec_type": "video", "codec_name": "h264", "width": "x", "height": 1e300})
        b["files"].append({"id": 10**20, "path": "s.srt"})
        p, _ = read(json.dumps(b))
        self.assertNotIn("channels", p["audio"][0])
        self.assertNotIn("duration", p)
        self.assertEqual(p["video"], "H264  0×0")
        self.assertEqual(p["subs"][0]["n"], 0)
        b["probe"]["streams"][0]["channels"] = "six"
        self.assertIsNotNone(read(json.dumps(b)))


if __name__ == "__main__":
    unittest.main()
