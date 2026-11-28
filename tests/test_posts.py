"""`get_posts` and `channel_posts` (`app/mcp/tools/posts.py`): full posts by ref, a channel's
posts by period in pages."""

import re
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from telethon.tl.types import (
    PageBlockList,
    PageBlockPhoto,
    PageBlockTable,
    PageBlockTitle,
    PageCaption,
    PageListItemText,
    PageTableCell,
    PageTableRow,
    TextPlain,
)

from app.collector.normalize import rich_text
from app.common.cursor import decode_cursor, encode_cursor
from app.common.dates import show
from app.common.db import connect
from app.common.state import get_state, set_state
from app.mcp.tools.posts import channel_posts, get_posts, render_channel
from tests.fakes import rich

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 11, 25, 5, 12, tzinfo=UTC)  # 09:12 in Tbilisi
TBILISI = ZoneInfo("Asia/Tbilisi")
HEADER = re.compile(r"page (\d+) · (\d+) posts · ([\d ]+) chars · left (\d+) · cursor=(\S+)")
REF = re.compile(r"^\[([^\]]+)\] ", re.M)


async def one(conn, query: str, params: tuple = ()):
    cur = await conn.execute(query, params)
    return (await cur.fetchone())[0]


async def channel(conn, username=None, tg_id=None, title=None) -> int:
    return await one(
        conn,
        "INSERT INTO channels (username, tg_id, title) VALUES (%s, %s, %s) RETURNING id",
        (username, tg_id, title),
    )


async def post(conn, cid: int, msg_id: int, text: str = "", **kw) -> int:
    kw.setdefault("date", NOW - timedelta(hours=10) + timedelta(minutes=msg_id % 1000))
    cols = {"channel_id": cid, "msg_id": msg_id, "text": text, **kw}
    marks = ", ".join(["%s"] * len(cols))
    return await one(
        conn,
        f"INSERT INTO posts ({', '.join(cols)}) VALUES ({marks}) RETURNING id",
        tuple(cols.values()),
    )


def parse(out: str) -> tuple[dict, list[str]]:
    """Header fields and the refs of a `channel_posts` page, in order."""
    head, _, body = out.partition("\n")
    m = HEADER.fullmatch(head)
    assert m, head
    assert int(m[3].replace(" ", "")) == len(body)
    fields = {"page": int(m[1]), "posts": int(m[2]), "left": int(m[4]), "raw": m[5]}
    fields["cursor"] = decode_cursor(m[5])
    return fields, REF.findall(body)


# get_posts -------------------------------------------------------------------------------


async def fill_get(conn) -> None:
    """Forwards from an archived and an unknown channel, a reprint, an album, marks."""
    econ = await channel(conn, "econ_x", 111)
    china = await channel(conn, "china_w", 222)
    rates = await channel(conn, "rates_y", 333)
    macro = await channel(conn, "macro_z", 444)
    closed = await channel(conn, tg_id=1234567, title="Китай вблизи")
    day = NOW - timedelta(days=400)  # last year: the date shows the year
    china_7701 = await post(
        conn, china, 7701, "Пекин снизил ставку.", views=3000, forwards=12, date=day
    )
    await post(
        conn,
        econ,
        4512,
        "Ставку не снизят.\nЦБ видит инфляцию выше прогноза.",
        views=12_300,
        forwards=340,
        media_kind="photo",
        edited_at=NOW,
    )
    await post(
        conn,
        rates,
        881,
        "Пекин снизил ставку.",
        views=700,
        fwd_from_chat_id=222,
        fwd_from_msg_id=7701,
        dup_of=china_7701,
        date=day + timedelta(hours=1),
    )
    await post(conn, macro, 90, "Пекин снизил ставку!", dup_of=china_7701, date=day)
    await post(conn, macro, 91, "Удалённый повтор.", dup_of=china_7701, deleted_at=NOW, date=day)
    await post(conn, econ, 4513, "Из чужого канала.", fwd_from_chat_id=999, fwd_from_msg_id=55)
    await post(conn, econ, 4520, "", media_kind="photo", grouped_id=9)
    await post(conn, econ, 4521, "Подпись альбома.", media_kind="video", grouped_id=9)
    await post(conn, econ, 4530, "Удалённый пост.", deleted_at=NOW)
    await post(conn, econ, 4531, "Реклама.", is_ad=True)
    await post(conn, closed, 45, "Пост закрытого канала.", views=40)


