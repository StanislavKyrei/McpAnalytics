"""`fetch_new` (`app/mcp/tools/fetch_new.py`): selection, order, quota, budget, `left`, cursor,
channel lines, albums, duplicates, resonance."""

import re
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest

from app.collector import joins
from app.common.cursor import decode_cursor, encode_cursor
from app.common.db import connect
from app.common.state import set_state
from app.mcp.tools.fetch_new import fetch_new, render
from app.mcp.tools.posts import render_channel
from app.mcp.tools.search import render as search
from app.mcp.tools.status import render as status

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 11, 25, 5, 12, tzinfo=UTC)  # 09:12 in Tbilisi
HEADER = re.compile(r"page (\d+) · (\d+) posts · ([\d ]+) chars · left (\d+) · cursor=(\S+)")
REF = re.compile(r"^\[([^\]]+)\] ", re.M)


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


async def post(conn, cid: int, msg_id: int, text: str = "", **kw) -> int:
    date = NOW - timedelta(hours=10) + timedelta(minutes=msg_id)
    cols = {"channel_id": cid, "msg_id": msg_id, "date": date, "text": text, **kw}
    marks = ", ".join(["%s"] * len(cols))
    return await one(
        conn,
        f"INSERT INTO posts ({', '.join(cols)}) VALUES ({marks}) RETURNING id",
        tuple(cols.values()),
    )


async def read_until(conn, cid: int, msg_id: int) -> None:
    await conn.execute(
        "INSERT INTO read_state VALUES (1, %s, %s) ON CONFLICT (reader_id, channel_id)"
        " DO UPDATE SET read_until_id = EXCLUDED.read_until_id",
        (cid, msg_id),
    )


async def fetch(conn, **args) -> str:
    """`fetch_new` at the fixed `NOW` (resonance and `~` depend on the time)."""
    return await render(conn, NOW, **args)


def parse(out: str) -> tuple[dict, list[str]]:
    """Header fields and the refs of the page, in order."""
    head, _, body = out.partition("\n")
    m = HEADER.fullmatch(head)
    assert m, head
    fields = {
        "page": int(m[1]),
        "posts": int(m[2]),
        "chars": int(m[3].replace(" ", "")),
        "left": int(m[4]),
        "cursor": decode_cursor(m[5]),
        "raw": m[5],
    }
    assert fields["chars"] == len(body)
    return fields, REF.findall(body)


async def test_page_format(db):
    econ = await channel(db, "econ_x", ["Экономика"])
    rates = await channel(db, "rates_y")
    ads = await channel(db, "ads_only")
    await read_until(db, econ, 100)
    await post(db, econ, 100, "Прочитано.")
    original = await post(db, econ, 101, "Ставку не снизят.", views=12000, media_kind="photo")
    await post(db, econ, 102, "Реклама.", is_ad=True)
    await post(db, econ, 103, "Удалено.", deleted_at=NOW)
    await post(db, econ, 104, "", grouped_id=7, media_kind="photo")
    await post(db, econ, 105, "Подпись альбома.", grouped_id=7, media_kind="photo")
    await post(db, econ, 106, "Ставку не снизят.", dup_of=original)
    await post(db, econ, 107, "Реклама в конце.", is_ad=True)
    for msg_id in (1, 2, 3):
        await post(db, rates, msg_id, f"Пост {msg_id}.", views=950)
    await post(db, ads, 5, "Только реклама.", is_ad=True)

    out = await fetch(db)

    body = "\n".join(
        [
            "== rates_y",
            "[rates_y/1] 11-24 23:13 · views 950",
            "Пост 1.",
            "[rates_y/2] 11-24 23:14 · views 950",
            "Пост 2.",
            "[rates_y/3] 11-24 23:15 · views 950",
            "Пост 3.",
            "== econ_x · Экономика",
            "[econ_x/101] 11-25 00:53 · views 12k · photo",
            "Ставку не снизят.",
            "  also: econ_x/106",
            "[econ_x/104] 11-25 00:56 · album 2 photo",
            "Подпись альбома.",
        ]
    )
    cursor = encode_cursor({econ: 107, rates: 3, ads: 5}, page=1)
    assert out == f"page 1 · 5 posts · {len(body)} chars · left 0 · cursor={cursor}\n{body}"


