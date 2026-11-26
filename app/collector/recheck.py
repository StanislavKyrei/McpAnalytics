"""Recheck (concept «Цикл опроса» step 4): edits, deletions, views and forwards of recent posts.

Due once per `state.recheck_hours` (by `state.last_recheck_at`). For each active channel the
not deleted posts of the last `recheck_days` are asked by id, `batch_size` per request
(`channels.GetMessagesRequest`): a changed text is overwritten (no versions kept) with
`edited_at` and a fresh `is_ad`; a missing post gets `deleted_at` (its text stays); `views`,
`forwards`, `views_updated_at` are refreshed. Each batch is one transaction (in
`check_channels` with a savepoint per channel).
Before it, `check_channels` (A7): username, title and membership of `active`/`paused` channels.
"""

import logging
from datetime import UTC, datetime, timedelta

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool
from telethon.tl.functions.channels import GetChannelsRequest, GetMessagesRequest
from telethon.tl.types import Channel, ChannelForbidden, InputChannel, InputMessageID, Message

from app.collector.ads import is_ad
from app.collector.joins import CLOSED
from app.collector.normalize import normalize
from app.collector.store import update_username
from app.collector.tg import FloodStop, Tg
from app.common.state import get_state, set_state

log = logging.getLogger(__name__)

CHECKED = """
SELECT id, tg_id, access_hash, COALESCE(username, title, '#' || id)
FROM channels WHERE tg_id IS NOT NULL AND status IN ('active', 'paused') ORDER BY id
"""
# `left`: an active channel goes back to the join queue; a paused one keeps its status.
SEEN = """
UPDATE channels SET title = %(title)s, member = NOT %(left)s,
  status = CASE WHEN %(left)s AND status = 'active' THEN 'joining' ELSE status END
WHERE id = %(id)s
"""
FORBIDDEN = "UPDATE channels SET member = false, status = 'error', error = %s WHERE id = %s"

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


async def check_channels(tg: Tg, pool: AsyncConnectionPool, batch: int) -> dict[str, str]:
    """`GetChannelsRequest` for `active`/`paused` channels, `batch` per request (A7).

    `Channel` -> username (old one kept), title, `member` = not `left`; `left` moves an
    `active` channel to `joining`. `ChannelForbidden` -> `member` false, status `error` CLOSED.
    Channels missing from the answer are left as they are. Each row has its own savepoint: a
    DB error (username clash, N11) rolls back that row only. Returns errors for `last_pass`:
    CLOSED or a DB error's class name by channel, a failed batch's under "channels check".
    """
    async with pool.connection() as conn:
        rows = await (await conn.execute(CHECKED)).fetchall()
    errors: dict[str, str] = {}
    for i in range(0, len(rows), batch):
        chunk = rows[i : i + batch]
        try:
            res = await tg.call(GetChannelsRequest([InputChannel(r[1], r[2] or 0) for r in chunk]))
        except FloodStop:
            raise
        except Exception as e:
            errors["channels check"] = type(e).__name__
            log.warning("channels check failed (%s)", errors["channels check"])
            continue
        chats = {c.id: c for c in res.chats if isinstance(c, Channel | ChannelForbidden)}
        async with pool.connection() as conn:  # one transaction per batch, a savepoint per row
            for channel_id, tg_id, _, name in chunk:
                chat = chats.get(tg_id)
                try:
                    async with conn.transaction():
                        if isinstance(chat, Channel):
                            left = bool(chat.left)
                            params = {"title": chat.title, "left": left, "id": channel_id}
                            await conn.execute(SEEN, params)
                            await update_username(conn, channel_id, chat.username)
                            if left:
                                log.info("channel %s: account is not a member", name)
                        elif isinstance(chat, ChannelForbidden):
                            await conn.execute(FORBIDDEN, (CLOSED, channel_id))
                            errors[name] = CLOSED
                            log.warning("channel %s: %s", name, CLOSED)
                except Exception as e:  # a username clash (N11): this row stays as it was
                    errors[name] = type(e).__name__
                    log.warning("channel %s check failed (%s)", name, errors[name])
    return errors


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
