"""Schema of `db/migrations/` (CHECKs, unique indexes, card_history trigger, tsv) and `state`."""

import re
from pathlib import Path

import psycopg
import pytest

from app.common.state import DEFAULTS, get_state, set_state

pytestmark = pytest.mark.anyio

CONCEPT = Path(__file__).resolve().parents[1] / "docs" / "spec" / "concept-v2.md"


async def one(db, query: str, params: tuple = ()):
    cur = await db.execute(query, params)
    return await cur.fetchone()


async def channel(db, username: str = "chan") -> int:
    return (await one(db, "INSERT INTO channels (username) VALUES (%s) RETURNING id", (username,)))[
        0
    ]


async def post(db, channel_id: int, msg_id: int = 1, text: str = "") -> int:
    row = await one(
        db,
        "INSERT INTO posts (channel_id, msg_id, date, text) VALUES (%s, %s, now(), %s)"
        " RETURNING id",
        (channel_id, msg_id, text),
    )
    return row[0]


async def topic(db, norm: str = "rate") -> int:
    row = await one(
        db, "INSERT INTO topics (title, norm) VALUES (%s, %s) RETURNING id", (norm, norm)
    )
    return row[0]


async def fails(db, exc: type[Exception], query: str, params: tuple = ()) -> None:
    """The statement fails with `exc`; a savepoint keeps the test transaction usable."""
    with pytest.raises(exc):
        async with db.transaction():
            await db.execute(query, params)


DOSSIER = (
    "INSERT INTO dossier (channel_id, topic_id, kind, date, text, post_id, covers_until)"
    " VALUES (%s, %s, %s, current_date, 'x', %s, %s)"
)


async def test_reader_row(db):
    assert await one(db, "SELECT id, name FROM readers") == (1, "owner")


async def test_channel_checks_and_username_unique(db):
    ch = await channel(db, "Econ_X")
    assert await one(
        db, "SELECT status, kind, last_collected_id FROM channels WHERE id = %s", (ch,)
    ) == (
        "new",
        "telegram",
        0,
    )
    await fails(db, psycopg.errors.CheckViolation, "UPDATE channels SET status = 'gone'")
    await fails(
        db, psycopg.errors.UniqueViolation, "INSERT INTO channels (username) VALUES ('econ_x')"
    )
    await db.execute("INSERT INTO channels (username) VALUES (NULL), (NULL)")


async def test_channel_history_days_check(db):
    ch = await channel(db)
    depth = "UPDATE channels SET history_days = %s WHERE id = %s"
    for bad in (0, 366):
        await fails(db, psycopg.errors.CheckViolation, depth, (bad, ch))
    for good in (1, 365, None):
        await db.execute(depth, (good, ch))
    assert await one(db, "SELECT history_days FROM channels WHERE id = %s", (ch,)) == (None,)


async def test_post_unique_and_tsv(db):
    ch = await channel(db)
    p = await post(db, ch, 1, "Центробанк повысил ключевую ставку. Inflation is rising.")
    await fails(
        db,
        psycopg.errors.UniqueViolation,
        "INSERT INTO posts (channel_id, msg_id, date) VALUES (%s, 1, now())",
        (ch,),
    )
    found = await one(
        db,
        "SELECT id FROM posts WHERE tsv @@ plainto_tsquery('russian', 'ставки')"
        " AND tsv @@ plainto_tsquery('english', 'inflations')",
    )
    assert found == (p,)
    await db.execute("UPDATE posts SET text = 'Новый текст' WHERE id = %s", (p,))
    assert await one(db, "SELECT tsv @@ plainto_tsquery('russian', 'новые') FROM posts") == (True,)


