"""`ping`/`echo` through the in-memory MCP client, and the `tool_calls` log of `calllog.logged`."""

import re
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from mcp import Client

from app.common.db import connect, make_pool
from app.mcp import server
from app.mcp.calllog import logged, strip_texts
from app.mcp.server import mcp

pytestmark = pytest.mark.anyio


@pytest.fixture
def mcp_db(db_commit, monkeypatch):
    """The `Client(mcp)` lifespan opens its pool on `DATABASE_URL`: point it at a fresh DB."""
    monkeypatch.setenv("DATABASE_URL", db_commit)
    return db_commit


async def calls(url: str) -> list[tuple]:
    async with await connect(url) as conn:
        cur = await conn.execute(
            "SELECT tool, args, out_chars, ok, ms >= 0 FROM tool_calls ORDER BY at, tool"
        )
        return await cur.fetchall()


async def test_tools_and_annotations(mcp_db):
    async with Client(mcp) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    assert set(tools) == {"ping", "echo"}
    for t in tools.values():
        assert t.annotations is not None and t.annotations.read_only_hint is True
        assert t.output_schema is None
        assert 0 < len(t.description) < 200
    assert set(tools["echo"].input_schema["properties"]) == {"n"}
    assert tools["ping"].input_schema.get("properties", {}) == {}


async def test_ping(mcp_db):
    async with Client(mcp) as c:
        res = await c.call_tool("ping", {})
    text = res.content[0].text
    m = re.fullmatch(r"pong (\d{4}-\d\d-\d\d \d\d:\d\d)", text)
    assert m is not None and not res.is_error
    shown = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo("Asia/Tbilisi"))
    assert abs(datetime.now(UTC) - shown) < timedelta(minutes=2)
    assert await calls(mcp_db) == [("ping", {}, len(text), True, True)]


@pytest.mark.parametrize("n", [1, 34, 40_000, 200_000])
async def test_echo_length(mcp_db, n):
    async with Client(mcp) as c:
        res = await c.call_tool("echo", {"n": n})
    assert len(res.content) == 1 and res.structured_content is None
    text = res.content[0].text
    assert len(text) == n
    assert re.fullmatch(r"[а-яё]+", text)
    assert await calls(mcp_db) == [("echo", {"n": n}, n, True, True)]


@pytest.mark.parametrize("n", [0, -5, 200_001])
async def test_echo_bad_args(mcp_db, n):
    async with Client(mcp) as c:
        res = await c.call_tool("echo", {"n": n})
    text = res.content[0].text
    assert re.fullmatch(r"ERROR bad_args: [^\n]+\. [^\n]+\.", text)
    assert await calls(mcp_db) == [("echo", {"n": n}, len(text), False, True)]


def test_strip_texts():
    args = {
        "channel": "econ_x",
        "text": "t",
        "digest": "d",
        "head": "h",
        "kind": "card",
        "items": [{"ref": "econ_x/1", "statement": "s", "note": "n", "text": "t"}, "x"],
    }
    assert strip_texts(args) == {
        "channel": "econ_x",
        "kind": "card",
        "items": [{"ref": "econ_x/1"}, "x"],
    }


async def test_logged_texts_and_exception(db_commit, monkeypatch):
    """Texts never reach `args`; a raising tool is rolled back but still logged with ok=false."""

    async def boom(conn, channel: str, text: str) -> str:
        await conn.execute("INSERT INTO state (key, value) VALUES ('x', '1')")
        raise ValueError("secret detail")

    async def fine(conn, channel: str, digest: str) -> str:
        return "OK: done"

    async with make_pool(db_commit) as pool:
        monkeypatch.setattr(server, "_pool", pool)
        with pytest.raises(ValueError):
            await logged("boom")(boom)(channel="econ_x", text="memory text")
        assert await logged("fine")(fine)(channel="econ_x", digest="digest text") == "OK: done"
    assert await calls(db_commit) == [
        ("boom", {"channel": "econ_x"}, None, False, True),
        ("fine", {"channel": "econ_x"}, 8, True, True),
    ]
    async with await connect(db_commit) as conn:
        cur = await conn.execute("SELECT count(*) FROM state WHERE key = 'x'")
        assert await cur.fetchone() == (0,)
