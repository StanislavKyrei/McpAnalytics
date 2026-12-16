"""New and archived channels, run at the start of every pass (concept «New channel»).

`new`/`joining` -> a known `tg_id` is checked first (`GetChannels`; a member goes straight to
history), else (no `tg_id`, or it is forbidden, private or stale) identify by username
(`ResolveUsername`, at most `resolve_per_pass` per pass), else by invite (`CheckChatInvite`), else
`CLOSED`; store `tg_id`/`access_hash`/`member` (status `joining`), join if not
a member (at most `join_per_pass` per pass and `join_per_day` per rolling 24 h by `joined_at`),
load the channel's `history_days` (else `state.history_days`) newest first, down to
`last_collected_id` if posts were collected before; a channel without them is marked read for
every reader; status `active`.
Failures -> one of the fixed texts of concept «Writes to Telegram», status `error` (a second row
of a channel another row already holds -> `DUPLICATE` with that row's id, N23); a pending
join request keeps `joining` and is not re-sent; its invite is checked at most once per
`recheck_hours` (an answered check writes `last_polled_at`, N24). `TRANSIENT` failures keep the
status (the channel stays queued and is retried next pass) with the class name in `error`, but
never replace `REQUESTED`.
`archived` -> `LeaveChannel` while `member`; a channel closed for the account or already left
counts as left.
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
    UserNotParticipantError,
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

# Concept «Writes to Telegram»: the only error texts a join may leave on a channel.
EXPIRED = "инвайт истёк или неверен"
REQUESTED = "заявка подана, ждём одобрения"
TOO_MANY = "слишком много каналов"
CLOSED = "канал закрыт для аккаунта"
OTHER = "прочее"
DUPLICATE = "дубль канала #{id}"  # id of the row that already holds the channel's `tg_id` (N23)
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

# A pending join request waits `recheck_hours` after its last invite check (`last_polled_at`, N24).
PENDING = """
SELECT id, username, invite, tg_id, access_hash, error, member, last_collected_id,
  COALESCE(history_days, %(days)s) AS days, COALESCE(username, title, '#' || id) AS name
FROM channels WHERE status IN ('new', 'joining')
  AND (error IS DISTINCT FROM %(requested)s OR last_polled_at IS NULL
       OR last_polled_at <= %(since)s)
ORDER BY id
"""
CHECKED = "UPDATE channels SET last_polled_at = %s WHERE id = %s"  # the invite check answered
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
TG_ID_KEY = "channels_tg_id_key"  # `tg_id bigint UNIQUE` in 001_init.sql
OWNER = "SELECT id FROM channels WHERE tg_id = %s"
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


class Duplicate(Exception):
    """Another row (`owner`) already holds this channel's `tg_id` (N23)."""

    def __init__(self, owner: int) -> None:
        super().__init__(owner)
        self.owner = owner


def _utcnow() -> datetime:
    return datetime.now(UTC)


def error_text(e: Exception) -> str:
    """Fixed text for a join or leave failure; never the exception's own message."""
    if isinstance(e, Duplicate):
        return DUPLICATE.format(id=e.owner)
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
        """Store the found channel; another row holding its `tg_id` -> `Duplicate` (N23)."""
        try:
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
        except psycopg.errors.UniqueViolation as e:
            if e.diag.constraint_name != TG_ID_KEY:
                raise
            async with self.pool.connection() as conn:  # after the rollback
                owner = await (await conn.execute(OWNER, (chat.id,))).fetchone()
            if owner is None:  # the other row let it go meanwhile
                raise
            raise Duplicate(owner[0]) from None

    def _take(self, name: str) -> bool:
        if self.budget <= 0:
            log.info("channel %s waits: join limit reached", name)
            return False
        self.budget -= 1
        return True

    async def _known(self, row: Any) -> Channel | None:
        """The stored channel by `tg_id` (no lookup by name); None = forbidden, private or a
        stale `access_hash` (`ChannelInvalidError`, N22)."""
        req = GetChannelsRequest([InputChannel(row.tg_id, row.access_hash or 0)])
        try:
            chat = _channel((await self.tg.call(req)).chats)
        except (ChannelPrivateError, ChannelInvalidError, NotAChannel):  # NotAChannel = forbidden
            return None
        await self._save(row.id, chat, member=not chat.left)
        return chat

    async def _resolve(self, row: Any) -> Channel | None:
        """The channel by username (strictly limited by Telegram); None = resolve budget spent."""
        if self.resolves <= 0:
            log.info("channel %s waits: resolve limit reached", row.name)
            return None
        self.resolves -= 1
        req = ResolveUsernameRequest(row.username.lstrip("@"))
        chat = _channel((await self.tg.call(req)).chats)
        await self._save(row.id, chat, member=not chat.left)
        return chat

    async def enter(self, row: Any) -> Channel | None:
        """The channel once the account is a member; None = wait (limits, pending request).

        Order (N22): a known `tg_id` (A10: a member is never sent to a stored invite) -> the
        username (none or a lost `tg_id`; a new `access_hash` is stored) -> the invite -> `CLOSED`.
        A found channel the account left joins by the invite if stored, else by `JoinChannel`."""
        chat = await self._known(row) if row.tg_id else None
        if chat is None and row.username:
            chat = await self._resolve(row)
            if chat is None:
                return None
        if chat is not None and not chat.left:
            return chat
        if row.invite:
            hash_ = invite_hash(row.invite)
            res = await self.tg.call(CheckChatInviteRequest(hash=hash_))
            async with self.pool.connection() as conn:
                await conn.execute(CHECKED, (self.now, row.id))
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
            if chat is None:
                raise NotAChannel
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
    failure (N16) or `UserNotParticipantError` (N21) counts as left; another failed one keeps
    `member` and gets its text, the others still leave.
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
            # closed (N16) or no longer a member (N21): no leave possible, counts as left
            if text == CLOSED or isinstance(e, UserNotParticipantError):
                async with pool.connection() as conn:
                    await conn.execute(LEFT, (channel_id,))
                log.info("archived channel %s closed or left: counted as left", name)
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
        since = at - timedelta(hours=await get_state(conn, "recheck_hours"))
        cur = conn.cursor(row_factory=namedtuple_row)
        params = {"days": days, "requested": REQUESTED, "since": since}
        rows = await (await cur.execute(PENDING, params)).fetchall()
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
            if row.error != REQUESTED:  # a pending request stays marked: never re-sent (N24)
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
