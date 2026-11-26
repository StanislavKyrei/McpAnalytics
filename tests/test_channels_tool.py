"""`channels` (`app/mcp/tools/channels.py`): list (snapshot `channels_list`, no invite), add
(targets, queue place, join limit, NOTIFY at commit), status moves, groups, side, errors,
the call log hides an invite target."""

import re
from datetime import UTC, datetime, timedelta

import pytest

from app.collector import poll
from app.common.db import connect, make_pool
from app.common.targets import NOTIFY
from app.mcp import server
from app.mcp.calllog import logged
from app.mcp.tools.channels import channels

pytestmark = pytest.mark.anyio

SECRET = "SECRETHASH"
DAY = datetime(2026, 11, 24, 10, 5, tzinfo=UTC)  # 14:05 in Tbilisi


async def one(conn, query: str, params: tuple = ()):
    cur = await conn.execute(query, params)
    return (await cur.fetchone())[0]


async def channel(conn, username=None, status="active", **cols) -> int:
    cols = {"username": username, "status": status, **cols}
    marks = ", ".join(["%s"] * len(cols))
    return await one(
        conn,
        f"INSERT INTO channels ({', '.join(cols)}) VALUES ({marks}) RETURNING id",
        tuple(cols.values()),
    )


async def post(conn, cid: int, msg_id: int, date: datetime = DAY, **kw) -> None:
    cols = {"channel_id": cid, "msg_id": msg_id, "date": date, "text": "Пост.", **kw}
    marks = ", ".join(["%s"] * len(cols))
    await conn.execute(
        f"INSERT INTO posts ({', '.join(cols)}) VALUES ({marks})", tuple(cols.values())
    )


async def row(conn, cid: int) -> tuple:
    cur = await conn.execute("SELECT status, side, error FROM channels WHERE id = %s", (cid,))
    return await cur.fetchone()


async def groups(conn, cid: int) -> list[str]:
    cur = await conn.execute(
        "SELECT grp FROM channel_groups WHERE channel_id = %s ORDER BY grp", (cid,)
    )
    return [r[0] for r in await cur.fetchall()]


async def test_list(db, snapshot):
    econ = await channel(db, "econ_x", title="Экономист Х", side="ru_state")
    for grp in ("Россия", "Экономика"):
        await db.execute("INSERT INTO channel_groups VALUES (%s, %s)", (econ, grp))
    await post(db, econ, 10, DAY - timedelta(days=1))
    await post(db, econ, 11, grouped_id=7)
    await post(db, econ, 12, grouped_id=7)  # an album: one post
    await post(db, econ, 13, is_ad=True)
    await post(db, econ, 14, DAY + timedelta(days=1), deleted_at=DAY)  # not the last post
    await db.execute("INSERT INTO read_state VALUES (1, %s, 10)", (econ,))
    hidden = await channel(db, status="new", invite=SECRET, side="cn")
    await db.execute("INSERT INTO channel_groups VALUES (%s, 'Китай')", (hidden,))
    closed = await channel(db, title="Закрытый", status="error", error="канал закрыт для аккаунта")
    old = await channel(db, "old_y", status="archived")
    out = await channels(db)
    assert SECRET not in out
    assert await channels(db, "list", target=f"t.me/+{SECRET}") == out
    # Ids depend on the sequence (rolled-back tests advance it): number them 1..4.
    ids = {f"#{cid} ": f"#{n} " for n, cid in enumerate((econ, hidden, closed, old), 1)}
    snapshot("channels_list", re.sub(r"^#\d+ ", lambda m: ids[m[0]], out, flags=re.M))


async def test_list_empty(db):
    assert await channels(db, "list") == "channels 0"


async def test_add_queue_and_join_limit(db):
    await channel(db, "first_x", status="new")
    now = await one(db, "SELECT now()")
    await channel(db, "joined_a", joined_at=now - timedelta(hours=1))
    await channel(db, "joined_b", joined_at=now - timedelta(hours=25))
    out = await channels(db, "add", "@econ_x", groups=[" Китай", "Китай", ""], side=" cn ")
    assert out == "OK: econ_x added, place in queue 2, joins left in 24 h: 9 of 10"
    cid = await one(db, "SELECT id FROM channels WHERE username = 'econ_x'")
    assert await row(db, cid) == ("new", "cn", None)
    assert await groups(db, cid) == ["Китай"]


async def test_add_invite_hidden(db):
    out = await channels(db, "add", f"https://t.me/+{SECRET}")
    cid = await one(db, "SELECT id FROM channels WHERE invite = %s", (SECRET,))
    assert out == f"OK: #{cid} added, place in queue 1, joins left in 24 h: 10 of 10"
    again = await channels(db, "add", f"t.me/joinchat/{SECRET}", groups=["Китай"])
    assert again == f"OK: #{cid} already known, status new"
    assert await one(db, "SELECT count(*) FROM channels") == 1
    assert await groups(db, cid) == ["Китай"]
    for text in (out, again, await channels(db)):
        assert SECRET not in text


async def test_add_known_keeps_status(db):
    cid = await channel(db, "econ_x", status="paused", side="ru_state")
    out = await channels(db, "add", "t.me/ECON_X", groups=["Россия"], side="")
    assert out == "OK: econ_x already known, status paused"
    assert await row(db, cid) == ("paused", "ru_state", None)
    assert await groups(db, cid) == ["Россия"]
    assert await one(db, "SELECT count(*) FROM channels") == 1


