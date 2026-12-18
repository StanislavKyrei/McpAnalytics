"""`mark_read` (`app/mcp/tools/mark_read.py`): marks from a cursor or `before_date` (+ `group`),
forward only, the count of posts marked read, the digest, the call log."""

import re
from datetime import UTC, datetime, timedelta

import anyio
import pytest
from mcp import Client

from app.common.cursor import encode_cursor
from app.common.db import connect
from app.mcp.server import mcp
from app.mcp.tools.fetch_new import render as fetch
from app.mcp.tools.mark_read import mark_read
from app.mcp.tools.posts import render_channel
from app.mcp.tools.status import render as status

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 11, 25, 5, 12, tzinfo=UTC)  # 09:12 in Tbilisi
CURSOR = re.compile(r"cursor=(\S+)")


async def one(conn, query: str, params: tuple = ()):
    cur = await conn.execute(query, params)
    return (await cur.fetchone())[0]


async def channel(conn, username, groups=(), status="active") -> int:
    cid = await one(
        conn,
        "INSERT INTO channels (username, status) VALUES (%s, %s) RETURNING id",
        (username, status),
    )
    for grp in groups:
        await conn.execute("INSERT INTO channel_groups VALUES (%s, %s)", (cid, grp))
    return cid


async def post(conn, cid: int, msg_id: int, text: str = "Пост.", **kw) -> int:
    date = NOW - timedelta(hours=10) + timedelta(minutes=msg_id)
    cols = {"channel_id": cid, "msg_id": msg_id, "date": date, "text": text, **kw}
    marks = ", ".join(["%s"] * len(cols))
    return await one(
        conn,
        f"INSERT INTO posts ({', '.join(cols)}) VALUES ({marks}) RETURNING id",
        tuple(cols.values()),
    )


async def marks(conn) -> dict[int, int]:
    cur = await conn.execute("SELECT channel_id, read_until_id FROM read_state WHERE reader_id = 1")
    return dict(await cur.fetchall())


async def unread(conn) -> int:
    line = (await status(conn, NOW)).splitlines()[2]
    return int(re.match(r"unread (\d+) posts", line)[1])


async def all_pages(conn, **args) -> str:
    """The cursor after reading every `fetch_new` page."""
    cursor = None
    while True:
        out = await fetch(conn, NOW, cursor=cursor, **args)
        cursor = CURSOR.search(out.partition("\n")[0])[1]
        if " · left 0 · " in out.partition("\n")[0]:
            return cursor


async def test_post_arriving_after_fetch_is_not_lost(db):
    cid = await channel(db, "econ_x")
    for msg_id in (1, 2, 3):
        await post(db, cid, msg_id)
    cursor = await all_pages(db)
    await post(db, cid, 4, "Пришёл после fetch_new.")

    assert await mark_read(db, cursor=cursor) == "OK: 1 channels advanced, 3 posts marked read"
    assert await marks(db) == {cid: 3}
    assert await unread(db) == 1
    assert "[econ_x/4] " in await fetch(db, NOW)


async def test_never_backwards_and_repeat_safe(db):
    cid = await channel(db, "econ_x")
    other = await channel(db, "other")
    for msg_id in range(1, 11):
        await post(db, cid, msg_id)
        await post(db, other, msg_id)
    cursor = encode_cursor({cid: 8, other: 4}, 1)
    assert await mark_read(db, cursor=cursor) == "OK: 2 channels advanced, 12 posts marked read"
    assert await mark_read(db, cursor=cursor) == "OK: 0 channels advanced, 0 posts marked read"
    out = await mark_read(db, cursor=encode_cursor({cid: 5, other: 6}))
    assert out == "OK: 1 channels advanced, 2 posts marked read"
    assert await marks(db) == {cid: 8, other: 6}


async def test_count_matches_status_and_hidden_posts_covered(db):
    """M = what `status` counted: albums once; ads, deleted posts and hidden duplicates not;
    the cursor covers trailing ads and duplicates, so nothing unread is left."""
    econ = await channel(db, "econ_x", ["Экономика"])
    rates = await channel(db, "rates_y", ["Экономика"])
    await hidden_and_albums(db, econ, rates)
    before = await unread(db)
    cursor = await all_pages(db)

    out = await mark_read(db, cursor=cursor)
    assert out == f"OK: 2 channels advanced, {before} posts marked read"
    assert before == 4
    assert await unread(db) == 0
    assert await marks(db) == {econ: 7, rates: 3}


@pytest.mark.parametrize("reading", [{"channels": ["rates_y"]}, {"group": "Финансы"}])
async def test_duplicate_of_original_outside_reading_counted(db, reading):
    """A12: a duplicate is hidden only when its original's channel is in the reading. Read alone,
    it is given as `repost of` and `mark_read` by that cursor counts it; `status` (no filter)
    still hides it while the original is unread."""
    econ = await channel(db, "econ_x", ["Экономика"])
    rates = await channel(db, "rates_y", ["Финансы"])
    original = await post(db, econ, 1, "Оригинал.")
    await post(db, rates, 5, "Оригинал.", dup_of=original)
    assert await unread(db) == 1

    out = await fetch(db, NOW, **reading)
    assert "[rates_y/5] 11-24 23:17 · repost of econ_x/1\n" in out + "\n"
    cursor = CURSOR.search(out.partition("\n")[0])[1]
    assert await mark_read(db, cursor=cursor) == "OK: 1 channels advanced, 1 posts marked read"
    assert await marks(db) == {rates: 5}
    assert await unread(db) == 1


