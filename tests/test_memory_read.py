"""`memory_read` (`app/mcp/tools/memory_read.py`): card modes with version, dossier index,
digests, the `page_chars` budget, errors."""

import re

import pytest

from app.common.state import set_state
from app.mcp.memory_common import norm_topic
from app.mcp.tools.memory_read import memory_read, render

pytestmark = pytest.mark.anyio

CARD = """## Профиль
Экономист, прорыночный, критикует ЦБ. 3–5 постов в день, много графиков.
## Линия (≤ 6 тезисов)
- Инфляция недооценена, снижать ставку рано (с октября) · econ_x/4100
## Журнал (≤ 10 строк)
- 11-24: впервые признал риск рецессии · econ_x/4512
## Досье: темы
Ставка ЦБ · Бюджет · Смена позиций"""
HEAD = "Экономист, прорыночный, критикует ЦБ.\nЛиния: инфляция недооценена, ставку не снижать."


async def one(db, query: str, params: tuple = ()):
    cur = await db.execute(query, params)
    return (await cur.fetchone())[0]


async def channel(db, username: str | None, title: str | None = None) -> int:
    return await one(
        db,
        "INSERT INTO channels (username, title) VALUES (%s, %s) RETURNING id",
        (username, title),
    )


async def post(db, ch: int, msg_id: int) -> int:
    return await one(
        db,
        "INSERT INTO posts (channel_id, msg_id, date) VALUES (%s, %s, now()) RETURNING id",
        (ch, msg_id),
    )


async def card(db, ch: int | None, text: str, head: str, version: int, at: str) -> None:
    await db.execute(
        "INSERT INTO cards (channel_id, text, head, version, updated_at)"
        " VALUES (%s, %s, %s, %s, %s)",
        (ch, text, head, version, at),
    )


async def topic(db, title: str) -> int:
    return await one(
        db,
        "INSERT INTO topics (title, norm) VALUES (%s, %s) RETURNING id",
        (title, norm_topic(title)),
    )


async def row(db, ch, t, kind, day, chars, post_id=None, covers=None) -> None:
    await db.execute(
        "INSERT INTO dossier (channel_id, topic_id, kind, date, text, post_id, covers_until)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (ch, t, kind, day, "я" * chars, post_id, covers),
    )


async def digest(
    db, did: int, text: str, at: str, scope: str | None = "all", posts: int | None = 5
):
    await db.execute(
        "INSERT INTO digests (id, reader_id, created_at, scope, posts_count, text)"
        " OVERRIDING SYSTEM VALUE VALUES (%s, 1, %s, %s, %s, %s)",
        (did, at, scope, posts, text),
    )


async def fill(db) -> tuple[int, int]:
    """econ_x: card, 2 topics (one over `topic_soft`, one with a summary); rates_y: no card,
    no dossier, 3 forecasts; `_global`: card and a note topic; 3 digests."""
    econ = await channel(db, "econ_x", "Экономист Х")
    rates = await channel(db, "rates_y")
    await card(db, econ, CARD, HEAD, 7, "2026-11-23 21:30+00")  # 11-24 01:30 in Tbilisi
    await card(
        db,
        None,
        "## Сквозные сюжеты\n- нефть и бюджет",
        "слежу за нефтью",
        2,
        "2026-11-20 08:00+00",
    )
    rate, budget, oil = (
        await topic(db, "Ставка ЦБ"),
        await topic(db, "Бюджет"),
        await topic(db, "Нефть"),
    )
    p = [await post(db, econ, m) for m in (1, 2, 3, 4)]
    await row(db, econ, rate, "entry", "2026-11-02", 2500, p[0])
    await row(db, econ, rate, "shift", "2026-11-24", 2400, p[1])
    await row(db, econ, budget, "summary", "2026-10-01", 300, covers="2026-10-01")
    await row(db, econ, budget, "entry", "2026-09-20", 100, p[2])  # covered by the summary
    await row(db, econ, budget, "entry", "2026-11-03", 120, p[3])
    await row(db, None, oil, "note", "2026-11-10", 80)
    r = await post(db, rates, 1)
    for statement, deadline, status in (
        ("ставку снизят", "2026-12-20", "open"),
        ("рубль окрепнет", "2026-12-01", "open"),
        ("инфляция 8%", "2026-11-01", "hit"),
    ):
        await db.execute(
            "INSERT INTO forecasts (channel_id, post_id, made_at, deadline, statement, status,"
            " closed_at) VALUES (%s, %s, '2026-10-01', %s, %s, %s,"
            " CASE WHEN %s = 'open' THEN NULL ELSE %s::timestamptz END)",
            (rates, r, deadline, statement, status, status, deadline),
        )
    await digest(db, 39, "Обзор первый.", "2026-11-22 17:00+00")
    await digest(db, 40, "Обзор второй.", "2026-11-23 17:00+00", scope=None, posts=None)
    await digest(db, 41, "Обзор третий:\nнефть дорожает.", "2026-11-24 17:05+00", "Экономика", 1)
    return econ, rates