async def test_get_posts_snapshot(db, snapshot):
    await fill_get(db)
    refs = [
        "china_w/7701",
        "https://t.me/econ_x/4512",
        "@rates_y/881",
        "macro_z/90",
        "econ_x/4513",
        "econ_x/4521",
        "econ_x/4520",
        "c/1234567/45",
        "econ_x/4530",
        "econ_x/4531",
        "china_w/7701",
    ]
    out = await get_posts(db, refs)
    snapshot("get_posts", out + "\n")
    assert REF.findall(out) == [
        "china_w/7701",
        "econ_x/4512",
        "rates_y/881",
        "macro_z/90",
        "econ_x/4513",
        "econ_x/4520",
        "c/1234567/45",
        "econ_x/4530",
        "econ_x/4531",
    ]


async def test_get_posts_over_budget_lists_the_rest(db, small_pages):
    await set_state(db, "page_chars", 900)
    cid = await channel(db, "long_x")
    for msg_id in (1, 2, 3):
        await post(db, cid, msg_id, f"Пост {msg_id}. " + "слово " * 50)
    out = await get_posts(db, ["long_x/1", "long_x/2", "long_x/3"])
    assert len(out) <= 900
    assert REF.findall(out) == ["long_x/1", "long_x/2"]
    assert out.endswith("\nleft 1: long_x/3. Call get_posts again with these refs")

    await post(db, cid, 4, "Огромный. " * 500)
    out = await get_posts(db, ["long_x/4", "long_x/1"])  # the first one is cut to fit
    assert len(out) <= 900 and "[cut, " in out
    assert out.endswith("\nleft 1: long_x/1. Call get_posts again with these refs")


@pytest.mark.parametrize(
    ("refs", "code", "shown"),
    [
        ([], "bad_args", "refs has 0 items"),
        ([f"econ_x/{i}" for i in range(21)], "bad_args", "refs has 21 items"),
        (["joinchat/AbCdEf"], "unknown_ref", "not a post ref"),
        (["nobody_here/5"], "unknown_ref", "nobody_here/5 names no known channel"),
        (["econ_x/1", "ECON_X/999"], "unknown_ref", "econ_x/999 is not in the archive"),
    ],
)
async def test_get_posts_errors(db, refs, code, shown):
    cid = await channel(db, "econ_x")
    await post(db, cid, 1, "Пост.")
    out = await get_posts(db, refs)
    assert out.startswith(f"ERROR {code}: {shown}. ") and "\n" not in out
    assert "AbCdEf" not in out


# channel_posts ---------------------------------------------------------------------------


async def fill_channel(conn) -> dict[str, int]:
    """Snapshot fixture: channel line and card head, album, duplicates, resonance."""
    econ = await channel(conn, "econ_x", 111)
    rates = await channel(conn, "rates_y", 333)
    china = await channel(conn, "china_w", 222)
    await conn.execute("INSERT INTO channel_groups VALUES (%s, 'Экономика')", (econ,))
    await conn.execute("UPDATE channels SET side = 'ru_independent' WHERE id = %s", (econ,))
    await conn.execute(
        "INSERT INTO cards (channel_id, text, head, version) VALUES (%s, 'Карточка.', %s, 7)",
        (econ, "Экономист, прорыночный."),
    )
    await conn.execute("INSERT INTO read_state VALUES (1, %s, 30)", (econ,))  # ignored
    # Median views of [now - 30 d, now - 1 d) = 3500 (10..14, 21); 5 is older than `since`.
    # Views measured now: x for the posts of 5 and 2 days ago, `@3h` for the album (N31).
    await post(conn, econ, 5, "Давно.", views=100_000, date=NOW - timedelta(days=40))
    for msg_id, views in zip(range(10, 15), (1000, 2000, 3000, 4000, 10_000), strict=True):
        await post(
            conn,
            econ,
            msg_id,
            f"Старое {msg_id}.",
            views=views,
            date=NOW - timedelta(days=5),
            views_updated_at=NOW,
        )
    text = "Ставку не снизят. ЦБ видит инфляцию выше прогноза."
    two_days = NOW - timedelta(days=2)
    econ_21 = await post(
        conn, econ, 21, text, views=6000, media_kind="photo", date=two_days, views_updated_at=NOW
    )
    for msg_id, media, caption in ((22, "photo", ""), (23, "video", "Подпись.")):
        await post(
            conn,
            econ,
            msg_id,
            caption,
            views=1500,
            views_updated_at=NOW,
            media_kind=media,
            grouped_id=77,
            date=NOW - timedelta(hours=3),
        )
    await post(conn, econ, 25, "Реклама.", is_ad=True)
    await post(conn, econ, 26, "Удалённый.", deleted_at=NOW)
    china_7 = await post(conn, china, 7, "Пекин снизил ставку.", date=two_days)
    await post(
        conn, econ, 27, "Пекин снизил ставку.", dup_of=china_7, date=NOW - timedelta(hours=1)
    )
    await post(conn, rates, 31, text, dup_of=econ_21)
    return {"econ": econ}