async def hidden_and_albums(db, econ: int, rates: int) -> None:
    original = await post(db, econ, 1, "Оригинал.")
    await post(db, econ, 2, "", grouped_id=5, media_kind="photo")
    await post(db, econ, 3, "Альбом.", grouped_id=5, media_kind="photo")
    await post(db, econ, 4, "Реклама.", is_ad=True)
    await post(db, econ, 5, "Удалён.", deleted_at=NOW)
    await post(db, econ, 6, "Пост.")
    await post(db, econ, 7, "Реклама в конце.", is_ad=True)
    await post(db, rates, 1, "Своё.")
    await post(db, rates, 2, "Оригинал.", dup_of=original)  # hidden: its original is unread
    await post(db, rates, 3, "Оригинал.", dup_of=original)


async def test_cursor_mark_above_newest_post_is_lowered(db):
    cid = await channel(db, "econ_x")
    await post(db, cid, 1)
    await post(db, cid, 2)
    out = await mark_read(db, cursor=encode_cursor({cid: 999, 424242: 5}))
    assert out == "OK: 1 channels advanced, 2 posts marked read"
    await post(db, cid, 3, "Новый.")
    assert await marks(db) == {cid: 2}
    assert await unread(db) == 1


async def test_cursor_mark_of_channel_without_posts_marks_nothing(db):
    """N13: `LEAST` skips a NULL newest post, so the mark must not pass through unchanged."""
    cid = await channel(db, "empty_x")
    out = await mark_read(db, cursor=encode_cursor({cid: 999999}))
    assert out == "OK: 0 channels advanced, 0 posts marked read"
    assert await marks(db) == {}


async def test_before_date_and_group(db):
    econ = await channel(db, "econ_x", ["Экономика"])
    china = await channel(db, "china_w", ["Китай"])
    # 2026-11-24 local midnight = 2026-11-23 20:00 UTC.
    for cid in (econ, china):
        await post(db, cid, 1, date=datetime(2026, 11, 23, 10, 0, tzinfo=UTC))
        await post(db, cid, 2, date=datetime(2026, 11, 23, 19, 59, tzinfo=UTC))
        await post(db, cid, 3, date=datetime(2026, 11, 23, 20, 0, tzinfo=UTC))

    out = await mark_read(db, before_date="2026-11-24", group="экономика")
    assert out == "OK: 1 channels advanced, 2 posts marked read"
    assert await marks(db) == {econ: 2}
    out = await mark_read(db, before_date="2026-11-24 00:01")
    assert out == "OK: 2 channels advanced, 4 posts marked read"
    assert await marks(db) == {econ: 3, china: 3}
    out = await mark_read(db, before_date="2026-11-01")
    assert out == "OK: 0 channels advanced, 0 posts marked read"
    assert await marks(db) == {econ: 3, china: 3}


async def test_before_date_takes_last_post_of_equal_dates(db):
    """N27: the mark is the channel's last post before the date; equal dates → higher msg_id."""
    econ = await channel(db, "econ_x")
    same = datetime(2026, 11, 23, 10, 0, tzinfo=UTC)
    for msg_id in (1, 2, 3):
        await post(db, econ, msg_id, date=same)
    await post(db, econ, 4, date=datetime(2026, 11, 23, 20, 0, tzinfo=UTC))

    out = await mark_read(db, before_date="2026-11-24")
    assert out == "OK: 1 channels advanced, 3 posts marked read"
    assert await marks(db) == {econ: 3}


async def test_before_date_skips_unreadable_channels(db):
    """N6, N8: `before_date` neither moves nor counts the marks of channels that are not
    `active`/`error`; a cursor is not filtered by status."""
    econ = await channel(db, "econ_x")
    broken = await channel(db, "broken_e", status="error")
    paused = await channel(db, "rates_y", status="paused")
    loading = await channel(db, "load_j", status="joining")
    for cid in (econ, broken, paused, loading):
        await post(db, cid, 1, date=datetime(2026, 11, 23, 10, 0, tzinfo=UTC))

    out = await mark_read(db, before_date="2026-11-24")
    assert out == "OK: 2 channels advanced, 2 posts marked read"
    assert await marks(db) == {econ: 1, broken: 1}
    await mark_read(db, cursor=encode_cursor({paused: 1}))
    assert await marks(db) == {econ: 1, broken: 1, paused: 1}


async def test_group_limits_a_cursor(db):
    econ = await channel(db, "econ_x", ["Экономика"])
    china = await channel(db, "china_w", ["Китай"])
    for cid in (econ, china):
        await post(db, cid, 1)
    await mark_read(db, cursor=encode_cursor({econ: 1, china: 1}), group="Китай")
    assert await marks(db) == {china: 1}