async def test_every_post_once_over_pages(db):
    """Small budget and quota: every unread post exactly once, `left` exact on each page."""
    await set_state(db, "page_chars", 1500)
    await set_state(db, "page_per_channel", 4)
    expected, tops = [], {}
    for i, (name, count) in enumerate([("aa", 3), ("bb", 12), ("cc", 7), ("dd", 9)]):
        cid = await channel(db, name, ["Все"])
        await read_until(db, cid, 2)
        await post(db, cid, 1, "Старое.")
        await post(db, cid, 2, "Старое.")
        msg_id = 2
        for k in range(count):
            msg_id += 1
            pid = await post(db, cid, msg_id, f"Пост {k}. " + "слово " * (30 * ((k + i) % 5)))
            expected.append(f"{name}/{msg_id}")
            if k % 3 == 1:  # a hidden ad and a hidden duplicate (its original is unread)
                await post(db, cid, msg_id + 1, "Реклама.", is_ad=True)
                await post(db, cid, msg_id + 2, "Повтор.", dup_of=pid)
                msg_id += 2
        if name == "cc":  # an album of three = one post
            await post(db, cid, msg_id + 1, "Альбом.", grouped_id=9)
            await post(db, cid, msg_id + 2, "", grouped_id=9)
            await post(db, cid, msg_id + 3, "", grouped_id=9)
            expected.append(f"{name}/{msg_id + 1}")
            msg_id += 3
        await post(db, cid, msg_id + 1, "Реклама в конце.", is_ad=True)
        tops[cid] = msg_id + 1

    unread_line = (await status(db, NOW)).splitlines()[2]
    assert unread_line.startswith(f"unread {len(expected)} posts in 4 channels")

    seen, cursor, pages = [], None, 0
    while True:
        out = await fetch(db, cursor=cursor)
        pages += 1
        assert len(out) <= 1500
        fields, refs = parse(out)
        assert fields["page"] == pages
        assert fields["posts"] == len(refs) > 0
        assert max(Counter(r.split("/")[0] for r in refs).values()) <= 4
        seen += refs
        assert fields["left"] == len(expected) - len(seen)
        cursor = fields["raw"]
        if fields["left"] == 0:
            break
        assert pages < 30
    assert pages > 2
    assert sorted(seen) == sorted(expected) and len(set(seen)) == len(seen)
    assert fields["cursor"] == tops  # trailing ads and duplicates are covered

    fields, refs = parse(await fetch(db, cursor=cursor))
    assert (fields["posts"], fields["left"], refs) == (0, 0, [])


async def test_order_and_quota(db):
    """Channels by unread desc, then name; posts by msg_id; ≤ page_per_channel per channel."""
    small = await channel(db, "b_small")
    big = await channel(db, "z_big")
    tie = await channel(db, "a_tie")
    for msg_id in range(1, 21):
        await post(db, big, msg_id, f"Большой {msg_id}.")
    for cid in (small, tie):
        for msg_id in (8, 3):
            await post(db, cid, msg_id, "Пост.")

    fields, refs = parse(await fetch(db))
    assert refs == [f"z_big/{i}" for i in range(1, 16)] + [
        "a_tie/3",
        "a_tie/8",
        "b_small/3",
        "b_small/8",
    ]
    assert fields["left"] == 5
    assert fields["cursor"] == {big: 15, tie: 8, small: 8}

    # A cursor without the page number (issued before it was added) counts as page 1.
    fields, refs = parse(await fetch(db, cursor=encode_cursor(fields["cursor"])))
    assert refs == [f"z_big/{i}" for i in range(16, 21)]
    assert (fields["page"], fields["left"]) == (2, 0)


