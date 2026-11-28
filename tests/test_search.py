"""`search` (`app/mcp/tools/search.py`): full text search ru+en, fuzzy fill-up, filters, pages."""

import re
from datetime import UTC, datetime, timedelta

import pytest

from app.common.state import get_state, set_state
from app.mcp.tools.search import render, search
from tests.test_posts import long_rich_text

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 11, 25, 5, 12, tzinfo=UTC)  # 09:12 in Tbilisi
HEAD = re.compile(r"^\[([^\]]+)\] \d{4}-\d\d-\d\d \d\d:\d\d(.*)$", re.M)
HEADER = re.compile(r"found (\d+) · shown (0|\d+–\d+) · left (\d+)(?: · next offset=(\d+))?")


async def one(conn, query: str, params: tuple = ()):
    cur = await conn.execute(query, params)
    return (await cur.fetchone())[0]


async def channel(conn, username=None, tg_id=None, title=None) -> int:
    return await one(
        conn,
        "INSERT INTO channels (username, tg_id, title) VALUES (%s, %s, %s) RETURNING id",
        (username, tg_id, title),
    )


async def post(conn, cid: int, msg_id: int, text: str, days: float = 1, **kw) -> None:
    cols = {"channel_id": cid, "msg_id": msg_id, "text": text, "date": NOW - timedelta(days=days)}
    cols |= kw
    marks = ", ".join(["%s"] * len(cols))
    await conn.execute(
        f"INSERT INTO posts ({', '.join(cols)}) VALUES ({marks})", tuple(cols.values())
    )


async def fill(conn) -> None:
    econ = await channel(conn, "econ_x", 111)
    rates = await channel(conn, "rates_y", 333)
    closed = await channel(conn, tg_id=1234567, title="Китай вблизи")
    await conn.execute(
        "INSERT INTO channel_groups (channel_id, grp) VALUES (%s, 'Банки')", (rates,)
    )
    await post(conn, econ, 10, "ЦБ сохранил ставку на уровне 21%, а рубль укрепился.", 2)
    await post(conn, econ, 11, "Ставка ЦБ останется высокой до весны.", 3)
    await post(conn, econ, 12, "Старая заметка: ставка ЦБ останется высокой.", 300)
    await post(conn, econ, 13, "", 1, grouped_id=7, media_kind="photo")
    await post(conn, econ, 14, "Набиуллина говорит о паузе до весны.", 1, grouped_id=7)
    await post(conn, econ, 15, "Удалённая ставка на рост.", 5, deleted_at=NOW)
    await post(conn, rates, 20, "Банк России повысил ставки по вкладам.", 4)
    await post(conn, rates, 21, "The Fed cut rates again, Jerome Powell said.", 6)
    await post(conn, rates, 22, "Реклама: лучшие ставки по вкладам!", 1, is_ad=True)
    await post(conn, closed, 45, "Ставка и инфляция в Китае.", 10)


def parse(out: str) -> tuple[re.Match, list[str], list[str]]:
    """Header match, exact refs and fuzzy refs, in order."""
    head, _, body = out.partition("\n")
    m = HEADER.fullmatch(head)
    assert m, head
    exact = [r for r, rest in HEAD.findall(body) if "fuzzy" not in rest]
    fuzzy = [r for r, rest in HEAD.findall(body) if "fuzzy" in rest]
    return m, exact, fuzzy


async def test_snapshot(db, snapshot):
    await fill(db)
    out = await render(db, NOW, "ставка")
    snapshot("search", out + "\n")
    _, exact, fuzzy = parse(out)
    # Fresh first at equal text; deleted marked; the closed channel named; the ad left out.
    assert exact.index("econ_x/11") < exact.index("econ_x/12")
    assert "rates_y/22" not in exact + fuzzy and fuzzy == []


async def test_phrase(db):
    await fill(db)
    _, exact, _ = parse(await render(db, NOW, '"ставка ЦБ"'))
    assert exact == ["econ_x/11", "econ_x/12"]  # "ставку на уровне" is not the phrase


async def test_minus(db):
    await fill(db)
    m, exact, fuzzy = parse(await render(db, NOW, "ЦБ -рубль"))
    assert exact == ["econ_x/11", "econ_x/12"]
    assert "econ_x/10" not in fuzzy  # the minus holds for fuzzy hits too (рубль ~ рубля)
    _, exact, _ = parse(await render(db, NOW, "ставка -рубли"))
    assert "econ_x/10" not in exact and "econ_x/11" in exact


