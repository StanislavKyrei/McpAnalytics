"""New and archived channels (`app/collector/joins.py`): identify, join limits, history, leave."""

import inspect
import logging
import traceback
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from telethon.errors import (
    ChannelsTooMuchError,
    FloodWaitError,
    InviteHashExpiredError,
    InviteRequestSentError,
    UsernameNotOccupiedError,
)
from telethon.tl.types import ChatInvite, ChatInviteAlready, PhotoEmpty

from app.collector import joins, poll
from app.collector.joins import (
    CLOSED,
    EXPIRED,
    OTHER,
    REQUESTED,
    TOO_MANY,
    invite_hash,
    process,
)
from app.collector.tg import FloodStop, Tg
from app.common.db import make_pool
from app.common.state import get_state, set_state
from tests.fakes import FakeClient, FakeClock, message, tg_channel

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
SECRET = "SECRETHASH"


@pytest.fixture
async def pool(db_commit):
    async with make_pool(db_commit) as p:
        yield p


async def one(pool, query: str, params: tuple = ()):
    async with pool.connection() as conn:
        return await (await conn.execute(query, params)).fetchone()


async def add(pool, username=None, invite=None, status="new", tg_id=None) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO channels (username, invite, status, tg_id, access_hash)"
            " VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (username, invite, status, tg_id, tg_id and tg_id * 10),
        )
        return (await cur.fetchone())[0]


async def row(pool, ch: int) -> tuple:
    return await one(
        pool,
        "SELECT status, error, tg_id, access_hash, last_collected_id, joined_at FROM channels"
        " WHERE id = %s",
        (ch,),
    )


async def run(client, pool, now: datetime = NOW) -> dict:
    clock = FakeClock()
    tg = await Tg.create(client, pool, sleep=clock.sleep, clock=clock, now=lambda: now)
    return await process(tg, pool, now=lambda: now)


class Telegram:
    """Handlers for a FakeClient: public channels by username, membership in `members`."""

    def __init__(self, client: FakeClient, names: dict[str, int], members: set[int]) -> None:
        self.names = names
        self.members = members
        client.handlers |= {
            "ResolveUsernameRequest": self.resolve,
            "GetChannelsRequest": self.get,
            "JoinChannelRequest": self.join,
            "LeaveChannelRequest": self.leave,
        }

    def chat(self, tg_id: int):
        name = next((n for n, i in self.names.items() if i == tg_id), None)
        return tg_channel(tg_id, name, left=tg_id not in self.members)

    def resolve(self, r):
        if r.username not in self.names:
            raise UsernameNotOccupiedError(r)
        return SimpleNamespace(chats=[self.chat(self.names[r.username])], users=[])

    def get(self, r):
        return SimpleNamespace(chats=[self.chat(c.channel_id) for c in r.id])

    def join(self, r):
        self.members.add(r.channel.channel_id)
        return SimpleNamespace(chats=[self.chat(r.channel.channel_id)])

    def leave(self, r):
        self.members.discard(r.channel.channel_id)
        return SimpleNamespace(chats=[])


async def test_member_by_username_loads_history_without_join(pool):
    ch = await add(pool, "econ")
    async with pool.connection() as conn:
        await set_state(conn, "batch_size", 2)
        await conn.execute("INSERT INTO read_state VALUES (1, %s, 9)", (ch,))
    old = message(100, 1, "too old", date=NOW - timedelta(days=31))
    client = FakeClient({100: [old] + [message(100, i, f"post {i}") for i in range(2, 6)]})
    Telegram(client, {"econ": 100}, members={100})

    assert await run(client, pool) == {}
    assert client.names == ["ResolveUsernameRequest"] + ["GetHistoryRequest"] * 3
    assert [r.offset_id for r in client.calls[1:]] == [0, 4, 2]  # newest first
    assert await row(pool, ch) == ("active", None, 100, 1000, 5, None)
    assert await one(pool, "SELECT title FROM channels WHERE id = %s", (ch,)) == ("Channel 100",)
    assert await one(pool, "SELECT array_agg(msg_id ORDER BY msg_id) FROM posts") == ([2, 3, 4, 5],)
    assert await one(pool, "SELECT read_until_id FROM read_state") == (9,)  # forward only

    async with pool.connection() as conn:
        await conn.execute("DELETE FROM read_state")
        await conn.execute("UPDATE channels SET status = 'new' WHERE id = %s", (ch,))
    client.calls.clear()
    assert await run(client, pool) == {}
    assert client.names[0] == "GetChannelsRequest"  # tg_id known: no lookup by name
    assert await one(pool, "SELECT count(*) FROM posts") == (4,)  # no duplicates
    assert await one(pool, "SELECT reader_id, read_until_id FROM read_state") == (1, 5)


async def test_join_limits_per_pass_and_per_day(pool):
    a, b, c = [await add(pool, name) for name in ("a", "b", "c")]
    async with pool.connection() as conn:
        await set_state(conn, "join_per_day", 2)
    client = FakeClient()
    Telegram(client, {"a": 1, "b": 2, "c": 3}, members=set())

    await run(client, pool)
    assert client.names.count("JoinChannelRequest") == 1
    assert (await row(pool, a))[:2] == ("active", None)
    assert (await row(pool, a))[5] == NOW
    assert await row(pool, b) == ("joining", None, 2, 20, 0, None)
    assert await row(pool, c) == ("joining", None, 3, 30, 0, None)

    client.calls.clear()
    later = NOW + timedelta(hours=1)
    await run(client, pool, later)
    assert "ResolveUsernameRequest" not in client.names
    assert client.names.count("JoinChannelRequest") == 1
    assert (await row(pool, b))[0] == "active"

    client.calls.clear()
    await run(client, pool, NOW + timedelta(hours=2))  # 2 joins in 24 h
    assert "JoinChannelRequest" not in client.names
    assert (await row(pool, c))[0] == "joining"

    await run(client, pool, NOW + timedelta(hours=24, minutes=1))  # the first join aged out
    assert (await row(pool, c))[0] == "active"


