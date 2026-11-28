"""Poll loop (`app/collector/poll.py`): batches, resume, per-channel failures, flood, NOTIFY."""

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import anyio
import pytest
from telethon.errors import AuthKeyUnregisteredError, ChannelPrivateError
from telethon.tl.types import MessageService, PageBlockTitle, TextPlain

from app.collector import poll
from app.collector.health import check
from app.collector.poll import CLOSED, run_pass, serve
from app.collector.tg import Tg
from app.common.config import Config
from app.common.db import connect, make_pool
from app.common.state import get_state, set_state
from tests.fakes import FakeClient, FakeClock, message, rich, tg_channel

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)


@pytest.fixture
async def pool(db_commit):
    async with make_pool(db_commit) as p:
        async with p.connection() as conn:  # recheck not due: tested in tests/test_recheck.py
            await set_state(conn, "last_recheck_at", NOW.isoformat())
        yield p


async def one(pool, query: str, params: tuple = ()):
    async with pool.connection() as conn:
        return await (await conn.execute(query, params)).fetchone()


async def channel(pool, username: str, tg_id: int, status: str = "active") -> int:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO channels (username, tg_id, access_hash, status) VALUES (%s, %s, 7, %s)"
            " RETURNING id",
            (username, tg_id, status),
        )
        return (await cur.fetchone())[0]


async def set_states(pool, **values) -> None:
    async with pool.connection() as conn:
        for key, value in values.items():
            await set_state(conn, key, value)


def posts(tg_id: int, ids) -> list:
    return [message(tg_id, i, f"post {i}") for i in ids]


class Pings:
    def __init__(self) -> None:
        self.count = 0

    async def __call__(self) -> None:
        self.count += 1


async def no_joins(tg, pool) -> dict:
    return {}


async def make_tg(client, pool) -> Tg:
    clock = FakeClock()
    return await Tg.create(client, pool, sleep=clock.sleep, clock=clock, now=lambda: NOW)


async def a_pass(client, pool, **kw) -> bool:
    return await run_pass(await make_tg(client, pool), pool, now=lambda: NOW, **kw)


async def collected(pool, ch: int) -> tuple:
    return await one(
        pool,
        "SELECT c.last_collected_id, c.status, c.error, count(p.id) FROM channels c"
        " LEFT JOIN posts p ON p.channel_id = c.id WHERE c.id = %s"
        " GROUP BY c.last_collected_id, c.status, c.error",
        (ch,),
    )


async def test_pass_collects_oldest_first_in_batches(pool):
    ch = await channel(pool, "econ", 100)
    await channel(pool, "waiting", 200, status="new")
    await set_states(pool, batch_size=2)
    service = MessageService(id=6, peer_id=None, action=None, date=NOW)
    client = FakeClient({100: [*posts(100, range(1, 6)), service], 200: posts(200, [1])})
    pings = Pings()

    assert await a_pass(client, pool, ping=pings, joins=no_joins) is True
    assert await collected(pool, ch) == (6, "active", None, 5)
    assert client.names == ["GetUsersRequest"] + ["GetHistoryRequest"] * 4
    assert [r.offset_id for r in client.calls[1:]] == [1, 3, 5, 7]  # 1-2, 3-4, 5-6, none above 6
    assert await one(pool, "SELECT last_polled_at IS NOT NULL FROM channels WHERE id = %s", (ch,))
    async with pool.connection() as conn:
        assert await get_state(conn, "last_pass") == {
            "at": NOW.isoformat(),
            "new_posts": 5,
            "errors": {},
        }
    assert pings.count == 1

    client.messages[100] += posts(100, [7])
    assert await a_pass(client, pool, ping=pings, joins=no_joins) is True
    assert await collected(pool, ch) == (7, "active", None, 6)
    assert (await one(pool, "SELECT value FROM state WHERE key = 'last_pass'"))[0]["new_posts"] == 1


async def test_pass_collects_rich_posts(pool):
    ch = await channel(pool, "econ", 100)
    longread = rich(PageBlockTitle(TextPlain("Title")), "body")
    client = FakeClient({100: [*posts(100, [1]), message(100, 2, "", rich_message=longread)]})

    assert await a_pass(client, pool, joins=no_joins) is True
    assert await collected(pool, ch) == (2, "active", None, 2)
    texts = "SELECT array_agg(text ORDER BY msg_id) FROM posts WHERE channel_id = %s"
    assert await one(pool, texts, (ch,)) == (["post 1", "Title\nbody"],)


async def test_resume_after_failure(pool):
    ch = await channel(pool, "econ", 100)
    await set_states(pool, batch_size=2)
    client = FakeClient({100: posts(100, range(1, 6))})
    calls = 0

    def flaky(request):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise TimeoutError("secret detail")
        return client._history(request)

    client.handlers["GetHistoryRequest"] = flaky
    await a_pass(client, pool)
    assert await collected(pool, ch) == (2, "active", "TimeoutError", 2)
    async with pool.connection() as conn:
        assert (await get_state(conn, "last_pass"))["errors"] == {"econ": "TimeoutError"}

    await a_pass(client, pool)
    assert await collected(pool, ch) == (5, "active", None, 5)
    histories = [r for r in client.calls if type(r).__name__ == "GetHistoryRequest"]
    assert [r.offset_id for r in histories] == [1, 3, 3, 5]


