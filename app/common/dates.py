"""Tool dates: input and output in local time (`state.timezone`, Asia/Tbilisi), storage UTC.

Input: `2026-11-24` (local midnight) or `2026-11-24 14:05`. Output: `show` (`2026-11-24 14:05`),
`show_short` (`11-24 14:05`, post lines), `show_day` (`2026-11-24`).
"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from app.common.errors import ToolError
from app.common.state import get_state

FULL = "%Y-%m-%d %H:%M"
DAY = "%Y-%m-%d"
SHORT = "%m-%d %H:%M"


async def local_tz(conn: AsyncConnection) -> ZoneInfo:
    """The display time zone from `state.timezone`."""
    return ZoneInfo(await get_state(conn, "timezone"))


def parse_local(text: str, tz: ZoneInfo, arg: str = "date") -> datetime:
    """UTC moment of a local `YYYY-MM-DD` or `YYYY-MM-DD HH:MM` (`T` also accepted).

    Raises `ToolError(bad_args)` naming the argument `arg`.
    """
    s = text.strip().replace("T", " ", 1)
    for fmt in (FULL, DAY):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=tz).astimezone(UTC)
        except ValueError:
            continue
    raise ToolError(
        "bad_args",
        f"{arg} is not a date like 2026-11-24 or 2026-11-24 14:05",
        f"Pass {tz.key} time in one of these forms",
    )


def _local(dt: datetime, tz: ZoneInfo) -> datetime:
    return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).astimezone(tz)  # naive = UTC


def show(dt: datetime, tz: ZoneInfo) -> str:
    """`2026-11-24 14:05` in `tz`."""
    return _local(dt, tz).strftime(FULL)


def show_short(dt: datetime, tz: ZoneInfo) -> str:
    """`11-24 14:05` in `tz`."""
    return _local(dt, tz).strftime(SHORT)


def show_day(dt: datetime, tz: ZoneInfo) -> str:
    """`2026-11-24` in `tz`."""
    return _local(dt, tz).strftime(DAY)