async def test_channel_posts_snapshot(db_commit, snapshot):
    # A fresh database: the channel id in the cursor is stable.
    async with await connect(db_commit) as conn:
        ids = await fill_channel(conn)
        out = await render_channel(conn, NOW, "@econ_x", since="2026-11-20")
    snapshot("channel_posts_page", out + "\n")
    fields, refs = parse(out)
    assert refs == [f"econ_x/{i}" for i in (10, 11, 12, 13, 14, 21, 22, 27)]
    assert (fields["page"], fields["left"]) == (1, 0)
    assert fields["cursor"] == {ids["econ"]: 27}


async def test_channel_posts_pages_and_period(db, small_pages):
    """Small budget: every post of [since, until) exactly once, in order, `left` exact."""
    await set_state(db, "page_chars", 600)
    cid = await channel(db, "econ_x")
    await db.execute("INSERT INTO read_state VALUES (1, %s, 20)", (cid,))
    dates = {k: NOW - timedelta(hours=100 - k) for k in range(1, 31)}
    for k, date in dates.items():
        await post(db, cid, k, f"Пост {k}. " + "слово " * (k % 4 * 10), date=date)
    expected = [f"econ_x/{k}" for k in range(5, 25)]
    period = {"since": show(dates[5], TBILISI), "until": show(dates[25], TBILISI)}

    seen, cursor, pages = [], None, 0
    while True:
        out = await render_channel(db, NOW, "econ_x", mode="full", cursor=cursor, **period)
        pages += 1
        assert len(out) <= 600
        fields, refs = parse(out)
        assert fields["page"] == pages and fields["posts"] == len(refs) > 0
        assert out.count("\n== econ_x") == 1  # the channel line on every page
        seen += refs
        assert fields["left"] == len(expected) - len(seen)
        cursor = fields["raw"]
        if not fields["left"]:
            break
        assert pages < 30
    assert pages > 2 and seen == expected
    assert fields["cursor"] == {cid: 24}

    fields, refs = parse(await render_channel(db, NOW, "econ_x", cursor=cursor, **period))
    assert (fields["posts"], fields["left"], refs) == (0, 0, [])


async def test_channel_posts_brief_by_default(db):
    cid = await channel(db, "econ_x")
    await post(db, cid, 1, "Первое предложение. " * 30)
    out = await channel_posts(db, "econ_x")
    text = out.splitlines()[3]
    assert text.startswith("> ") and text.endswith("[cut, 599]")
    assert len(text.removeprefix("> ").removesuffix(" [cut, 599]")) <= 300


# rich posts (P6) ---------------------------------------------------------------------------

RICH_TITLE = "Бюджет 2027: главное"