async def test_one_channel_fails_others_collected(pool):
    closed = await channel(pool, "closed", 100)
    flaky = await channel(pool, "flaky", 200)
    good = await channel(pool, "good", 300)
    client = FakeClient({300: posts(300, [1, 2])})

    def history(request):
        tg_id = request.peer.channel_id
        if tg_id == 100:
            raise ChannelPrivateError(request)
        if tg_id == 200:
            raise ConnectionError("detail with secret")
        return client._history(request)

    client.handlers["GetHistoryRequest"] = history
    await a_pass(client, pool)
    assert await collected(pool, closed) == (0, "error", CLOSED, 0)
    assert await collected(pool, flaky) == (0, "active", "ConnectionError", 0)
    assert await collected(pool, good) == (2, "active", None, 2)
    async with pool.connection() as conn:
        last = await get_state(conn, "last_pass")
    assert last["errors"] == {"closed": CLOSED, "flaky": "ConnectionError"}
    assert last["new_posts"] == 2
    assert "secret" not in str(last)


async def test_joins_hook_runs_first_and_reports_errors(pool):
    seen = []

    async def joins(tg, p):
        seen.append(await one(p, "SELECT count(*) FROM posts"))
        return {"newbie": "прочее"}

    await a_pass(FakeClient(), pool, joins=joins)
    assert seen == [(0,)]
    async with pool.connection() as conn:
        assert (await get_state(conn, "last_pass"))["errors"] == {"newbie": "прочее"}


async def test_flood_until_skips_pass(pool):
    await channel(pool, "econ", 100)
    await set_states(pool, flood_until=(NOW + timedelta(minutes=5)).isoformat())
    client = FakeClient({100: posts(100, [1])})
    pings = Pings()
    assert await a_pass(client, pool, ping=pings) is False
    assert client.calls == []
    assert pings.count == 0
    async with pool.connection() as conn:
        assert await get_state(conn, "last_pass") is None

    await set_states(pool, flood_until=(NOW - timedelta(seconds=1)).isoformat())
    assert await a_pass(client, pool, ping=pings) is True
    assert pings.count == 1


async def test_long_flood_stops_pass(pool):
    first = await channel(pool, "first", 100)
    second = await channel(pool, "second", 200)
    client = FakeClient({100: posts(100, [1]), 200: posts(200, [1])})
    client.floods_by = {"GetHistoryRequest": [3600]}
    pings = Pings()
    await a_pass(client, pool, ping=pings)
    assert client.names == ["GetUsersRequest", "GetHistoryRequest"]  # second channel not asked
    assert await collected(pool, first) == (0, "active", None, 0)
    assert await collected(pool, second) == (0, "active", None, 0)
    async with pool.connection() as conn:
        assert await get_state(conn, "flood_until") is not None
        assert (await get_state(conn, "last_pass"))["errors"] == {}
    assert pings.count == 1


async def test_dead_session_fails_pass(pool):
    ch = await channel(pool, "econ", 100)
    client = FakeClient({100: posts(100, [1])})

    def dead(request):
        raise AuthKeyUnregisteredError(request)

    client.handlers["GetUsersRequest"] = dead
    joined = []

    async def joins(tg, p):
        joined.append(1)
        return {}

    pings = Pings()
    assert await a_pass(client, pool, ping=pings, joins=joins) is True
    assert client.names == ["GetUsersRequest"]  # no joins, no history
    assert joined == []
    assert await collected(pool, ch) == (0, "active", None, 0)
    async with pool.connection() as conn:
        last = await get_state(conn, "last_pass")
        assert last == {
            "at": NOW.isoformat(),
            "new_posts": 0,
            "errors": {},
            "fatal": "AuthKeyUnregisteredError",
        }
        assert (await check(conn, NOW))[0] is False
    assert pings.count == 0


async def test_serve_reconnects_before_pass(pool):
    ch = await channel(pool, "econ", 100)
    client = FakeClient({100: posts(100, [1, 2])})
    client.disconnect_after = 1  # the probe is answered, then the link drops (N20)
    clock = FakeClock()
    kw = {"joins": no_joins, "now": lambda: NOW, "passes": 1, "sleep": clock.sleep, "clock": clock}

    await serve(client, pool, None, **kw)
    assert client.connects == 0
    assert await collected(pool, ch) == (0, "active", "ConnectionError", 0)
    assert client.is_connected() is False

    client.calls.clear()
    await serve(client, pool, None, **kw)
    assert client.connects == 1
    assert client.names == ["GetUsersRequest", "GetHistoryRequest"]
    assert await collected(pool, ch) == (2, "active", None, 2)
    async with pool.connection() as conn:
        assert (await get_state(conn, "last_pass"))["errors"] == {}


