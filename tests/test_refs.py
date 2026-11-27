"""Refs and channel input (`app/common/refs.py`), cursor (`cursor.py`), dates (`dates.py`),
`ToolError` (`errors.py`)."""

import base64
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from app.common.cursor import decode_cursor, encode_cursor, read_cursor
from app.common.dates import local_tz, parse_local, show, show_day, show_short
from app.common.errors import ToolError
from app.common.refs import find_refs, ref_of, resolve_channel, resolve_ref

pytestmark = pytest.mark.anyio

SECRET = "SECRETHASH"
TBILISI = ZoneInfo("Asia/Tbilisi")


async def add_channel(db, username=None, tg_id=None, old=()) -> int:
    cur = await db.execute(
        "INSERT INTO channels (username, tg_id, old_usernames) VALUES (%s, %s, %s) RETURNING id",
        (username, tg_id, list(old)),
    )
    return (await cur.fetchone())[0]


def error_of(info) -> str:
    return str(info.value)


# ToolError ------------------------------------------------------------------------------


def test_tool_error_line():
    error = ToolError("bad_args", "n is out of range.", "Pass n from 1 to 5.")
    assert str(error) == "ERROR bad_args: n is out of range. Pass n from 1 to 5."
    assert error.code == "bad_args"


def test_tool_error_rejects_unknown_code():
    with pytest.raises(ValueError):
        ToolError("oops", "what", "todo")


# Refs ------------------------------------------------------------------------------------


def test_ref_of():
    assert ref_of("econ_x", 777, 4512) == "econ_x/4512"
    assert ref_of(None, 1234567890, 45) == "c/1234567890/45"
    with pytest.raises(ValueError):
        ref_of(None, None, 1)


@pytest.mark.parametrize(
    "text",
    [
        "econ_x/4512",
        " @Econ_X/4512 ",
        "t.me/econ_x/4512",
        "https://t.me/econ_x/4512/",
        "https://telegram.me/econ_x/4512",
    ],
)
async def test_resolve_ref_by_username(db, text):
    econ = await add_channel(db, "econ_x", 777)
    assert await resolve_ref(db, text) == (econ, 4512)


async def test_resolve_ref_private_and_old_username(db):
    closed = await add_channel(db, None, 1234567890)
    renamed = await add_channel(db, "econ_new", 778, old=["Econ_Old"])
    assert await resolve_ref(db, "c/1234567890/45") == (closed, 45)
    assert await resolve_ref(db, "https://t.me/c/1234567890/45") == (closed, 45)
    assert await resolve_ref(db, "econ_old/9") == (renamed, 9)


async def test_resolve_ref_current_username_wins_over_old(db):
    await add_channel(db, "first_now", 1, old=["shared_x"])
    current = await add_channel(db, "shared_x", 2)
    assert await resolve_ref(db, "shared_x/5") == (current, 5)


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("nobody_x/45", "ERROR unknown_ref: nobody_x/45 names no known channel."),
        ("c/999/45", "ERROR unknown_ref: c/999/45 names no known channel."),
        ("econ_x", "ERROR unknown_ref: not a post ref."),
        ("econ_x/abc", "ERROR unknown_ref: not a post ref."),
        ("econ_x#14", "ERROR unknown_ref: not a post ref."),
        (f"https://t.me/+{SECRET}", "ERROR unknown_ref: not a post ref."),
        (f"t.me/joinchat/{SECRET}", "ERROR unknown_ref: not a post ref."),
    ],
)
async def test_resolve_ref_errors_without_echo(db, text, error):
    await add_channel(db, "econ_x", 777)
    with pytest.raises(ToolError) as info:
        await resolve_ref(db, text)
    assert error_of(info).startswith(error)
    assert info.value.code == "unknown_ref"
    assert SECRET not in error_of(info)


def test_find_refs():
    text = (
        "Line: econ_x/4512 and https://t.me/c/1234567890/45, again econ_x/4512; "
        "(rates_y/881). Not refs: econ_x#14, 2026/11/24, abc/12, x_econ_x/1z, "
        f"t.me/+{SECRET}, t.me/joinchat/{SECRET}."
    )
    assert find_refs(text) == ["econ_x/4512", "c/1234567890/45", "rates_y/881"]
    assert find_refs("") == []


