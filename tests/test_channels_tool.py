"""`channels` (`app/mcp/tools/channels.py`): list (snapshot `channels_list`, no invite,
subscription segment), add (one target or up to 30 `targets`, `history_days`, queue place,
join limit, NOTIFY at commit), status moves, groups, side, errors, the call log hides invite
targets."""

import re
from datetime import UTC, datetime, timedelta

import pytest

from app.collector import joins, poll
from app.common import targets
from app.common.db import connect, make_pool
from app.common.state import set_state
from app.common.targets import NOTIFY
from app.mcp import server
from app.mcp.calllog import logged
from app.mcp.tools.channels import _list, channels
from app.mcp.tools.status import REQUESTED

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
    econ = await channel(db, "econ_x", title="Экономист Х", side="ru_state", member=True)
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
    asked = await channel(db, title="Ждём", status="joining", error=REQUESTED)
    later = await channel(db, "later_z", status="new", tg_id=1006)  # identified: queued
    await set_state(db, "join_flood_until", (DAY + timedelta(hours=2)).isoformat())
    out = await _list(db, DAY)
    assert SECRET not in out
    assert await channels(db, "list", target=f"t.me/+{SECRET}") == await channels(db)
    # Ids depend on the sequence (rolled-back tests advance it): number them 1..6.
    order = (econ, hidden, closed, old, asked, later)
    ids = {f"#{cid} ": f"#{n} " for n, cid in enumerate(order, 1)}
    snapshot("channels_list", re.sub(r"^#\d+ ", lambda m: ids[m[0]], out, flags=re.M))


async def test_list_queue_waits(db):
    """The queue skips members, a pending request and channels not yet identified (`tg_id`
    NULL: `to identify`, no wait reason; N33); past flood → the 24 h limit, if spent."""
    await channel(db, "member_a", status="new", member=True)
    await channel(db, "asked_b", status="joining", error=REQUESTED)
    await channel(db, "unknown_e", status="new")
    await channel(db, "queued_c", status="joining", tg_id=1003)
    await set_state(db, "join_flood_until", (DAY - timedelta(minutes=1)).isoformat())
    out = await _list(db, DAY)
    assert "member_a · new · member · unread" in out
    assert "asked_b · joining · request pending · unread" in out
    assert "unknown_e · new · to identify · unread" in out
    assert "queued_c · joining · in queue 1 · unread" in out
    await set_state(db, "join_per_day", 1)
    await channel(db, "joined_d", joined_at=await one(db, "SELECT now()"), member=True)
    assert "queued_c · joining · in queue 1 · join waits: limit · unread" in await _list(db, DAY)
    later = (DAY + timedelta(days=1, hours=2)).isoformat()
    await set_state(db, "join_flood_until", later)
    out = await _list(db, DAY)
    assert "in queue 1 · join flood until 11-25 16:05 · unread" in out
    assert "unknown_e · new · to identify · unread" in out
    assert REQUESTED == joins.REQUESTED  # the MCP copy of the collector's text


async def test_list_unread_only_of_readable(db):
    """N8: `unread` counts posts only of `active`/`error` channels; others show `unread 0`."""
    for status in ("active", "error", "new", "joining", "paused", "archived"):
        cid = await channel(db, f"{status}_x", status=status)
        await post(db, cid, 1)
    out = await _list(db, DAY)
    for status in ("active", "error", "new", "joining", "paused", "archived"):
        n = 1 if status in ("active", "error") else 0
        line = rf"^#\d+ {status}_x · {status} · (?:.* · )?unread {n} · "
        assert re.search(line, out, re.M), status


async def test_list_empty(db):
    assert await channels(db, "list") == "channels 0"


async def test_add_queue_and_join_limit(db):
    await channel(db, "first_x", status="new", tg_id=1001)
    now = await one(db, "SELECT now()")
    await channel(db, "joined_a", joined_at=now - timedelta(hours=1))
    await channel(db, "joined_b", joined_at=now - timedelta(hours=25))
    out = await channels(db, "add", "@econ_x", groups=[" Китай", "Китай", ""], side=" cn ")
    assert out == "OK: econ_x added, to identify, joins left in 24 h: 14 of 15"
    cid = await one(db, "SELECT id FROM channels WHERE username = 'econ_x'")
    assert await row(db, cid) == ("new", "cn", None)
    assert await groups(db, cid) == ["Китай"]


async def test_add_invite_hidden(db):
    out = await channels(db, "add", f"https://t.me/+{SECRET}")
    cid = await one(db, "SELECT id FROM channels WHERE invite = %s", (SECRET,))
    assert out == f"OK: #{cid} added, to identify, joins left in 24 h: 15 of 15"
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


async def test_add_history_days_only_new(db):
    out = await channels(db, "add", "econ_x", history_days=7)
    assert out == "OK: econ_x added, to identify, joins left in 24 h: 15 of 15"
    await channel(db, "rates_y")
    again = await channels(db, "add", "@rates_y", history_days=90)
    assert again == "OK: rates_y already known, status active, history_days unchanged"
    cur = await db.execute("SELECT username, history_days FROM channels ORDER BY id")
    assert await cur.fetchall() == [("econ_x", 7), ("rates_y", None)]
    assert await channels(db, "add", "@rates_y") == "OK: rates_y already known, status active"


