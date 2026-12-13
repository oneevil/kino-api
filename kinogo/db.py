"""The database: the pool from kinoapi's DB_* settings, and our small key-value state (kg_kv)."""

from __future__ import annotations

import json
import logging
import os
from typing import Any

import asyncpg

log = logging.getLogger("kinogo.db")


async def connect(min_size: int = 1, max_size: int = 4) -> asyncpg.Pool:
    return await asyncpg.create_pool(
        host=os.environ.get("DB_HOST", "db"),
        port=int(os.environ.get("DB_PORT", "5432")),
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        database=os.environ["DB_NAME"],
        min_size=min_size,
        max_size=max_size,
        command_timeout=120,
    )


class KV:
    """kg_kv: a JSON value by key."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self.pool = pool

    async def get(self, key: str) -> Any:
        raw = await self.pool.fetchval("SELECT value::text FROM kg_kv WHERE key = $1", key)
        return None if raw is None else json.loads(raw)

    async def set(self, key: str, value: Any) -> None:
        await self.pool.execute(
            """INSERT INTO kg_kv (key, value, updated_at) VALUES ($1, $2::jsonb, NOW())
ON CONFLICT (key) DO UPDATE SET value = excluded.value, updated_at = NOW()""",
            key,
            json.dumps(value, ensure_ascii=False),
        )

    async def delete(self, key: str) -> None:
        await self.pool.execute("DELETE FROM kg_kv WHERE key = $1", key)

    async def event(self, source: str, target: str, kind: str, data: dict[str, Any] | None = None) -> None:
        """A line of the panel's journal (kg_events). Failing to write it never stops the work."""
        try:
            await self.pool.execute(
                "INSERT INTO kg_events (source, target, kind, data) VALUES ($1, $2, $3, $4::jsonb)",
                source,
                target,
                kind,
                json.dumps(data or {}, ensure_ascii=False),
            )
        except Exception as error:
            log.warning("journal: %s", error)

    async def prune_events(self, days: int) -> None:
        try:
            await self.pool.execute("DELETE FROM kg_events WHERE at < NOW() - make_interval(days => $1)", days)
        except Exception as error:
            log.warning("journal: %s", error)