# Channel input ---------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["@econ_x", "econ_x", "ECON_X", "t.me/econ_x", "econ_old"])
async def test_resolve_channel_by_name(db, text):
    econ = await add_channel(db, "econ_x", 777, old=["econ_old"])
    assert await resolve_channel(db, text) == econ


async def test_resolve_channel_by_id_and_global(db):
    closed = await add_channel(db, None, 1234567890)
    assert await resolve_channel(db, str(closed)) == closed
    assert await resolve_channel(db, f"#{closed}") == closed
    assert await resolve_channel(db, "_global") is None


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("nobody_x", "ERROR unknown_channel: no channel nobody_x."),
        ("@nobody_x", "ERROR unknown_channel: no channel nobody_x."),
        ("999999", "ERROR unknown_channel: no channel #999999."),
        ("Экономика", "ERROR unknown_channel: no channel with this name."),
        (f"https://t.me/+{SECRET}", "ERROR unknown_channel: no channel with this name."),
        ("_GLOBAL", "ERROR unknown_channel: no channel with this name."),
    ],
)
async def test_resolve_channel_errors_without_echo(db, text, error):
    with pytest.raises(ToolError) as info:
        await resolve_channel(db, text)
    assert error_of(info).startswith(error)
    assert info.value.code == "unknown_channel"
    assert SECRET not in error_of(info)


# Cursor ----------------------------------------------------------------------------------


def test_cursor_round_trip():
    marks = {12: 4512, 3: 881}
    cursor = encode_cursor(marks)
    assert "=" not in cursor
    assert base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)) == b'{"3":881,"12":4512}'
    assert decode_cursor(cursor) == marks
    assert encode_cursor({3: 881, 12: 4512}) == cursor
    assert decode_cursor(encode_cursor({})) == {}
    assert decode_cursor(None) == {} and decode_cursor("") == {}


def test_cursor_page():
    cursor = encode_cursor({3: 881}, page=4)
    assert base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)) == b'{"3":881,"p":4}'
    assert read_cursor(cursor)[:2] == ({3: 881}, 4)
    assert decode_cursor(cursor) == {3: 881}
    assert read_cursor(encode_cursor({3: 881}))[:2] == ({3: 881}, 1)  # an old cursor: page 1
    assert read_cursor(None)[:2] == ({}, 0)
    assert read_cursor(encode_cursor({}, page=1))[:2] == ({}, 1)


def raw_of(cursor: str) -> bytes:
    return base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))


def test_cursor_kind_and_filter():
    """N29: the kind (`new` = fetch_new, `chan` = channel_posts) and fetch_new's filter."""
    cursor = encode_cursor({3: 881}, 2, kind="new", group="Китай")
    assert raw_of(cursor) == '{"3":881,"p":2,"k":"new","g":"Китай"}'.encode()
    assert read_cursor(cursor, "new") == ({3: 881}, 2, "new", "Китай", None)
    cursor = encode_cursor({3: 881}, 1, kind="new", channels=[12, 3])
    assert raw_of(cursor) == b'{"3":881,"p":1,"k":"new","c":[3,12]}'
    assert read_cursor(cursor) == ({3: 881}, 1, "new", None, [3, 12])
    assert read_cursor(encode_cursor({3: 5}, 1, kind="new", channels=[])).channels == []
    cursor = encode_cursor({3: 881}, 1, kind="chan")
    assert raw_of(cursor) == b'{"3":881,"p":1,"k":"chan"}'
    assert read_cursor(cursor, "chan") == ({3: 881}, 1, "chan", None, None)
    old = encode_cursor({3: 881}, 1)  # issued before P5: no kind, accepted by every reader
    for kind in (None, "new", "chan"):
        assert read_cursor(old, kind) == ({3: 881}, 1, None, None, None)
    assert read_cursor(None, "new") == ({}, 0, None, None, None)