async def test_snapshot(db, snapshot):
    await fill(db)
    out = await render(db, ["@econ_x", "rates_y", "_global", "econ_x"], index=True, digests=2)
    snapshot("memory_read", out)


async def test_card_head_and_none(db):
    econ, _ = await fill(db)
    head = await render(db, ["econ_x"], card="head")
    assert head == "# econ_x · v7 · 2026-11-24\nhead:\n" + HEAD
    assert await render(db, ["econ_x", "rates_y"], card="none") == "# econ_x\n# rates_y"
    assert await render(db, [f"#{econ}"], card="none", digests=1) == (
        "# econ_x\n# digest #41 · 2026-11-24 21:05 · scope Экономика · 1 post\n"
        "Обзор третий:\nнефть дорожает."
    )


async def test_empty(db):
    out = await render(db, ["_global"], index=True, digests=3)
    assert out == "# _global · no card\nindex: 0 topics · dossier 0/100 000 chars"


async def test_name_without_username(db):
    cid = await channel(db, None, "Без имени")
    assert await render(db, [str(cid)], card="none", index=True) == (
        "# Без имени\nindex: 0 topics · dossier 0/100 000 chars"
    )


async def test_needs_compaction_from_state(db):
    await fill(db)
    await set_state(db, "topic_soft", 400)
    out = await render(db, ["econ_x"], card="none", index=True)
    assert out.count("needs_compaction") == 2


async def test_budget_names_what_is_left(db, small_pages):
    await fill(db)
    await set_state(db, "page_chars", 700)
    out = await render(db, ["econ_x", "rates_y", "_global"], digests=3)
    assert len(out) <= 700
    assert out.startswith("# econ_x · v7 · 2026-11-24\nhead:\n")
    assert out.endswith(
        "\nleft 4 blocks, next: _global. Call memory_read with the same arguments and skip=2"
    )
    assert "# rates_y · no card" in out


def pages(out: str) -> tuple[str, int | None]:
    """The blocks of one answer and its `skip=M` (None on the last page)."""
    *body, last = out.split("\n")
    m = re.fullmatch(r"left \d+ blocks?, next: .+ the same arguments and skip=(\d+)", last)
    return ("\n".join(body), int(m[1])) if m else (out, None)


async def test_skip_pages_every_block_once(db, small_pages):
    """Calls with the `skip=M` of the last line give every block once, in order (N36)."""
    macro = await fill_topics(db)
    await card(db, macro, "## Профиль\nМакро.", "Макроэкономист.", 3, "2026-11-20 08:00+00")
    for did in (39, 40, 41):
        await digest(db, did, f"Обзор {did}.", f"2026-11-{did - 17} 17:00+00")
    args = {
        "channels": ["macro_z", "rates_y", "_global"],
        "index": True,
        "topics": ["Инфляция", "Смена позиций", "Нефть", "Прогнозы"],
        "digests": 3,
    }
    whole = await render(db, **args)
    await set_state(db, "page_chars", 700)
    bodies, skip, calls = [], 0, 0
    while skip is not None:
        out = await render(db, **args, skip=skip)
        assert len(out) <= 700 and "[cut, " not in out
        body, after = pages(out)
        assert after is None or after > skip
        bodies.append(body)
        skip, calls = after, calls + 1
    assert calls > 3
    assert "\n".join(bodies) == whole


