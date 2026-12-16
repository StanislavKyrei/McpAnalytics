"""Poll loop: one pass every `state.poll_minutes` or on `NOTIFY channel_changed`.

A pass: skipped while `now < flood_until`; a disconnected client (Telethon spent its reconnect
retries, or the first pass) is connected; the session probe (`GetUsersRequest` of the account
itself, a read): a failure of either but `FloodStop` (a dead session: `AuthKeyUnregisteredError`)
fails the pass at once, `state.last_pass` gets `fatal` = the class name (plus `net: true` for a
network error: `OSError`, `TimeoutError`), no ping goes out (the healthcheck turns red); then
`joins.process` (archived left, new joined); `active` channels -> messages with id >
`last_collected_id`, oldest first, in batches of `batch_size`, each batch upserted and
`last_collected_id` moved in one transaction (a failure resumes from there next pass). Then
`readmarks.sync`: the owner's read marks ahead of `channels.tg_read_id` go to Telegram
(channels failed this pass skipped). Then,
once per `recheck_hours`, `recheck.check_channels` (username, title, membership) and
`recheck` of recent posts of channels still active. A failing channel gets its error on the
row and in `state.last_pass`; the pass goes on. Any other recheck failure ->
`last_pass.errors["recheck"]` = class name, the recheck stays due. `FloodStop` (also on the
probe) ends the pass (an unfinished recheck reruns next pass). Then `state.last_pass` and the
healthcheck ping.
"""

import asyncio
import logging
import urllib.request
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool
from telethon import TelegramClient
from telethon.errors import ChannelInvalidError, ChannelPrivateError
from telethon.tl.functions.messages import GetHistoryRequest
from telethon.tl.functions.users import GetUsersRequest
from telethon.tl.types import InputPeerChannel, InputUserSelf

from app.collector import readmarks, recheck
from app.collector.joins import CLOSED, process
from app.collector.login import SESSION
from app.collector.normalize import normalize
from app.collector.store import (
    advance_collected,
    set_channel_error,
    upsert_posts,
    write_last_pass,
)
from app.collector.tg import FloodStop, Tg
from app.common.config import Config
from app.common.db import connect, make_pool
from app.common.migrate import pending
from app.common.state import get_state

LOCK_ID = 7302
CHANNEL = "channel_changed"
MIGRATIONS_WAIT_S = 5  # how often to look for applied migrations at start (not tunable)
PING_TIMEOUT_S = 10

# Unreadable channel -> status `error` with the fixed text CLOSED (concept «Writes to Telegram»).
UNAVAILABLE = (ChannelPrivateError, ChannelInvalidError)
# A failed connect or probe with these is a network failure (`last_pass.net`), not a dead session;
# ConnectionError is an OSError.
NET = (OSError, TimeoutError)

ACTIVE = """
SELECT id, tg_id, access_hash, last_collected_id, COALESCE(username, title, '#' || id)
FROM channels WHERE status = 'active' ORDER BY id
"""
POLLED = "UPDATE channels SET last_polled_at = now(), error = NULL WHERE id = %s"

log = logging.getLogger(__name__)

Joins = Callable[[Tg, AsyncConnectionPool], Awaitable[dict[str, str]]]
Ping = Callable[[], Awaitable[None]]


async def no_ping() -> None:
    return None


def http_ping(url: str | None) -> Ping:
    """GET `url` after each pass; failures log the class name only (the URL may hold a token)."""
    if not url:
        return no_ping

    def get() -> None:
        with urllib.request.urlopen(url, timeout=PING_TIMEOUT_S):
            pass

    async def ping() -> None:
        try:
            await asyncio.to_thread(get)
        except Exception as e:
            log.warning("healthcheck ping failed (%s)", type(e).__name__)

    return ping


def _utcnow() -> datetime:
    return datetime.now(UTC)


