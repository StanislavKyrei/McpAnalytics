"""`003_memory.sql` unique indexes and `app/mcp/memory_common.py` (topic names, virtual topics,
topic and dossier sizes, forecast score and head line)."""

from datetime import date

import psycopg
import pytest

from app.common.state import set_state
from app.mcp.memory_common import (
    FORECASTS,
    SHIFTS,
    Score,
    TopicSize,
    dossier_size,
    forecast_heads,
    forecast_scores,
    norm_topic,
    score_text,
    topic_sizes,
    virtual_topic,
)

pytestmark = pytest.mark.anyio


async def one(db, query: str, params: tuple = ()):
    cur = await db.execute(query, params)
    return (await cur.fetchone())[0]


async def channel(db, username: str = "chan") -> int:
    return await one(db, "INSERT INTO channels (username) VALUES (%s) RETURNING id", (username,))


async def post(db, channel_id: int, msg_id: int = 1) -> int:
    return await one(
        db,
        "INSERT INTO posts (channel_id, msg_id, date) VALUES (%s, %s, now()) RETURNING id",
        (channel_id, msg_id),
    )


async def topic(db, title: str = "Ставка ЦБ") -> int:
    return await one(
        db,
        "INSERT INTO topics (title, norm) VALUES (%s, %s) RETURNING id",
        (title, norm_topic(title)),
    )


async def row(db, ch, t, kind, day, text, post_id=None, covers=None, revoked=False) -> int:
    return await one(
        db,
        "INSERT INTO dossier (channel_id, topic_id, kind, date, text, post_id, covers_until,"
        " revoked_at) VALUES (%s, %s, %s, %s, %s, %s, %s, CASE WHEN %s THEN now() END)"
        " RETURNING id",
        (ch, t, kind, day, text, post_id, covers, revoked),
    )


async def forecast(db, ch, p, statement="x", status="open") -> None:
    await db.execute(
        "INSERT INTO forecasts (channel_id, post_id, made_at, deadline, statement, status,"
        " closed_at) VALUES (%s, %s, current_date, current_date + 30, %s, %s,"
        " CASE WHEN %s = 'open' THEN NULL ELSE now() END)",
        (ch, p, statement, status, status),
    )


async def fails(db, exc: type[Exception], coro) -> None:
    """The statement fails with `exc`; a savepoint keeps the test transaction usable."""
    with pytest.raises(exc):
        async with db.transaction():
            await coro


async def test_dossier_unique_ref(db):
    ch = await channel(db)
    p = await post(db, ch)
    t, t2 = await topic(db), await topic(db, "Бюджет")
    await row(db, ch, t, "entry", "2026-11-01", "a", p)
    await fails(db, psycopg.errors.UniqueViolation, row(db, ch, t, "entry", "2026-11-02", "a", p))
    # 006 `dossier_ref_text_uq`: another text with the same ref is a different row, another kind
    # with the same text is not; another topic is.
    await row(db, ch, t, "entry", "2026-11-01", "b", p)
    await fails(db, psycopg.errors.UniqueViolation, row(db, ch, t, "shift", "2026-11-01", "a", p))
    await row(db, ch, t2, "entry", "2026-11-01", "a", p)
    # `_global` (NULL channel) is unique too; a note by topic and text (005 `dossier_note_uq`);
    # summaries are not limited.
    await row(db, None, t, "entry", "2026-11-01", "a", p)
    await fails(db, psycopg.errors.UniqueViolation, row(db, None, t, "entry", "2026-11-02", "a", p))
    await row(db, None, t, "note", "2026-11-01", "n")
    await fails(db, psycopg.errors.UniqueViolation, row(db, None, t, "note", "2026-11-02", "n"))
    await row(db, None, t, "note", "2026-11-01", "n2")
    await row(db, ch, t, "summary", "2026-11-01", "s", covers="2026-10-01")
    await row(db, ch, t, "summary", "2026-11-01", "s", covers="2026-10-01")
    assert await one(db, "SELECT count(*) FROM dossier") == 8


async def test_forecasts_unique_statement(db):
    ch = await channel(db)
    p, p2 = await post(db, ch), await post(db, ch, 2)
    await forecast(db, ch, p, "Ставку не снизят")
    await fails(db, psycopg.errors.UniqueViolation, forecast(db, ch, p, "Ставку не снизят"))
    await forecast(db, ch, p, "Рубль упадёт")
    await forecast(db, ch, p2, "Ставку не снизят")
    assert await one(db, "SELECT count(*) FROM forecasts") == 3


def test_norm_topic():
    assert norm_topic("Ставка ЦБ") == "ставка цб"
    assert norm_topic("  Ёлки,  ЗЕЛЁНЫЕ!! ") == "елки зеленые"
    assert norm_topic("Ставка-ЦБ (РФ)…") == "ставка цб рф"
    assert norm_topic("US_rates: 2026") == "us rates 2026"
    assert norm_topic("!!!") == ""


def test_virtual_topics():
    assert virtual_topic("прогнозы") == FORECASTS == "Прогнозы"
    assert virtual_topic(" Смена   позиций. ") == SHIFTS == "Смена позиций"
    assert virtual_topic("Ставка ЦБ") is None