async def test_budget_cuts_a_huge_post(db):
    await set_state(db, "page_chars", 600)
    cid = await channel(db, "long_x")
    await post(db, cid, 1, "Очень длинный пост. " * 250)
    await post(db, cid, 2, "Второй.")
    out = await fetch(db)
    assert len(out) <= 600
    fields, refs = parse(out)
    assert (refs, fields["left"], fields["cursor"]) == (["long_x/1"], 1, {cid: 1})
    assert "[cut, " in out


async def test_mode_cuts_text(db):
    cid = await channel(db, "econ_x")
    await post(db, cid, 1, "Первое предложение. " * 20)
    out = await fetch(db, mode="headlines")
    text = out.splitlines()[3]
    assert text.endswith("[cut, 399]") and len(text.removesuffix(" [cut, 399]")) <= 120


async def test_mark_is_max_of_read_state_and_cursor(db):
    cid = await channel(db, "econ_x")
    await read_until(db, cid, 10)
    for msg_id in range(9, 15):
        await post(db, cid, msg_id, "Пост.")
    _, refs = parse(await fetch(db, cursor=encode_cursor({cid: 5})))
    assert refs == ["econ_x/11", "econ_x/12", "econ_x/13", "econ_x/14"]
    _, refs = parse(await fetch(db, cursor=encode_cursor({cid: 12})))
    assert refs == ["econ_x/13", "econ_x/14"]


async def test_post_arriving_after_a_page_is_not_lost(db):
    cid = await channel(db, "econ_x")
    other = await channel(db, "other")
    await post(db, cid, 1, "Первый.")
    fields, _ = parse(await fetch(db, cursor=encode_cursor({other: 40})))
    assert fields["cursor"] == {cid: 1, other: 40}  # the given cursor accumulates
    await post(db, cid, 2, "Пришёл позже.")
    fields, refs = parse(await fetch(db, cursor=fields["raw"]))
    assert refs == ["econ_x/2"]
    assert fields["cursor"] == {cid: 2, other: 40}


async def test_group_and_channels_filters(db):
    econ = await channel(db, "econ_x", ["Экономика"])
    rates = await channel(db, "rates_y", ["Экономика", "Китай"])
    china = await channel(db, "china_w", ["Китай"])
    for cid in (econ, rates, china):
        await post(db, cid, 1, "Пост.")

    _, refs = parse(await fetch(db, group="экономика"))
    assert refs == ["econ_x/1", "rates_y/1"]
    _, refs = parse(await fetch(db, channels=["@china_w", "t.me/econ_x"]))
    assert refs == ["china_w/1", "econ_x/1"]
    fields, refs = parse(await fetch(db, group="Китай", channels=["econ_x", "rates_y"]))
    assert refs == ["rates_y/1"] and fields["cursor"] == {rates: 1}


async def test_paused_and_archived_left_out(db):
    """A11: posts of `paused` and `archived` channels are not fetched, even by name;
    `channel_posts` and `search` still show them."""
    econ = await channel(db, "econ_x")
    paused = await channel(db, "rates_y")
    china = await channel(db, "china_w")
    archived = await channel(db, "old_arch")
    macro = await channel(db, "macro_z")
    await db.execute("UPDATE channels SET status = 'paused' WHERE id = %s", (paused,))
    await db.execute("UPDATE channels SET status = 'archived' WHERE id = %s", (archived,))
    for cid in (econ, paused, china, archived, macro):
        await post(db, cid, 1, "Ставка ЦБ.")

    fields, refs = parse(await fetch(db))
    assert refs == ["china_w/1", "econ_x/1", "macro_z/1"] and fields["left"] == 0
    assert fields["cursor"] == {econ: 1, china: 1, macro: 1}
    _, refs = parse(await fetch(db, channels=[f"#{econ}", f"#{china}"]))
    assert refs == ["china_w/1", "econ_x/1"]
    fields, refs = parse(await fetch(db, channels=[f"#{paused}", f"#{archived}"]))
    assert refs == [] and fields["left"] == 0 and fields["cursor"] == {}

    assert "[rates_y/1]" in await render_channel(db, NOW, "rates_y")
    found = await search(db, NOW, "ставка")
    assert "rates_y/1" in found and "old_arch/1" in found


