"""`remember` (`app/mcp/tools/remember.py`): entry / shift / note / forecast / outcome batches, a
line per item, every error code, repeats, post dates, warnings, forecast score and overdue."""

from datetime import UTC, date, datetime

import anyio
import pytest

from app.common.db import connect
from app.common.state import set_state
from app.mcp.memory_common import forecast_heads, norm_topic
from app.mcp.tools.remember import HANDLERS, _dossier, remember, save
from app.mcp.tools.status import render as status

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 11, 25, 5, 12, tzinfo=UTC)  # 09:12 in Tbilisi


async def one(db, query: str, params: tuple = ()):
    cur = await db.execute(query, params)
    return (await cur.fetchone())[0]


async def channel(db, username: str) -> int:
    return await one(db, "INSERT INTO channels (username) VALUES (%s) RETURNING id", (username,))


async def post(db, ch: int, msg_id: int, at: str = "2026-11-24 10:00+00") -> int:
    return await one(
        db,
        "INSERT INTO posts (channel_id, msg_id, date) VALUES (%s, %s, %s) RETURNING id",
        (ch, msg_id, at),
    )


async def topic(db, title: str) -> int:
    return await one(
        db,
        "INSERT INTO topics (title, norm) VALUES (%s, %s) RETURNING id",
        (title, norm_topic(title)),
    )


async def rows(db) -> list[tuple]:
    cur = await db.execute(
        "SELECT channel_id, t.title, kind, date, text, post_id FROM dossier d"
        " JOIN topics t ON t.id = d.topic_id ORDER BY d.id"
    )
    return await cur.fetchall()


def item(**kw) -> dict:
    base = {"type": "entry", "channel": "econ_x", "topic": "Ставка ЦБ", "text": "Слова автора."}
    return base | {"ref": "econ_x/1"} | kw


async def setup(db) -> tuple[int, int]:
    econ = await channel(db, "econ_x")
    rates = await channel(db, "rates_y")
    await post(db, econ, 1)
    await post(db, econ, 2, "2026-11-24 22:30+00")  # 2026-11-25 02:30 in Tbilisi
    await post(db, rates, 7)
    await topic(db, "Ставка ЦБ")
    return econ, rates


async def test_batch_lines(db, snapshot):
    econ, _ = await setup(db)
    out = await save(
        db,
        [
            item(),
            item(type="shift", topic="Инфляция", text="было: под контролем → стало: выше цели"),
            item(ref="rates_y/7"),
            item(),
            {"type": "note", "topic": "Интересы", "text": "Слежу за ставкой."},
            item(channel="_global", topic="Ставки мира", ref="rates_y/7", text="Обе о ставке."),
            item(ref="econ_x/2", text="Повтор позиции."),
            item(text="Вторая мысль."),  # another text on econ_x/1: its second row
            item(type="shift", text="Третья."),  # a third row on econ_x/1: ref_limit
        ],
        NOW,
    )
    snapshot("remember", out)
    assert await rows(db) == [
        (econ, "Ставка ЦБ", "entry", date(2026, 11, 24), "Слова автора.", await post_id(db, 1)),
        (
            econ,
            "Инфляция",
            "shift",
            date(2026, 11, 24),
            "было: под контролем → стало: выше цели",
            await post_id(db, 1),
        ),
        (None, "Интересы", "note", date(2026, 11, 25), "Слежу за ставкой.", None),
        (None, "Ставки мира", "entry", date(2026, 11, 24), "Обе о ставке.", await post_id(db, 7)),
        # The post's day in Tbilisi, not in UTC.
        (econ, "Ставка ЦБ", "entry", date(2026, 11, 25), "Повтор позиции.", await post_id(db, 2)),
        (econ, "Ставка ЦБ", "entry", date(2026, 11, 24), "Вторая мысль.", await post_id(db, 1)),
    ]


async def post_id(db, msg_id: int) -> int:
    return await one(db, "SELECT id FROM posts WHERE msg_id = %s", (msg_id,))


