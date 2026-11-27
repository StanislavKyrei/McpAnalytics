"""Connection pool and single connections; the URL defaults to `DATABASE_URL`."""

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from app.common.config import load

# postgres allows 20 connections; mcp, collector and tests share them.
POOL_MIN = 1
POOL_MAX = 4


def make_pool(url: str | None = None) -> AsyncConnectionPool:
    """Closed pool: `async with make_pool() as pool` or `await pool.open()`.

    `check` pings a connection before handing it out: one killed by a DB restart is
    replaced instead of failing the caller (N41).
    """
    return AsyncConnectionPool(
        url or load().database_url,
        min_size=POOL_MIN,
        max_size=POOL_MAX,
        open=False,
        check=AsyncConnectionPool.check_connection,
    )


async def connect(url: str | None = None, *, autocommit: bool = False) -> AsyncConnection:
    """One connection outside the pool (migrations, LISTEN, scripts)."""
    return await AsyncConnection.connect(url or load().database_url, autocommit=autocommit)