async def test_invites_already_member_import_and_request(pool):
    member = await add(pool, invite="https://t.me/+HASHA")
    fresh = await add(pool, invite="t.me/joinchat/HASHB")
    closed = await add(pool, invite="+HASHC")
    client = FakeClient()
    approved = False
    request = ChatInvite(
        title="c", photo=PhotoEmpty(id=0), participants_count=0, color=0, request_needed=True
    )

    def check(r):
        if r.hash == "HASHA":
            return ChatInviteAlready(chat=tg_channel(1))
        if r.hash == "HASHB":
            return ChatInvite(title="b", photo=PhotoEmpty(id=0), participants_count=0, color=0)
        return ChatInviteAlready(chat=tg_channel(3)) if approved else request

    def import_(r):
        if r.hash == "HASHC":
            raise InviteRequestSentError(r)
        return SimpleNamespace(chats=[tg_channel(2, "public_b")])

    client.handlers |= {"CheckChatInviteRequest": check, "ImportChatInviteRequest": import_}
    assert await run(client, pool) == {}
    assert await row(pool, member) == ("active", None, 1, 10, 0, None)  # no join used
    assert await row(pool, fresh) == ("active", None, 2, 20, 0, NOW)
    assert await one(pool, "SELECT username FROM channels WHERE id = %s", (fresh,)) == ("public_b",)
    assert await row(pool, closed) == ("new", None, None, None, 0, None)  # 1 join per pass
    assert client.names.count("ImportChatInviteRequest") == 1

    errors = await run(client, pool, NOW + timedelta(hours=2))
    assert errors == {f"#{closed}": REQUESTED}
    assert (await row(pool, closed))[:2] == ("joining", REQUESTED)

    client.calls.clear()
    assert await run(client, pool, NOW + timedelta(hours=3)) == {}
    assert client.names == ["CheckChatInviteRequest"]  # the request is not sent again

    approved = True
    await run(client, pool, NOW + timedelta(hours=4))
    assert (await row(pool, closed))[:3] == ("active", None, 3)


async def test_errors_are_fixed_texts_without_invite_hash(pool, caplog):
    expired = await add(pool, invite=f"https://t.me/+{SECRET}1")
    too_many = await add(pool, invite=f"https://t.me/+{SECRET}2")
    broken = await add(pool, invite=f"https://t.me/+{SECRET}3")
    missing = await add(pool, "nobody")
    client = FakeClient()
    Telegram(client, {}, members=set())

    def check(r):
        if r.hash.endswith("1"):
            raise InviteHashExpiredError(r)
        if r.hash.endswith("3"):
            raise RuntimeError(f"boom {r.hash}")
        return ChatInvite(title="t", photo=PhotoEmpty(id=0), participants_count=0, color=0)

    def import_(r):
        raise ChannelsTooMuchError(r)

    client.handlers |= {"CheckChatInviteRequest": check, "ImportChatInviteRequest": import_}
    caplog.set_level(logging.DEBUG)
    errors = await run(client, pool)
    assert errors == {
        f"#{expired}": EXPIRED,
        f"#{too_many}": TOO_MANY,
        f"#{broken}": OTHER,
        "nobody": CLOSED,
    }
    for ch, text in ((expired, EXPIRED), (too_many, TOO_MANY), (broken, OTHER), (missing, CLOSED)):
        assert (await row(pool, ch))[:2] == ("error", text)
    assert "RuntimeError" in caplog.text
    assert SECRET not in caplog.text

    # A long FloodWait on the import: FloodStop leaves the pass without the hash.
    stuck = await add(pool, invite=f"+{SECRET}4")

    def flood(r):
        raise FloodWaitError(r, capture=3600)

    client.handlers["ImportChatInviteRequest"] = flood
    with pytest.raises(FloodStop) as info:
        await run(client, pool)
    text = "".join(traceback.format_exception(info.value))
    assert SECRET not in text and SECRET not in repr(info.value.args)
    assert (await row(pool, stuck))[:2] == ("new", None)
    assert SECRET not in caplog.text
    async with pool.connection() as conn:
        assert SECRET not in str(await get_state(conn, "flood_until"))


async def test_archived_channels_are_left_once(pool):
    member = await add(pool, "gone", status="archived", tg_id=1)
    await add(pool, "left", status="archived", tg_id=2)
    await add(pool, "never", status="archived")
    await add(pool, "kept", status="paused", tg_id=4)
    client = FakeClient()
    telegram = Telegram(client, {}, members={1, 4})

    assert await run(client, pool) == {}
    assert client.names == ["GetChannelsRequest", "LeaveChannelRequest"]
    assert [c.channel_id for c in client.calls[0].id] == [1, 2]
    assert client.calls[1].channel.channel_id == 1
    assert telegram.members == {4}
    assert (await row(pool, member))[0] == "archived"

    client.calls.clear()
    await run(client, pool)
    assert client.names == ["GetChannelsRequest"]


@pytest.mark.parametrize(
    "invite",
    [
        "https://t.me/+AbC_1",
        "t.me/joinchat/AbC_1",
        "https://t.me/joinchat/AbC_1/",
        "+AbC_1",
        "AbC_1",
    ],
)
def test_invite_hash(invite):
    assert invite_hash(invite) == "AbC_1"


def test_poll_uses_process():
    for fn in (poll.run_pass, poll.serve):
        assert inspect.signature(fn).parameters["joins"].default is joins.process
    assert poll.CLOSED == CLOSED