@pytest.mark.parametrize(
    ("cursor", "kind", "error"),
    [
        (
            encode_cursor({3: 881}, 1, kind="chan"),
            "new",
            "ERROR bad_cursor: the cursor is of channel_posts. "
            "Pass the cursor of the last fetch_new page.",
        ),
        (
            encode_cursor({3: 881}, 1, kind="new"),
            "chan",
            "ERROR bad_cursor: the cursor is of fetch_new. "
            "Pass the cursor of the last channel_posts page of this channel, or omit it.",
        ),
    ],
)
def test_cursor_of_another_kind(cursor, kind, error):
    with pytest.raises(ToolError) as info:
        read_cursor(cursor, kind)
    assert error_of(info) == error


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode()


@pytest.mark.parametrize(
    "cursor",
    [
        "not base64!",
        "%%%",
        b64(b"\xff\xfe"),
        b64(b"not json"),
        b64(b"[1, 2]"),
        b64(b'{"econ_x": 4512}'),
        b64(b'{"12": "4512"}'),
        b64(b'{"12": -1}'),
        b64(b'{"12": 1.5}'),
        b64(b'{"12": true}'),
        b64(b'{"12": 1, "q": 2}'),
        b64(b'{"p": "2"}'),
        b64(b'{"12": 1, "k": "old"}'),
        b64(b'{"12": 1, "k": 1}'),
        b64(b'{"12": 1, "k": ["new"]}'),
        b64(b'{"12": 1, "k": "new", "g": 5}'),
        b64(b'{"12": 1, "k": "new", "g": " "}'),
        b64(b'{"12": 1, "k": "new", "c": 12}'),
        b64(b'{"12": 1, "k": "new", "c": ["12"]}'),
        b64(b'{"12": 1, "k": "new", "c": [-1]}'),
        b64(b'{"12": 1, "k": "new", "g": "x", "c": [12]}'),
        b64(b'{"12": 1, "k": "chan", "c": [12]}'),
        b64(b'{"12": 1, "g": "x"}'),
    ],
)
def test_bad_cursor(cursor):
    with pytest.raises(ToolError) as info:
        decode_cursor(cursor)
    assert error_of(info) == (
        "ERROR bad_cursor: the cursor was not issued by this server. "
        "Pass the cursor from the last fetch_new page unchanged, or omit it."
    )


# Dates -----------------------------------------------------------------------------------


async def test_local_tz_from_state(db):
    assert await local_tz(db) == TBILISI


@pytest.mark.parametrize(
    ("text", "utc"),
    [
        ("2026-11-24", datetime(2026, 11, 23, 20, 0, tzinfo=UTC)),
        (" 2026-11-24 14:05 ", datetime(2026, 11, 24, 10, 5, tzinfo=UTC)),
        ("2026-11-24T14:05", datetime(2026, 11, 24, 10, 5, tzinfo=UTC)),
        ("2026-01-01 02:00", datetime(2025, 12, 31, 22, 0, tzinfo=UTC)),
    ],
)
def test_parse_local(text, utc):
    parsed = parse_local(text, TBILISI)
    assert parsed == utc
    assert parsed.tzinfo == UTC


@pytest.mark.parametrize("text", ["", "yesterday", "24.11.2026", "2026-11-24 25:00", "2026-13-01"])
def test_parse_local_bad(text):
    with pytest.raises(ToolError) as info:
        parse_local(text, TBILISI, arg="since")
    assert error_of(info) == (
        "ERROR bad_args: since is not a date like 2026-11-24 or 2026-11-24 14:05. "
        "Pass Asia/Tbilisi time in one of these forms."
    )


def test_show():
    moment = datetime(2026, 11, 24, 10, 5, tzinfo=UTC)
    assert show(moment, TBILISI) == "2026-11-24 14:05"
    assert show_short(moment, TBILISI) == "11-24 14:05"
    assert show_day(datetime(2026, 11, 23, 21, 0, tzinfo=UTC), TBILISI) == "2026-11-24"
    assert show(datetime(2026, 11, 24, 10, 5), TBILISI) == "2026-11-24 14:05"  # naive = UTC
