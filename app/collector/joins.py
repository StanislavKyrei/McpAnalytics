"""New and archived channels, run at the start of every pass (concept «Новый канал»).

`new`/`joining` -> identify by invite (`CheckChatInvite`) or username (`ResolveUsername`, or
`GetChannels` once `tg_id` is known), store `tg_id`/`access_hash` (status `joining`), join if not
a member (at most 1 per pass and `join_per_day` per rolling 24 h by `joined_at`), load
`history_days` of history newest first, mark it read for every reader, status `active`.
Failures -> one of the fixed texts of concept «Записи в Telegram», status `error`; a pending
join request keeps `joining` and is not re-sent. `archived` -> `LeaveChannel` while still a member.
Invite hashes never reach logs, errors or exceptions: only fixed texts and class names do.
"""

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg_pool import AsyncConnectionPool
from telethon.errors import (
    ChannelInvalidError,
    ChannelPrivateError,
    ChannelsTooMuchError,
    InviteHashEmptyError,
    InviteHashExpiredError,
    InviteHashInvalidError,
    InviteRequestSentError,
    UserChannelsTooMuchError,
    UsernameInvalidError,
    UsernameNotOccupiedError,
)
from telethon.tl.functions.channels import (
    GetChannelsRequest,
    JoinChannelRequest,
    LeaveChannelRequest,
)
from telethon.tl.functions.contacts import ResolveUsernameRequest
from telethon.tl.functions.messages import (
    CheckChatInviteRequest,
    GetHistoryRequest,
    ImportChatInviteRequest,
)
from telethon.tl.types import (
    Channel,
    ChatInviteAlready,
    ChatInvitePeek,
    InputChannel,
    InputPeerChannel,
)

from app.collector.normalize import normalize
from app.collector.store import (
    advance_collected,
    set_channel_error,
    update_username,
    upsert_posts,
)
from app.collector.tg import FloodStop, Tg
from app.common.state import get_state
from app.common.targets import invite_hash

# Concept «Записи в Telegram»: the only error texts a join may leave on a channel.
EXPIRED = "инвайт истёк или неверен"
REQUESTED = "заявка подана, ждём одобрения"
TOO_MANY = "слишком много каналов"
CLOSED = "канал закрыт для аккаунта"
OTHER = "прочее"
TEXTS = {
    InviteHashExpiredError: EXPIRED,
    InviteHashInvalidError: EXPIRED,
    InviteHashEmptyError: EXPIRED,
    InviteRequestSentError: REQUESTED,
    ChannelsTooMuchError: TOO_MANY,
    UserChannelsTooMuchError: TOO_MANY,
    ChannelPrivateError: CLOSED,
    ChannelInvalidError: CLOSED,
    UsernameNotOccupiedError: CLOSED,
    UsernameInvalidError: CLOSED,
}

PENDING = """
SELECT id, username, invite, tg_id, access_hash, error, COALESCE(username, title, '#' || id)
FROM channels WHERE status IN ('new', 'joining') ORDER BY id
"""
ARCHIVED = """
SELECT id, tg_id, access_hash, COALESCE(username, title, '#' || id)
FROM channels WHERE status = 'archived' AND tg_id IS NOT NULL ORDER BY id
"""
IDENTIFIED = """
UPDATE channels SET tg_id = %s, access_hash = %s, title = %s, status = 'joining',
  joined_at = COALESCE(%s, joined_at)
WHERE id = %s
"""
JOINED_24H = "SELECT count(*) FROM channels WHERE joined_at > %s"
READ_ALL = """
INSERT INTO read_state (reader_id, channel_id, read_until_id)
SELECT id, %(ch)s, %(last)s FROM readers
ON CONFLICT (reader_id, channel_id) DO UPDATE SET
  read_until_id = GREATEST(read_state.read_until_id, EXCLUDED.read_until_id), updated_at = now()
"""
ACTIVATE = "UPDATE channels SET status = 'active', error = NULL WHERE id = %s"

log = logging.getLogger(__name__)


class NotAChannel(Exception):
    """Telegram returned no readable channel for this username or invite."""


def _utcnow() -> datetime:
    return datetime.now(UTC)


def error_text(e: Exception) -> str:
    """Fixed text for a join or leave failure; never the exception's own message."""
    return TEXTS.get(type(e), CLOSED if isinstance(e, NotAChannel) else OTHER)


def _channel(chats: list) -> Channel:
    chat = next((c for c in chats if isinstance(c, Channel)), None)
    if chat is None:
        raise NotAChannel
    return chat


def _input(chat: Any) -> InputChannel:
    return InputChannel(chat.id, chat.access_hash or 0)