async def test_cursor_of_channel_posts_refused(db):
    """N29: a `channel_posts` cursor is not a reading of the unread."""
    econ = await channel(db, "econ_x")
    await post(db, econ, 1)
    cursor = CURSOR.search(await render_channel(db, NOW, "econ_x"))[1]
    out = await mark_read(db, cursor=cursor)
    assert out == (
        "ERROR bad_cursor: the cursor is of channel_posts. "
        "Pass the cursor of the last fetch_new page."
    )
    assert await marks(db) == {}


async def test_digest_saved_once(db):
    econ = await channel(db, "econ_x", ["Экономика"])
    for msg_id in (1, 2):
        await post(db, econ, msg_id)
    cursor = encode_cursor({econ: 2}, 1)

    out = await mark_read(db, cursor=cursor, digest="  Обзор дня.  ", group="Экономика")
    digest_id = await one(db, "SELECT max(id) FROM digests")
    assert out == f"OK: 1 channels advanced, 2 posts marked read, digest #{digest_id} saved"
    again = await mark_read(db, cursor=cursor, digest="Обзор дня.", group="Экономика")
    assert again == f"OK: 0 channels advanced, 0 posts marked read, digest #{digest_id} saved"
    await mark_read(db, cursor=cursor, digest="Другой обзор.", scope="Китай и Экономика")
    await mark_read(db, cursor=cursor, digest="Третий.")
    cur = await db.execute("SELECT reader_id, scope, posts_count, text FROM digests ORDER BY id")
    assert await cur.fetchall() == [
        (1, "Экономика", 2, "Обзор дня."),
        (1, "Китай и Экономика", 0, "Другой обзор."),
        (1, "all", 0, "Третий."),
    ]
    out = await mark_read(db, cursor=cursor, digest="   ")
    assert out == "OK: 0 channels advanced, 0 posts marked read"


@pytest.mark.parametrize(
    ("args", "code"),
    [
        ({}, "bad_args"),
        ({"cursor": "CURSOR", "before_date": "2026-11-24"}, "bad_args"),
        ({"cursor": "not-a-cursor"}, "bad_cursor"),
        ({"before_date": "yesterday"}, "bad_args"),
        ({"cursor": "CURSOR", "group": "Нет такой"}, "bad_args"),
    ],
)
async def test_errors_write_nothing(db, args, code):
    cid = await channel(db, "econ_x", ["Экономика"])
    await post(db, cid, 1)
    if args.get("cursor") == "CURSOR":
        args["cursor"] = encode_cursor({cid: 1}, 1)
    out = await mark_read(db, digest="Обзор.", **args)
    assert out.startswith(f"ERROR {code}: ") and "\n" not in out
    assert "Нет такой" not in out
    assert await marks(db) == {}
    assert await one(db, "SELECT count(*) FROM digests") == 0


async def test_logged_without_digest(db_commit, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", db_commit)
    async with await connect(db_commit) as conn:
        cid = await channel(conn, "econ_x")
        await post(conn, cid, 1)
        await conn.commit()
    cursor = encode_cursor({cid: 1}, 1)
    async with Client(mcp) as c:
        res = await c.call_tool("mark_read", {"cursor": cursor, "digest": "Текст обзора."})
    assert res.content[0].text.startswith("OK: 1 channels advanced, 1 posts marked read, digest #")
    async with await connect(db_commit) as conn:
        cur = await conn.execute("SELECT tool, args, ok FROM tool_calls")
        [(tool, args, ok)] = await cur.fetchall()
        assert (tool, ok, args["cursor"], "digest" in args) == ("mark_read", True, cursor, False)
        assert await one(conn, "SELECT text FROM digests") == "Текст обзора."


async def test_parallel_digest_one_row(db_commit):
    """S11: the same digest from two connections at once: the second waits on the reader row
    (`READER_LOCK`), then answers the first one's id; one `digests` row."""
    async with await connect(db_commit) as conn:
        cid = await channel(conn, "econ_x")
        await post(conn, cid, 1)
        cursor = encode_cursor({cid: 1}, 1)
        await mark_read(conn, cursor=cursor)
    waiting = (
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    async with await connect(db_commit) as first, await connect(db_commit) as second:
        out = await mark_read(first, cursor=cursor, digest="Обзор дня.")
        digest_id = await one(first, "SELECT max(id) FROM digests")
        assert out == f"OK: 0 channels advanced, 0 posts marked read, digest #{digest_id} saved"
        async with anyio.create_task_group() as tg:
            answers = []

            async def repeat() -> None:
                answers.append(await mark_read(second, cursor=cursor, digest="Обзор дня."))

            tg.start_soon(repeat)
            with anyio.fail_after(5):
                while await one(first, waiting) == 0:
                    await anyio.sleep(0.05)
            assert answers == []
            await first.commit()
        assert answers == [out]
        await second.commit()
        assert await one(first, "SELECT count(*) FROM digests") == 1