async def test_skip_starts_at_the_next_block(db, small_pages):
    await fill(db)
    await set_state(db, "page_chars", 700)
    out = await render(db, ["econ_x", "rates_y", "_global"], digests=3, skip=2)
    assert out.startswith("# _global · v2 · 2026-11-20\n")
    assert "# econ_x" not in out and "# rates_y" not in out
    assert out.endswith("# digest #39 · 2026-11-22 21:00 · scope all · 5 posts\nОбзор первый.")
    last = await render(db, ["econ_x", "rates_y", "_global"], digests=3, skip=5)
    assert last == "# digest #39 · 2026-11-22 21:00 · scope all · 5 posts\nОбзор первый."


async def test_block_cut_when_alone_too_long(db, small_pages):
    await fill(db)
    await set_state(db, "page_chars", 300)
    out = await render(db, ["econ_x"])
    assert len(out) <= 300
    assert re.search(r" \[cut, \d+\]$", out)


@pytest.mark.parametrize(
    ("args", "code"),
    [
        ({"channels": []}, "bad_args"),
        ({"channels": [f"c{i}" for i in range(31)]}, "bad_args"),
        ({"channels": ["econ_x"], "card": "short"}, "bad_args"),
        ({"channels": ["econ_x"], "digests": -1}, "bad_args"),
        ({"channels": ["econ_x"], "skip": -1}, "bad_args"),
        ({"channels": ["econ_x"], "skip": 1}, "bad_args"),  # past the only block
        ({"channels": ["nobody"]}, "unknown_channel"),
    ],
)
async def test_errors(db, args, code):
    await fill(db)
    out = await memory_read(db, **args)
    assert re.fullmatch(rf"ERROR {code}: [^\n]+\. [^\n]+", out)


# Topics and forecasts (4.3).


async def say(
    db, ch, t, kind, day, text, post_id=None, covers=None, revoked=False, did=None
) -> None:
    """A dossier row; `did` = a fixed id (high, clear of the identity sequence) for snapshots."""
    fixed = "id, " if did else ""
    await db.execute(
        f"INSERT INTO dossier ({fixed}channel_id, topic_id, kind, date, text, post_id,"
        f" covers_until, revoked_at) {'OVERRIDING SYSTEM VALUE ' if did else ''}"
        f"VALUES ({'%s, ' if did else ''}%s, %s, %s, %s, %s, %s, %s, CASE WHEN %s THEN now() END)",
        (*([did] if did else []), ch, t, kind, day, text, post_id, covers, revoked),
    )


# id, msg_id, statement, made, deadline, estimated, status, closed (UTC), outcome note, url
FORECAST_FIXTURES = [
    (
        14,
        15,
        "в декабре ставку не снизят",
        "2026-11-02",
        "2026-12-20",
        True,
        "open",
        None,
        None,
        None,
    ),
    (
        9,
        16,
        "ставку сохранят",
        "2026-08-01",
        "2026-10-01",
        False,
        "hit",
        "2026-10-01 21:00+00",
        "ставку сохранили",
        "https://cbr.ru/press/1",
    ),
    (
        10,
        17,
        "рубль по 120",
        "2026-09-01",
        "2026-11-01",
        False,
        "miss",
        "2026-11-02 08:00+00",
        None,
        None,
    ),
    (
        11,
        18,
        "рецессия к ноябрю",
        "2026-09-05",
        "2026-11-10",
        False,
        "unclear",
        "2026-11-11 08:00+00",
        "данных нет",
        None,
    ),
]


async def forecast(db, ch: int, posts: dict[int, int], fid, msg_id, *fields) -> None:
    await db.execute(
        "INSERT INTO forecasts (id, channel_id, post_id, statement, made_at, deadline,"
        " deadline_estimated, status, closed_at, outcome_note, outcome_url)"
        " OVERRIDING SYSTEM VALUE VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (fid, ch, posts[msg_id], *fields),
    )


