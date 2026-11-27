"""Collector writes (`app/collector/store.py`) and the columns of `002_collector.sql`, `004`."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.collector.normalize import Post
from app.collector.store import (
    advance_collected,
    set_channel_error,
    update_username,
    upsert_posts,
    write_last_pass,
)
from app.common.state import get_state

pytestmark = pytest.mark.anyio

T0 = datetime(2026, 11, 24, 10, 0, tzinfo=UTC)


async def one(db, query: str, params: tuple = ()):
    cur = await db.execute(query, params)
    return await cur.fetchone()


async def channel(db, username: str | None = "chan") -> int:
    return (await one(db, "INSERT INTO channels (username) VALUES (%s) RETURNING id", (username,)))[
        0
    ]


def post(msg_id: int, text: str = "text", **kw) -> Post:
    fields = {
        "msg_id": msg_id,
        "date": T0 + timedelta(minutes=msg_id),
        "text": text,
        "media_kind": None,
        "views": 10,
        "forwards": 1,
        "fwd_from_chat_id": None,
        "fwd_from_msg_id": None,
        "grouped_id": None,
    }
    return Post(**(fields | kw))


async def test_002_columns_defaults(db):
    ch = await channel(db)
    assert await one(db, "SELECT joined_at, old_usernames FROM channels WHERE id = %s", (ch,)) == (
        None,
        [],
    )


async def test_004_columns_defaults(db):
    ch = await channel(db)
    assert await one(db, "SELECT member, history_days FROM channels WHERE id = %s", (ch,)) == (
        False,
        None,
    )


async def test_upsert_inserts_all_fields(db):
    ch = await channel(db)
    p = post(5, "Ставка", media_kind="photo", fwd_from_chat_id=777, fwd_from_msg_id=9)
    assert await upsert_posts(db, ch, [p]) == 1
    row = await one(
        db,
        "SELECT msg_id, date, text, media_kind, views, forwards, fwd_from_chat_id,"
        " fwd_from_msg_id, grouped_id, is_ad, dup_of, views_updated_at IS NOT NULL"
        " FROM posts WHERE channel_id = %s",
        (ch,),
    )
    assert row == (5, p.date, "Ставка", "photo", 10, 1, 777, 9, None, False, None, True)


async def test_upsert_is_idempotent_and_refreshes(db):
    ch = await channel(db)
    other = await channel(db, "other")
    posts = [post(1), post(2)]
    assert await upsert_posts(db, ch, posts) == 2
    assert await upsert_posts(db, ch, posts) == 0
    assert await upsert_posts(db, other, posts) == 2  # same msg_id in another channel
    (orig,) = await one(db, "SELECT id FROM posts WHERE channel_id = %s AND msg_id = 1", (other,))
    await db.execute(
        "UPDATE posts SET dup_of = %s, is_ad = true WHERE channel_id = %s AND msg_id = 1",
        (orig, ch),
    )

    changed = replace(posts[0], text="new text", views=50, forwards=3)
    assert await upsert_posts(db, ch, [changed]) == 0
    assert await one(
        db,
        "SELECT text, views, forwards, dup_of, is_ad, edited_at FROM posts"
        " WHERE channel_id = %s AND msg_id = 1",
        (ch,),
    ) == ("new text", 50, 3, orig, True, None)
    assert await one(db, "SELECT count(*) FROM posts") == (4,)
    assert await upsert_posts(db, ch, []) == 0


async def test_album_from_two_passes_kept_whole(db):
    ch = await channel(db)
    album = [post(10, "caption", grouped_id=42, media_kind="photo")]
    album += [post(i, "", grouped_id=42, media_kind="photo") for i in (11, 12)]
    assert await upsert_posts(db, ch, album[:2]) == 2
    await advance_collected(db, ch, 11)
    assert await upsert_posts(db, ch, album[1:]) == 1
    await advance_collected(db, ch, 12)
    cur = await db.execute(
        "SELECT msg_id, text FROM posts WHERE channel_id = %s AND grouped_id = 42 ORDER BY msg_id",
        (ch,),
    )
    assert await cur.fetchall() == [(10, "caption"), (11, ""), (12, "")]
    assert await one(db, "SELECT last_collected_id FROM channels WHERE id = %s", (ch,)) == (12,)


async def test_advance_collected_only_forward(db):
    ch = await channel(db)
    other = await channel(db, "other")
    await advance_collected(db, ch, 100)
    await advance_collected(db, ch, 50)
    assert await one(db, "SELECT last_collected_id FROM channels WHERE id = %s", (ch,)) == (100,)
    await advance_collected(db, ch, 101)
    assert await one(db, "SELECT last_collected_id FROM channels WHERE id = %s", (ch,)) == (101,)
    assert await one(db, "SELECT last_collected_id FROM channels WHERE id = %s", (other,)) == (0,)


async def test_set_channel_error(db):
    ch = await channel(db)
    await db.execute("UPDATE channels SET status = 'active' WHERE id = %s", (ch,))
    await set_channel_error(db, ch, "TimeoutError")
    assert await one(db, "SELECT status, error FROM channels WHERE id = %s", (ch,)) == (
        "active",
        "TimeoutError",
    )
    await set_channel_error(db, ch, "канал закрыт для аккаунта", status="error")
    assert await one(db, "SELECT status, error FROM channels WHERE id = %s", (ch,)) == (
        "error",
        "канал закрыт для аккаунта",
    )
    await set_channel_error(db, ch, None, status="active")
    assert await one(db, "SELECT status, error FROM channels WHERE id = %s", (ch,)) == (
        "active",
        None,
    )


async def test_update_username_keeps_old(db):
    ch = await channel(db, "econ_x")
    names = "SELECT username, old_usernames FROM channels WHERE id = %s"
    await update_username(db, ch, "econ_x")
    await update_username(db, ch, "Econ_X")  # case only: not a rename
    assert await one(db, names, (ch,)) == ("Econ_X", [])
    await update_username(db, ch, "econ_y")
    assert await one(db, names, (ch,)) == ("econ_y", ["Econ_X"])
    await update_username(db, ch, None)
    await update_username(db, ch, "econ_y")
    assert await one(db, names, (ch,)) == ("econ_y", ["Econ_X", "econ_y"])
    await update_username(db, ch, "Econ_X")
    await update_username(db, ch, "econ_z")
    assert await one(db, names, (ch,)) == ("econ_z", ["Econ_X", "econ_y"])

    nameless = await channel(db, None)
    await update_username(db, nameless, "fresh")
    assert await one(db, names, (nameless,)) == ("fresh", [])


async def test_write_last_pass(db):
    tbilisi = timezone(timedelta(hours=4))
    await write_last_pass(db, T0.astimezone(tbilisi), 7, {"econ_x": "TimeoutError"})
    assert await get_state(db, "last_pass") == {
        "at": "2026-11-24T10:00:00+00:00",
        "new_posts": 7,
        "errors": {"econ_x": "TimeoutError"},
    }
    await write_last_pass(db, T0 + timedelta(minutes=20), 0, {})
    assert (await get_state(db, "last_pass"))["errors"] == {}
    assert await one(db, "SELECT count(*) FROM state WHERE key = 'last_pass'") == (1,)

    await write_last_pass(db, T0, 0, {}, fatal="AuthKeyUnregisteredError")
    assert await get_state(db, "last_pass") == {
        "at": "2026-11-24T10:00:00+00:00",
        "new_posts": 0,
        "errors": {},
        "fatal": "AuthKeyUnregisteredError",
    }

    await write_last_pass(db, T0, 0, {}, fatal="ConnectionError", net=True)
    assert await get_state(db, "last_pass") == {
        "at": "2026-11-24T10:00:00+00:00",
        "new_posts": 0,
        "errors": {},
        "fatal": "ConnectionError",
        "net": True,
    }
