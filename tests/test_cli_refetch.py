"""Refetch of skipped posts (`app/cli/refetch.py`): rewinding `last_collected_id`."""

from datetime import UTC, datetime, timedelta

import pytest

from app.cli import refetch
from app.cli.refetch import rewind, run
from app.collector import poll
from app.collector.poll import run_pass
from app.collector.tg import Tg
from app.common.db import connect, make_pool
from app.common.state import set_state
from app.mcp.tools.status import unread_channels
from tests.fakes import FakeClient, FakeClock, message, rich

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 11, 28, 12, tzinfo=UTC)
SECRET = "SECRETHASH"
POINTS = "SELECT id, last_collected_id FROM channels ORDER BY id"
# Per post of the end-to-end test: its marks, its memory rows and the read mark.
KEPT = (
    "SELECT p.msg_id, p.id, p.text, p.dup_of, p.is_ad,"
    " (SELECT read_until_id FROM read_state WHERE channel_id = c.id),"
    " (SELECT array_agg(post_id) FROM dossier WHERE channel_id = c.id),"
    " (SELECT array_agg(post_id) FROM forecasts WHERE channel_id = c.id)"
    " FROM channels c JOIN posts p ON p.channel_id = c.id WHERE c.id = %s ORDER BY p.msg_id"
)


async def channel(conn, username, last, status="active", invite=None) -> int:
    row = await (
        await conn.execute(
            "INSERT INTO channels (username, invite, status, last_collected_id)"
            " VALUES (%s, %s, %s, %s) RETURNING id",
            (username, invite, status, last),
        )
    ).fetchone()
    return row[0]


async def post(conn, channel_id, msg_id, days_ago, deleted=False) -> None:
    date = NOW - timedelta(days=days_ago)
    await conn.execute(
        "INSERT INTO posts (channel_id, msg_id, date, text, deleted_at)"
        " VALUES (%s, %s, %s, 'x', %s)",
        (channel_id, msg_id, date, date if deleted else None),
    )


async def fill(conn) -> dict[str, int]:
    """before: posts before and in the window; inside: only in the window; the rest untouched."""
    ids = {
        "before": await channel(conn, "before_x", 50),
        "inside": await channel(conn, None, 40, invite=SECRET),
        "empty": await channel(conn, "empty_x", 30),
        "paused": await channel(conn, "paused_x", 20, status="paused"),
        "low": await channel(conn, "low_x", 10),
    }
    for msg_id, days_ago in ((10, 30), (11, 20), (12, 9), (13, 2)):
        await post(conn, ids["before"], msg_id, days_ago, deleted=msg_id == 12)
    for msg_id in (35, 38):
        await post(conn, ids["inside"], msg_id, 3)
    await post(conn, ids["paused"], 5, 30)
    await post(conn, ids["paused"], 19, 1)
    await post(conn, ids["low"], 12, 30)
    await post(conn, ids["low"], 14, 1)
    await conn.execute(
        "INSERT INTO read_state (reader_id, channel_id, read_until_id) VALUES (1, %s, 11)",
        (ids["before"],),
    )
    return ids


async def test_rewind_points(db):
    ids = await fill(db)
    moved = await rewind(db, 7, NOW)
    assert moved == [
        ("@before_x", 50, 12, 11),  # newest post before the window, deleted included
        (f"#{ids['inside']}", 40, 34, 0),  # only window posts: oldest - 1
    ]
    points = dict(await (await db.execute(POINTS)).fetchall())
    assert points == {
        ids["before"]: 12,
        ids["inside"]: 34,
        ids["empty"]: 30,  # no posts
        ids["paused"]: 20,  # not active
        ids["low"]: 10,  # already below the point 12
    }
    assert await rewind(db, 7, NOW) == []  # a rerun changes nothing
    assert dict(await (await db.execute(POINTS)).fetchall()) == points


async def test_run_output_and_notify_only_when_rewound(db_commit):
    async with await connect(db_commit) as conn:
        ids = await fill(conn)
    async with await connect(db_commit, autocommit=True) as listen:
        await listen.execute(f"LISTEN {poll.CHANNEL}")

        async def notified() -> bool:
            async for _ in listen.notifies(timeout=0.5):
                return True
            return False

        lines: list[str] = []
        assert await run(["7"], db_commit, lines.append, NOW) == 0
        assert lines == [
            "rewound @before_x: 50 -> 12, read up to 11",
            f"rewound #{ids['inside']}: 40 -> 34, read up to 0",
            "2 channels rewound",
            "posts at or below the read mark come back as read",
        ]
        assert await notified()
        assert not any(SECRET in line for line in lines)

        lines.clear()
        assert await run(["7"], db_commit, lines.append, NOW) == 0
        assert lines == ["0 channels rewound"]
        assert not await notified()


