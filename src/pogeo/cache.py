from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from dataclasses import dataclass
from time import monotonic
from typing import Any

import orjson
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

from pogeo.auth import principal
from pogeo.catalog import Catalog
from pogeo.sql import PreparedQuery


@dataclass(frozen=True, slots=True)
class CacheStats:
    hits: int
    misses: int
    size: int
    max_items: int
    ttl_seconds: float


class TTLCache[K, V]:
    """Small bounded TTL cache optimized for event-loop-local use."""

    def __init__(self, *, max_items: int, ttl_seconds: float) -> None:
        if max_items < 1:
            raise ValueError("max_items must be positive")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive")
        self._max_items = max_items
        self._ttl_seconds = ttl_seconds
        self._values: OrderedDict[K, tuple[float, V]] = OrderedDict()
        self._hits = 0
        self._misses = 0

    def get(self, key: K) -> V | None:
        entry = self._values.get(key)
        if entry is None:
            self._misses += 1
            return None

        expires_at, value = entry
        if expires_at <= monotonic():
            del self._values[key]
            self._misses += 1
            return None

        self._values.move_to_end(key)
        self._hits += 1
        return value

    def set(self, key: K, value: V) -> None:
        self._values[key] = (monotonic() + self._ttl_seconds, value)
        self._values.move_to_end(key)
        while len(self._values) > self._max_items:
            self._values.popitem(last=False)

    def clear(self) -> None:
        self._values.clear()

    @property
    def stats(self) -> CacheStats:
        return CacheStats(
            hits=self._hits,
            misses=self._misses,
            size=len(self._values),
            max_items=self._max_items,
            ttl_seconds=self._ttl_seconds,
        )


class QueryCache:
    """Redis is optional. Bypass it on failure, never switch to stale local entries."""

    def __init__(
        self,
        url: str,
        namespace: str,
        catalog: Catalog,
        issuer: str,
        maximum: int,
        tile_ttl: float,
        result_ttl: float,
    ) -> None:
        self.redis = (
            Redis.from_url(
                url, socket_connect_timeout=1, socket_timeout=1, retry=Retry(NoBackoff(), 0)
            )
            if url
            else None
        )
        self.local: TTLCache[str, bytes] = TTLCache(max_items=maximum, ttl_seconds=tile_ttl)
        self.ttl = {"tile": tile_ttl, "result": result_ttl}
        self.hits = {"tile": 0, "result": 0}
        self.misses = self.hits.copy()
        self.errors = 0
        self.prefix = hashlib.sha256(
            orjson.dumps([namespace, issuer, [c.model_dump(mode="json") for c in catalog.list()]])
        ).hexdigest()

    def key(self, query: PreparedQuery, generation: int) -> str:
        data = json.dumps(
            [vars(principal.get()), generation, query.sql, query.parameters], allow_nan=False
        ).encode()
        return f"pogeo:v1:{self.prefix}:{hashlib.sha256(data).hexdigest()}"

    async def get(self, kind: str, key: str) -> bytes | None:
        value = None
        if self.redis:
            try:
                value = await self.redis.get(key)
            except RedisError:
                self.errors += 1
        elif kind == "tile":
            value = self.local.get(key)
        if isinstance(value, str):
            value = None
        (self.misses if value is None else self.hits)[kind] += 1
        return value

    async def put(self, kind: str, key: str, value: bytes) -> None:
        if self.redis:
            try:
                await self.redis.set(key, value, px=max(1, int(1000 * self.ttl[kind])))
            except RedisError:
                self.errors += 1
        elif kind == "tile":
            self.local.set(key, value)

    async def close(self) -> None:
        if self.redis:
            await self.redis.aclose()

    def stats(self, kind: str) -> dict[str, Any]:
        hits, misses = self.hits[kind], self.misses[kind]
        backend = "redis" if self.redis else ("local" if kind == "tile" else "disabled")
        stats = {
            "backend": backend,
            "ttlSeconds": self.ttl[kind],
            "hits": hits,
            "misses": misses,
            "hitRate": round(hits / (hits + misses), 4) if hits + misses else 0.0,
        }
        if backend == "local":
            stats.update(size=self.local.stats.size, maxItems=self.local.stats.max_items)
        return stats