async def test_cards_checks_unique_and_history(db):
    ch = await channel(db)
    await db.execute("INSERT INTO cards (channel_id, text, head) VALUES (NULL, 'g', 'gh')")
    await db.execute("INSERT INTO cards (channel_id, text, head) VALUES (%s, 'c', 'ch')", (ch,))
    # `_global` (NULL) is unique too, through COALESCE(channel_id, 0).
    await fails(
        db,
        psycopg.errors.UniqueViolation,
        "INSERT INTO cards (channel_id, text, head) VALUES (NULL, 'g2', 'gh2')",
    )
    await fails(
        db,
        psycopg.errors.UniqueViolation,
        "INSERT INTO cards (channel_id, text, head) VALUES (%s, 'c', 'h')",
        (ch,),
    )
    await fails(
        db,
        psycopg.errors.CheckViolation,
        "UPDATE cards SET text = repeat('a', 3501) WHERE channel_id = %s",
        (ch,),
    )
    await fails(
        db,
        psycopg.errors.CheckViolation,
        "UPDATE cards SET head = repeat('a', 801) WHERE channel_id = %s",
        (ch,),
    )
    assert await one(db, "SELECT count(*) FROM card_history") == (0,)

    await db.execute(
        "UPDATE cards SET text = 'c2', head = 'ch2', version = version + 1 WHERE channel_id = %s",
        (ch,),
    )
    await db.execute(
        "UPDATE cards SET text = 'c3', version = version + 1 WHERE channel_id = %s", (ch,)
    )
    cur = await db.execute(
        "SELECT channel_id, version, text, head FROM card_history ORDER BY version"
    )
    assert await cur.fetchall() == [(ch, 1, "c", "ch"), (ch, 2, "c2", "ch2")]
    assert await one(db, "SELECT version, text FROM cards WHERE channel_id = %s", (ch,)) == (
        3,
        "c3",
    )


async def test_dossier_checks(db):
    ch = await channel(db)
    p = await post(db, ch)
    t = await topic(db)
    # A channel entry or shift must reference a post; _global may not.
    await fails(db, psycopg.errors.CheckViolation, DOSSIER, (ch, t, "entry", None, None))
    await fails(db, psycopg.errors.CheckViolation, DOSSIER, (ch, t, "shift", None, None))
    await db.execute(DOSSIER, (ch, t, "entry", p, None))
    await db.execute(DOSSIER, (ch, t, "shift", p, None))
    await db.execute(DOSSIER, (None, t, "entry", None, None))
    # note: _global only.
    await fails(db, psycopg.errors.CheckViolation, DOSSIER, (ch, t, "note", p, None))
    await db.execute(DOSSIER, (None, t, "note", None, None))
    # summary <-> covers_until.
    await fails(db, psycopg.errors.CheckViolation, DOSSIER, (ch, t, "summary", None, None))
    await fails(db, psycopg.errors.CheckViolation, DOSSIER, (ch, t, "entry", p, "2026-11-01"))
    await db.execute(DOSSIER, (ch, t, "summary", None, "2026-11-01"))
    await fails(db, psycopg.errors.CheckViolation, DOSSIER, (None, t, "other", None, None))
    assert await one(db, "SELECT count(*) FROM dossier") == (5,)


async def test_topics_and_forecasts_checks(db):
    ch = await channel(db)
    p = await post(db, ch)
    await topic(db, "rate")
    await fails(
        db,
        psycopg.errors.UniqueViolation,
        "INSERT INTO topics (title, norm) VALUES ('Rate', 'rate')",
    )
    forecast = (
        "INSERT INTO forecasts (channel_id, post_id, made_at, deadline, statement, status)"
        " VALUES (%s, %s, current_date, current_date + 30, %s, %s)"
    )
    await db.execute(forecast, (ch, p, "x" * 400, "open"))
    await fails(db, psycopg.errors.CheckViolation, forecast, (ch, p, "x" * 401, "open"))
    await fails(db, psycopg.errors.CheckViolation, forecast, (ch, p, "x", "maybe"))
    await fails(db, psycopg.errors.NotNullViolation, forecast, (ch, None, "x", "open"))


async def test_state_defaults_and_set(db):
    assert await get_state(db, "poll_minutes") == 20
    assert await get_state(db, "page_chars") == 40000
    assert await get_state(db, "mode_chars") == {"full": 1200, "brief": 300, "headlines": 120}
    assert await get_state(db, "flood_until") is None
    with pytest.raises(KeyError, match="no_such_key"):
        await get_state(db, "no_such_key")

    await set_state(db, "poll_minutes", 15)
    await set_state(db, "poll_minutes", 25)
    await set_state(db, "last_pass", {"at": "2026-11-24T10:00:00Z", "errors": 0})
    assert await get_state(db, "poll_minutes") == 25
    assert await get_state(db, "last_pass") == {"at": "2026-11-24T10:00:00Z", "errors": 0}
    assert await one(db, "SELECT count(*) FROM state WHERE key = 'poll_minutes'") == (1,)


def test_defaults_cover_concept_keys():
    """Every key of the concept list «Ключи state» has a default, and nothing else."""
    text = CONCEPT.read_text(encoding="utf-8")
    line = next(s for s in text.splitlines() if s.startswith("**Ключи `state`"))
    assert set(re.findall(r"`(\w+)`", line)) - {"state"} == set(DEFAULTS)
