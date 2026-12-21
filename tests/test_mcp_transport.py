"""The tool set through the in-memory MCP client, `echo`, and the `tool_calls` log of `logged`."""

import logging
import re

import pytest
from mcp import Client
from mcp.server.mcpserver import MCPServer

from app.common.db import connect, make_pool
from app.mcp import server
from app.mcp.calllog import ERROR_LINE, logged, strip_texts
from app.mcp.server import mcp
from app.mcp.tools.remember import FIELDS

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
    # Concept: exactly 11 tools; `echo` is the extra diagnostic tool until 1.12.
    assert len(set(tools) - {"echo"}) == 11
    assert set(tools) == {
        "echo",
        "guide",
        "status",
        "fetch_new",
        "mark_read",
        "get_posts",
        "channel_posts",
        "search",
        "memory_read",
        "remember",
        "memory_rewrite",
        "channels",
    }
    for name, t in tools.items():
        assert t.annotations is not None
        assert t.annotations.read_only_hint is (
            name not in {"mark_read", "remember", "memory_rewrite", "channels"}
        )
        assert t.output_schema is None
        assert 0 < len(t.description) < 200
    for name in ("mark_read", "remember", "memory_rewrite"):
        writes = tools[name].annotations
        assert (writes.destructive_hint, writes.idempotent_hint) == (False, True)
    admin = tools["channels"].annotations
    assert (admin.destructive_hint, admin.idempotent_hint) == (True, True)
    assert set(tools["channels"].input_schema["properties"]) == {
        "action",
        "target",
        "groups",
        "side",
        "targets",
        "history_days",
    }
    assert set(tools["echo"].input_schema["properties"]) == {"n"}
    assert set(tools["guide"].input_schema["properties"]) == {"section"}
    assert set(tools["status"].input_schema["properties"]) == {"mode", "max_parts"}
    assert set(tools["fetch_new"].input_schema["properties"]) == {
        "group",
        "channels",
        "mode",
        "cursor",
    }
    assert set(tools["mark_read"].input_schema["properties"]) == {
        "cursor",
        "before_date",
        "group",
        "digest",
        "scope",
    }
    assert set(tools["get_posts"].input_schema["properties"]) == {"refs"}
    assert set(tools["memory_read"].input_schema["properties"]) == {
        "channels",
        "card",
        "index",
        "topics",
        "forecasts",
        "digests",
        "skip",
        "refs_only",
    }
    assert set(tools["remember"].input_schema["properties"]) == {"items"}
    assert set(tools["memory_rewrite"].input_schema["properties"]) == {
        "kind",
        "channel",
        "text",
        "head",
        "version",
        "topic",
        "covers_until",
    }
    assert set(tools["channel_posts"].input_schema["properties"]) == {
        "channel",
        "since",
        "until",
        "mode",
        "cursor",
    }
    assert set(tools["search"].input_schema["properties"]) == {
        "query",
        "channels",
        "group",
        "since",
        "until",
        "limit",
        "offset",
    }


async def test_remember_items_schema(mcp_db):
    """A13: `tools/list` names each item type of `remember` with its fields."""
    async with Client(mcp) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
    items = tools["remember"].input_schema["properties"]["items"]
    assert items["type"] == "array"
    desc = items["description"]
    for kind, fields in FIELDS.items():
        assert f"{kind}: {', '.join(sorted(fields))}" in desc


# One call per tool on an empty DB: answers and errors alike must land in `tool_calls`.
EVERY_TOOL = {
    "guide": {"section": "deep"},
    "status": {},
    "fetch_new": {"mode": "brief"},
    "mark_read": {"before_date": "2026-11-24", "digest": "digest text"},
    "get_posts": {"refs": ["econ_x/1"]},
    "channel_posts": {"channel": "econ_x"},
    "search": {"query": "нефть"},
    "memory_read": {
        "channels": ["_global"],
        "index": True,
        "digests": 1,
        "skip": 0,
        "refs_only": False,
    },
    "remember": {
        "items": [{"type": "note", "topic": "Интересы", "text": "secret note text"}],
    },
    "memory_rewrite": {
        "kind": "card",
        "channel": "_global",
        "text": "secret card text",
        "head": "secret head text",
    },
    "channels": {"action": "list"},
    "echo": {"n": 5},
}