async def fill_topics(db) -> int:
    """macro_z: «Инфляция» with a covered entry, an older shift, an active and a revoked
    summary, an entry after the summary, a revoked entry; «Ставка» with a shift; 4 forecasts.
    `_global`: «Нефть» with a note and an entry on a post of rates_y."""
    macro = await channel(db, "macro_z")
    rates = await channel(db, "rates_y")
    infl, rate, oil = (
        await topic(db, "Инфляция"),
        await topic(db, "Ставка"),
        await topic(db, "Нефть"),
    )
    p = {m: await post(db, macro, m) for m in range(10, 20)}
    await say(db, macro, infl, "entry", "2026-09-01", "инфляция под контролем", p[10])
    await say(
        db, macro, infl, "shift", "2026-09-15", "было: под контролем → стало: выше цели", p[11]
    )
    await say(
        db,
        macro,
        infl,
        "summary",
        "2026-10-01",
        "с весны: инфляция недооценена",
        covers="2026-10-01",
        did=7001,
    )
    await say(
        db,
        macro,
        infl,
        "summary",
        "2026-11-02",
        "неудачное сжатие",
        covers="2026-11-01",
        revoked=True,
    )
    await say(db, macro, infl, "entry", "2026-10-20", "инфляция ускоряется", p[12])
    await say(db, macro, infl, "entry", "2026-11-05", "отозванная запись", p[13], revoked=True)
    await say(db, macro, rate, "shift", "2026-11-24", "было: снизят → стало: не снизят", p[14])
    for row in FORECAST_FIXTURES:
        await forecast(db, macro, p, *row)
    await say(db, None, oil, "note", "2026-11-10", "слежу за нефтью")
    await say(db, None, oil, "entry", "2026-11-12", "нефть дорожает", await post(db, rates, 7))
    return macro


async def test_topics_snapshot(db, snapshot):
    await fill_topics(db)
    out = await render(
        db,
        ["macro_z", "_global"],
        card="none",
        topics=["инфляция", "Смена позиций", "Нефть", "прогнозы"],
    )
    snapshot("memory_read_topics", out)


async def test_summary_hides_old_entries_but_not_shifts(db):
    await fill_topics(db)
    out = await render(db, ["macro_z"], card="none", topics=["Инфляция"])
    assert "summary #7001 (to 2026-10-01): с весны" in out
    assert "[shift] было: под контролем" in out and "инфляция ускоряется" in out
    assert "инфляция под контролем" not in out  # covered by the summary
    assert "неудачное сжатие" not in out and "отозванная запись" not in out  # revoked


async def test_topic_size_matches_index(db):
    await fill_topics(db)
    out = await render(db, ["macro_z"], card="none", index=True, topics=["Инфляция"])
    line = next(x for x in out.splitlines() if x.startswith("- Инфляция"))
    head = next(x for x in out.splitlines() if x.startswith("## Инфляция"))
    assert head.split(" · ")[2:] == line.split(" · ")[1:3]


async def test_forecasts_open_all_and_score(db):
    await fill_topics(db)
    opened = await render(db, ["macro_z"], card="none", topics=["Ставка"], forecasts="open")
    assert opened.splitlines()[-2:] == [
        "## Прогнозы · macro_z · open 1 of 4 · hit 1 of 2 · few data",
        "- #14 · 2026-11-02 · due ~2026-12-20 · open · в декабре ставку не снизят · macro_z/15",
    ]
    await set_state(db, "forecast_min", 2)
    everything = await render(db, ["macro_z", "_global"], card="none", forecasts="all")
    assert everything.count("## Прогнозы") == 1  # `_global` has no forecasts
    assert "## Прогнозы · macro_z · open 1 of 4 · hit 1 of 2\n" in everything
    assert (
        "\n- #10 · 2026-09-01 · due 2026-11-01 · miss 2026-11-02 · рубль по 120 · macro_z/17\n"
        in everything
    )
    # «Прогнозы» among the topics reads all of them once, at its place.
    both = await render(
        db, ["macro_z"], card="none", topics=["Прогнозы", "Ставка"], forecasts="open"
    )
    assert both.count("## Прогнозы") == 1 and "рубль по 120" in both
    assert both.index("## Прогнозы") < both.index("## Ставка")