async def collect(tg: Tg, pool: AsyncConnectionPool, row: tuple, batch: int) -> int:
    """Fetch messages above `last_collected_id`, oldest first; returns the new posts count."""
    channel_id, tg_id, access_hash, last, _ = row
    peer = InputPeerChannel(tg_id, access_hash or 0)
    new = 0
    while True:
        # offset_id = last + 1 with add_offset = -batch: the `batch` messages just above `last`.
        # min_id stays 0 (Telegram may return nothing with it); filtered here instead.
        res = await tg.call(
            GetHistoryRequest(
                peer=peer,
                offset_id=last + 1,
                offset_date=None,
                add_offset=-batch,
                limit=batch,
                max_id=0,
                min_id=0,
                hash=0,
            )
        )
        msgs = sorted((m for m in res.messages if m.id > last), key=lambda m: m.id)
        if not msgs:
            break
        posts = [p for m in msgs if (p := normalize(m)) is not None]
        async with pool.connection() as conn:
            new += await upsert_posts(conn, channel_id, posts)
            await advance_collected(conn, channel_id, msgs[-1].id)
        last = msgs[-1].id
        if len(msgs) < batch:  # fewer than asked: reached the newest message
            break
    async with pool.connection() as conn:
        await conn.execute(POLLED, (channel_id,))
    return new


async def _fail(pool: AsyncConnectionPool, channel_id: int, e: Exception) -> str:
    """Record a channel failure: unreadable -> status `error`; else class name, stays active."""
    if isinstance(e, UNAVAILABLE):
        text, status = CLOSED, "error"
    else:
        text, status = type(e).__name__, None
    async with pool.connection() as conn:
        await set_channel_error(conn, channel_id, text, status)
    return text


async def run_pass(
    tg: Tg,
    pool: AsyncConnectionPool,
    *,
    joins: Joins = process,
    ping: Ping = no_ping,
    now: Callable[[], datetime] = _utcnow,
) -> bool:
    """One pass; returns False if skipped because of `flood_until`.

    A disconnected client is connected first. A failed connect or probe writes `last_pass` with
    `fatal` (and `net` for `NET` errors) and returns True without joins and ping.
    """
    if tg.flood_until is not None and now() < tg.flood_until:
        log.info("pass skipped: Telegram calls paused until %s", tg.flood_until.isoformat())
        return False
    new = 0
    errors: dict[str, str] = {}
    try:
        try:
            if not tg.client.is_connected():  # Telethon gave up reconnecting (N20)
                await tg.client.connect()
            await tg.call(GetUsersRequest(id=[InputUserSelf()]))  # session probe, a read
        except FloodStop:
            raise
        except Exception as e:
            fatal = type(e).__name__
            net = isinstance(e, NET)
            async with pool.connection() as conn:
                await write_last_pass(conn, now(), 0, {}, fatal=fatal, net=net)
            if net:
                log.error("pass failed: Telegram unreachable (%s)", fatal)
            else:
                log.error("pass failed: session check raised %s; run ops/login.sh", fatal)
            return True
        errors |= await joins(tg, pool)
        async with pool.connection() as conn:
            batch = await get_state(conn, "batch_size")
            rows = await (await conn.execute(ACTIVE)).fetchall()
            start = await recheck.since(conn, now())
        failed: set[int] = set()
        for row in rows:
            try:
                new += await collect(tg, pool, row, batch)
            except FloodStop:
                raise
            except Exception as e:
                failed.add(row[0])
                errors[row[4]] = await _fail(pool, row[0], e)
                log.warning("channel %s failed: %s", row[4], errors[row[4]])
        errors |= await readmarks.sync(tg, pool, failed)
        if start is not None:
            try:
                began, changed = now(), 0
                errors |= await recheck.check_channels(tg, pool, batch)
                async with pool.connection() as conn:  # the check may have moved channels out
                    active = {r[0] for r in await (await conn.execute(ACTIVE)).fetchall()}
                for row in rows:
                    if row[0] in failed or row[0] not in active:
                        continue
                    try:
                        changed += await recheck.recheck(tg, pool, row, start, batch, now())
                    except FloodStop:
                        raise
                    except Exception as e:
                        errors[row[4]] = await _fail(pool, row[0], e)
                        log.warning("channel %s recheck failed: %s", row[4], errors[row[4]])
                async with pool.connection() as conn:
                    await recheck.done(conn, began)
                log.info("recheck done: %d posts edited or deleted", changed)
            except FloodStop:
                raise
            except Exception as e:  # not one channel's failure: the recheck stays due (N11)
                errors["recheck"] = type(e).__name__
                log.warning("recheck failed (%s)", errors["recheck"])
    except FloodStop as e:
        log.warning("pass stopped: Telegram calls paused until %s", e.until.isoformat())
    async with pool.connection() as conn:
        await write_last_pass(conn, now(), new, errors)
    log.info("pass done: %d new posts, %d channel errors", new, len(errors))
    await ping()
    return True


