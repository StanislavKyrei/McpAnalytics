"""New and archived channels (`app/collector/joins.py`): identify, join limits, history, leave."""

import inspect
import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from telethon.errors import (
    ChannelInvalidError,
    ChannelPrivateError,
    ChannelsTooMuchError,
    FloodWaitError,
    InviteHashExpiredError,
    InviteRequestSentError,
    UsernameNotOccupiedError,
    UserNotParticipantError,
)
from telethon.tl.types import ChannelForbidden, ChatInvite, ChatInviteAlready, PhotoEmpty

from app.collector import joins, poll
from app.collector.joins import (
    CLOSED,
    DUPLICATE,
    EXPIRED,
    OTHER,
    REQUESTED,
    TOO_MANY,
    invite_hash,
    process,
)
from app.collector.tg import Tg
from app.common.db import make_pool
from app.common.state import get_state, set_state
from tests.fakes import FakeClient, FakeClock, message, rich, tg_channel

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


async def add(pool, username=None, invite=None, status="new", tg_id=None, member=False) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO channels (username, invite, status, tg_id, access_hash, member)"
            " VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
            (username, invite, status, tg_id, tg_id and tg_id * 10, member),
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
    assert await one(pool, "SELECT count(*) FROM read_state") == (0,)  # collected: marks kept


async def test_history_of_new_channel_keeps_rich_posts(pool):
    ch = await add(pool, "econ")
    client = FakeClient(
        {100: [message(100, 1, "post"), message(100, 2, "", rich_message=rich("long"))]}
    )
    Telegram(client, {"econ": 100}, members={100})

    assert await run(client, pool) == {}
    assert (await row(pool, ch))[4] == 2
    texts = "SELECT array_agg(text ORDER BY msg_id) FROM posts WHERE channel_id = %s"
    assert await one(pool, texts, (ch,)) == (["post", "long"],)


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


async def test_join_budget_defaults_one_per_pass_fifteen_per_day(pool):
    async with pool.connection() as conn:  # 13 joins 23 h ago
        await conn.execute(
            "INSERT INTO channels (username, status, tg_id, access_hash, member, joined_at)"
            " SELECT 'old' || i, 'active', 100 + i, 1000 + i, true, %s"
            " FROM generate_series(1, 13) i",
            (NOW - timedelta(hours=23),),
        )
    new = [await add(pool, name) for name in ("a", "b", "c", "d")]
    client = FakeClient()
    Telegram(client, {"a": 1, "b": 2, "c": 3, "d": 4}, members=set())

    for minutes in (0, 10, 20):  # 1 per pass, then 15 in 24 h
        await run(client, pool, NOW + timedelta(minutes=minutes))
    assert client.names.count("JoinChannelRequest") == 2
    assert [(await row(pool, ch))[0] for ch in new] == ["active"] * 2 + ["joining"] * 2

    client.calls.clear()
    async with pool.connection() as conn:
        await set_state(conn, "join_per_pass", 2)
    await run(client, pool, NOW + timedelta(hours=1, minutes=1))  # the 13 aged out
    assert client.names.count("JoinChannelRequest") == 2
    assert [(await row(pool, ch))[0] for ch in new] == ["active"] * 4


async def test_resolve_limit_per_pass(pool):
    names = {f"m{i}": i for i in range(1, 8)}
    ids = [await add(pool, name) for name in names]
    client = FakeClient({i: [message(i, 1, "post")] for i in names.values()})
    Telegram(client, names, members=set(names.values()))

    assert await run(client, pool) == {}
    assert client.names.count("ResolveUsernameRequest") == 5
    assert [(await row(pool, ch))[:2] for ch in ids] == [("active", None)] * 5 + [
        ("new", None)
    ] * 2  # the rest wait without an error

    client.calls.clear()
    assert await run(client, pool, NOW + timedelta(minutes=20)) == {}
    assert client.names.count("ResolveUsernameRequest") == 2
    assert [(await row(pool, ch))[0] for ch in ids] == ["active"] * 7


