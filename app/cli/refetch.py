"""Refetch of skipped posts: `python -m app.cli.refetch DAYS` (`ops/refetch.sh DAYS`).

Moves `last_collected_id` of every `active` channel back, in one transaction, so the next
collector pass loads the last DAYS again (posts skipped before rich messages were read). The
new point is the newest stored post older than the window (deleted ones included); with none,
the oldest post of the window minus 1; a channel without posts, or already below the point, is
left alone. Stored posts are upserted again by natural key (Hard rule 6); `read_state` is not
touched, so posts at or below the read mark come back as read. Any channel moved ->
`NOTIFY channel_changed` wakes the collector. Channels are named `@username` or `#id`.
"""

import argparse
import asyncio
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from psycopg import AsyncConnection

from app.common.db import connect
from app.common.targets import NOTIFY
from app.mcp.tools.status import READER

# Direct UPDATE, not `advance_collected` (that one never moves back).
REWIND = f"""
WITH points AS (
  SELECT c.id, c.last_collected_id AS old,
         COALESCE(
           (SELECT max(p.msg_id) FROM posts p
             WHERE p.channel_id = c.id AND p.date < %(since)s),
           (SELECT min(p.msg_id) - 1 FROM posts p WHERE p.channel_id = c.id)
         ) AS n
  FROM channels c
  WHERE c.status = 'active'
), moved AS (
  UPDATE channels c SET last_collected_id = pt.n
  FROM points pt
  WHERE c.id = pt.id AND pt.n < c.last_collected_id
  RETURNING c.id, COALESCE('@' || c.username, '#' || c.id) AS name, pt.old, pt.n
)
SELECT m.name, m.old, m.n, COALESCE(r.read_until_id, 0)
FROM moved m
LEFT JOIN read_state r ON r.channel_id = m.id AND r.reader_id = {READER}
ORDER BY m.id
"""

Rewound = tuple[str, int, int, int]  # name, old point, new point, read_until_id


async def rewind(conn: AsyncConnection, days: int, now: datetime) -> list[Rewound]:
    """Move `last_collected_id` of `active` channels back to before `now - days`."""
    since = now - timedelta(days=days)
    return await (await conn.execute(REWIND, {"since": since})).fetchall()


def _days(text: str) -> int:
    days = int(text)
    if days < 1:
        raise argparse.ArgumentTypeError("DAYS must be 1 or more")
    return days


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ops/refetch.sh", description="Refetch the last days")
    parser.add_argument("days", type=_days, metavar="DAYS")
    return parser


async def run(
    argv: list[str],
    url: str | None = None,
    out: Callable[[str], None] = print,
    now: datetime | None = None,
) -> int:
    """Rewind in one transaction; the process exit code (argparse exits 2 itself)."""
    args = _parser().parse_args(argv)
    async with await connect(url) as conn:  # committed on exit, rolled back on an error
        moved = await rewind(conn, args.days, now or datetime.now(UTC))
        if moved:
            await conn.execute(NOTIFY)
    for name, old, new, read in moved:
        out(f"rewound {name}: {old} -> {new}, read up to {read}")
    out(f"{len(moved)} channels rewound")
    if moved:
        out("posts at or below the read mark come back as read")
    return 0


def main() -> int:
    try:
        return asyncio.run(run(sys.argv[1:]))
    except Exception as e:  # the URL holds the password: class name only
        print(f"ERROR: refetch failed ({type(e).__name__})")
        return 1


if __name__ == "__main__":
    sys.exit(main())