async def wait_notify(listen: AsyncConnection, timeout: float) -> bool:
    """Wait up to `timeout` s for `NOTIFY channel_changed`; True if one came (others drained)."""
    woke = False
    async for _ in listen.notifies(timeout=timeout, stop_after=1):
        woke = True
    if woke:
        async for _ in listen.notifies(timeout=0):
            pass
    return woke


async def serve(
    client: Any,
    pool: AsyncConnectionPool,
    listen: AsyncConnection,
    *,
    joins: Joins = process,
    ping: Ping = no_ping,
    now: Callable[[], datetime] = _utcnow,
    passes: int | None = None,
    **tg_kw: Any,
) -> None:
    """Run passes forever (or `passes` times); `listen` must already `LISTEN channel_changed`.

    A new `Tg` per pass picks up changed `state` limits; `tg_kw` (`sleep`, `clock`) go to it.
    """
    done = 0
    while True:
        tg = await Tg.create(client, pool, now=now, **tg_kw)
        await run_pass(tg, pool, joins=joins, ping=ping, now=now)
        done += 1
        if passes is not None and done >= passes:
            return
        async with pool.connection() as conn:
            minutes = await get_state(conn, "poll_minutes")
        await wait_notify(listen, minutes * 60)


def _client(session: Path, api_id: int, api_hash: str) -> Any:
    # No update loop: it would make Telegram calls outside the request wrapper.
    return TelegramClient(str(session), api_id, api_hash, receive_updates=False)


async def main(
    cfg: Config,
    *,
    session: Path = SESSION,
    make_client: Callable[[Path, int, str], Any] = _client,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
) -> None:
    """`python -m app.collector`: lock, wait for migrations and a session, then serve forever."""
    listen = await connect(cfg.database_url, autocommit=True)
    async with listen:
        log.info("taking collector lock %d", LOCK_ID)
        await listen.execute("SELECT pg_advisory_lock(%s)", (LOCK_ID,))
        if await pending(listen):
            log.info("waiting for migrations (applied by mcp on start)")
            while await pending(listen):
                await sleep(MIGRATIONS_WAIT_S)
        async with make_pool(cfg.database_url) as pool:
            if not _ready(cfg, session):
                log.warning(
                    "TG_API_ID, TG_API_HASH or the session file is missing; waiting."
                    " Set them in .env and run ops/login.sh."
                )
                while not _ready(cfg, session):
                    async with pool.connection() as conn:
                        minutes = await get_state(conn, "poll_minutes")
                    await sleep(minutes * 60)
            await listen.execute(f"LISTEN {CHANNEL}")
            client = make_client(session, cfg.tg_api_id, cfg.tg_api_hash)
            try:  # each pass connects the client if needed (`run_pass`)
                await serve(client, pool, listen, ping=http_ping(cfg.healthcheck_url))
            finally:
                await client.disconnect()


def _ready(cfg: Config, session: Path) -> bool:
    return cfg.tg_api_id is not None and bool(cfg.tg_api_hash) and session.exists()
