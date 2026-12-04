"""Read marks in Telegram (`app/collector/readmarks.py`) inside `poll.run_pass`."""

from datetime import UTC, datetime

import pytest
from telethon.errors import ChannelPrivateError, FloodWaitError

from app.collector import readmarks
from app.collector.poll import run_pass
from app.collector.tg import FloodStop, Tg
from app.common.db import make_pool
from app.common.state import get_state, set_state
from tests.fakes import FakeClient, FakeClock

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)


@pytest.fixture
async def pool(db_commit):
    async with make_pool(db_commit) as p:
        async with p.connection() as conn:  # recheck not due: only collect and read marks
            await set_state(conn, "last_recheck_at", NOW.isoformat())
        yield p


async def channel(
    pool, username: str, tg_id: int | None, mark: int, *, status="active", member=True, sent=0
) -> int:
    """A channel with reader 1's `read_until_id` = `mark` and `tg_read_id` = `sent`."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO channels (username, tg_id, access_hash, status, member, tg_read_id)"
            " VALUES (%s, %s, 7, %s, %s, %s) RETURNING id",
            (username, tg_id, status, member, sent),
        )
        ch = (await cur.fetchone())[0]
        await conn.execute(
            "INSERT INTO read_state (reader_id, channel_id, read_until_id) VALUES (1, %s, %s)",
            (ch, mark),
        )
        return ch


async def sent(pool, ch: int) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT tg_read_id FROM channels WHERE id = %s", (ch,))
        return (await cur.fetchone())[0]


async def tg_of(client, pool) -> Tg:
    clock = FakeClock()
    return await Tg.create(client, pool, sleep=clock.sleep, clock=clock, now=lambda: NOW)


async def no_joins(tg, pool) -> dict:
    return {}


async def a_pass(client, pool) -> None:
    await run_pass(await tg_of(client, pool), pool, now=lambda: NOW, joins=no_joins)


def marks(client) -> list[tuple[int, int]]:
    """(channel tg_id, max_id) of every `ReadHistoryRequest`, in order."""
    return [
        (r.channel.channel_id, r.max_id)
        for r in client.calls
        if type(r).__name__ == "ReadHistoryRequest"
    ]


async def test_mark_sent_once(pool):
    ch = await channel(pool, "econ", 100, 42)
    client = FakeClient({100: []})

    await a_pass(client, pool)
    assert marks(client) == [(100, 42)]
    assert await sent(pool, ch) == 42

    client.calls.clear()
    await a_pass(client, pool)
    assert marks(client) == []


async def test_only_member_channels_with_a_mark_ahead(pool):
    await channel(pool, "left", 101, 5, member=False)
    await channel(pool, "noid", None, 5, status="joining", member=False)
    await channel(pool, "arch", 103, 5, status="archived")
    await channel(pool, "err", 104, 5, status="error")
    await channel(pool, "done", 105, 5, sent=5)
    paused = await channel(pool, "pause", 106, 9, status="paused")
    client = FakeClient({})

    errors = await readmarks.sync(await tg_of(client, pool), pool, set())

    assert errors == {}
    assert marks(client) == [(106, 9)]
    assert await sent(pool, paused) == 9


async def test_failed_channel_keeps_its_mark(pool):
    bad = await channel(pool, "bad", 100, 10)
    good = await channel(pool, "good", 200, 20)
    client = FakeClient({100: [], 200: []})

    def read(request):
        if request.channel.channel_id == 100:
            raise ChannelPrivateError(request)
        return True

    client.handlers["ReadHistoryRequest"] = read
    await a_pass(client, pool)

    assert await sent(pool, bad) == 0
    assert await sent(pool, good) == 20
    async with pool.connection() as conn:
        assert (await get_state(conn, "last_pass"))["errors"] == {"bad": "ChannelPrivateError"}
        cur = await conn.execute("SELECT status FROM channels WHERE id = %s", (bad,))
        assert (await cur.fetchone())[0] == "active"


async def test_skip_channels_failed_this_pass(pool):
    ch = await channel(pool, "econ", 100, 10)
    client = FakeClient({})

    assert await readmarks.sync(await tg_of(client, pool), pool, {ch}) == {}
    assert marks(client) == []
    assert await sent(pool, ch) == 0


async def test_flood_stops_the_pass(pool):
    ch = await channel(pool, "econ", 100, 10)
    client = FakeClient({100: []})

    def flood(request):
        raise FloodWaitError(request, capture=3600)

    client.handlers["ReadHistoryRequest"] = flood
    with pytest.raises(FloodStop):
        await readmarks.sync(await tg_of(client, pool), pool, set())
    assert await sent(pool, ch) == 0

    async with pool.connection() as conn:
        await set_state(conn, "flood_until", None)
    await a_pass(client, pool)  # the pass stops but still writes last_pass, no fatal
    assert await sent(pool, ch) == 0
    async with pool.connection() as conn:
        assert await get_state(conn, "flood_until") is not None
        last = await get_state(conn, "last_pass")
    assert last["at"] == NOW.isoformat() and "fatal" not in last