def long_rich_text() -> str:
    """A rich post as `rich_text` stores it (~20 000 chars): the title first, paragraphs, a list
    (`ванадий`) and a table (`молибден`) far past any mode limit. Also `test_fetch_new`,
    `test_search`."""
    para = "Расходы на оборону растут быстрее доходов, дефицит покроют займами. " * 7
    paras = [f"Абзац {k}. {para}" for k in range(1, 41)]
    items = ["Нефть дешевеет", "Ванадий подорожал вдвое", "Рубль слабеет"]
    cells = [("Металл", "Экспорт"), ("Молибден", "12 тыс. т"), ("Никель", "8 тыс. т")]
    rows = [PageTableRow([PageTableCell(text=TextPlain(c)) for c in row]) for row in cells]
    text = rich_text(
        rich(
            PageBlockTitle(TextPlain(RICH_TITLE)),
            *paras[:20],
            PageBlockList([PageListItemText(TextPlain(t)) for t in items]),
            *paras[20:],
            PageBlockTable(TextPlain("Экспорт металлов"), rows),
        )
    )
    assert text.startswith(RICH_TITLE + "\n") and 19_000 < len(text) < 21_000
    assert "\n• Ванадий подорожал вдвое\n" in text and "\nМолибден | 12 тыс. т\n" in text
    return text


def post_lines(out: str) -> str:
    """The text of the only post in `out`, unquoted."""
    return "\n".join(line[2:] for line in out.split("\n") if line.startswith(">"))


async def test_get_posts_rich_in_full(db):
    cid = await channel(db, "econ_x")
    text = long_rich_text()
    await post(db, cid, 1, text)
    out = await get_posts(db, ["econ_x/1"])
    assert len(out) <= await get_state(db, "page_chars") and "[cut, " not in out
    assert out.split("\n")[1] == f"> {RICH_TITLE}" and post_lines(out) == text


async def test_get_posts_media_marks_are_quoted_text(db):
    """P7 5.2: a `[photo]` line of a rich post is shown quoted, as data."""
    cid = await channel(db, "econ_x")
    caption = PageCaption(TextPlain("Карта поставок"), TextPlain(""))
    text = rich_text(rich("Абзац.", PageBlockPhoto(1, caption)))
    assert text == "Абзац.\n[photo]\nКарта поставок"
    await post(db, cid, 1, text)
    out = await get_posts(db, ["econ_x/1"])
    assert out.split("\n")[1:] == ["> Абзац.", "> [photo]", "> Карта поставок"]


@pytest.mark.parametrize("mode", ["full", "brief", "headlines"])
async def test_channel_posts_rich_cut_by_mode(db, mode):
    cid = await channel(db, "econ_x")
    text = long_rich_text()
    await post(db, cid, 1, text)
    out = await render_channel(db, NOW, "econ_x", mode=mode)
    assert len(out) <= await get_state(db, "page_chars")
    fields, refs = parse(out)
    assert (refs, fields["left"]) == (["econ_x/1"], 0)
    shown = post_lines(out)
    tail = f" [cut, {len(text)}]"
    limit = (await get_state(db, "mode_chars"))[mode]
    assert shown.startswith(RICH_TITLE) and shown.endswith(tail)
    assert len(shown.removesuffix(tail)) <= limit and text.startswith(shown.removesuffix(tail))


@pytest.mark.parametrize(
    ("args", "code"),
    [
        ({"mode": "short"}, "bad_args"),
        ({"cursor": "not-a-cursor"}, "bad_cursor"),
        ({"cursor": encode_cursor({999_999: 5})}, "bad_cursor"),
        ({"cursor": "FETCH_NEW"}, "bad_cursor"),
        ({"channel": "_global"}, "bad_args"),
        ({"channel": "nobody_here"}, "unknown_channel"),
        ({"since": "yesterday"}, "bad_args"),
        ({"since": "2026-11-24", "until": "2026-11-24"}, "bad_args"),
    ],
)
async def test_channel_posts_errors(db, args, code):
    cid = await channel(db, "econ_x")
    if args.get("cursor") == "FETCH_NEW":  # N29: a fetch_new cursor of this very channel
        args = {"cursor": encode_cursor({cid: 5}, 1, kind="new")}
    out = await channel_posts(db, **({"channel": "econ_x"} | args))
    assert out.startswith(f"ERROR {code}: ") and "\n" not in out