async def test_history_days_of_channel_over_default(pool):
    short = await add(pool, "short")
    full = await add(pool, "full")
    async with pool.connection() as conn:
        await conn.execute("UPDATE channels SET history_days = 3 WHERE id = %s", (short,))
        await set_state(conn, "history_days", 10)
    ages = {1: 20, 2: 5, 3: 1}  # msg_id: days old
    client = FakeClient(
        {
            t: [message(t, i, f"post {i}", date=NOW - timedelta(days=d)) for i, d in ages.items()]
            for t in (1, 2)
        }
    )
    Telegram(client, {"short": 1, "full": 2}, members={1, 2})

    assert await run(client, pool) == {}
    loaded = "SELECT array_agg(msg_id ORDER BY msg_id) FROM posts WHERE channel_id = %s"
    assert await one(pool, loaded, (short,)) == ([3],)
    assert await one(pool, loaded, (full,)) == ([2, 3],)
    assert [(await row(pool, ch))[4] for ch in (short, full)] == [3, 3]


async def test_member_after_join_and_for_members(pool):
    joined = await add(pool, "joined")
    member = await add(pool, "member")
    waits = await add(pool, "waits")
    invited = await add(pool, invite="+HASHA")
    client = FakeClient()
    Telegram(client, {"joined": 1, "member": 2, "waits": 3}, members={2})
    client.handlers["CheckChatInviteRequest"] = lambda r: ChatInviteAlready(chat=tg_channel(4))

    assert await run(client, pool) == {}
    assert client.names.count("JoinChannelRequest") == 1
    flags = "SELECT status, member, joined_at FROM channels WHERE id = %s"
    assert await one(pool, flags, (joined,)) == ("active", True, NOW)
    assert await one(pool, flags, (member,)) == ("active", True, None)
    assert await one(pool, flags, (waits,)) == ("joining", False, None)  # no join budget
    assert await one(pool, flags, (invited,)) == ("active", True, None)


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
    assert client.names == []  # checked at +2 h: next check after recheck_hours (N24)

    assert await run(client, pool, NOW + timedelta(hours=8)) == {}
    assert client.names == ["CheckChatInviteRequest"]  # the request is not sent again

    approved = True
    await run(client, pool, NOW + timedelta(hours=14))
    assert (await row(pool, closed))[:3] == ("active", None, 3)


async def test_pending_request_survives_transient_error_and_is_checked_once_per_recheck(pool):
    ch = await add(pool, invite=f"+{SECRET}", status="joining")
    async with pool.connection() as conn:
        await conn.execute("UPDATE channels SET error = %s WHERE id = %s", (REQUESTED, ch))
    client = FakeClient()
    down = True

    def check(r):
        if down:
            raise ConnectionError("reset")
        return ChatInvite(
            title="t", photo=PhotoEmpty(id=0), participants_count=0, color=0, request_needed=True
        )

    client.handlers |= {
        "CheckChatInviteRequest": check,
        "ImportChatInviteRequest": lambda r: pytest.fail("the request is sent again"),
    }
    assert await run(client, pool) == {f"#{ch}": "ConnectionError"}
    assert (await row(pool, ch))[:2] == ("joining", REQUESTED)  # N24: not overwritten

    down = False
    client.calls.clear()
    assert await run(client, pool, NOW + timedelta(hours=1)) == {}
    assert client.names == ["CheckChatInviteRequest"]  # failed check: checked again, no import
    assert (await row(pool, ch))[:2] == ("joining", REQUESTED)

    client.calls.clear()
    assert await run(client, pool, NOW + timedelta(hours=2)) == {}
    assert client.names == []  # checked within recheck_hours

    client.calls.clear()
    assert await run(client, pool, NOW + timedelta(hours=7)) == {}
    assert client.names == ["CheckChatInviteRequest"]  # recheck_hours (6) passed
    assert (await row(pool, ch))[:2] == ("joining", REQUESTED)


async def test_back_channel_keeps_read_marks_and_loads_above_collected(pool):
    resumed = await add(pool, "resumed", tg_id=1)  # `resume`: back to `new`, still a member
    gone = await add(pool, "gone", status="joining", tg_id=2)  # `left`: joins again
    async with pool.connection() as conn:
        await set_state(conn, "batch_size", 2)
        await conn.execute(
            "UPDATE channels SET last_collected_id = tg_id * 2, member = (tg_id = 1)"
        )
        await conn.execute("INSERT INTO read_state VALUES (1, %s, 1), (1, %s, 2)", (resumed, gone))
    old = NOW - timedelta(days=40)
    client = FakeClient(
        {
            1: [message(1, i, f"post {i}") for i in range(1, 6)],
            2: [message(2, i, f"post {i}", date=old if i < 6 else NOW) for i in range(1, 8)],
        }
    )
    Telegram(client, {"resumed": 1, "gone": 2}, members={1})

    assert await run(client, pool) == {}
    assert client.names.count("JoinChannelRequest") == 1
    assert "ResolveUsernameRequest" not in client.names
    loaded = "SELECT array_agg(msg_id ORDER BY msg_id) FROM posts WHERE channel_id = %s"
    assert await one(pool, loaded, (resumed,)) == ([3, 4, 5],)  # above last_collected_id 2
    assert await one(pool, loaded, (gone,)) == ([6, 7],)  # 5 is older than the depth
    state = "SELECT status, error, last_collected_id, member FROM channels WHERE id = %s"
    assert await one(pool, state, (resumed,)) == ("active", None, 5, True)
    assert await one(pool, state, (gone,)) == ("active", None, 7, True)
    marks = "SELECT array_agg(read_until_id ORDER BY channel_id) FROM read_state"
    assert await one(pool, marks) == ([1, 2],)  # unread stays unread