async def test_or_and_english(db):
    await fill(db)
    _, exact, _ = parse(await render(db, NOW, "инфляция OR rate"))
    assert set(exact) == {"c/1234567/45", "rates_y/21"}
    _, exact, _ = parse(await render(db, NOW, "powell"))
    assert exact == ["rates_y/21"]


async def test_fuzzy_fill_up(db):
    await fill(db)
    out = await render(db, NOW, "Набиулина")  # typo: no exact hit
    m, exact, fuzzy = parse(out)
    assert exact == [] and fuzzy == ["econ_x/13"]  # the album by its first part
    assert m[1] == "1" and "Набиуллина говорит" in out
    _, exact, fuzzy = parse(await render(db, NOW, "Powwell"))
    assert exact == [] and fuzzy == ["rates_y/21"]
    _, exact, fuzzy = parse(await render(db, NOW, "ставка"))  # 3+ exact hits: no fuzzy
    assert len(exact) >= 3 and fuzzy == []


async def test_no_ads(db):
    await fill(db)
    _, exact, fuzzy = parse(await render(db, NOW, "вкладам"))
    assert exact == ["rates_y/20"] and "rates_y/22" not in fuzzy
    _, exact, fuzzy = parse(await render(db, NOW, "Реклама лучшие"))
    assert exact == [] and fuzzy == []


async def test_filters(db):
    await fill(db)
    _, exact, _ = parse(await render(db, NOW, "ставка", channels=["@rates_y"]))
    assert exact == ["rates_y/20"]
    _, exact, _ = parse(await render(db, NOW, "ставка", group="банки"))
    assert exact == ["rates_y/20"]
    _, exact, _ = parse(
        await render(db, NOW, "ставка", since="2026-11-20", until="2026-11-23 10:00")
    )
    assert set(exact) == {"econ_x/10", "econ_x/11", "econ_x/15", "rates_y/20"}


async def test_pages(db):
    await fill(db)
    m, first, _ = parse(await render(db, NOW, "ставка", limit=2))
    total = int(m[1])
    assert (m[2], m[3], m[4]) == ("1–2", str(total - 2), "2")
    m, second, _ = parse(await render(db, NOW, "ставка", limit=2, offset=2))
    assert m[2] == "3–4" and not set(first) & set(second)
    m, rest, _ = parse(await render(db, NOW, "ставка", offset=total))
    assert (m[1], m[2], m[3], m[4], rest) == (str(total), "0", "0", None, [])
    assert (await render(db, NOW, "ничегонетакого")).startswith("found 0 · shown 0 · left 0")


async def test_page_chars(db, small_pages):
    await fill(db)
    await set_state(db, "page_chars", 300)
    out = await render(db, NOW, "ставка")
    m, exact, _ = parse(out)
    assert len(out) <= 300 and 1 <= len(exact) < int(m[1])
    assert m[4] == str(len(exact))


@pytest.mark.parametrize(
    "args",
    [
        {"query": "  "},
        {"query": "ставка", "limit": 0},
        {"query": "ставка", "offset": -1},
        {"query": "ставка", "since": "вчера"},
        {"query": "ставка", "since": "2026-11-24", "until": "2026-11-24"},
        {"query": "ставка", "group": "https://t.me/+secretHash"},
        {"query": "ставка", "channels": ["_global"]},
    ],
)
async def test_bad_args(db, args):
    await fill(db)
    out = await search(db, **args)
    assert out.startswith("ERROR bad_args: ") and "\n" not in out and "secretHash" not in out


@pytest.mark.parametrize("word", ["молибден", "ванадий"])
async def test_rich_post_table_cell_and_list_item(db, word):
    """P6: words of a table cell and of a list item of a long rich post are found."""
    await fill(db)
    econ = await one(db, "SELECT id FROM channels WHERE username = %s", ("econ_x",))
    await post(db, econ, 30, long_rich_text())
    out = await render(db, NOW, word)
    m, exact, _ = parse(out)
    assert exact == ["econ_x/30"] and m[1] == "1"
    assert len(out) <= await get_state(db, "page_chars")


async def test_unknown_channel(db):
    out = await search(db, "ставка", channels=["nobody_here"])
    assert out.startswith("ERROR unknown_channel: ") and "\n" not in out