async def test_repeat_writes_nothing(db):
    await setup(db)
    shift = item(type="shift", text="Было → стало.")
    batch = [item(), shift, {"type": "note", "topic": "Интересы", "text": "Слежу."}]
    first = await save(db, batch, NOW)
    # A repeat = channel + topic + ref + text, whatever the type.
    again = await save(db, batch + [item(type="shift")], NOW)
    assert "already" not in first
    assert again.splitlines() == [
        "1. OK: entry already saved · econ_x · Ставка ЦБ · 26 chars",
        "2. OK: shift already saved · econ_x · Ставка ЦБ · 26 chars",
        "3. OK: note already saved · _global · Интересы · 6 chars",
        "4. OK: shift already saved · econ_x · Ставка ЦБ · 26 chars",
    ]
    assert len(await rows(db)) == 3


REF_LIMIT = (
    "ERROR ref_limit: econ_x/{} already has {} rows in Ставка ЦБ of econ_x. Add the new point to"
    " one of them via a topic summary (memory_rewrite kind=topic), or cite another post."
)


async def test_ref_limit(db):
    """At most `ref_entries_max` rows of any type cite one post in a channel topic; a repeat is
    never refused, neither by `ref_limit` nor by `topic_full`."""
    await setup(db)
    out = await save(
        db,
        [
            item(),
            item(text="Вторая мысль."),
            item(text="Третья мысль."),
            item(type="shift", ref="econ_x/2", text="Было → стало."),
            item(ref="econ_x/2", text="Слова о другом."),
            item(type="shift", ref="econ_x/2", text="Снова сдвиг."),
        ],
        NOW,
    )
    assert out.splitlines() == [
        "1. OK: entry saved · econ_x · Ставка ЦБ · 13 chars",
        "2. OK: entry saved · econ_x · Ставка ЦБ · 26 chars",
        f"3. {REF_LIMIT.format(1, 2)}",
        "4. OK: shift saved · econ_x · Ставка ЦБ · 39 chars",
        "5. OK: entry saved · econ_x · Ставка ЦБ · 54 chars",
        f"6. {REF_LIMIT.format(2, 2)}",
    ]
    await set_state(db, "topic_max", 10)
    out = await save(db, [item(), item(text="Вторая мысль.")], NOW)
    assert out.splitlines() == [
        "1. OK: entry already saved · econ_x · Ставка ЦБ · 54 chars",
        "2. OK: entry already saved · econ_x · Ставка ЦБ · 54 chars",
    ]
    await set_state(db, "topic_max", 6000)
    await set_state(db, "ref_entries_max", 3)  # the limit is read from `state`
    out = await save(db, [item(text="Третья мысль."), item(text="Четвёртая.")], NOW)
    assert out.splitlines() == [
        "1. OK: entry saved · econ_x · Ставка ЦБ · 67 chars",
        f"2. {REF_LIMIT.format(1, 3)}",
    ]
    assert len(await rows(db)) == 5


@pytest.mark.parametrize("items", [[], [item()] * 51])
async def test_batch_size(db, items):
    await setup(db)
    out = await remember(db, items)
    assert out == f"ERROR bad_args: items has {len(items)} entries. Pass 1 to 50 items."


@pytest.mark.parametrize(
    ("bad", "line"),
    [
        ({"type": "prophecy"}, "ERROR bad_args: type is missing or unknown"),
        ({"type": None}, "ERROR bad_args: type is missing or unknown"),
        ({"date": "2026-11-24"}, "ERROR bad_args: entry takes no date"),
        ({"channel": "nobody"}, "ERROR unknown_channel: no channel nobody"),
        ({"channel": 5}, "ERROR bad_args: channel is missing or blank"),
        ({"ref": "econ_x"}, "ERROR unknown_ref: not a post ref"),
        ({"ref": "ghost/1"}, "ERROR unknown_ref: ghost/1 names no known channel"),
        ({"ref": "econ_x/99"}, "ERROR unknown_ref: econ_x/99 is not in the archive"),
        ({"ref": "rates_y/7"}, "ERROR ref_wrong_channel: rates_y/7 is a post of rates_y, not "),
        ({"text": " "}, "ERROR bad_args: text is missing or blank"),
        ({"text": "я" * 401}, "ERROR too_long: text has 401 chars, over 400"),
        ({"topic": "!!"}, "ERROR bad_args: topic has no letters or digits"),
        ({"topic": "смена позиций"}, "ERROR bad_args: Смена позиций is built by the server"),
        ({"topic": "Прогнозы"}, "ERROR bad_args: Прогнозы is built by the server"),
        ({"new_topic": "yes"}, "ERROR bad_args: new_topic is not true or false"),
        ({"topic": "Ставки ЦБ"}, 'ERROR similar_topic: no topic "Ставки ЦБ", similar: Ставка ЦБ'),
        (
            {"type": "note", "channel": "econ_x", "ref": None},
            "ERROR bad_args: note takes no ref",
        ),
    ],
)
async def test_item_errors(db, bad, line):
    """One bad item gets its error line; the good item after it is still written."""
    await setup(db)
    out = await save(db, [item() | bad, item()], NOW)
    first, second = out.splitlines()
    assert first.startswith(f"1. {line}")
    assert second.startswith("2. OK: entry saved · econ_x · Ставка ЦБ")
    assert len(await rows(db)) == 1
    assert await one(db, "SELECT count(*) FROM topics") == 1  # no topic left by a failed item