async def test_known_channel_checked_before_invite(pool):
    member = await add(pool, invite="+OLD", tg_id=1)  # expired invite, still a member
    left = await add(pool, invite="+HASHB", tg_id=2)
    forbidden = await add(pool, invite="+HASHC", tg_id=3)
    closed = await add(pool, "closed", tg_id=4)
    client = FakeClient()
    telegram = Telegram(client, {}, members={1})

    def get(r):
        tg_id = r.id[0].channel_id
        if tg_id > 2:
            return SimpleNamespace(chats=[ChannelForbidden(id=tg_id, access_hash=0, title="x")])
        return telegram.get(r)

    def check(r):
        if r.hash == "HASHB":
            return ChatInvite(title="b", photo=PhotoEmpty(id=0), participants_count=0, color=0)
        raise InviteHashExpiredError(r)

    client.handlers |= {
        "GetChannelsRequest": get,
        "CheckChatInviteRequest": check,
        "ImportChatInviteRequest": lambda r: SimpleNamespace(chats=[tg_channel(2)]),
    }
    assert await run(client, pool) == {f"#{forbidden}": EXPIRED, "closed": CLOSED}
    assert [r.hash for r in client.calls if hasattr(r, "hash") and r.hash] == ["HASHB"] * 2 + [
        "HASHC"
    ]  # no CheckChatInvite for the member
    flags = "SELECT status, error, member, joined_at FROM channels WHERE id = %s"
    assert await one(pool, flags, (member,)) == ("active", None, True, None)
    assert await one(pool, flags, (left,)) == ("active", None, True, NOW)  # by the invite
    assert await one(pool, flags, (forbidden,)) == ("error", EXPIRED, False, None)
    assert await one(pool, flags, (closed,)) == ("error", CLOSED, False, None)


async def test_lost_tg_id_goes_username_then_invite_then_closed(pool):
    renamed = await add(pool, "renamed", tg_id=1)  # stale access_hash, still a member
    left = await add(pool, "left", tg_id=2)  # forbidden by tg_id, public by name: joins
    invited = await add(pool, invite="+HASHA", tg_id=3)
    gone = await add(pool, tg_id=4)
    waits = await add(pool, "waits", tg_id=5)  # over resolve_per_pass
    async with pool.connection() as conn:
        await set_state(conn, "resolve_per_pass", 2)
    client = FakeClient()
    telegram = Telegram(client, {"renamed": 1, "left": 2, "waits": 5}, members={1, 5})

    def get(r):
        tg_id = r.id[0].channel_id
        if tg_id == 2:
            return SimpleNamespace(chats=[ChannelForbidden(id=tg_id, access_hash=0, title="x")])
        raise ChannelInvalidError(r)

    def resolve(r):  # a new access_hash
        tg_id = telegram.names[r.username]
        chat = tg_channel(tg_id, r.username, left=tg_id not in telegram.members)
        chat.access_hash = tg_id * 100
        return SimpleNamespace(chats=[chat], users=[])

    client.handlers |= {
        "GetChannelsRequest": get,
        "ResolveUsernameRequest": resolve,
        "CheckChatInviteRequest": lambda r: ChatInviteAlready(chat=tg_channel(3)),
    }
    assert await run(client, pool) == {f"#{gone}": CLOSED}
    assert client.names.count("ResolveUsernameRequest") == 2
    assert client.names.count("CheckChatInviteRequest") == 1
    assert await row(pool, renamed) == ("active", None, 1, 100, 0, None)
    assert await row(pool, left) == ("active", None, 2, 200, 0, NOW)
    assert await row(pool, invited) == ("active", None, 3, 30, 0, None)
    assert await row(pool, gone) == ("error", CLOSED, 4, 40, 0, None)
    assert await row(pool, waits) == ("new", None, 5, 50, 0, None)  # waits without an error

    assert await run(client, pool, NOW + timedelta(minutes=20)) == {}
    assert await row(pool, waits) == ("active", None, 5, 500, 0, None)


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

    # A long FloodWait on the import: joins pause, the channel waits, the hash appears nowhere.
    stuck = await add(pool, invite=f"+{SECRET}4")

    def flood(r):
        raise FloodWaitError(r, capture=3600)

    client.handlers["ImportChatInviteRequest"] = flood
    assert await run(client, pool) == {}
    assert (await row(pool, stuck))[:2] == ("new", None)
    assert SECRET not in caplog.text
    async with pool.connection() as conn:
        assert SECRET not in str(await get_state(conn, "join_flood_until"))
        assert await get_state(conn, "flood_until") is None