async def test_topic_sizes_summary_hides_old_entries_not_shifts(db):
    ch, other = await channel(db), await channel(db, "other")
    p = [await post(db, ch, i) for i in range(1, 6)]
    t, t2 = await topic(db), await topic(db, "Бюджет")
    await row(db, ch, t, "entry", "2026-09-01", "a" * 10, p[0])  # covered by the summary
    await row(db, ch, t, "shift", "2026-09-02", "b" * 20, p[1])  # always read
    await row(db, ch, t, "entry", "2026-10-01", "c" * 40, p[2])  # on covers_until: covered
    await row(db, ch, t, "entry", "2026-10-02", "d" * 80, p[3])  # after it
    await row(db, ch, t, "summary", "2026-10-05", "o" * 1000, covers="2026-08-01")  # older
    await row(db, ch, t, "summary", "2026-10-06", "s" * 300, covers="2026-10-01")  # active
    await row(db, ch, t2, "entry", "2026-11-03", "e" * 7, p[4])
    x = await channel(db, "x")
    await row(db, x, t2, "entry", "2026-11-03", "f" * 50, await post(db, x))
    await row(db, None, t2, "note", "2026-11-04", "g" * 5)

    assert await topic_sizes(db, ch) == [
        TopicSize(t2, "Бюджет", 7, 1, date(2026, 11, 3)),
        TopicSize(t, "Ставка ЦБ", 300 + 20 + 80, 2, date(2026, 10, 2)),
    ]
    assert await topic_sizes(db, ch, t2) == [TopicSize(t2, "Бюджет", 7, 1, date(2026, 11, 3))]
    assert await dossier_size(db, ch) == 407
    assert await topic_sizes(db, None) == [TopicSize(t2, "Бюджет", 5, 1, date(2026, 11, 4))]
    assert await topic_sizes(db, other) == []
    assert await dossier_size(db, other) == 0


async def test_revoked_summary_falls_back(db):
    ch = await channel(db)
    p = [await post(db, ch, i) for i in range(1, 4)]
    t = await topic(db)
    await row(db, ch, t, "entry", "2026-09-01", "a" * 10, p[0])
    await row(db, ch, t, "entry", "2026-10-01", "b" * 20, p[1])
    await row(db, ch, t, "summary", "2026-10-02", "o" * 100, covers="2026-09-15")
    await row(db, ch, t, "summary", "2026-10-03", "s" * 300, covers="2026-10-01", revoked=True)
    # The revoked summary is not read: the older one and the entries after it are.
    assert await topic_sizes(db, ch) == [TopicSize(t, "Ставка ЦБ", 120, 1, date(2026, 10, 1))]

    await db.execute("UPDATE dossier SET revoked_at = now() WHERE kind = 'summary'")
    assert await topic_sizes(db, ch) == [TopicSize(t, "Ставка ЦБ", 30, 2, date(2026, 10, 1))]


async def test_forecast_scores(db):
    a, b, c = await channel(db, "a"), await channel(db, "b"), await channel(db, "c")
    pa, pb = await post(db, a), await post(db, b)
    for i, status in enumerate(["hit", "hit", "hit", "miss", "miss", "unclear", "open"]):
        await forecast(db, a, pa, f"a{i}", status)
    await forecast(db, b, pb, "b1", "hit")
    await forecast(db, b, pb, "b2", "open")

    assert await forecast_scores(db, [a, b, c]) == {
        a: Score(hit=3, of=5, few=False),
        b: Score(hit=1, of=1, few=True),
        c: Score(hit=0, of=0, few=True),
    }
    await set_state(db, "forecast_min", 6)
    assert (await forecast_scores(db, [a]))[a] == Score(3, 5, True)
    assert await forecast_scores(db, []) == {}


async def test_forecast_heads(db):
    a, b, c = await channel(db, "a"), await channel(db, "b"), await channel(db, "c")
    pa, pb = await post(db, a), await post(db, b)
    for statement, deadline, status in [
        ("a1", "2026-12-20", "open"),
        ("a2", "2026-12-01", "open"),
        ("a3", "2026-11-01", "hit"),  # closed: not the nearest open deadline
        ("a4", "2026-11-02", "miss"),
    ]:
        await db.execute(
            "INSERT INTO forecasts (channel_id, post_id, made_at, deadline, statement, status,"
            " closed_at) VALUES (%s, %s, '2026-10-01', %s, %s, %s,"
            " CASE WHEN %s = 'open' THEN NULL ELSE %s::timestamptz END)",
            (a, pa, deadline, statement, status, status, deadline),
        )
    await forecast(db, b, pb, "b1", "unclear")
    # c has no forecasts: no line.
    assert await forecast_heads(db, [a, b, c]) == {
        a: "Open forecasts: 2 (12-01) · hit 1 of 2 · few data",
        b: "Open forecasts: 0 · hit 0 of 0 · few data",
    }
    await set_state(db, "forecast_min", 2)
    assert score_text((await forecast_scores(db, [a]))[a]) == "hit 1 of 2"
