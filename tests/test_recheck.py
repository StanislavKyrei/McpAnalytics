"""Recheck (`app/collector/recheck.py`) inside `poll.run_pass`: edits, deletions, views."""

from datetime import UTC, datetime, timedelta

import pytest
from telethon.errors import FloodWaitError
from telethon.tl.types import ChannelForbidden

from app.collector import recheck
from app.collector.joins import CLOSED
from app.collector.poll import run_pass
from app.collector.tg import Tg
from app.common.db import make_pool
from app.common.state import get_state, set_state
from tests.fakes import FakeClient, FakeClock, message, rich, tg_channel

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
DUE = (NOW - timedelta(hours=7)).isoformat()  # recheck_hours 6 have passed


@pytest.fixture
async def pool(db_commit):
    async with make_pool(db_commit) as p:
        yield p


async def one(pool, query: str, params: tuple = ()):
    async with pool.connection() as conn:
        return await (await conn.execute(query, params)).fetchone()


async def set_states(pool, **values) -> None:
    async with pool.connection() as conn:
        for key, value in values.items():
            await set_state(conn, key, value)


async def channel(pool, username: str, tg_id: int, status: str = "active") -> int:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO channels (username, tg_id, access_hash, status, member)"
            " VALUES (%s, %s, 7, %s, true) RETURNING id",
            (username, tg_id, status),
        )
        return (await cur.fetchone())[0]


async def no_joins(tg, pool) -> dict:
    return {}


async def a_pass(client, pool) -> None:
    clock = FakeClock()
    tg = await Tg.create(client, pool, sleep=clock.sleep, clock=clock, now=lambda: NOW)
    await run_pass(tg, pool, now=lambda: NOW, joins=no_joins)


async def post(pool, ch: int, msg_id: int) -> tuple:
    """(text, is_ad, edited_at, deleted_at, views, forwards, views_updated_at = NOW)."""
    return await one(
        pool,
        "SELECT text, is_ad, edited_at, deleted_at, views, forwards, views_updated_at = %s"
        " FROM posts WHERE channel_id = %s AND msg_id = %s",
        (NOW, ch, msg_id),
    )


def asked(client) -> list[list[int]]:
    """Message ids of every `GetMessagesRequest`, in order."""
    return [[i.id for i in r.id] for r in client.calls if type(r).__name__ == "GetMessagesRequest"]


async def collected(pool, client) -> None:
    """First pass collects the fixtures (recheck not due), then the call log is cleared."""
    await set_states(pool, last_recheck_at=NOW.isoformat())
    await a_pass(client, pool)
    client.calls.clear()


async def test_edits_deletions_and_views(pool):
    ch = await channel(pool, "econ", 100)
    old = NOW - timedelta(days=4)
    client = FakeClient(
        {
            100: [
                message(100, 1, "old post", date=old, views=5),
                message(100, 2, "plain news", views=10),
                message(100, 3, "will be removed", views=20),
                message(100, 4, "stays the same", views=30, forwards=1),
            ]
        }
    )
    await set_states(pool, batch_size=2)
    await collected(pool, client)

    client.messages[100] = [
        message(100, 1, "old post edited", date=old, views=6),
        message(100, 2, "plain news\n\nerid: 2Vtzq", views=11, forwards=2),
        message(100, 4, "stays the same", views=31, forwards=3),
        message(100, 5, "brand new", views=1),
    ]
    await set_states(pool, last_recheck_at=DUE)
    await a_pass(client, pool)

    assert asked(client) == [[2, 3], [4, 5]]  # recent posts only, by id, batch_size each
    assert await post(pool, ch, 1) == ("old post", False, None, None, 5, None, False)
    assert await post(pool, ch, 2) == ("plain news\n\nerid: 2Vtzq", True, NOW, None, 11, 2, True)
    assert await post(pool, ch, 3) == ("will be removed", False, None, NOW, 20, None, False)
    assert await post(pool, ch, 4) == ("stays the same", False, None, None, 31, 3, True)
    async with pool.connection() as conn:
        assert await get_state(conn, "last_recheck_at") == NOW.isoformat()
        assert (await get_state(conn, "last_pass"))["new_posts"] == 1

    # An edit back to a clean text drops is_ad; the deleted post is not asked again.
    client.messages[100][1] = message(100, 2, "plain news", views=12)
    await set_states(pool, last_recheck_at=DUE)
    client.calls.clear()
    await a_pass(client, pool)
    assert asked(client) == [[2, 4], [5]]
    assert await post(pool, ch, 2) == ("plain news", False, NOW, None, 12, None, True)