async def test_unhashable_type_fails_only_its_item(db):
    """A list or dict `type` is an unknown type: its item fails, the rest are saved (S10)."""
    await setup(db)
    unknown = (
        "ERROR bad_args: type is missing or unknown. Pass type as one of: entry, shift, note,"
        " forecast, outcome."
    )
    out = await save(
        db, [item(), {"type": ["entry"]}, {"type": {"a": 1}}, item(ref="econ_x/2")], NOW
    )
    assert out.splitlines() == [
        "1. OK: entry saved · econ_x · Ставка ЦБ · 13 chars",
        f"2. {unknown}",
        f"3. {unknown}",
        "4. OK: entry saved · econ_x · Ставка ЦБ · 26 chars",
    ]
    assert len(await rows(db)) == 2


async def test_note_only_global(db):
    await setup(db)
    note = {"type": "note", "channel": "econ_x", "topic": "Интересы", "text": "Мои слова."}
    out = await save(db, [note, note | {"channel": "_global"}], NOW)
    assert out.splitlines() == [
        "1. ERROR bad_args: a note goes only to _global. Write the channel author's words as"
        " type=entry with a ref.",
        "2. OK: note saved · _global · Интересы · new topic · 10 chars",
    ]


async def test_similar_topic_and_new_topic(db):
    await setup(db)
    out = await save(
        db, [item(topic="Ставка ЦБ РФ"), item(topic="Ставка ЦБ РФ", new_topic=True)], NOW
    )
    assert out.splitlines() == [
        '1. ERROR similar_topic: no topic "Ставка ЦБ РФ", similar: Ставка ЦБ. Use one of these'
        " titles, or pass new_topic: true to start a new topic.",
        "2. OK: entry saved · econ_x · Ставка ЦБ РФ · new topic · 13 chars",
    ]
    # The same norm is the same topic: no similarity check, no second topic row.
    out = await save(db, [item(topic="ставка цб, рф", ref="econ_x/2")], NOW)
    assert out == "1. OK: entry saved · econ_x · Ставка ЦБ РФ · 26 chars"


async def test_topic_full_and_warnings(db):
    await setup(db)
    await set_state(db, "topic_soft", 20)
    await set_state(db, "topic_max", 30)
    await set_state(db, "dossier_warn", 25)
    out = await save(
        db,
        [
            item(text="я" * 20),  # 20: not over soft
            item(ref="econ_x/2", text="я" * 11),  # 31: soft and warn passed
            item(type="shift", text="я" * 5),  # 31 > topic_max: full
            item(text="я" * 20),  # a repeat of item 1 is no new entry: not refused
        ],
        NOW,
    )
    assert out.splitlines() == [
        "1. OK: entry saved · econ_x · Ставка ЦБ · 20 chars",
        "2. OK: entry saved · econ_x · Ставка ЦБ · 31 chars · needs_compaction"
        " · dossier_near_limit 31/100 000",
        "3. ERROR topic_full: Ставка ЦБ of econ_x has 31 chars, over 30. Compact it with"
        " memory_rewrite(kind=topic), then repeat this item.",
        "4. OK: entry already saved · econ_x · Ставка ЦБ · 31 chars · needs_compaction"
        " · dossier_near_limit 31/100 000",
    ]


async def test_answer_within_page_chars(db, small_pages):
    await setup(db)
    await set_state(db, "page_chars", 120)
    out = await save(db, [item(ref=f"econ_x/{n}") for n in range(100, 110)], NOW)
    assert len(out) <= 120 and out.endswith("]")


