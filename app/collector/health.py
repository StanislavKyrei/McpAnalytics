"""Docker healthcheck of the collector: `python -m app.collector.health`.

Exit 0 if `state.last_pass` is younger than `state.pass_stale_min` minutes, else 1; a failed
pass (`last_pass.fatal`: the session probe failed, run `ops/login.sh`) is unhealthy at any age. No
`last_pass` yet (fresh install waiting for `ops/login.sh`, or the first pass still running)
counts as healthy: there is nothing stale yet, and an unhealthy collector would fail
`docker compose up --wait` in `ops/deploy.sh` before the login. Prints one line; a failure to
reach the database prints the exception class name only (the URL holds the password).
"""

import asyncio
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from psycopg import AsyncConnection

from app.common.db import connect
from app.common.state import get_state


def _utcnow() -> datetime:
    return datetime.now(UTC)


async def check(conn: AsyncConnection, now: datetime) -> tuple[bool, str]:
    """(healthy, one-line reason) from `last_pass` and `pass_stale_min`."""
    last = await get_state(conn, "last_pass")
    if last is None:
        return True, "no pass yet (waiting for login or the first pass)"
    if last.get("fatal"):
        return False, f"last pass failed: {last['fatal']}"
    limit = await get_state(conn, "pass_stale_min")
    age = now - datetime.fromisoformat(last["at"])
    minutes = int(age.total_seconds() // 60)
    if age < timedelta(minutes=limit):
        return True, f"last pass {minutes} min ago"
    return False, f"last pass {minutes} min ago, limit {limit} min"


async def main(url: str | None = None, now: Callable[[], datetime] = _utcnow) -> int:
    """Process exit code: 0 healthy, 1 stale or the database is unreachable."""
    try:
        async with await connect(url) as conn:
            ok, reason = await check(conn, now())
    except Exception as e:
        print(f"unhealthy: {type(e).__name__}")
        return 1
    print(reason if ok else f"unhealthy: {reason}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