async def test_rich_post_edited_only_when_a_block_changes(pool):
    ch = await channel(pool, "econ", 100)
    client = FakeClient({100: [message(100, 1, "", views=5, rich_message=rich("intro", "body"))]})
    await collected(pool, client)

    client.messages[100] = [message(100, 1, "", views=6, rich_message=rich("intro", "body"))]
    await set_states(pool, last_recheck_at=DUE)
    await a_pass(client, pool)
    assert await post(pool, ch, 1) == ("intro\nbody", False, None, None, 6, None, True)

    client.messages[100] = [message(100, 1, "", views=7, rich_message=rich("intro", "new body"))]
    await set_states(pool, last_recheck_at=DUE)
    await a_pass(client, pool)
    assert await post(pool, ch, 1) == ("intro\nnew body", False, NOW, None, 7, None, True)


async def test_due_by_recheck_hours(pool):
    await channel(pool, "econ", 100)
    client = FakeClient({100: [message(100, 1, "news")]})
    await collected(pool, client)

    await set_states(pool, last_recheck_at=(NOW - timedelta(hours=2)).isoformat())
    await a_pass(client, pool)
    assert asked(client) == []
    assert "GetChannelsRequest" not in client.names  # channels are checked with the recheck
    await set_states(pool, recheck_hours=1)
    await a_pass(client, pool)
    assert asked(client) == [[1]]
    assert client.names.count("GetChannelsRequest") == 1
    async with pool.connection() as conn:
        assert await get_state(conn, "last_recheck_at") == NOW.isoformat()


async def test_channels_check_names_membership_and_forbidden(pool):
    renamed = await channel(pool, "econ", 100)
    left = await channel(pool, "gone", 200)
    paused = await channel(pool, "rest", 300, "paused")
    closed = await channel(pool, "closed", 400)
    await channel(pool, "old", 500, "archived")
    client = FakeClient({tg: [message(tg, 1, "news")] for tg in (100, 200, 400)})
    await set_states(pool, batch_size=2)
    await collected(pool, client)

    client.channels = {
        100: tg_channel(100, "econ_new", title="Economy"),
        200: tg_channel(200, "gone", left=True),
        300: tg_channel(300, "rest", left=True),
        400: ChannelForbidden(id=400, access_hash=7, title="x"),
        500: tg_channel(500, "old"),
    }
    await set_states(pool, last_recheck_at=DUE)
    await a_pass(client, pool)

    checks = [r for r in client.calls if type(r).__name__ == "GetChannelsRequest"]
    # batch_size each; archived not asked
    assert [[c.channel_id for c in r.id] for r in checks] == [[100, 200], [300, 400]]
    assert asked(client) == [[1]]  # only the channel still active is rechecked
    row = "SELECT username, old_usernames, title, member, status, error FROM channels WHERE id = %s"
    renamed_row = ("econ_new", ["econ"], "Economy", True, "active", None)
    assert await one(pool, row, (renamed,)) == renamed_row
    assert await one(pool, row, (left,)) == ("gone", [], "Channel 200", False, "joining", None)
    assert await one(pool, row, (paused,)) == ("rest", [], "Channel 300", False, "paused", None)
    assert await one(pool, row, (closed,)) == ("closed", [], None, False, "error", CLOSED)
    async with pool.connection() as conn:
        assert (await get_state(conn, "last_pass"))["errors"] == {"closed": CLOSED}
        assert await get_state(conn, "last_recheck_at") == NOW.isoformat()


async def test_channels_check_failed_batch(pool):
    ch = await channel(pool, "econ", 100)
    client = FakeClient({100: [message(100, 1, "news")]})
    await collected(pool, client)

    def fail(request):
        raise TimeoutError("secret detail")

    client.handlers["GetChannelsRequest"] = fail
    client.messages[100] = []
    await set_states(pool, last_recheck_at=DUE)
    await a_pass(client, pool)

    assert asked(client) == [[1]]  # the recheck goes on
    assert (await post(pool, ch, 1))[3] == NOW
    async with pool.connection() as conn:
        last = await get_state(conn, "last_pass")
    assert last["errors"] == {"channels check": "TimeoutError"}
    assert "secret" not in str(last)


