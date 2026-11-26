"""New and archived channels, run at the start of every pass (concept «Новый канал»).

`new`/`joining` -> a known `tg_id` is checked first (`GetChannels`; a member goes straight to
history), else identify by invite (`CheckChatInvite`) or username (`ResolveUsername`, at most
`resolve_per_pass` per pass), store `tg_id`/`access_hash`/`member` (status `joining`), join if not
a member (at most `join_per_pass` per pass and `join_per_day` per rolling 24 h by `joined_at`),
load the channel's `history_days` (else `state.history_days`) newest first, down to
`last_collected_id` if posts were collected before; a channel without them is marked read for
every reader; status `active`.
Failures -> one of the fixed texts of concept «Записи в Telegram», status `error`; a pending
join request keeps `joining` and is not re-sent. `TRANSIENT` failures keep the status (the channel
stays queued and is retried next pass) with the class name in `error`.
`archived` -> `LeaveChannel` while `member`; a channel closed for the account counts as left.
`JoinFloodStop` (join-area flood) -> the channel waits in the queue without an error, leaves wait
for the next pass; members already joined are still loaded.
Invite hashes never reach logs, errors or exceptions: only fixed texts and class names do.
"""

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
from psycopg.rows import namedtuple_row
from psycopg_pool import AsyncConnectionPool
from telethon.errors import (
    ChannelInvalidError,
    ChannelPrivateError,
    ChannelsTooMuchError,
    InviteHashEmptyError,
    InviteHashExpiredError,
    InviteHashInvalidError,
    InviteRequestSentError,
    ServerError,
    TimedOutError,
    UnauthorizedError,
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
from app.collector.tg import FloodStop, JoinFloodStop, Tg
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
# Network, Telegram server and DB hiccups: the channel stays queued with the class name (N10).
TRANSIENT = (OSError, ServerError, TimedOutError, UnauthorizedError, psycopg.OperationalError)

PENDING = """
SELECT id, username, invite, tg_id, access_hash, error, member, last_collected_id,
  COALESCE(history_days, %s) AS days, COALESCE(username, title, '#' || id) AS name
FROM channels WHERE status IN ('new', 'joining') ORDER BY id
"""
ARCHIVED = """
SELECT id, tg_id, access_hash, COALESCE(username, title, '#' || id)
FROM channels WHERE status = 'archived' AND member AND tg_id IS NOT NULL ORDER BY id
"""
LEFT = "UPDATE channels SET member = false, error = NULL WHERE id = %s"
IDENTIFIED = """
UPDATE channels SET tg_id = %s, access_hash = %s, title = %s, member = %s, status = 'joining',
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
    """One pass over `new`/`joining` channels; holds the join and resolve budgets of this pass."""

    def __init__(
        self, tg: Tg, pool: AsyncConnectionPool, now: datetime, budget: int, resolves: int
    ) -> None:
        self.tg = tg
        self.pool = pool
        self.now = now
        self.budget = budget  # min(join_per_pass, join_per_day left in the rolling 24 h)
        self.resolves = resolves  # resolve_per_pass

    async def _save(
        self, channel_id: int, chat: Channel, member: bool, joined: bool = False
    ) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                IDENTIFIED,
                (
                    chat.id,
                    chat.access_hash,
                    chat.title,
                    member,
                    self.now if joined else None,
                    channel_id,
                ),
            )
            await update_username(conn, channel_id, chat.username)

    def _take(self, name: str) -> bool:
        if self.budget <= 0:
            log.info("channel %s waits: join limit reached", name)
            return False
        self.budget -= 1
        return True

    async def _known(self, row: Any) -> Channel | None:
        """The stored channel by `tg_id` (no lookup by name); None = forbidden or private."""
        req = GetChannelsRequest([InputChannel(row.tg_id, row.access_hash or 0)])
        try:
            chat = _channel((await self.tg.call(req)).chats)
        except (ChannelPrivateError, NotAChannel):  # NotAChannel = `ChannelForbidden`
            return None
        await self._save(row.id, chat, member=not chat.left)
        return chat

    async def enter(self, row: Any) -> Channel | None:
        """The channel once the account is a member; None = wait (limits, pending request).

        A known `tg_id` is checked first (A10): a member is never sent to a stored invite."""
        known = None
        if row.tg_id:
            known = await self._known(row)
            if known is not None and not known.left:
                return known
            if known is None and not row.invite:
                raise NotAChannel
        if row.invite:
            hash_ = invite_hash(row.invite)
            res = await self.tg.call(CheckChatInviteRequest(hash=hash_))
            if isinstance(res, ChatInviteAlready):
                await self._save(row.id, _channel([res.chat]), member=True)
                return res.chat
            if isinstance(res, ChatInvitePeek):
                await self._save(row.id, _channel([res.chat]), member=False)
            elif getattr(res, "request_needed", False) and row.error == REQUESTED:
                return None  # request already sent; CheckChatInvite shows when it is approved
            if not self._take(row.name):
                return None
            chat = _channel((await self.tg.call(ImportChatInviteRequest(hash=hash_))).chats)
        else:
            chat = known
            if chat is None:  # first lookup by name (strictly limited by Telegram)
                if self.resolves <= 0:
                    log.info("channel %s waits: resolve limit reached", row.name)
                    return None
                self.resolves -= 1
                req = ResolveUsernameRequest(row.username.lstrip("@"))
                chat = _channel((await self.tg.call(req)).chats)
                await self._save(row.id, chat, member=not chat.left)
                if not chat.left:
                    return chat
            if not self._take(row.name):
                return None
            await self.tg.call(JoinChannelRequest(_input(chat)))
        await self._save(row.id, chat, member=True, joined=True)
        log.info("joined channel %s", row.name)
        return chat

    async def history(
        self, channel_id: int, chat: Channel, days: int, batch: int, last: int = 0
    ) -> None:
        """Posts of the last `days` above `last`, newest first in batches; then active.

        A new channel (`last` 0) is read up to the newest for every reader; a channel with
        collected posts (back after `resume` or `left`, A9) keeps its read marks."""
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
                    min_id=last,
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
            if not last:
                await conn.execute(READ_ALL, {"ch": channel_id, "last": newest})
            await conn.execute(ACTIVATE, (channel_id,))


async def leave_archived(tg: Tg, pool: AsyncConnectionPool) -> dict[str, str]:
    """`LeaveChannel` for every archived channel still marked `member`; errors by channel.

    No membership lookup (N2): one leave per channel, success -> `member = false`; a `CLOSED`
    failure counts as left (N16); another failed one keeps `member` and gets its text, the others
    still leave.
    """
    async with pool.connection() as conn:
        rows = await (await conn.execute(ARCHIVED)).fetchall()
    errors: dict[str, str] = {}
    for channel_id, tg_id, access_hash, name in rows:
        try:
            await tg.call(LeaveChannelRequest(InputChannel(tg_id, access_hash or 0)))
            async with pool.connection() as conn:
                await conn.execute(LEFT, (channel_id,))
            log.info("left archived channel %s", name)
        except FloodStop:
            raise
        except JoinFloodStop as e:
            log.info("leaving archived channels waits: joins paused until %s", e.until.isoformat())
            break
        except Exception as e:
            text = error_text(e)
            if text == CLOSED:  # no leave possible: counts as left (N16)
                async with pool.connection() as conn:
                    await conn.execute(LEFT, (channel_id,))
                log.info("archived channel %s closed: counted as left", name)
                continue
            errors[name] = text
            async with pool.connection() as conn:
                await set_channel_error(conn, channel_id, text)
            log.warning("channel %s: leave failed: %s (%s)", name, errors[name], type(e).__name__)
    return errors


async def process(
    tg: Tg, pool: AsyncConnectionPool, now: Callable[[], datetime] = _utcnow
) -> dict[str, str]:
    """The poll hook: archived channels left, new ones joined and loaded; errors by channel."""
    errors = await leave_archived(tg, pool)
    at = now()
    async with pool.connection() as conn:
        days = await get_state(conn, "history_days")  # default depth
        cur = conn.cursor(row_factory=namedtuple_row)
        rows = await (await cur.execute(PENDING, (days,))).fetchall()
        batch = await get_state(conn, "batch_size")
        per_pass = await get_state(conn, "join_per_pass")
        per_day = await get_state(conn, "join_per_day")
        resolves = await get_state(conn, "resolve_per_pass")
        joined = (await (await conn.execute(JOINED_24H, (at - timedelta(hours=24),))).fetchone())[0]
    joiner = Joiner(tg, pool, at, min(per_pass, max(per_day - joined, 0)), resolves)
    for row in rows:
        channel_id, name = row.id, row.name
        try:
            chat = await joiner.enter(row)
            if chat is not None:
                await joiner.history(channel_id, chat, row.days, batch, row.last_collected_id)
                log.info("channel %s active", name)
        except FloodStop:
            raise
        except JoinFloodStop as e:
            log.info("channel %s waits: joins paused until %s", name, e.until.isoformat())
        except TRANSIENT as e:
            errors[name] = type(e).__name__
            async with pool.connection() as conn:
                await set_channel_error(conn, channel_id, errors[name], None)
            log.warning("channel %s waits: %s, retried next pass", name, errors[name])
        except Exception as e:
            text = error_text(e)
            status = "joining" if text == REQUESTED else "error"
            async with pool.connection() as conn:
                await set_channel_error(conn, channel_id, text, status)
            errors[name] = text
            log.warning("channel %s: %s (%s)", name, text, type(e).__name__)
    return errors