async def test_forecasts_line_in_head(db):
    """The server's forecasts line follows the head (card=head|full), never with card=none."""
    macro = await fill_topics(db)
    await card(db, macro, "## Профиль\nМакро.", "Макроэкономист.", 3, "2026-11-20 08:00+00")
    line = "Open forecasts: 1 (12-20) · hit 1 of 2 · few data"
    full = await render(db, ["macro_z", "_global"])
    assert full.splitlines()[:6] == [
        "# macro_z · v3 · 2026-11-20",
        "head:",
        "Макроэкономист.",
        line,
        "card:",
        "## Профиль",
    ]
    assert full.count("Open forecasts") == 1  # `_global` has no forecasts
    assert await render(db, ["macro_z"], card="head") == (
        f"# macro_z · v3 · 2026-11-20\nhead:\nМакроэкономист.\n{line}"
    )
    assert await render(db, ["macro_z"], card="none") == "# macro_z"


async def test_unknown_topic_names_similar(db):
    """A title not in `topics` says so and lists close titles by `state.topic_similar` (N37);
    a known topic without rows in the channel stays an empty block."""
    await fill_topics(db)
    await topic(db, "Ставка ЦБ")
    out = await render(
        db, ["macro_z"], card="none", topics=["Ставки ЦБ", "Нет такой", "нет  такой!", "Нефть"]
    )
    assert out.splitlines() == [
        "# macro_z",
        "## Ставки ЦБ · macro_z · no such topic; similar: Ставка ЦБ",
        "## Нет такой · macro_z · no such topic",
        "## Нефть · macro_z · 0 chars · 0 entries",
    ]
    await set_state(db, "topic_similar", 0.95)
    out = await render(db, ["macro_z"], card="none", topics=["Ставки ЦБ"])
    assert out == "# macro_z\n## Ставки ЦБ · macro_z · no such topic"


async def test_topic_blocks_named_in_left(db, small_pages):
    await fill_topics(db)
    await set_state(db, "page_chars", 450)
    out = await render(db, ["macro_z"], card="none", topics=["Инфляция", "Ставка"], digests=0)
    assert len(out) <= 450
    assert out.endswith(
        "\nleft 1 block, next: macro_z: Ставка. Call memory_read with the same arguments and skip=2"
    )


async def test_many_blocks_page_on(db):
    """30 channels × 40 topics exceed `page_chars`: the line names only the next block and
    the next call starts with it (N17, N36)."""
    chans = [f"channel_{i:02}" for i in range(30)]
    for name in chans:
        await channel(db, name)
    titles = [f"Длинная тема номер {i:02} про бюджет и ставку" for i in range(40)]
    names = [n for c in chans for n in [c, *(f"{c}: {t}" for t in titles)]]
    out = await render(db, chans, card="none", topics=titles)
    assert len(out) <= 40000
    *body, last = out.split("\n")
    m = re.fullmatch(
        r"left (\d+) blocks, next: (.+)\. Call memory_read with the same arguments and skip=(\d+)",
        last,
    )
    assert m and int(m[1]) + int(m[3]) == len(names) and m[2] == names[int(m[3])]
    assert body[-1].startswith("## ")
    after = await render(db, chans, card="none", topics=titles, skip=int(m[3]))
    title = m[2].split(": ", 1)[1]
    assert after.startswith(f"## {title} · ")


@pytest.mark.parametrize(
    "args",
    [
        {"channels": ["macro_z"], "topics": ["  ", "Инфляция"]},
        {"channels": ["macro_z"], "forecasts": "some"},
    ],
)
async def test_topic_errors(db, args):
    await fill_topics(db)
    assert (await memory_read(db, **args)).startswith("ERROR bad_args: ")


# `refs_only` (P7 3.1).