async def test_loading_channels_left_out(db):
    """N8: posts of `new` and `joining` channels are not fetched, even by name; once `active`
    after `READ_ALL` nothing of the loaded history is unread."""
    econ = await channel(db, "econ_x")
    fresh = await channel(db, "fresh_n", status="new")
    loading = await channel(db, "load_j", status="joining")
    for cid in (econ, fresh, loading):
        await post(db, cid, 1, "Ставка ЦБ.")

    fields, refs = parse(await fetch(db))
    assert refs == ["econ_x/1"] and fields["left"] == 0 and fields["cursor"] == {econ: 1}
    fields, refs = parse(await fetch(db, channels=[f"#{fresh}", f"#{loading}"]))
    assert refs == [] and fields["left"] == 0 and fields["cursor"] == {}

    await db.execute(joins.READ_ALL, {"ch": loading, "last": 1})
    await db.execute(joins.ACTIVATE, (loading,))
    fields, refs = parse(await fetch(db))
    assert refs == ["econ_x/1"] and fields["left"] == 0 and fields["cursor"] == {econ: 1}


@pytest.mark.parametrize(
    ("args", "code"),
    [
        ({"mode": "short"}, "bad_args"),
        ({"cursor": "not-a-cursor"}, "bad_cursor"),
        ({"group": "Нет такой"}, "bad_args"),
        ({"channels": ["nobody_here"]}, "unknown_channel"),
        ({"channels": ["_global"]}, "bad_args"),
    ],
)
async def test_errors(db, args, code):
    await channel(db, "econ_x", ["Экономика"])
    out = await fetch_new(db, **args)
    assert out.startswith(f"ERROR {code}: ") and "\n" not in out


async def fill(conn) -> dict[str, int]:
    """Snapshot fixture: channel lines, card head, forecasts lines, album, duplicates,
    resonance."""
    econ = await channel(conn, "econ_x", ["Экономика", "Китай"])
    rates = await channel(conn, "rates_y", ["Экономика"])
    china = await one(
        conn,
        "INSERT INTO channels (tg_id, title, status) VALUES (1234567, 'Китай вблизи', 'active')"
        " RETURNING id",
    )
    await conn.execute("UPDATE channels SET side = 'ru_independent' WHERE id = %s", (econ,))
    await conn.execute(
        "INSERT INTO cards (channel_id, text, head, version) VALUES (%s, 'Карточка.', %s, 7)",
        (econ, "Экономист, прорыночный.\nЛиния: инфляция недооценена, снижать ставку рано."),
    )
    for cid, mark in ((econ, 20), (rates, 30), (china, 10)):
        await read_until(conn, cid, mark)
    # econ_x: median views of [now - 30 d, now - 1 d) = 3500 (10..14 and 21; 5 is too old).
    await post(conn, econ, 5, "Давно.", views=100_000, date=NOW - timedelta(days=40))
    for msg_id, views in zip(range(10, 15), (1000, 2000, 3000, 4000, 10_000), strict=True):
        await post(conn, econ, msg_id, "Старое.", views=views, date=NOW - timedelta(days=5))
    two_days = NOW - timedelta(days=2)
    text = "Ставку не снизят. ЦБ видит инфляцию выше прогноза."
    econ_21 = await post(conn, econ, 21, text, views=5400, media_kind="photo", date=two_days)
    for msg_id, media, caption in ((22, "photo", ""), (23, "video", "Подпись."), (24, "photo", "")):
        await post(
            conn,
            econ,
            msg_id,
            caption,
            views=2900,
            media_kind=media,
            grouped_id=77,
            date=NOW - timedelta(hours=3),
        )
    await post(conn, econ, 25, "Реклама.", is_ad=True)
    # rates_y: 31 duplicates the unread econ_x/21 (hidden, in its `also:`); 32 forwards a read
    # post as is, 33 reprints a read post with its own words; 34 is a deleted duplicate.
    china_7 = await post(conn, china, 7, "Пекин снизил ставку.", date=two_days)
    china_8 = await post(conn, china, 8, "Юань слабеет.", date=two_days)
    await post(conn, rates, 31, text, dup_of=econ_21, date=two_days)
    await post(conn, rates, 32, "Пекин снизил ставку.", views=700, dup_of=china_7)
    await post(conn, rates, 33, "Наш комментарий: юань слабеет.", dup_of=china_8)
    await post(conn, rates, 34, text, dup_of=econ_21, deleted_at=NOW)
    await post(conn, china, 11, "Новый пост без имени канала.", views=40)
    # Forecasts: econ_x 2 open + 1 miss (line after its head), china 1 hit (a line, no card).
    for cid, pid, deadline, state in (
        (econ, econ_21, "2026-12-20", "open"),
        (econ, econ_21, "2026-12-01", "open"),
        (econ, econ_21, "2026-11-01", "miss"),
        (china, china_7, "2026-11-10", "hit"),
    ):
        await conn.execute(
            "INSERT INTO forecasts (channel_id, post_id, made_at, deadline, statement, status,"
            " closed_at) VALUES (%s, %s, '2026-10-01', %s, %s, %s,"
            " CASE WHEN %s = 'open' THEN NULL ELSE %s::timestamptz END)",
            (cid, pid, deadline, f"сбудется к {deadline}", state, state, deadline),
        )
    return {"econ": econ, "rates": rates, "china": china}


