"""The one door to Telegram: every request goes through `Tg.call`.

Pauses `request_gap_s` between request starts, waits out short FloodWaits and turns long ones
into `state.flood_until` + `FloodStop`. Only whitelisted request classes pass (root CLAUDE.md
Hard rule 3). Requests are never logged or put in errors: they may carry invite hashes.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg_pool import AsyncConnectionPool
from telethon.errors import FloodPremiumWaitError, FloodWaitError

from app.common.state import get_state, set_state

log = logging.getLogger(__name__)

# Read calls the collector may make; add a read here together with its use (docs/RECIPES.md 6).
READS = frozenset(
    {
        "GetHistoryRequest",
        "GetMessagesRequest",
        "GetChannelsRequest",
        "GetFullChannelRequest",
        "ResolveUsernameRequest",
    }
)
# Exactly the four write calls of Hard rule 3. Adding one is not allowed.
WRITES = frozenset(
    {
        "JoinChannelRequest",
        "CheckChatInviteRequest",
        "ImportChatInviteRequest",
        "LeaveChannelRequest",
    }
)
ALLOWED = READS | WRITES


class FloodStop(Exception):
    """Telegram asked to wait too long; no calls until `until` (UTC). Stop the pass."""

    def __init__(self, until: datetime) -> None:
        self.until = until
        super().__init__(f"Telegram calls paused until {until.isoformat()}. Retry after it.")


class NotAllowed(Exception):
    """The request class is not in the whitelist."""


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Tg:
    """Serialized Telegram calls for one client; build with `await Tg.create(client, pool)`."""

    def __init__(
        self,
        client: Any,
        pool: AsyncConnectionPool,
        *,
        gap_s: float,
        flood_wait_max_s: float,
        flood_extra_s: float,
        flood_retries: int,
        flood_until: datetime | None = None,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = _utcnow,
    ) -> None:
        client.flood_sleep_threshold = 0  # Telethon must not sleep on its own
        self.client = client
        self.pool = pool
        self.gap_s = gap_s
        self.flood_wait_max_s = flood_wait_max_s
        self.flood_extra_s = flood_extra_s
        self.flood_retries = flood_retries
        self.flood_until = flood_until
        self._sleep = sleep
        self._clock = clock
        self._now = now
        self._last_start: float | None = None
        self._lock = asyncio.Lock()

    @classmethod
    async def create(cls, client: Any, pool: AsyncConnectionPool, **kw: Any) -> "Tg":
        """Read the limits and `flood_until` from `state`; they apply until the next `create`."""
        async with pool.connection() as conn:
            values = {
                key: await get_state(conn, key)
                for key in (
                    "request_gap_s",
                    "flood_wait_max_s",
                    "flood_extra_s",
                    "flood_retries",
                    "flood_until",
                )
            }
        until = values["flood_until"]
        return cls(
            client,
            pool,
            gap_s=values["request_gap_s"],
            flood_wait_max_s=values["flood_wait_max_s"],
            flood_extra_s=values["flood_extra_s"],
            flood_retries=values["flood_retries"],
            flood_until=datetime.fromisoformat(until) if until else None,
            **kw,
        )

    async def call(self, request: Any) -> Any:
        """Send one whitelisted request; other Telegram errors pass through unchanged."""
        name = type(request).__name__
        if name not in ALLOWED:
            raise NotAllowed(f"{name} is not an allowed Telegram request. See app/collector/tg.py.")
        async with self._lock:
            retries = 0
            while True:
                if self.flood_until is not None and self._now() < self.flood_until:
                    raise FloodStop(self.flood_until)
                await self._gap()
                try:
                    return await self.client(request)
                except (FloodWaitError, FloodPremiumWaitError) as e:
                    if e.seconds > self.flood_wait_max_s or retries >= self.flood_retries:
                        raise await self._stop(e.seconds) from None
                    retries += 1
                    log.warning("FloodWait %s s on %s, retry %s", e.seconds, name, retries)
                    await self._sleep(e.seconds + self.flood_extra_s)

    async def _gap(self) -> None:
        if self._last_start is not None:
            wait = self._last_start + self.gap_s - self._clock()
            if wait > 0:
                await self._sleep(wait)
        self._last_start = self._clock()

    async def _stop(self, seconds: int) -> FloodStop:
        """Store `flood_until` = now + wait + `flood_extra_s` (committed) and build the stop."""
        self.flood_until = self._now() + timedelta(seconds=seconds + self.flood_extra_s)
        async with self.pool.connection() as conn:
            await set_state(conn, "flood_until", self.flood_until.isoformat())
        log.warning("FloodWait %s s: Telegram calls paused until %s", seconds, self.flood_until)
        return FloodStop(self.flood_until)
