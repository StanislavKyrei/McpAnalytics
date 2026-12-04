"""Read marks in Telegram (concept «Цикл опроса» step 3): the owner's read mark goes to Telegram.

A pass step after collect: each channel the account is in (`member`, `active`/`paused`) whose
`read_state.read_until_id` of reader 1 is above `channels.tg_read_id` gets one
`channels.ReadHistoryRequest(max_id = read_until_id)`, then `tg_read_id` moves to it. A failed
channel keeps `tg_read_id` (sent again next pass) and its status; `FloodStop` ends the pass.
"""

import logging

from psycopg_pool import AsyncConnectionPool
from telethon.tl.functions.channels import ReadHistoryRequest
from telethon.tl.types import InputChannel

from app.collector.tg import FloodStop, Tg

log = logging.getLogger(__name__)

OWNER = 1  # the reader of the Telegram account (`readers (1, 'owner')`)

DUE = """
SELECT c.id, c.tg_id, c.access_hash, r.read_until_id, COALESCE(c.username, c.title, '#' || c.id)
FROM channels c JOIN read_state r ON r.channel_id = c.id AND r.reader_id = %s
WHERE c.member AND c.tg_id IS NOT NULL AND c.status IN ('active', 'paused')
  AND r.read_until_id > c.tg_read_id
ORDER BY c.id
"""
SENT = "UPDATE channels SET tg_read_id = GREATEST(tg_read_id, %s) WHERE id = %s"


async def sync(tg: Tg, pool: AsyncConnectionPool, skip: set[int]) -> dict[str, str]:
    """Send the read marks ahead of `tg_read_id`, except channels in `skip`; errors by channel."""
    async with pool.connection() as conn:
        rows = await (await conn.execute(DUE, (OWNER,))).fetchall()
    errors: dict[str, str] = {}
    for channel_id, tg_id, access_hash, mark, name in rows:
        if channel_id in skip:
            continue
        try:
            await tg.call(
                ReadHistoryRequest(channel=InputChannel(tg_id, access_hash or 0), max_id=mark)
            )
        except FloodStop:
            raise
        except Exception as e:
            errors[name] = type(e).__name__
            log.warning("channel %s read mark failed: %s", name, errors[name])
            continue
        async with pool.connection() as conn:
            await conn.execute(SENT, (mark, channel_id))
    return errors