async def test_page_snapshot(db_commit, snapshot):
    # A fresh database: channel ids in the cursor are stable.
    async with await connect(db_commit) as conn:
        ids = await fill(conn)
        out = await fetch(conn)
        unread = (await status(conn, NOW)).splitlines()[2]
    snapshot("fetch_new_page", out + "\n")
    fields, refs = parse(out)
    assert refs == ["econ_x/21", "econ_x/22", "rates_y/32", "rates_y/33", "c/1234567/11"]
    assert unread.startswith(f"unread {fields['posts']} posts in 3 channels")
    assert fields["cursor"] == {ids["econ"]: 25, ids["rates"]: 34, ids["china"]: 11}


async def test_duplicate_hidden_until_original_read(db):
    """A duplicate stays hidden while its original is unread, even after the original was
    given on an earlier page; once the original is read, it is a `repost of` post."""
    econ = await channel(db, "econ_x")
    rates = await channel(db, "rates_y")
    original = await post(db, econ, 1, "Оригинал.")
    await post(db, rates, 5, "Оригинал.", dup_of=original)

    fields, refs = parse(await fetch(db, channels=["rates_y"]))
    assert (refs, fields["left"], fields["cursor"]) == ([], 0, {rates: 5})
    first, refs = parse(await fetch(db))
    assert refs == ["econ_x/1"] and first["left"] == 0
    fields, refs = parse(await fetch(db, cursor=encode_cursor({econ: 1})))
    assert refs == []

    await read_until(db, econ, 1)
    out = await fetch(db)
    assert "[rates_y/5] 11-24 23:17 · repost of econ_x/1 (already read)\n" in out + "\n"
    assert parse(out)[0]["posts"] == 1


@pytest.mark.parametrize("status", ["paused", "archived"])
async def test_duplicate_of_unreadable_original_shown(db, status):
    """N12: an unread original in a `paused` or `archived` channel never gets read, so its
    duplicate is shown at once as `repost of <original>`; an `active` original still hides it."""
    gone = await channel(db, "old_arch", status=status)
    econ = await channel(db, "econ_x")
    rates = await channel(db, "rates_y")
    await post(db, rates, 5, "Оригинал.", dup_of=await post(db, gone, 1, "Оригинал."))
    await post(db, rates, 6, "Свой.", dup_of=await post(db, econ, 1, "Свой."))

    out = await fetch(db, channels=["rates_y"])
    assert "[rates_y/5] 11-24 23:17 · repost of old_arch/1\n" in out + "\n"
    fields, refs = parse(out)
    assert (refs, fields["left"], fields["cursor"]) == (["rates_y/5"], 0, {rates: 6})
