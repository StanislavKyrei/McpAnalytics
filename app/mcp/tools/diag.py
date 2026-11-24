"""Diagnostic tools of plan item 1, removed in 3.10: `ping` and `echo`.

Tool functions take the connection first (given by `calllog.logged`); the docstring is the
tool description sent to the client.
"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from app.common.state import get_state

# echo measures how long a response the chat accepts (20/40/80k chars), so it ignores
# `page_chars`; this bound only keeps a typo from building a huge string.
ECHO_MAX = 200_000
CYRILLIC = "абвгдеёжзийклмнопрстуфхцчшщъыьэюя"


async def ping(conn: AsyncConnection) -> str:
    """Check the connection: returns `pong` and the server time (Asia/Tbilisi)."""
    tz = ZoneInfo(await get_state(conn, "timezone"))
    return f"pong {datetime.now(UTC).astimezone(tz):%Y-%m-%d %H:%M}"


async def echo(conn: AsyncConnection, n: int) -> str:
    """Return exactly n Cyrillic characters (1 to 200000) to test response size limits."""
    if not 1 <= n <= ECHO_MAX:
        return f"ERROR bad_args: n={n} is out of range. Pass n from 1 to {ECHO_MAX}."
    return (CYRILLIC * (n // len(CYRILLIC) + 1))[:n]