async def test_connect_failure_fails_pass(pool):
    ch = await channel(pool, "econ", 100)
    client = FakeClient({100: posts(100, [1])})
    client.connected = False
    client.connect_fails = [OSError("network is unreachable: secret detail")]
    joined = []

    async def joins(tg, p):
        joined.append(1)
        return {}

    pings = Pings()
    assert await a_pass(client, pool, ping=pings, joins=joins) is True
    assert client.connects == 1
    assert client.calls == []
    assert joined == []
    assert await collected(pool, ch) == (0, "active", None, 0)
    async with pool.connection() as conn:
        assert await get_state(conn, "last_pass") == {
            "at": NOW.isoformat(),
            "new_posts": 0,
            "errors": {},
            "fatal": "OSError",
            "net": True,
        }
        assert (await check(conn, NOW))[0] is False
    assert pings.count == 0


async def test_probe_connection_error_is_net(pool):
    client = FakeClient()
    client.disconnect_after = 0
    pings = Pings()
    assert await a_pass(client, pool, ping=pings) is True
    assert client.names == ["GetUsersRequest"]
    async with pool.connection() as conn:
        last = await get_state(conn, "last_pass")
    assert (last["fatal"], last["net"]) == ("ConnectionError", True)
    assert pings.count == 0


async def test_long_flood_on_probe_stops_pass(pool):
    ch = await channel(pool, "econ", 100)
    client = FakeClient({100: posts(100, [1])})
    client.floods = [3600]
    pings = Pings()
    assert await a_pass(client, pool, ping=pings) is True
    assert client.names == ["GetUsersRequest"]
    assert await collected(pool, ch) == (0, "active", None, 0)
    async with pool.connection() as conn:
        assert await get_state(conn, "flood_until") is not None
        assert await get_state(conn, "last_pass") == {
            "at": NOW.isoformat(),
            "new_posts": 0,
            "errors": {},
        }
    assert pings.count == 1


async def test_long_join_flood_keeps_polling(pool):
    active = await channel(pool, "econ", 100)
    await channel(pool, "newbie", 300, status="new")
    client = FakeClient({100: posts(100, [1])})
    client.handlers["GetChannelsRequest"] = lambda r: SimpleNamespace(
        chats=[tg_channel(300, "newbie", left=True)]
    )
    client.floods_by = {"JoinChannelRequest": [3600]}
    assert await a_pass(client, pool) is True
    assert client.names == [
        "GetUsersRequest",
        "GetChannelsRequest",
        "JoinChannelRequest",
        "GetHistoryRequest",
    ]
    assert await collected(pool, active) == (1, "active", None, 1)
    async with pool.connection() as conn:
        assert await get_state(conn, "join_flood_until") is not None
        assert await get_state(conn, "flood_until") is None
        assert (await get_state(conn, "last_pass"))["errors"] == {}


async def test_notify_wakes_the_loop(pool, db_commit):
    await set_states(pool, poll_minutes=60)
    clock = FakeClock()
    pings = Pings()
    async with await connect(db_commit, autocommit=True) as listen:
        await listen.execute(f"LISTEN {poll.CHANNEL}")
        async with await connect(db_commit, autocommit=True) as other:
            with anyio.fail_after(10):
                async with anyio.create_task_group() as tg:
                    tg.start_soon(
                        lambda: serve(
                            FakeClient(),
                            pool,
                            listen,
                            ping=pings,
                            now=lambda: NOW,
                            passes=2,
                            sleep=clock.sleep,
                            clock=clock,
                        )
                    )
                    while pings.count < 1:
                        await anyio.sleep(0.05)
                    await other.execute(f"NOTIFY {poll.CHANNEL}")
                    await other.execute(f"NOTIFY {poll.CHANNEL}")
    assert pings.count == 2


async def test_wait_notify_times_out(db_commit):
    async with await connect(db_commit, autocommit=True) as listen:
        await listen.execute(f"LISTEN {poll.CHANNEL}")
        assert await poll.wait_notify(listen, 0.1) is False


async def test_main_waits_without_session(db_commit, tmp_path: Path, caplog):
    made = []

    class Stop(Exception):
        pass

    async def sleep(seconds):
        assert seconds == 20 * 60  # poll_minutes default
        raise Stop

    cfg = Config(database_url=db_commit, tg_api_id=1, tg_api_hash="h")
    caplog.set_level(logging.INFO, logger="app.collector.poll")
    with pytest.raises(Stop):
        await poll.main(
            cfg,
            session=tmp_path / "tg.session",
            make_client=lambda *a: made.append(a),
            sleep=sleep,
        )
    assert made == []
    assert sum("session file is missing" in r.message for r in caplog.records) == 1


async def test_http_ping_hides_url(monkeypatch, caplog):
    def boom(url, timeout):
        raise OSError(f"cannot reach {url}")

    monkeypatch.setattr(poll.urllib.request, "urlopen", boom)
    caplog.set_level(logging.WARNING, logger="app.collector.poll")
    await poll.http_ping("https://hc.example/secret-token")()
    assert "secret-token" not in caplog.text
    assert "OSError" in caplog.text
    assert poll.http_ping(None) is poll.no_ping