async def test_every_tool_logged(mcp_db):
    async with Client(mcp) as c:
        assert {t.name for t in (await c.list_tools()).tools} == set(EVERY_TOOL)
        texts = {}
        for name, args in EVERY_TOOL.items():
            res = await c.call_tool(name, args)
            assert len(res.content) == 1 and res.structured_content is None
            texts[name] = res.content[0].text
    assert texts["get_posts"].startswith("ERROR unknown_ref: ")
    assert texts["guide"].startswith("## deep\n")
    assert not texts["status"].startswith("ERROR")
    rows = await calls(mcp_db)
    assert sorted(r[0] for r in rows) == sorted(EVERY_TOOL)
    for name, args, out_chars, ok, ms_ok in rows:
        text = texts[name]
        assert (out_chars, ok, ms_ok) == (len(text), not ERROR_LINE.search(text), True)
        # `args` holds every argument (defaults too) except the stripped texts.
        assert strip_texts(EVERY_TOOL[name]).items() <= args.items()
    assert "digest" not in dict((r[0], r[1]) for r in rows)["mark_read"]
    assert texts["remember"].startswith("1. OK: note saved")
    assert "secret note text" not in str(dict((r[0], r[1]) for r in rows)["remember"])
    assert texts["memory_rewrite"] == "OK: card saved · _global · v1"
    assert "secret" not in str(dict((r[0], r[1]) for r in rows)["memory_rewrite"])
    # The in-memory client sends no token: no caller identity.
    async with await connect(mcp_db) as conn:
        cur = await conn.execute("SELECT DISTINCT client_id, subject FROM tool_calls")
        assert await cur.fetchall() == [(None, None)]


async def test_item_error_logged_not_ok(mcp_db):
    """A14: a `remember` batch with one refused item is logged with ok=false."""
    note = {"type": "note", "topic": "Интересы", "text": "Мои слова."}
    batches = [[note], [note | {"text": "Другие слова."}, {"type": "prophecy"}]]
    async with Client(mcp) as c:
        texts = [(await c.call_tool("remember", {"items": b})).content[0].text for b in batches]
    assert texts[1].splitlines()[1].startswith("2. ERROR bad_args: ")
    assert [r[3] for r in await calls(mcp_db)] == [True, False]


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
        "target": "t.me/+HASH",
        "targets": ["@econ_x", "https://t.me/+HASH", "t.me/joinchat/HASH", "#5", "bad link"],
    }
    assert strip_texts(args) == {
        "channel": "econ_x",
        "kind": "card",
        "items": [{"ref": "econ_x/1"}, "x"],
        "target": "hidden",
        "targets": ["@econ_x", "hidden", "hidden", "hidden", "hidden"],
    }
    assert strip_texts({"targets": None, "target": "econ_x"}) == {
        "targets": None,
        "target": "econ_x",
    }


def test_strip_texts_hides_invites_everywhere():
    """N14: an invite hash in any string argument, nested in dicts and lists, is hidden."""
    args = {
        "channel": "https://t.me/+SECRETa1",
        "channels": ["econ_x", "t.me/joinchat/SECRET-b2", "telegram.me/+SECRET_c3"],
        "query": "see www.T.me/+SECRETd4 now",
        "items": [{"ref": "econ_x/1", "topic": ["http://t.me/joinchat/SECRETe5"]}],
        "nested": {"deep": [["t.me/+SECRETf6"]], "n": 5},
        "group": "t.me/econ_x",
    }
    out = strip_texts(args)
    assert "SECRET" not in str(out)
    assert out == {
        "channel": "https://t.me/+<hidden>",
        "channels": ["econ_x", "t.me/joinchat/<hidden>", "telegram.me/+<hidden>"],
        "query": "see www.T.me/+<hidden> now",
        "items": [{"ref": "econ_x/1", "topic": ["http://t.me/joinchat/<hidden>"]}],
        "nested": {"deep": [["t.me/+<hidden>"]], "n": 5},
        "group": "t.me/econ_x",
    }


def test_strip_texts_hides_short_and_tg_invites():
    """N40: `+HASH` at the start or after a space and `tg://join?invite=HASH` are hidden too;
    `C++` and phone numbers are kept."""
    args = {
        "channel": "+AbCdEfGhIj12",
        "channels": ["econ_x", "tg://join?invite=SECRETb2", "TG://JOIN?INVITE=SECRET-c3"],
        "query": "join +SECRETd4_x or\n+SECRETe5 · C++ +7 999 1+SECRET",
        "items": [{"ref": "econ_x/1", "topic": "see tg://join?invite=H&x=1"}],
    }
    out = strip_texts(args)
    assert "SECRET" not in str(out).replace("1+SECRET", "")
    assert out == {
        "channel": "+<hidden>",
        "channels": ["econ_x", "tg://join?invite=<hidden>", "TG://JOIN?INVITE=<hidden>"],
        "query": "join +<hidden> or\n+<hidden> · C++ +7 999 1+SECRET",
        "items": [{"ref": "econ_x/1", "topic": "see tg://join?invite=<hidden>&x=1"}],
    }


INVITE_CALLS = {
    "channel_posts": {"channel": "https://t.me/+SECRETa1"},
    "fetch_new": {"channels": ["econ_x", "t.me/joinchat/SECRETb2"]},
    "search": {"query": "нефть", "channels": ["telegram.me/+SECRETc3"]},
    "memory_read": {"channels": ["https://t.me/+SECRETd4"]},
}


