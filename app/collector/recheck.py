"""Recheck (concept «Цикл опроса» step 4): edits, deletions, views and forwards of recent posts.

Due once per `state.recheck_hours` (by `state.last_recheck_at`). For each active channel the
not deleted posts of the last `recheck_days` are asked by id, `batch_size` per request
(`channels.GetMessagesRequest`): a changed text is overwritten (no versions kept) with
`edited_at` and a fresh `is_ad`; a missing post gets `deleted_at` (its text stays); `views`,
`forwards`, `views_updated_at` are refreshed. Each batch is one transaction.
"""

from datetime import UTC, datetime, timedelta

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool
from telethon.tl.functions.channels import GetMessagesRequest
from telethon.tl.types import InputChannel, InputMessageID, Message

from app.collector.ads import is_ad
from app.collector.normalize import normalize
from app.collector.tg import Tg
from app.common.state import get_state, set_state

RECENT = """
SELECT msg_id FROM posts
WHERE channel_id = %s AND date >= %s AND deleted_at IS NULL
ORDER BY msg_id
"""
# SET expressions see the old row: `text IS DISTINCT FROM` compares with the stored text.
REFRESH = """
UPDATE posts SET
  edited_at = CASE WHEN text IS DISTINCT FROM %(text)s THEN %(now)s ELSE edited_at END,
  is_ad = CASE WHEN text IS DISTINCT FROM %(text)s THEN %(is_ad)s ELSE is_ad END,
  text = %(text)s,
  views = %(views)s,
  forwards = %(forwards)s,
  views_updated_at = %(now)s
WHERE channel_id = %(channel_id)s AND msg_id = %(msg_id)s
RETURNING edited_at = %(now)s
"""
DELETED = """
UPDATE posts SET deleted_at = %s
WHERE channel_id = %s AND msg_id = ANY (%s) AND deleted_at IS NULL
"""


async def since(conn: AsyncConnection, now: datetime) -> datetime | None:
    """Oldest post date to recheck if a recheck is due (`recheck_hours` passed), else None."""
    last = await get_state(conn, "last_recheck_at")
    hours = await get_state(conn, "recheck_hours")
    if last is not None and now - datetime.fromisoformat(last) < timedelta(hours=hours):
        return None
    return now - timedelta(days=await get_state(conn, "recheck_days"))


async def done(conn: AsyncConnection, at: datetime) -> None:
    """`state.last_recheck_at` = `at` (ISO 8601 UTC)."""
    await set_state(conn, "last_recheck_at", at.astimezone(UTC).isoformat())


async def recheck(
    tg: Tg, pool: AsyncConnectionPool, row: tuple, start: datetime, batch: int, now: datetime
) -> int:
    """Recheck one channel's posts dated >= `start`; returns how many were edited or deleted.

    `row` is a `poll.ACTIVE` row: (id, tg_id, access_hash, ...).
    """
    channel_id, tg_id, access_hash = row[:3]
    async with pool.connection() as conn:
        ids = [r[0] for r in await (await conn.execute(RECENT, (channel_id, start))).fetchall()]
    channel = InputChannel(tg_id, access_hash or 0)
    changed = 0
    for i in range(0, len(ids), batch):
        chunk = ids[i : i + batch]
        res = await tg.call(
            GetMessagesRequest(channel=channel, id=[InputMessageID(id=m) for m in chunk])
        )
        # Deleted ids come back as MessageEmpty; anything not a Message counts as gone.
        found = {m.id: m for m in res.messages if isinstance(m, Message) and m.id in chunk}
        gone = [m for m in chunk if m not in found]
        async with pool.connection() as conn:
            for m in found.values():
                post = normalize(m)
                if post is None:  # blank and no media: nothing to keep, leave the row as is
                    continue
                cur = await conn.execute(
                    REFRESH,
                    {
                        "text": post.text,
                        "is_ad": is_ad(post.text),
                        "views": post.views,
                        "forwards": post.forwards,
                        "now": now,
                        "channel_id": channel_id,
                        "msg_id": post.msg_id,
                    },
                )
                edited = await cur.fetchone()
                changed += bool(edited and edited[0])
            if gone:
                cur = await conn.execute(DELETED, (now, channel_id, gone))
                changed += cur.rowcount
    return changed
