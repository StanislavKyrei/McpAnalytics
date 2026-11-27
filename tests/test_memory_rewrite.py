"""`memory_rewrite` (`app/mcp/tools/memory_rewrite.py`), kind=card: first write without version,
rewrites from the read version, a repeat, `version_conflict`, history by the trigger, `lost refs`,
limits.
kind=topic: a summary row with `covers_until`, old rows kept, shifts and forecasts never folded,
`lost refs` against the visible topic, `topic_max`, errors."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import anyio
import pytest

from app.common.db import connect
from app.common.errors import ToolError
from app.common.state import set_state
from app.mcp.memory_common import norm_topic, topic_sizes
from app.mcp.tools.memory_read import render
from app.mcp.tools.memory_rewrite import memory_rewrite, rewrite

pytestmark = pytest.mark.anyio

CARD_V1 = """## Профиль
Экономист, прорыночный, критикует ЦБ.
## Линия (≤ 6 тезисов)
- Инфляция недооценена, снижать ставку рано · econ_x/4100
## Журнал (≤ 10 строк)
- 11-02: ставку в декабре не снизят · https://t.me/econ_x/4400
- 11-24: впервые признал риск рецессии · econ_x/4512"""

CARD_V2 = """## Профиль
Экономист, прорыночный, критикует ЦБ.
## Линия (≤ 6 тезисов)
- Риск рецессии выше риска инфляции (с ноября) · ECON_X/4512"""


async def one(db, query: str, params: tuple = ()):
    cur = await db.execute(query, params)
    return (await cur.fetchone())[0]


async def channel(db, username: str) -> int:
    return await one(db, "INSERT INTO channels (username) VALUES (%s) RETURNING id", (username,))


async def card(db, ch: int | None) -> tuple:
    cur = await db.execute(
        "SELECT version, head, text FROM cards WHERE COALESCE(channel_id, 0) = %s", (ch or 0,)
    )
    return await cur.fetchone()


async def history(db) -> list[tuple]:
    cur = await db.execute(
        "SELECT channel_id, version, head, text FROM card_history ORDER BY channel_id, version"
    )
    return await cur.fetchall()


async def test_answers(db, snapshot):
    await channel(db, "econ_x")
    head = "Экономист, прорыночный, критикует ЦБ. Линия: снижать ставку рано · econ_x/4100"
    out = [
        await memory_rewrite(db, "card", "econ_x", CARD_V1, head=head),
        await memory_rewrite(db, "card", "@econ_x", CARD_V2, head="Ждёт рецессии.", version=1),
        await memory_rewrite(db, "card", "econ_x", CARD_V2, head="Ждёт рецессии.", version=1),
        await memory_rewrite(db, "card", "econ_x", CARD_V1, version=1),
        await memory_rewrite(db, "card", "_global", "## Сюжеты\n- Ставки мира"),
        await memory_rewrite(db, "card", "econ_x", "x" * 3501, version=2),
    ]
    snapshot("memory_rewrite", "\n".join(out))


async def test_first_write_and_rewrite(db):
    econ = await channel(db, "econ_x")
    assert await rewrite(db, "card", "econ_x", f"  {CARD_V1}\n", head=" Голова. ") == (
        "OK: card saved · econ_x · v1"
    )
    assert await card(db, econ) == (1, "Голова.", CARD_V1)
    # A head left out stays; a given head replaces.
    assert await rewrite(db, "card", "econ_x", CARD_V2, version=1) == (
        "OK: card saved · econ_x · v2 · lost refs: econ_x/4100, econ_x/4400"
    )
    assert await card(db, econ) == (2, "Голова.", CARD_V2)
    await rewrite(db, "card", "econ_x", CARD_V2, head="Новая.", version=2)
    assert await card(db, econ) == (3, "Новая.", CARD_V2)
    # A card without head: empty head, `memory_read` leaves it out.
    assert await rewrite(db, "card", "_global", "Сюжеты.") == "OK: card saved · _global · v1"
    assert await card(db, None) == (1, "", "Сюжеты.")
    out = await render(db, ["econ_x"])
    assert out.startswith("# econ_x · v3 · ") and "head:\nНовая.\ncard:\n## Профиль" in out


async def test_history_by_trigger(db):
    econ = await channel(db, "econ_x")
    await rewrite(db, "card", "econ_x", "v1 text", head="h1")
    await rewrite(db, "card", "_global", "g1")
    assert await history(db) == []
    await rewrite(db, "card", "econ_x", "v2 text", version=1)
    await rewrite(db, "card", "econ_x", "v3 text", head="h3", version=2)
    await rewrite(db, "card", "_global", "g2", version=1)
    assert await history(db) == [
        (econ, 1, "h1", "v1 text"),
        (econ, 2, "h1", "v2 text"),
        (None, 1, "", "g1"),
    ]
    assert await card(db, econ) == (3, "h3", "v3 text")


async def test_version_conflict(db):
    econ = await channel(db, "econ_x")
    await rewrite(db, "card", "econ_x", "v1 text")
    await rewrite(db, "card", "econ_x", "v2 text", version=1)
    for version, passed in ((1, "not v1"), (3, "not v3"), (None, "no version was passed")):
        assert await memory_rewrite(db, "card", "econ_x", "lost", version=version) == (
            f"ERROR version_conflict: the card of econ_x is v2, {passed}."
            " Read it with memory_read(card=full) and rewrite it from v2."
        )
    assert await memory_rewrite(db, "card", "_global", "first", version=1) == (
        "ERROR version_conflict: _global has no card yet, version 1 was passed."
        " Write the first card without version."
    )
    assert await card(db, econ) == (2, "", "v2 text")
    assert await card(db, None) is None
    assert len(await history(db)) == 1


async def test_repeat_card(db):
    # A repeated call (its answer lost) writes nothing (N38).
    econ = await channel(db, "econ_x")
    assert await memory_rewrite(db, "card", "econ_x", CARD_V1, head="h") == (
        "OK: card saved · econ_x · v1"
    )
    assert await memory_rewrite(db, "card", "econ_x", f" {CARD_V1} ", head=" h ") == (
        "OK: card already saved · econ_x · v1"
    )
    await rewrite(db, "card", "econ_x", CARD_V2, version=1)
    for args in ({"version": 1}, {"version": 2}, {"head": "h", "version": 1}):
        assert await memory_rewrite(db, "card", "econ_x", CARD_V2, **args) == (
            "OK: card already saved · econ_x · v2"
        )
    # Another text or head, or no version: the old conflict.
    for text, args in ((CARD_V1, {"version": 1}), (CARD_V2, {"head": "x", "version": 1})):
        assert await memory_rewrite(db, "card", "econ_x", text, **args) == (
            "ERROR version_conflict: the card of econ_x is v2, not v1."
            " Read it with memory_read(card=full) and rewrite it from v2."
        )
    assert (await memory_rewrite(db, "card", "econ_x", CARD_V2)).startswith(
        "ERROR version_conflict: the card of econ_x is v2, no version was passed."
    )
    assert await card(db, econ) == (2, "h", CARD_V2)
    assert len(await history(db)) == 1


async def test_lost_refs(db):
    await channel(db, "econ_x")
    await channel(db, "rates_y")
    old = "Линия · econ_x/1 · c/123456/7 · t.me/rates_y/9 · econ_x/1"
    await rewrite(db, "card", "econ_x", old, head="Шапка · econ_x/2")
    # Kept: a ref in another form (case, inside a link), or moved between head and card.
    new = "Линия · https://t.me/Econ_X/1 · econ_x/2"
    assert await rewrite(db, "card", "econ_x", new, head="Шапка", version=1) == (
        "OK: card saved · econ_x · v2 · lost refs: c/123456/7, rates_y/9"
    )
    assert await rewrite(db, "card", "econ_x", "Ничего", version=2) == (
        "OK: card saved · econ_x · v3 · lost refs: Econ_X/1, econ_x/2"
    )


async def test_too_long(db):
    econ = await channel(db, "econ_x")
    await set_state(db, "card_max", 10)
    await set_state(db, "head_max", 5)
    assert await memory_rewrite(db, "card", "econ_x", " " + "x" * 10 + " ", head="12345") == (
        "OK: card saved · econ_x · v1"
    )
    assert await memory_rewrite(db, "card", "econ_x", "x" * 11, version=1) == (
        "ERROR too_long: text has 11 chars, over 10."
        " Fold old journal lines into the line, keep at most 6 theses."
    )
    assert await memory_rewrite(db, "card", "econ_x", "x", head="123456", version=1) == (
        "ERROR too_long: head has 6 chars, over 5. Keep the head to 2-4 lines."
    )
    assert await card(db, econ) == (1, "12345", "x" * 10)


async def test_bad_args(db):
    await channel(db, "econ_x")
    cases = [
        ("digest", "econ_x", "t", {}, "ERROR bad_args: kind is missing or unknown."),
        ("card", "econ_x", " ", {}, "ERROR bad_args: text is missing or blank."),
        ("card", "econ_x", "t", {"topic": "Ставка"}, "ERROR bad_args: kind=card takes no topic."),
        ("card", "econ_x", "t", {"head": 5}, "ERROR bad_args: head is not a string."),
        ("card", "econ_x", "t", {"version": True}, "ERROR bad_args: version is not a number."),
        ("card", "nobody_z", "t", {}, "ERROR unknown_channel: no channel nobody_z."),
    ]
    for kind, ch, text, args, start in cases:
        with pytest.raises(ToolError) as error:
            await rewrite(db, kind, ch, text, **args)
        assert str(error.value).startswith(start), error.value
    assert await one(db, "SELECT count(*) FROM cards") == 0


# kind=topic ------------------------------------------------------------------------------------

E1 = "с весны считает инфляцию недооценённой"
E2 = "снижать ставку рано, см. rates_y/9"
S1 = "было: снизят → стало: не снизят"
E3 = "в декабре ставку не снизят"
E4 = "впервые признал риск рецессии"
RATE = "Ставка ЦБ"


async def topic(db, title: str) -> int:
    return await one(
        db,
        "INSERT INTO topics (title, norm) VALUES (%s, %s) RETURNING id",
        (title, norm_topic(title)),
    )


async def say(db, ch, t, kind, day, text, post_id=None) -> None:
    await db.execute(
        "INSERT INTO dossier (channel_id, topic_id, kind, date, text, post_id)"
        " VALUES (%s, %s, %s, %s, %s, %s)",
        (ch, t, kind, day, text, post_id),
    )


async def fill_topic(db) -> tuple[int, int, dict[int, int]]:
    """econ_x «Ставка ЦБ»: entries 09-01, 09-20, a shift 10-01, entries 11-02, 11-24; a forecast."""
    econ = await channel(db, "econ_x")
    await channel(db, "rates_y")
    posts = {}
    days = {3900: "09-01", 4100: "09-20", 4300: "10-01", 4400: "11-02", 4512: "11-24"}
    for msg_id, day in days.items():
        posts[msg_id] = await one(
            db,
            "INSERT INTO posts (channel_id, msg_id, date) VALUES (%s, %s, %s) RETURNING id",
            (econ, msg_id, f"2026-{day} 10:00+00"),
        )
    rate = await topic(db, RATE)
    await say(db, econ, rate, "entry", "2026-09-01", E1, posts[3900])
    await say(db, econ, rate, "entry", "2026-09-20", E2, posts[4100])
    await say(db, econ, rate, "shift", "2026-10-01", S1, posts[4300])
    await say(db, econ, rate, "entry", "2026-11-02", E3, posts[4400])
    await say(db, econ, rate, "entry", "2026-11-24", E4, posts[4512])
    await db.execute(
        "INSERT INTO forecasts (channel_id, post_id, made_at, deadline, statement)"
        " VALUES (%s, %s, '2026-11-02', '2026-12-20', %s)",
        (econ, posts[4400], E3),
    )
    return econ, rate, posts


async def summarize(db, text: str, covers: str, channel: str = "econ_x", title: str = RATE):
    return await rewrite(db, "topic", channel, text, topic=title, covers_until=covers)


async def test_topic_answers(db, snapshot):
    await fill_topic(db)
    calls = [
        ("econ_x", "Осенью: рано снижать · econ_x/4100", "ставка цб", "2026-10-15"),
        ("@econ_x", "Ставку не снизят", RATE, "2026-11-02"),
        ("econ_x", "x", RATE, "2026-10-31"),
        ("econ_x", "x", "Смена позиций", "2026-10-31"),
        ("econ_x", "x" * 6000, RATE, "2026-11-24"),
    ]
    out = [
        await memory_rewrite(db, "topic", ch, text, topic=title, covers_until=covers)
        for ch, text, title, covers in calls
    ]
    snapshot("memory_rewrite_topic", "\n".join(out))


async def test_summary_hides_entries_not_shifts(db):
    econ, rate, _ = await fill_topic(db)
    summary = "Осенью: рано снижать · econ_x/4100"
    chars = len(summary) + len(S1) + len(E4)
    assert await summarize(db, f" {summary}\n", "2026-11-02") == (
        f"OK: summary saved · econ_x · Ставка ЦБ · {chars} chars"
        " · lost refs: econ_x/3900, rates_y/9, econ_x/4400"
    )
    # The summary row: today's local day, no post; every old row stays in the DB.
    today = datetime.now(ZoneInfo("Asia/Tbilisi")).date()
    cur = await db.execute(
        "SELECT channel_id, date, text, post_id, covers_until FROM dossier WHERE kind = 'summary'"
    )
    assert await cur.fetchall() == [(econ, today, summary, None, date(2026, 11, 2))]
    assert await one(db, "SELECT count(*) FROM dossier WHERE kind <> 'summary'") == 5
    assert [(t.chars, t.entries) for t in await topic_sizes(db, econ, rate)] == [(chars, 2)]
    sid = await one(db, "SELECT id FROM dossier WHERE kind = 'summary'")
    out = await render(db, ["econ_x"], card="none", topics=[RATE], forecasts="all")
    assert out.split("\n")[1:5] == [
        f"## Ставка ЦБ · econ_x · {chars} chars · 2 entries",
        f"summary #{sid} (to 2026-11-02): {summary}",
        f"- 2026-10-01 [shift] {S1} · econ_x/4300",
        f"- 2026-11-24 {E4} · econ_x/4512",
    ]
    assert f"open · {E3} · econ_x/4400" in out  # forecasts are never folded


async def test_topic_lost_refs(db):
    await fill_topic(db)
    rest = len(S1) + len(E3) + len(E4)
    # Kept: a ref in another form, or still visible in a later entry or a shift.
    text = "Итог: https://t.me/ECON_X/3900, RATES_Y/9 и econ_x/4300"
    assert await summarize(db, text, "2026-10-15") == (
        f"OK: summary saved · econ_x · Ставка ЦБ · {len(text) + rest} chars"
        " · lost refs: econ_x/4100"
    )
    # The current summary's own refs are visible text too.
    assert await summarize(db, "Сводка", "2026-10-15") == (
        f"OK: summary saved · econ_x · Ставка ЦБ · {6 + rest} chars"
        " · lost refs: ECON_X/3900, RATES_Y/9"
    )


async def test_global_topic(db):
    _, _, posts = await fill_topic(db)
    plots = await topic(db, "Ставки мира")
    await say(db, None, plots, "entry", "2026-09-20", "ЦБ держит", posts[4100])
    await say(db, None, plots, "note", "2026-11-01", "слежу за ставками")
    assert await summarize(db, "Ставки держат", "2026-11-01", "_global", "Ставки мира") == (
        "OK: summary saved · _global · Ставки мира · 13 chars · lost refs: econ_x/4100"
    )
    assert await one(db, "SELECT channel_id FROM dossier WHERE kind = 'summary'") is None


async def test_topic_max(db):
    await fill_topic(db)
    rest = len(S1) + len(E4)
    await set_state(db, "topic_max", rest + 10)
    assert await memory_rewrite(
        db, "topic", "econ_x", "x" * 11, topic=RATE, covers_until="2026-11-02"
    ) == (
        f"ERROR too_long: the topic would have {rest + 11} chars, over {rest + 10}."
        " Fold more entries with a later covers_until or shorten the summary."
    )
    assert await one(db, "SELECT count(*) FROM dossier WHERE kind = 'summary'") == 0
    assert await summarize(db, "x" * 10, "2026-11-02") == (
        f"OK: summary saved · econ_x · Ставка ЦБ · {rest + 10} chars"
        " · lost refs: econ_x/3900, rates_y/9, econ_x/4100, econ_x/4400"
    )


async def test_topic_bad_args(db):
    await fill_topic(db)
    await topic(db, "Бюджет")  # a topic without rows of econ_x
    tomorrow = datetime.now(ZoneInfo("Asia/Tbilisi")).date() + timedelta(days=1)
    await summarize(db, "s", "2026-10-15")
    day = "2026-11-02"
    cases = [
        ({"covers_until": day}, "topic is missing or blank."),
        ({"topic": " ", "covers_until": day}, "topic is missing or blank."),
        ({"topic": "…", "covers_until": day}, "topic has no letters or digits."),
        ({"topic": "смена позиций", "covers_until": day}, "Смена позиций is never summarized."),
        ({"topic": "Прогнозы", "covers_until": day}, "Прогнозы is never summarized."),
        ({"topic": RATE}, "covers_until is missing or blank."),
        ({"topic": RATE, "covers_until": 5}, "covers_until is missing or blank."),
        ({"topic": RATE, "covers_until": "11-02"}, "covers_until is not a date"),
        ({"topic": RATE, "covers_until": f"{tomorrow}"}, f"covers_until {tomorrow} is after"),
        ({"topic": "Нет такой", "covers_until": day}, "econ_x has no topic Нет такой."),
        ({"topic": "Бюджет", "covers_until": day}, "econ_x has no topic Бюджет."),
        (
            {"topic": RATE, "covers_until": "2026-10-14"},
            "covers_until 2026-10-14 is before 2026-10-15 of the current summary."
            " Pass 2026-10-15 or later: the new summary replaces the current one.",
        ),
        ({"topic": RATE, "version": 1}, "kind=topic takes no version."),
        ({"head": "h", "covers_until": day}, "kind=topic takes no head."),
    ]
    for args, start in cases:
        with pytest.raises(ToolError) as error:
            await rewrite(db, "topic", "econ_x", "s", **args)
        assert str(error.value).startswith(f"ERROR bad_args: {start}"), error.value
    with pytest.raises(ToolError) as error:
        await rewrite(db, "card", "econ_x", "t", covers_until=day)
    assert str(error.value).startswith("ERROR bad_args: kind=card takes no covers_until.")
    with pytest.raises(ToolError) as error:
        await summarize(db, "s", day, channel="nobody_z")
    assert str(error.value).startswith("ERROR unknown_channel: no channel nobody_z.")
    assert await one(db, "SELECT count(*) FROM dossier WHERE kind = 'summary'") == 1
    assert await one(db, "SELECT count(*) FROM cards") == 0
    # The same covers_until again: the new summary replaces the current one.
    chars = 2 + len(S1) + len(E3) + len(E4)
    assert await summarize(db, "s2", "2026-10-15") == (
        f"OK: summary saved · econ_x · Ставка ЦБ · {chars} chars"
    )
    # A repeat (same text and covers_until as the active summary) writes nothing.
    assert await summarize(db, " s2 ", "2026-10-15") == (
        f"OK: summary already saved · econ_x · Ставка ЦБ · {chars} chars"
    )
    assert await one(db, "SELECT count(*) FROM dossier WHERE kind = 'summary'") == 2


async def test_parallel_summary_waits(db_commit):
    # The topic row is locked before the compare: a parallel repeat waits and sees the first (N3).
    async with await connect(db_commit) as conn:
        await fill_topic(conn)
    waiting = (
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    async with await connect(db_commit) as first, await connect(db_commit) as second:
        assert (await summarize(first, "Сводка", "2026-11-02")).startswith("OK: summary saved")
        async with anyio.create_task_group() as tg:
            answers = []

            async def repeat() -> None:
                answers.append(await summarize(second, "Сводка", "2026-11-02"))

            tg.start_soon(repeat)
            with anyio.fail_after(5):
                while await one(first, waiting) == 0:
                    await anyio.sleep(0.05)
            assert answers == []
            await first.commit()
        assert answers[0].startswith("OK: summary already saved · econ_x · Ставка ЦБ")
        await second.commit()
        assert await one(first, "SELECT count(*) FROM dossier WHERE kind = 'summary'") == 1