async def test_second_row_of_one_channel_is_a_duplicate(pool, caplog):
    first = await add(pool, "econ")
    second = await add(pool, invite=f"https://t.me/+{SECRET}")  # the same channel (N23)
    client = FakeClient({100: [message(100, 1, "post")]})
    Telegram(client, {"econ": 100}, members={100})
    client.handlers["CheckChatInviteRequest"] = lambda r: ChatInviteAlready(
        chat=tg_channel(100, "econ")
    )
    caplog.set_level(logging.DEBUG)

    text = DUPLICATE.format(id=first)
    assert text == f"дубль канала #{first}"
    assert await run(client, pool) == {f"#{second}": text}
    assert await row(pool, first) == ("active", None, 100, 1000, 1, None)
    assert await row(pool, second) == ("error", text, None, None, 0, None)
    assert SECRET not in caplog.text

    client.calls.clear()
    assert await run(client, pool, NOW + timedelta(hours=1)) == {}
    assert "CheckChatInviteRequest" not in client.names  # the next pass leaves it alone
    assert (await row(pool, second))[:2] == ("error", text)


async def test_transient_errors_keep_queue_and_retry(pool, caplog):
    invited = await add(pool, invite=f"+{SECRET}1")
    named = await add(pool, "named")
    expired = await add(pool, invite=f"+{SECRET}2")
    async with pool.connection() as conn:
        await set_state(conn, "join_per_pass", 5)
    client = FakeClient()
    down = True

    def check(r):
        if r.hash.endswith("2"):
            raise InviteHashExpiredError(r)
        if down:
            raise ConnectionError(f"reset {r.hash}")
        return ChatInvite(title="t", photo=PhotoEmpty(id=0), participants_count=0, color=0)

    def join(r):
        if down:
            raise ConnectionError("reset")
        return telegram.join(r)

    telegram = Telegram(client, {"named": 2}, members=set())
    client.handlers |= {
        "CheckChatInviteRequest": check,
        "JoinChannelRequest": join,
        "ImportChatInviteRequest": lambda r: SimpleNamespace(chats=[tg_channel(1)]),
    }
    caplog.set_level(logging.DEBUG)
    errors = await run(client, pool)
    assert errors == {
        f"#{invited}": "ConnectionError",
        "named": "ConnectionError",
        f"#{expired}": EXPIRED,
    }
    assert (await row(pool, invited))[:2] == ("new", "ConnectionError")  # still queued
    assert (await row(pool, named))[:3] == ("joining", "ConnectionError", 2)
    assert (await row(pool, expired))[:2] == ("error", EXPIRED)
    assert SECRET not in caplog.text

    down = False
    client.calls.clear()
    assert await run(client, pool, NOW + timedelta(hours=2)) == {}
    assert "ImportChatInviteRequest" in client.names and "JoinChannelRequest" in client.names
    assert (await row(pool, invited))[:3] == ("active", None, 1)
    assert (await row(pool, named))[:3] == ("active", None, 2)
    assert (await row(pool, expired))[:2] == ("error", EXPIRED)
    assert SECRET not in caplog.text