@pytest.mark.parametrize("days", ["0", "-1", "x"])
async def test_days_at_least_one(days):
    with pytest.raises(SystemExit) as info:
        await run([days], None, print, NOW)
    assert info.value.code == 2


def test_main_prints_class_name_only(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["refetch", "7"])
    monkeypatch.setenv("DATABASE_URL", f"postgresql://u:{SECRET}@/x?host=/nonexistent")
    assert refetch.main() == 1
    out = capsys.readouterr().out
    assert out.startswith("ERROR: refetch failed (")
    assert SECRET not in out


async def value(conn, query: str, params: tuple = ()):
    return (await (await conn.execute(query, params)).fetchone())[0]


def day(i: int) -> datetime:
    """Date of post `i` in the end-to-end test: 1 → 11-21 10:00 ... 5 → 11-25 10:00."""
    return datetime(2026, 11, 20 + i, 10, tzinfo=UTC)


async def no_joins(tg, pool) -> dict:
    return {}


async def test_rewind_and_pass_keep_marks_and_memory(db_commit):
    """A rich post 3 skipped by the old collector comes back; marks, memory and ids stay."""
    tg_posts = [message(100, i, f"post {i}", date=day(i)) for i in (1, 2, 4, 5)]
    tg_posts.insert(2, message(100, 3, "", rich_message=rich("long read"), date=day(3)))
    async with make_pool(db_commit) as pool:
        async with pool.connection() as conn:
            await set_state(conn, "last_recheck_at", NOW.isoformat())  # recheck not due
            ch = await value(
                conn,
                "INSERT INTO channels (username, tg_id, access_hash, status, last_collected_id)"
                " VALUES ('econ_x', 100, 7, 'active', 5) RETURNING id",
            )
            ids = {
                i: await value(
                    conn,
                    "INSERT INTO posts (channel_id, msg_id, date, text)"
                    " VALUES (%s, %s, %s, %s) RETURNING id",
                    (ch, i, day(i), f"post {i}"),
                )
                for i in (1, 2, 4, 5)
            }
            await conn.execute(
                "UPDATE posts SET dup_of = %s, is_ad = true WHERE id = %s", (ids[1], ids[2])
            )
            await conn.execute(
                "INSERT INTO read_state (reader_id, channel_id, read_until_id) VALUES (1, %s, 4)",
                (ch,),
            )
            topic = await value(
                conn, "INSERT INTO topics (title, norm) VALUES ('Rate', 'rate') RETURNING id"
            )
            await conn.execute(
                "INSERT INTO dossier (channel_id, topic_id, kind, date, text, post_id)"
                " VALUES (%s, %s, 'entry', '2026-11-24', 'Words.', %s)",
                (ch, topic, ids[4]),
            )
            await conn.execute(
                "INSERT INTO forecasts (channel_id, post_id, made_at, deadline, statement)"
                " VALUES (%s, %s, '2026-11-24', '2026-12-31', 'No cut.')",
                (ch, ids[4]),
            )
            before = await (await conn.execute(KEPT, (ch,))).fetchall()
            unread = [(u.id, u.posts) for u in await unread_channels(conn)]
        assert unread == [(ch, 1)]  # post 5; post 2 is read (and an ad)

        async with pool.connection() as conn:  # window from 11-21 12:00: post 1 is before it
            assert await rewind(conn, 7, NOW) == [("@econ_x", 5, 1, 4)]
        clock = FakeClock()
        tg = await Tg.create(
            FakeClient({100: tg_posts}), pool, sleep=clock.sleep, clock=clock, now=lambda: NOW
        )
        assert await run_pass(tg, pool, joins=no_joins, now=lambda: NOW) is True

        async with pool.connection() as conn:
            after = await (await conn.execute(KEPT, (ch,))).fetchall()
            assert [row for row in after if row[0] != 3] == before  # posts 2, 4, 5 refetched
            assert [row[2:5] for row in after if row[0] == 3] == [("long read", None, False)]
            last = "SELECT last_collected_id FROM channels WHERE id = %s"
            assert await value(conn, last, (ch,)) == 5
            # Post 3 is at or below the read mark 4: it comes back as read (plan assumption).
            assert [(u.id, u.posts) for u in await unread_channels(conn)] == unread