async def test_invites_not_logged(mcp_db):
    """N14: invite links passed as `channel` / `channels` reach `tool_calls` without the hash."""
    async with Client(mcp) as c:
        for name, args in INVITE_CALLS.items():
            await c.call_tool(name, args)
    rows = await calls(mcp_db)
    assert sorted(r[0] for r in rows) == sorted(INVITE_CALLS)
    for _, args, *_ in rows:
        assert "SECRET" not in str(args)
        assert "<hidden>" in str(args)


async def test_logged_texts_and_exception(db_commit, monkeypatch):
    """Texts never reach `args`; a raising tool is rolled back but still logged with ok=false."""

    async def boom(conn, channel: str, text: str) -> str:
        await conn.execute("INSERT INTO state (key, value) VALUES ('x', '1')")
        raise ValueError("secret detail")

    async def fine(conn, channel: str, digest: str) -> str:
        return "OK: done"

    async with make_pool(db_commit) as pool:
        monkeypatch.setattr(server, "_pool", pool)
        with pytest.raises(RuntimeError, match=r"^boom failed \(ValueError\)$") as err:
            await logged("boom")(boom)(channel="econ_x", text="memory text")
        assert err.value.__cause__ is None and err.value.__suppress_context__
        assert await logged("fine")(fine)(channel="econ_x", digest="digest text") == "OK: done"
    assert await calls(db_commit) == [
        ("boom", {"channel": "econ_x"}, None, False, True),
        ("fine", {"channel": "econ_x"}, 8, True, True),
    ]
    async with await connect(db_commit) as conn:
        cur = await conn.execute("SELECT count(*) FROM state WHERE key = 'x'")
        assert await cur.fetchone() == (0,)


async def test_exception_text_hidden(mcp_db):
    """Guard on the SDK: a raising tool answers `isError` without the exception text."""

    async def boom(conn) -> str:
        raise ValueError("secret detail")

    t = MCPServer(name="t", lifespan=server.lifespan)
    t.add_tool(logged("boom")(boom), structured_output=False)
    async with Client(t) as c:
        res = await c.call_tool("boom", {})
    assert res.is_error
    text = " ".join(getattr(part, "text", "") for part in res.content)
    assert "secret detail" not in text
    assert await calls(mcp_db) == [("boom", {}, None, False, True)]


async def test_db_error_text_hidden(mcp_db):
    """N15: a real `CheckViolation` answers `isError` without the psycopg text or constraint."""

    async def broken(conn) -> str:
        await conn.execute(
            "INSERT INTO channels (username, status) VALUES (repeat('x', 40), 'gone')"
        )
        return "OK"

    t = MCPServer(name="t", lifespan=server.lifespan)
    t.add_tool(logged("broken")(broken), structured_output=False)
    async with Client(t) as c:
        res = await c.call_tool("broken", {})
    assert res.is_error
    text = " ".join(getattr(part, "text", "") for part in res.content)
    for leak in ("channels_status_check", "check constraint", "violates", "xxxx"):
        assert leak not in text
    assert await calls(mcp_db) == [("broken", {}, None, False, True)]


SECRET = "secret-value-42"
UNIQUE = (
    "INSERT INTO state (key, value) VALUES (%s, '1')",
    "UniqueViolation",
    "state_pkey",
)
CHECK = (
    "INSERT INTO channels (username, status) VALUES (%s, 'gone')",
    "CheckViolation",
    "channels_status_check",
)


@pytest.mark.parametrize(("sql", "cls", "constraint"), [UNIQUE, CHECK], ids=["unique", "check"])
async def test_db_error_not_in_log(mcp_db, caplog, sql, cls, constraint):
    """N19: a DB error in a tool logs `tool <name> failed: <Class>` and frames, never its text,
    `DETAIL` or row values; neither the SDK's own crash log nor the client sees them."""

    async def broken(conn) -> str:
        await conn.execute(sql, (SECRET,))
        await conn.execute(sql, (SECRET,))  # UNIQUE fails here, CHECK on the first
        return "OK"

    caplog.set_level(logging.ERROR)
    t = MCPServer(name="t", lifespan=server.lifespan)
    t.add_tool(logged("broken")(broken), structured_output=False)
    async with Client(t) as c:
        res = await c.call_tool("broken", {})
    assert res.is_error
    text = " ".join(getattr(part, "text", "") for part in res.content)
    assert await calls(mcp_db) == [("broken", {}, None, False, True)]
    ours = [r.getMessage() for r in caplog.records if r.name == "app.mcp.calllog"]
    assert len(ours) == 1 and ours[0].startswith(f"tool broken failed: {cls}\n")
    assert "in broken" in ours[0] and "in wrapper" in ours[0]
    for leak in (SECRET, "DETAIL", "violates", "duplicate key", constraint):
        assert leak not in caplog.text and leak not in text