class Joiner:
    """One pass over `new`/`joining` channels; holds the join budget of this pass."""

    def __init__(self, tg: Tg, pool: AsyncConnectionPool, now: datetime, budget: int) -> None:
        self.tg = tg
        self.pool = pool
        self.now = now
        self.budget = budget  # 1 per pass, 0 if `join_per_day` is used up

    async def _save(self, channel_id: int, chat: Channel, joined: bool = False) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                IDENTIFIED,
                (chat.id, chat.access_hash, chat.title, self.now if joined else None, channel_id),
            )
            await update_username(conn, channel_id, chat.username)

    def _take(self, name: str) -> bool:
        if self.budget <= 0:
            log.info("channel %s waits: join limit reached", name)
            return False
        self.budget -= 1
        return True

    async def enter(self, row: tuple) -> Channel | None:
        """The channel once the account is a member; None = wait (join limit, pending request)."""
        channel_id, username, invite, tg_id, access_hash, error, name = row
        if invite:
            hash_ = invite_hash(invite)
            res = await self.tg.call(CheckChatInviteRequest(hash=hash_))
            if isinstance(res, ChatInviteAlready):
                await self._save(channel_id, _channel([res.chat]))
                return res.chat
            if isinstance(res, ChatInvitePeek):
                await self._save(channel_id, _channel([res.chat]))
            elif getattr(res, "request_needed", False) and error == REQUESTED:
                return None  # request already sent; CheckChatInvite shows when it is approved
            if not self._take(name):
                return None
            chat = _channel((await self.tg.call(ImportChatInviteRequest(hash=hash_))).chats)
        else:
            if tg_id:  # known: no new lookup by name (strictly limited by Telegram)
                req = GetChannelsRequest([InputChannel(tg_id, access_hash or 0)])
            else:
                req = ResolveUsernameRequest(username.lstrip("@"))
            chat = _channel((await self.tg.call(req)).chats)
            await self._save(channel_id, chat)
            if not chat.left:
                return chat
            if not self._take(name):
                return None
            await self.tg.call(JoinChannelRequest(_input(chat)))
        await self._save(channel_id, chat, joined=True)
        log.info("joined channel %s", name)
        return chat

    async def history(self, channel_id: int, chat: Channel, days: int, batch: int) -> None:
        """Posts of the last `days`, newest first in batches; then read up to the newest, active."""
        peer = InputPeerChannel(chat.id, chat.access_hash or 0)
        since = self.now - timedelta(days=days)
        newest = offset = 0
        while True:
            res = await self.tg.call(
                GetHistoryRequest(
                    peer=peer,
                    offset_id=offset,
                    offset_date=None,
                    add_offset=0,
                    limit=batch,
                    max_id=0,
                    min_id=0,
                    hash=0,
                )
            )
            msgs = res.messages
            if not msgs:
                break
            newest = max(newest, *(m.id for m in msgs))
            offset = min(m.id for m in msgs)
            posts = [p for m in msgs if (p := normalize(m)) is not None]
            fresh = [p for p in posts if p.date >= since]
            async with self.pool.connection() as conn:
                await upsert_posts(conn, channel_id, fresh)
            if len(fresh) < len(posts) or len(msgs) < batch:
                break
        async with self.pool.connection() as conn:  # one transaction
            await advance_collected(conn, channel_id, newest)
            await conn.execute(READ_ALL, {"ch": channel_id, "last": newest})
            await conn.execute(ACTIVATE, (channel_id,))


async def leave_archived(tg: Tg, pool: AsyncConnectionPool) -> dict[str, str]:
    """`LeaveChannel` for every archived channel the account is still in; errors by channel."""
    async with pool.connection() as conn:
        rows = await (await conn.execute(ARCHIVED)).fetchall()
    if not rows:
        return {}
    errors: dict[str, str] = {}
    try:
        res = await tg.call(GetChannelsRequest([InputChannel(r[1], r[2] or 0) for r in rows]))
        members = {c.id for c in res.chats if isinstance(c, Channel) and not c.left}
    except FloodStop:
        raise
    except Exception as e:
        log.warning("archived channels check failed (%s)", type(e).__name__)
        return {r[3]: error_text(e) for r in rows}
    for channel_id, tg_id, access_hash, name in rows:
        if tg_id not in members:
            continue
        try:
            await tg.call(LeaveChannelRequest(InputChannel(tg_id, access_hash or 0)))
            log.info("left archived channel %s", name)
        except FloodStop:
            raise
        except Exception as e:
            errors[name] = error_text(e)
            async with pool.connection() as conn:
                await set_channel_error(conn, channel_id, errors[name])
            log.warning("channel %s: leave failed: %s (%s)", name, errors[name], type(e).__name__)
    return errors


async def process(
    tg: Tg, pool: AsyncConnectionPool, now: Callable[[], datetime] = _utcnow
) -> dict[str, str]:
    """The poll hook: archived channels left, new ones joined and loaded; errors by channel."""
    errors = await leave_archived(tg, pool)
    at = now()
    async with pool.connection() as conn:
        rows = await (await conn.execute(PENDING)).fetchall()
        days = await get_state(conn, "history_days")
        batch = await get_state(conn, "batch_size")
        per_day = await get_state(conn, "join_per_day")
        joined = (await (await conn.execute(JOINED_24H, (at - timedelta(hours=24),))).fetchone())[0]
    joiner = Joiner(tg, pool, at, 1 if joined < per_day else 0)
    for row in rows:
        channel_id, name = row[0], row[6]
        try:
            chat = await joiner.enter(row)
            if chat is not None:
                await joiner.history(channel_id, chat, days, batch)
                log.info("channel %s active", name)
        except FloodStop:
            raise
        except Exception as e:
            text = error_text(e)
            status = "joining" if text == REQUESTED else "error"
            async with pool.connection() as conn:
                await set_channel_error(conn, channel_id, text, status)
            errors[name] = text
            log.warning("channel %s: %s (%s)", name, text, type(e).__name__)
    return errors