async def fill_refs(db) -> int:
    """spydell_finance: «Нефть» with a summary folding an entry and a shift repeating a post,
    «Ставка ЦБ» with entries out of msg_id order and a revoked one, 2 forecasts;
    `_global`: «Нефть» with a note and entries on posts of two channels."""
    spy = await channel(db, "spydell_finance")
    other = await channel(db, None, "Без имени")
    await db.execute("UPDATE channels SET tg_id = 777 WHERE id = %s", (other,))
    oil, rate = await topic(db, "Нефть"), await topic(db, "Ставка ЦБ")
    p = {
        m: await post(db, spy, m) for m in (10109, 10114, 10203, 10225, 10229, 10231, 10260, 10300)
    }
    await say(db, spy, oil, "entry", "2026-11-01", "нефть 80", p[10229])
    await say(db, spy, oil, "summary", "2026-11-05", "нефть растёт", covers="2026-11-05")
    await say(db, spy, oil, "entry", "2026-11-10", "нефть 85", p[10225])
    await say(db, spy, oil, "shift", "2026-11-11", "было: 80 → стало: 90", p[10225])
    await say(db, spy, rate, "entry", "2026-11-12", "ставку повысят", p[10260])
    await say(db, spy, rate, "entry", "2026-11-02", "ставку сохранят", p[10109])
    await say(db, spy, rate, "shift", "2026-11-03", "было: снизят → стало: нет", p[10114])
    await say(db, spy, rate, "entry", "2026-11-13", "отозвано", p[10300], revoked=True)
    for fid, msg_id in ((21, 10231), (22, 10203)):
        await forecast(
            db,
            spy,
            p,
            fid,
            msg_id,
            f"прогноз {fid}",
            "2026-11-01",
            "2026-12-01",
            False,
            "open",
            None,
            None,
            None,
        )
    await say(db, None, oil, "note", "2026-11-14", "слежу за нефтью")
    await say(db, None, oil, "entry", "2026-11-15", "нефть у spydell", p[10229])
    await say(db, None, oil, "entry", "2026-11-16", "нефть без имени", await post(db, other, 5))
    return spy


async def test_refs_snapshot(db, snapshot):
    await fill_refs(db)
    out = await render(db, ["spydell_finance"], card="head", refs_only=True)
    snapshot("memory_read_refs", out)


async def test_refs_global_and_empty(db):
    """`_global` shows full refs, no forecasts; a channel without memory a bare header."""
    await fill_refs(db)
    await channel(db, "empty_x")
    out = await render(db, ["_global", "empty_x"], refs_only=True)
    assert out.splitlines() == [
        "# _global · refs · 2 refs in 1 topic",
        "- Нефть: c/777/5, spydell_finance/10229",
        "# empty_x · refs · 0 refs",
    ]


async def test_refs_forecasts_only(db):
    await fill_refs(db)
    rates = await channel(db, "rates_y")
    await forecast(
        db,
        rates,
        {1: await post(db, rates, 1)},
        30,
        1,
        "прогноз",
        "2026-11-01",
        "2026-12-01",
        False,
        "hit",
        "2026-12-01 08:00+00",
        None,
        None,
    )
    out = await render(db, ["rates_y"], refs_only=True)
    assert out == "# rates_y · refs · 1 ref in 1 topic\n- Прогнозы: 1"


async def test_refs_skip(db, small_pages):
    await fill_refs(db)
    await channel(db, "empty_x")
    await set_state(db, "page_chars", 200)
    args = {"channels": ["spydell_finance", "_global", "empty_x"], "refs_only": True}
    first = await render(db, **args)
    assert len(first) <= 200
    body, skip = pages(first)
    assert body.startswith("# spydell_finance · refs") and skip == 1
    rest = await render(db, **args, skip=skip)
    assert rest.startswith("# _global · refs") and "spydell_finance · refs" not in rest


@pytest.mark.parametrize(
    "extra",
    [
        {"index": True},
        {"topics": ["Нефть"]},
        {"forecasts": "open"},
        {"digests": 1},
        {"skip": 1},
    ],
)
async def test_refs_bad_args(db, extra):
    await fill_refs(db)
    out = await memory_read(db, ["spydell_finance"], refs_only=True, **extra)
    assert re.fullmatch(r"ERROR bad_args: [^\n]+\. [^\n]+", out)