async def test_channels_check_username_clash(pool):
    clash = await channel(pool, "econ", 100)
    renamed = await channel(pool, "news", 200)
    await channel(pool, "taken", 300, "archived")  # not checked; holds the username
    client = FakeClient({tg: [message(tg, 1, "news")] for tg in (100, 200)})
    await collected(pool, client)

    client.channels = {100: tg_channel(100, "Taken"), 200: tg_channel(200, "news_new")}
    await set_states(pool, last_recheck_at=DUE)
    await a_pass(client, pool)

    row = "SELECT username, title FROM channels WHERE id = %s"
    assert await one(pool, row, (clash,)) == ("econ", None)  # its savepoint rolled back
    assert await one(pool, row, (renamed,)) == ("news_new", "Channel 200")
    assert asked(client) == [[1], [1]]  # the recheck goes on for both
    async with pool.connection() as conn:
        last = await get_state(conn, "last_pass")
        assert await get_state(conn, "last_recheck_at") == NOW.isoformat()
    assert last["at"] == NOW.isoformat()
    assert last["errors"] == {"econ": "UniqueViolation"}


async def test_recheck_failure_keeps_pass(pool, monkeypatch):
    await channel(pool, "econ", 100)
    client = FakeClient({100: [message(100, 1, "news")]})
    await collected(pool, client)

    async def broken(tg, pool, batch):
        raise RuntimeError("secret detail")

    monkeypatch.setattr(recheck, "check_channels", broken)
    await set_states(pool, last_recheck_at=DUE)
    await a_pass(client, pool)

    assert asked(client) == []
    async with pool.connection() as conn:
        last = await get_state(conn, "last_pass")
        assert await get_state(conn, "last_recheck_at") == DUE  # due again next pass
    assert last["at"] == NOW.isoformat()
    assert last["errors"] == {"recheck": "RuntimeError"}
    assert "secret" not in str(last)


async def test_failing_channel_does_not_stop_recheck(pool):
    broken = await channel(pool, "broken", 100)
    down = await channel(pool, "down", 200)
    good = await channel(pool, "good", 300)
    client = FakeClient({tg: [message(tg, 1, "news")] for tg in (100, 200, 300)})
    await collected(pool, client)

    def by_id(request):
        if request.channel.channel_id == 100:
            raise TimeoutError("secret detail")
        return client._by_id(request)

    def history(request):
        if request.peer.channel_id == 200:
            raise ConnectionError("secret detail")
        return client._history(request)

    client.handlers = {"GetMessagesRequest": by_id, "GetHistoryRequest": history}
    client.messages[300] = []
    await set_states(pool, last_recheck_at=DUE)
    await a_pass(client, pool)

    # The channel that failed collecting is not rechecked; the others are.
    assert [r.channel.channel_id for r in client.calls if hasattr(r, "channel")] == [100, 300]
    error = "SELECT error FROM channels WHERE id = %s"
    assert await one(pool, error, (broken,)) == ("TimeoutError",)
    assert await one(pool, error, (down,)) == ("ConnectionError",)
    assert (await post(pool, good, 1))[3] == NOW
    async with pool.connection() as conn:
        last = await get_state(conn, "last_pass")
        assert await get_state(conn, "last_recheck_at") == NOW.isoformat()
    assert last["errors"] == {"broken": "TimeoutError", "down": "ConnectionError"}
    assert "secret" not in str(last)


async def test_flood_stop_leaves_recheck_due(pool):
    ch = await channel(pool, "econ", 100)
    client = FakeClient({100: [message(100, 1, "news")]})
    await collected(pool, client)

    def flood(request):
        raise FloodWaitError(request, capture=3600)

    client.handlers["GetMessagesRequest"] = flood
    client.messages[100] = []
    await set_states(pool, last_recheck_at=DUE)
    await a_pass(client, pool)

    assert await post(pool, ch, 1) == ("news", False, None, None, None, None, False)
    async with pool.connection() as conn:
        assert await get_state(conn, "last_recheck_at") == DUE
        assert await get_state(conn, "flood_until") is not None
        assert (await get_state(conn, "last_pass"))["at"] == NOW.isoformat()