class Racing:
    """The connection of `add_target`; right after its first `FIND` a second connection
    inserts and commits the same channel (the race of two adds, N23)."""

    def __init__(self, conn, other, cols: dict) -> None:
        self._conn, self._other, self._cols, self._raced = conn, other, cols, False

    def __getattr__(self, name):
        return getattr(self._conn, name)

    async def execute(self, query, params=None):
        cur = await self._conn.execute(query, params)
        if query == targets.FIND and not self._raced:
            self._raced = True
            await channel(self._other, status="new", **self._cols)
        return cur


@pytest.mark.parametrize(
    ("target", "cols"),
    [("@econ_x", {"username": "econ_x"}), (f"https://t.me/+{SECRET}", {"invite": SECRET})],
)
async def test_add_race_finds_inserted(db_commit, target, cols):
    async with (
        await connect(db_commit) as conn,
        await connect(db_commit, autocommit=True) as other,
    ):
        out = await channels(Racing(conn, other, cols), "add", target, groups=["Китай"])
        await conn.commit()
        cid = await one(conn, "SELECT id FROM channels")
        name = cols.get("username", f"#{cid}")
        assert out == f"OK: {name} already known, status new"
        assert await one(conn, "SELECT count(*) FROM channels") == 1
        assert await groups(conn, cid) == ["Китай"]


async def test_add_targets_hides_invites(db_commit, monkeypatch):
    """30 targets (new, known, bad, invites): a numbered line each, no invite hash in the
    answer or in `tool_calls.args`; `history_days` only on the new rows."""
    news = [f"chan_{i:02}" for i in range(20)]
    invites = [f"https://t.me/+{SECRET}{i}" for i in range(5)]
    known = ["@known_a", f"t.me/joinchat/{SECRET}"]
    bad = [f"https://evil.example/+{SECRET}", "x", ""]
    targets = [*news, *invites, *known, *bad]
    assert len(targets) == 30
    tool = logged("channels")(channels)
    async with make_pool(db_commit) as pool:
        monkeypatch.setattr(server, "_pool", pool)
        async with pool.connection() as conn:
            await channel(conn, "known_a")
            await channel(conn, status="new", invite=SECRET)  # also to identify
        out = await tool(action="add", targets=targets, groups=["Китай"], history_days=7)
    lines = out.split("\n")
    assert lines[0] == "OK: 30 targets: 25 added, 2 already known, 3 bad"
    assert lines[1] == "1. chan_00 added, to identify"
    assert re.fullmatch(r"21\. #\d+ added, to identify", lines[21])
    assert lines[26] == "26. known_a already known, status active, history_days unchanged"
    assert re.fullmatch(r"27\. #\d+ already known, status new, history_days unchanged", lines[27])
    assert lines[28].startswith("28. ERROR bad_args: target is not a channel username")
    assert lines[30].startswith("30. ERROR bad_args: ")
    assert lines[31] == "joins left in 24 h: 15 of 15, 1 per pass"
    assert SECRET not in out
    async with await connect(db_commit) as conn:
        args = await one(conn, "SELECT args FROM tool_calls")
        cur = await conn.execute("SELECT count(*) FILTER (WHERE history_days = 7) FROM channels")
        assert (await cur.fetchone())[0] == 25
        cur = await conn.execute(
            "SELECT count(*) FROM channel_groups g JOIN channels c ON c.id = g.channel_id"
        )
        assert (await cur.fetchone())[0] == 27
    assert args["targets"] == [*news, *["hidden"] * 5, "@known_a", "hidden", *["hidden"] * 3]
    assert SECRET not in str(args)


@pytest.mark.parametrize(
    ("args", "start"),
    [
        ({"targets": ["econ_x"] * 31}, "ERROR bad_args: targets has 31 entries."),
        ({"targets": []}, "ERROR bad_args: targets has 0 entries."),
        ({"targets": ["econ_x"], "target": "rates_y"}, "ERROR bad_args: add takes target or"),
        ({"targets": ["econ_x"], "history_days": 0}, "ERROR bad_args: history_days is out of"),
        ({"target": "econ_x", "history_days": 366}, "ERROR bad_args: history_days is out of"),
        (
            {"action": "pause", "target": "econ_x", "targets": ["econ_x"]},
            "ERROR bad_args: targets and history_days are only for add.",
        ),
    ],
)
async def test_add_targets_errors_write_nothing(db, args, start):
    out = await channels(db, **{"action": "add", **args})
    assert out.startswith(start)
    assert await one(db, "SELECT count(*) FROM channels") == 0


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
    cid = await channel(db, "econ_x", status=before, member=True)
    assert (await channels(db, action, "@econ_x")).startswith(f"OK: {answer}")
    assert (await row(db, cid))[0] == after


async def test_resume_paused_not_member_queues(db):
    """The account left a paused channel (recheck): resume puts it in the join queue; the
    place counts only identified channels (N33)."""
    await channel(db, "first_x", status="new", tg_id=1001)
    await channel(db, "unknown_y", status="new")
    cid = await channel(db, "econ_x", status="paused", tg_id=1002)
    out = await channels(db, "resume", "econ_x")
    assert out == "OK: econ_x paused → new, place in queue 2, joins left in 24 h: 15 of 15"
    assert await row(db, cid) == ("new", None, None)


@pytest.mark.parametrize("before", ["error", "archived"])
async def test_resume_to_new_clears_error(db, before):
    cid = await channel(db, "econ_x", status=before, error="инвайт истёк или неверен", tg_id=1001)
    out = await channels(db, "resume", f"#{cid}")
    assert out == f"OK: econ_x {before} → new, place in queue 1, joins left in 24 h: 15 of 15"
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
