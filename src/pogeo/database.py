from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

import asyncpg

from pogeo.auth import principal


class Database:
    def __init__(
        self,
        dsn: str,
        *,
        min_size: int = 2,
        max_size: int = 20,
        statement_timeout_ms: int = 15_000,
        connect_timeout_seconds: float = 10.0,
        max_queries_per_connection: int = 50_000,
        max_idle_seconds: float = 300.0,
    ) -> None:
        self._dsn = dsn
        self._min_size = min_size
        self._max_size = max_size
        self._statement_timeout_ms = statement_timeout_ms
        self._connect_timeout_seconds = connect_timeout_seconds
        self._max_queries_per_connection = max_queries_per_connection
        self._max_idle_seconds = max_idle_seconds
        self._pool: asyncpg.Pool | None = None

    async def connect(self) -> None:
        if self._pool is None:
            self._pool = await asyncpg.create_pool(
                dsn=self._dsn,
                min_size=self._min_size,
                max_size=self._max_size,
                timeout=self._connect_timeout_seconds,
                command_timeout=self._statement_timeout_ms / 1000,
                max_queries=self._max_queries_per_connection,
                max_inactive_connection_lifetime=self._max_idle_seconds,
                statement_cache_size=1024,
                server_settings={
                    "application_name": "pogeo",
                    "statement_timeout": str(self._statement_timeout_ms),
                    "jit": "off",
                },
            )

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    def _require_pool(self) -> asyncpg.Pool:
        if self._pool is None:
            raise RuntimeError("Database pool is not initialized")
        return self._pool

    @asynccontextmanager
    async def transaction(self, *, write: bool = False) -> AsyncIterator[asyncpg.Connection]:
        actor = principal.get()
        async with self._require_pool().acquire() as conn, conn.transaction(readonly=not write):
            await conn.execute(
                """
                SELECT set_config('pogeo.subject',$1,true),
                       set_config('pogeo.tenant_id',$2,true),
                       set_config('pogeo.scopes',$3,true)
            """,
                actor.subject,
                actor.tenant,
                " ".join(actor.scopes),
            )
            try:
                yield conn
            except (
                asyncpg.DataError,
                asyncpg.UndefinedFunctionError,
                asyncpg.DatatypeMismatchError,
                asyncpg.InvalidTextRepresentationError,
                asyncpg.NumericValueOutOfRangeError,
            ) as exc:
                raise ValueError("Invalid query value or property type") from exc

    async def fetch(self, query: str, *args: Any) -> Sequence[asyncpg.Record]:
        async with self.transaction() as conn:
            rows: Sequence[asyncpg.Record] = await conn.fetch(query, *args)
            return rows

    async def fetchrow(self, query: str, *args: Any) -> asyncpg.Record | None:
        async with self.transaction() as conn:
            return await conn.fetchrow(query, *args)

    async def fetchval(self, query: str, *args: Any) -> Any:
        async with self.transaction() as conn:
            return await conn.fetchval(query, *args)

    async def ping(self) -> bool:
        return bool(await self.fetchval("SELECT TRUE"))