async def test_join_flood_keeps_queue_and_loads_members(pool):
    a = await add(pool, "a")
    b = await add(pool, "b", tg_id=2)  # already a member
    c = await add(pool, "c")
    client = FakeClient({2: [message(2, 1, "post")]})
    telegram = Telegram(client, {"a": 1, "b": 2, "c": 3}, members={2, 4, 5})
    client.floods_by = {"JoinChannelRequest": [3600]}

    assert await run(client, pool) == {}
    assert client.names == [
        "ResolveUsernameRequest",
        "JoinChannelRequest",  # flooded: joins pause
        "GetChannelsRequest",
        "GetHistoryRequest",
    ]  # no lookup of `c` by name
    assert await row(pool, a) == ("joining", None, 1, 10, 0, None)
    assert (await row(pool, b))[:2] == ("active", None)
    assert await row(pool, c) == ("new", None, None, None, 0, None)
    async with pool.connection() as conn:
        until = await get_state(conn, "join_flood_until")
        assert until == (NOW + timedelta(seconds=3605)).isoformat()
        assert await get_state(conn, "flood_until") is None

    gone = [
        await add(pool, name, status="archived", tg_id=i, member=True)
        for name, i in (("d", 4), ("e", 5))
    ]
    client.calls.clear()
    assert await run(client, pool, NOW + timedelta(minutes=30)) == {}
    assert client.names == ["GetChannelsRequest"]  # `a` by tg_id; leaves refused unsent
    assert telegram.members == {2, 4, 5}
    assert [(await row(pool, ch))[:2] for ch in gone] == [("archived", None)] * 2

    client.calls.clear()
    await run(client, pool, NOW + timedelta(hours=2))  # the pause is over
    assert client.names.count("LeaveChannelRequest") == 2
    assert telegram.members == {1, 2}
    assert (await row(pool, a))[0] == "active"


async def test_archived_channels_are_left_once(pool):
    member = await add(pool, "gone", status="archived", tg_id=1, member=True)
    await add(pool, "left", status="archived", tg_id=2)
    await add(pool, "never", status="archived")
    await add(pool, "kept", status="paused", tg_id=4, member=True)
    client = FakeClient()
    telegram = Telegram(client, {}, members={1, 2, 4})

    assert await run(client, pool) == {}
    assert client.names == ["LeaveChannelRequest"]  # no membership lookup (N2)
    assert client.calls[0].channel.channel_id == 1
    assert telegram.members == {2, 4}
    flags = "SELECT status, member, error FROM channels WHERE id = %s"
    assert await one(pool, flags, (member,)) == ("archived", False, None)

    client.calls.clear()
    await run(client, pool)
    assert client.names == []


async def test_failed_leave_keeps_member_and_others_leave(pool):
    broken = await add(pool, "broken", status="archived", tg_id=1, member=True)
    gone = await add(pool, "gone", status="archived", tg_id=2, member=True)
    client = FakeClient()
    telegram = Telegram(client, {}, members={1, 2})

    def leave(r):
        if r.channel.channel_id == 1:
            raise RuntimeError("boom")
        return telegram.leave(r)

    client.handlers["LeaveChannelRequest"] = leave
    assert await run(client, pool) == {"broken": OTHER}
    assert client.names == ["LeaveChannelRequest"] * 2
    flags = "SELECT status, member, error FROM channels WHERE id = %s"
    assert await one(pool, flags, (broken,)) == ("archived", True, OTHER)
    assert await one(pool, flags, (gone,)) == ("archived", False, None)
    assert telegram.members == {1}

    client.calls.clear()
    client.handlers["LeaveChannelRequest"] = telegram.leave  # it works now: error cleared
    assert await run(client, pool) == {}
    assert [c.channel.channel_id for c in client.calls] == [1]
    assert await one(pool, flags, (broken,)) == ("archived", False, None)


@pytest.mark.parametrize("error", [ChannelPrivateError, UserNotParticipantError])
async def test_leave_of_closed_channel_counts_as_left(pool, caplog, error):
    closed = await add(pool, "closed", status="archived", tg_id=1, member=True)
    client = FakeClient()

    def leave(r):
        raise error(r)  # closed for the account (N16) or already left (N21)

    client.handlers["LeaveChannelRequest"] = leave
    with caplog.at_level(logging.INFO, logger=joins.__name__):
        assert await run(client, pool) == {}  # not in `last_pass.errors` (N16)
    assert client.names == ["LeaveChannelRequest"]
    flags = "SELECT status, member, error FROM channels WHERE id = %s"
    assert await one(pool, flags, (closed,)) == ("archived", False, None)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]

    client.calls.clear()
    await run(client, pool)
    assert client.names == []  # no leave retried every pass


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