async def test_db_error_keeps_other_items(db, monkeypatch):
    """N39: a DB error rolls back only its item (savepoint); the line names the class only."""
    await setup(db)

    async def broken(conn, kind, item, lim):
        await _dossier(conn, kind, item, lim)  # its topic and row are written first
        await conn.execute("SELECT 1 / 0")
        return "unreachable"

    monkeypatch.setitem(HANDLERS, "shift", broken)
    out = await save(db, [item(), item(type="shift", topic="Инфляция"), item(ref="econ_x/2")], NOW)
    assert out.splitlines() == [
        "1. OK: entry saved · econ_x · Ставка ЦБ · 13 chars",
        "2. ERROR server_error: item failed on the server (DivisionByZero). Retry it once.",
        "3. OK: entry saved · econ_x · Ставка ЦБ · 26 chars",
    ]
    assert [r[2] for r in await rows(db)] == ["entry", "entry"]
    assert await one(db, "SELECT count(*) FROM topics") == 1  # «Инфляция» rolled back too


async def test_parallel_notes_one_row(db_commit):
    """N3: the same note from two connections at once is written once (`dossier_note_uq`)."""
    note = {"type": "note", "topic": "Интересы", "text": "Слежу за ставкой."}
    async with await connect(db_commit) as conn:
        await topic(conn, "Интересы")
    waiting = (
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    async with await connect(db_commit) as first, await connect(db_commit) as second:
        assert (await save(first, [note], NOW)).startswith("1. OK: note saved")
        async with anyio.create_task_group() as tg:
            answers = []

            async def repeat() -> None:
                answers.append(await save(second, [note], NOW))

            tg.start_soon(repeat)
            with anyio.fail_after(5):
                while await one(first, waiting) == 0:
                    await anyio.sleep(0.05)
            assert answers == []
            await first.commit()
        assert answers == ["1. OK: note already saved · _global · Интересы · 17 chars"]
        await second.commit()
        assert await one(first, "SELECT count(*) FROM dossier WHERE kind = 'note'") == 1


async def test_parallel_texts_on_one_ref(db_commit):
    """N3: two different texts on a post that already has one row, from two connections at once:
    the topic row lock (`TOPIC_LOCK`) makes the second count the first, so it gets `ref_limit`."""
    async with await connect(db_commit) as conn:
        await setup(conn)
        assert (await save(conn, [item()], NOW)).startswith("1. OK: entry saved")
    waiting = (
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    async with await connect(db_commit) as first, await connect(db_commit) as second:
        assert (await save(first, [item(text="Вторая мысль.")], NOW)).startswith("1. OK: entry")
        async with anyio.create_task_group() as tg:
            answers = []

            async def other() -> None:
                answers.append(await save(second, [item(text="Третья мысль.")], NOW))

            tg.start_soon(other)
            with anyio.fail_after(5):
                while await one(first, waiting) == 0:
                    await anyio.sleep(0.05)
            assert answers == []
            await first.commit()
        assert answers == [f"1. {REF_LIMIT.format(1, 2)}"]
        await second.commit()
        assert await one(first, "SELECT count(*) FROM dossier") == 2


# Forecasts and outcomes (4.5).


def forecast(**kw) -> dict:
    base = {"type": "forecast", "channel": "econ_x", "ref": "econ_x/1"}
    return base | {"statement": "В декабре ставку не снизят.", "deadline": "2026-12-20"} | kw


def outcome(fid: int, **kw) -> dict:
    return {"type": "outcome", "forecast_id": fid, "status": "hit", "note": "Сохранили."} | kw


async def forecasts(db) -> list[tuple]:
    cur = await db.execute(
        "SELECT channel_id, post_id, made_at, deadline, deadline_estimated, statement, status,"
        " outcome_note, outcome_url, closed_at FROM forecasts ORDER BY id"
    )
    return await cur.fetchall()


async def test_forecast_lines(db_commit, snapshot):
    # A fresh database: forecast ids are stable.
    async with await connect(db_commit) as conn:
        econ, _ = await setup(conn)
        out = await save(
            conn,
            [
                forecast(deadline_estimated=True),
                forecast(deadline="2027-01-31"),  # a repeat: the stored deadline stays
                forecast(ref="econ_x/2", statement="Рубль по 120.", deadline="2026-11-30"),
                forecast(ref="rates_y/7"),
                outcome(1, source_url="https://cbr.ru/press/1"),
                outcome(1, note="Другие слова."),  # the same outcome again: nothing written
                outcome(1, status="miss"),
                outcome(99),
            ],
            NOW,
        )
        snapshot("remember_forecasts", out)
        assert await forecasts(conn) == [
            (
                econ,
                await post_id(conn, 1),
                date(2026, 11, 24),
                date(2026, 12, 20),
                True,
                "В декабре ставку не снизят.",
                "hit",
                "Сохранили.",
                "https://cbr.ru/press/1",
                NOW,
            ),
            # Made on the post's day in Tbilisi.
            (
                econ,
                await post_id(conn, 2),
                date(2026, 11, 25),
                date(2026, 11, 30),
                False,
                "Рубль по 120.",
                "open",
                None,
                None,
                None,
            ),
        ]


@pytest.mark.parametrize(
    ("bad", "line"),
    [
        ({"channel": "_global"}, "ERROR bad_args: _global has no forecasts"),
        ({"topic": "Ставка ЦБ"}, "ERROR bad_args: forecast takes no topic"),
        ({"statement": " "}, "ERROR bad_args: statement is missing or blank"),
        ({"statement": "я" * 401}, "ERROR too_long: statement has 401 chars, over 400"),
        ({"ref": "econ_x/99"}, "ERROR unknown_ref: econ_x/99 is not in the archive"),
        ({"ref": "rates_y/7"}, "ERROR ref_wrong_channel: rates_y/7 is a post of rates_y, not "),
        ({"deadline": "soon"}, "ERROR bad_args: deadline is not a date"),
        (
            {"deadline": "2026-11-23"},
            "ERROR bad_args: deadline 2026-11-23 is before the post's day 2026-11-24",
        ),
        ({"deadline_estimated": "yes"}, "ERROR bad_args: deadline_estimated is not true or false"),
    ],
)
async def test_forecast_errors(db, bad, line):
    """One bad forecast gets its error line; the good one after it is still written."""
    await setup(db)
    first, second = (await save(db, [forecast() | bad, forecast()], NOW)).splitlines()
    assert first.startswith(f"1. {line}")
    assert second.startswith("2. OK: forecast saved · econ_x · #")
    assert len(await forecasts(db)) == 1


@pytest.mark.parametrize(
    ("bad", "line"),
    [
        ({"forecast_id": "1"}, "ERROR bad_args: forecast_id is not a number"),
        ({"forecast_id": True}, "ERROR bad_args: forecast_id is not a number"),
        ({"status": "open"}, "ERROR bad_args: status is missing or unknown"),
        ({"note": ""}, "ERROR bad_args: note is missing or blank"),
        ({"note": "я" * 401}, "ERROR too_long: note has 401 chars, over 400"),
        ({"source_url": "h" * 401}, "ERROR too_long: source_url has 401 chars, over 400"),
        ({"ref": "econ_x/1"}, "ERROR bad_args: outcome takes no ref"),
    ],
)
async def test_outcome_errors(db, bad, line):
    """A bad outcome leaves the forecast open."""
    await setup(db)
    out = await save(db, [forecast()], NOW)
    fid = int(out.split("#")[1].split(" ")[0])
    assert (await save(db, [outcome(fid) | bad], NOW)).startswith(f"1. {line}")
    assert (await forecasts(db))[0][6] == "open"


async def test_outcome_updates_heads_and_overdue(db):
    """An outcome closes the forecast: it leaves the overdue list, the head line counts it."""
    econ, _ = await setup(db)
    out = await save(db, [forecast(deadline="2026-11-24")], NOW)
    fid = int(out.split("#")[1].split(" ")[0])
    assert f"forecasts overdue 1: econ_x#{fid} (11-24)" in await status(db, NOW)
    assert await forecast_heads(db, [econ]) == {
        econ: "Open forecasts: 1 (11-24) · hit 0 of 0 · few data"
    }
    out = await save(db, [outcome(fid, status="miss")], NOW)
    assert out == f"1. OK: outcome saved · econ_x · #{fid} · miss · hit 0 of 1 · few data"
    assert "forecasts overdue 0\n" in await status(db, NOW)
    assert await forecast_heads(db, [econ]) == {econ: "Open forecasts: 0 · hit 0 of 1 · few data"}
