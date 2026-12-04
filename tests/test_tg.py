"""`app/collector/tg.py`: pauses, FloodWait retries, both flood marks, request whitelist."""

import pkgutil
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import telethon.tl.functions as functions
from telethon.tl.functions.channels import JoinChannelRequest
from telethon.tl.functions.contacts import ResolveUsernameRequest
from telethon.tl.functions.messages import (
    GetHistoryRequest,
    ImportChatInviteRequest,
    SendMessageRequest,
)
from telethon.tl.types import InputChannel, InputPeerChannel, InputPeerEmpty

from app.collector.tg import ALLOWED, JOIN_AREA, WRITES, FloodStop, JoinFloodStop, NotAllowed, Tg
from app.common.db import make_pool
from app.common.state import get_state, set_state
from tests.fakes import FakeClient, FakeClock, message

pytestmark = pytest.mark.anyio

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)


def history(channel: int = 1, limit: int = 100, min_id: int = 0) -> GetHistoryRequest:
    return GetHistoryRequest(
        peer=InputPeerChannel(channel, 0),
        offset_id=0,
        offset_date=None,
        add_offset=0,
        limit=limit,
        max_id=0,
        min_id=min_id,
        hash=0,
    )


@pytest.fixture
async def pool(db_commit):
    async with make_pool(db_commit) as p:
        yield p


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def client() -> FakeClient:
    return FakeClient({1: [message(1, i, f"post {i}") for i in range(1, 6)]})


async def make_tg(pool, client, clock, now: datetime = NOW) -> Tg:
    return await Tg.create(client, pool, sleep=clock.sleep, clock=clock, now=lambda: now)


async def stored_until(pool, key: str = "flood_until") -> str | None:
    async with pool.connection() as conn:
        return await get_state(conn, key)


async def test_gap_between_starts(pool, client, clock):
    tg = await make_tg(pool, client, clock)
    assert client.flood_sleep_threshold == 0
    first = await tg.call(history(limit=2, min_id=1))
    assert [m.id for m in first.messages] == [5, 4]
    await tg.call(history())
    clock.t += 0.3  # the caller worked 0.3 s after the second start
    await tg.call(history())
    assert clock.sleeps == [1, pytest.approx(0.7)]
    assert client.names == ["GetHistoryRequest"] * 3


async def test_limits_from_state(pool, client, clock):
    async with pool.connection() as conn:
        await set_state(conn, "request_gap_s", 3)
        await set_state(conn, "flood_extra_s", 1)
    tg = await make_tg(pool, client, clock)
    client.floods = [4]
    await tg.call(history())
    await tg.call(history())
    assert clock.sleeps == [5, 3]  # FloodWait 4 + 1, then a full gap after the retry start


async def test_short_flood_retried(pool, client, clock):
    tg = await make_tg(pool, client, clock)
    client.floods = [10, 30]
    result = await tg.call(history(limit=1))
    assert [m.id for m in result.messages] == [5]
    assert clock.sleeps == [15, 35]
    assert len(client.calls) == 3
    assert await stored_until(pool) is None


async def test_retries_exhausted(pool, client, clock):
    tg = await make_tg(pool, client, clock)
    client.floods = [3, 3, 3]
    with pytest.raises(FloodStop) as e:
        await tg.call(history())
    assert clock.sleeps == [8, 8]
    assert len(client.calls) == 3
    assert e.value.until == NOW + timedelta(seconds=8)
    assert await stored_until(pool) == (NOW + timedelta(seconds=8)).isoformat()


async def test_long_flood_sets_flood_until(pool, client, clock):
    tg = await make_tg(pool, client, clock)
    client.floods = [31]
    with pytest.raises(FloodStop) as e:
        await tg.call(history())
    until = NOW + timedelta(seconds=36)
    assert e.value.until == until and clock.sleeps == []
    assert e.value.__suppress_context__
    assert await stored_until(pool) == until.isoformat()
    assert await stored_until(pool, "join_flood_until") is None

    with pytest.raises(FloodStop):  # same wrapper: no more calls
        await tg.call(history())
    with pytest.raises(FloodStop):  # the join area too
        await tg.call(ImportChatInviteRequest(hash="SECRETHASH"))
    with pytest.raises(FloodStop):  # next pass reads flood_until from state
        await (await make_tg(pool, client, clock)).call(history())
    assert len(client.calls) == 1

    later = await make_tg(pool, client, clock, now=until + timedelta(seconds=1))
    await later.call(history())
    assert len(client.calls) == 2


async def test_long_join_flood_pauses_only_joins(pool, client, clock):
    tg = await make_tg(pool, client, clock)
    client.floods_by = {"JoinChannelRequest": [31]}
    with pytest.raises(JoinFloodStop) as e:
        await tg.call(JoinChannelRequest(InputChannel(1, 0)))
    until = NOW + timedelta(seconds=36)
    assert e.value.until == until and not isinstance(e.value, FloodStop)
    assert await stored_until(pool, "join_flood_until") == until.isoformat()
    assert await stored_until(pool) is None

    joins = [
        JoinChannelRequest(InputChannel(1, 0)),
        ResolveUsernameRequest("econ"),
        ImportChatInviteRequest(hash="SECRETHASH"),
    ]
    for wrapper in (tg, await make_tg(pool, client, clock)):  # this pass and the next one
        for request in joins:
            with pytest.raises(JoinFloodStop):
                await wrapper.call(request)
        await wrapper.call(history())  # reads go on
    assert client.names == ["JoinChannelRequest", "GetHistoryRequest", "GetHistoryRequest"]

    later = await make_tg(pool, client, clock, now=until + timedelta(seconds=1))
    client.handlers["ResolveUsernameRequest"] = lambda r: "resolved"
    client.floods_by = {"ResolveUsernameRequest": [10], "ImportChatInviteRequest": [31]}
    assert await later.call(ResolveUsernameRequest("econ")) == "resolved"  # short one waited out
    assert clock.sleeps[-1] == 15
    with pytest.raises(JoinFloodStop) as e:
        await later.call(ImportChatInviteRequest(hash="SECRETHASH"))
    assert "SECRETHASH" not in str(e.value) and e.value.__suppress_context__
    assert "SECRETHASH" not in str(await stored_until(pool, "join_flood_until"))


async def test_not_allowed(pool, client, clock):
    tg = await make_tg(pool, client, clock)
    with pytest.raises(NotAllowed, match="SendMessageRequest"):
        await tg.call(SendMessageRequest(peer=InputPeerEmpty(), message="x"))
    assert client.calls == []


def test_whitelist():
    """Writes are exactly Hard rule 3; every allowed name is a real Telethon request."""
    assert WRITES == {
        "JoinChannelRequest",
        "CheckChatInviteRequest",
        "ImportChatInviteRequest",
        "LeaveChannelRequest",
        "ReadHistoryRequest",
    }
    assert "ReadHistoryRequest" not in JOIN_AREA  # its long FloodWait stops the pass
    names = {"GetHistoryRequest"}
    for mod in pkgutil.iter_modules(functions.__path__):
        module = __import__(f"telethon.tl.functions.{mod.name}", fromlist=["_"])
        names |= {n for n in dir(module) if n.endswith("Request")}
    assert ALLOWED <= names


def test_guard_collector_requests():
    """Every `*Request` name in app/collector/ is whitelisted; Telethon only in the collector."""
    for path in (ROOT / "app").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "collector" in path.relative_to(ROOT).parts:
            used = set(re.findall(r"\b\w+Request\b", text))
            assert used <= ALLOWED, f"{path.name}: {sorted(used - ALLOWED)}"
        else:
            assert "telethon" not in text, path