async def test_add_bad_target_not_echoed(db):
    out = await channels(db, "add", f"https://evil.example/+{SECRET}")
    assert out.startswith("ERROR bad_args: target is not a channel username or invite link.")
    assert SECRET not in out
    assert await one(db, "SELECT count(*) FROM channels") == 0


@pytest.mark.parametrize(
    ("action", "before", "after", "answer"),
    [
        ("pause", "active", "paused", "econ_x active → paused"),
        ("pause", "paused", "paused", "econ_x already paused"),
        ("resume", "paused", "active", "econ_x paused → active"),
        ("resume", "active", "active", "econ_x already active"),
        ("resume", "joining", "joining", "econ_x already joining"),
        ("archive", "active", "archived", "econ_x active → archived, the collector leaves it"),
        ("archive", "archived", "archived", "econ_x already archived"),
    ],
)
async def test_moves(db, action, before, after, answer):
    cid = await channel(db, "econ_x", status=before)
    assert (await channels(db, action, "@econ_x")).startswith(f"OK: {answer}")
    assert (await row(db, cid))[0] == after


@pytest.mark.parametrize("before", ["error", "archived"])
async def test_resume_to_new_clears_error(db, before):
    cid = await channel(db, "econ_x", status=before, error="инвайт истёк или неверен")
    out = await channels(db, "resume", f"#{cid}")
    assert out == f"OK: econ_x {before} → new, place in queue 1, joins left in 24 h: 10 of 10"
    assert await row(db, cid) == ("new", None, None)


@pytest.mark.parametrize("before", ["new", "joining", "error"])
async def test_pause_only_active(db, before):
    cid = await channel(db, "econ_x", status=before)
    out = await channels(db, "pause", "econ_x")
    assert out.startswith(f"ERROR bad_args: econ_x is {before}, only an active channel")
    assert (await row(db, cid))[0] == before


async def test_set_groups_and_side(db):
    cid = await channel(db, "econ_x")
    await db.execute("INSERT INTO channel_groups VALUES (%s, 'Старая')", (cid,))
    out = await channels(db, "set_groups", "econ_x", groups=["Экономика", " Китай ", "Китай"])
    assert out == "OK: econ_x groups: Китай, Экономика"
    assert await groups(db, cid) == ["Китай", "Экономика"]
    assert await channels(db, "set_groups", "econ_x", groups=[]) == "OK: econ_x groups: none"
    assert await groups(db, cid) == []
    assert await channels(db, "set_side", "econ_x", side=" ua ") == "OK: econ_x side ua"
    assert (await row(db, cid))[1] == "ua"
    assert await channels(db, "set_side", "econ_x", side="") == "OK: econ_x side cleared"
    assert (await row(db, cid))[1] is None


@pytest.mark.parametrize(
    ("args", "start"),
    [
        ({"action": "delete", "target": "econ_x"}, "ERROR bad_args: unknown action. Use one of"),
        ({"action": "pause"}, "ERROR bad_args: pause needs a target."),
        ({"action": "set_side", "target": "econ_x"}, "ERROR bad_args: set_side needs side."),
        ({"action": "set_groups", "target": "econ_x"}, "ERROR bad_args: set_groups needs groups."),
        ({"action": "archive", "target": "_global"}, "ERROR bad_args: _global is not a channel."),
        ({"action": "pause", "target": "nobody_z"}, "ERROR unknown_channel: no channel nobody_z."),
        (
            {"action": "pause", "target": f"t.me/+{SECRET}"},
            "ERROR unknown_channel: no channel with this name.",
        ),
    ],
)
async def test_errors(db, args, start):
    await channel(db, "econ_x")
    out = await channels(db, **args)
    assert out.startswith(start)
    assert SECRET not in out
    assert (await row(db, await one(db, "SELECT id FROM channels")))[0] == "active"


async def test_notify_and_call_log(db_commit, monkeypatch):
    """Through `logged`: a channel becoming `new` wakes the collector at commit; an invite
    target is not stored in `tool_calls.args`."""
    assert NOTIFY == f"NOTIFY {poll.CHANNEL}"
    tool = logged("channels")(channels)
    async with (
        await connect(db_commit, autocommit=True) as listen,
        make_pool(db_commit) as pool,
    ):
        monkeypatch.setattr(server, "_pool", pool)
        await listen.execute(f"LISTEN {poll.CHANNEL}")

        async def notified() -> bool:
            async for _ in listen.notifies(timeout=0.5):
                return True
            return False

        assert "added" in await tool(action="add", target=f"https://t.me/+{SECRET}")
        assert await notified()
        assert "already known" in await tool(action="add", target=f"t.me/+{SECRET}")
        assert not await notified()
        await tool(action="add", target="econ_x")
        assert await notified()
        await listen.execute("UPDATE channels SET status = 'error' WHERE username = 'econ_x'")
        assert (await tool(action="pause", target="econ_x")).startswith("ERROR bad_args")
        assert "error → new" in await tool(action="resume", target="econ_x")
        assert await notified()
        await listen.execute("UPDATE channels SET status = 'active' WHERE username = 'econ_x'")
        assert "active → paused" in await tool(action="pause", target="econ_x")
        assert not await notified()
    async with await connect(db_commit) as conn:
        cur = await conn.execute("SELECT args->>'target' FROM tool_calls ORDER BY at")
        targets = [r[0] for r in await cur.fetchall()]
        args = await one(conn, "SELECT string_agg(args::text, ' ') FROM tool_calls")
    assert targets == ["hidden", "hidden", "econ_x", "econ_x", "econ_x", "econ_x"]
    assert SECRET not in args
