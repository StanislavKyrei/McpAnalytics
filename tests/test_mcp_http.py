"""MCP over the real ASGI app: JSON-RPC POSTs to `/mcp` through `build_app()` and its lifespan."""

import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest
from mcp.types import LATEST_PROTOCOL_VERSION
from starlette.testclient import TestClient

from app.common.db import connect
from app.mcp import server
from app.mcp.server import build_app

# `status` answers on any DB; its first line starts with the current time.
STATUS_HEAD = "now "
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.fixture
def client(db_commit, monkeypatch):
    """A fresh app (its session manager runs once) with the lifespan pool on a fresh DB."""
    monkeypatch.setenv("DATABASE_URL", db_commit)
    with TestClient(build_app(), follow_redirects=False) as c:
        yield c


def rpc(client: TestClient, id_: int, method: str, params: dict | None, version: str = "") -> dict:
    """POST one JSON-RPC request; the answer is a plain JSON 200, never a redirect."""
    body = {"jsonrpc": "2.0", "id": id_, "method": method}
    if params is not None:
        body["params"] = params
    headers = {**HEADERS, "MCP-Protocol-Version": version} if version else HEADERS
    r = client.post("/mcp", headers=headers, json=body)
    assert r.status_code == 200 and not r.is_redirect
    assert r.headers["content-type"].startswith("application/json")
    data = r.json()
    assert data["id"] == id_ and "error" not in data
    return data["result"]


def status(client: TestClient, id_: int, version: str) -> str:
    res = rpc(client, id_, "tools/call", {"name": "status", "arguments": {}}, version)
    assert res["isError"] is False
    return res["content"][0]["text"]


def tool_call_count(url: str) -> int:
    async def count() -> int:
        async with await connect(url) as conn:
            cur = await conn.execute("SELECT count(*) FROM tool_calls")
            return (await cur.fetchone())[0]

    return asyncio.run(count())


def initialize(client: TestClient) -> str:
    """`initialize` with the SDK's own protocol constant; returns the negotiated version."""
    params = {
        "protocolVersion": LATEST_PROTOCOL_VERSION,
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    }
    res = rpc(client, 1, "initialize", params)
    assert res["serverInfo"]["name"] == "tg-reader"
    assert res["instructions"] == server.INSTRUCTIONS
    return res["protocolVersion"]


def test_initialize_list_call(client, db_commit):
    version = initialize(client)
    tools = rpc(client, 2, "tools/list", None, version)["tools"]
    assert {t["name"] for t in tools} == {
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
    assert status(client, 3, version).startswith(STATUS_HEAD)
    assert tool_call_count(db_commit) == 1


def test_pool_survives_requests(client, db_commit):
    """The lifespan runs once for the app: every request shares one pool, nothing reopens it."""
    version = initialize(client)
    pool = server._pool
    assert pool is not None
    for i in range(3):
        assert status(client, 10 + i, version).startswith(STATUS_HEAD)
    with ThreadPoolExecutor(max_workers=5) as ex:
        texts = list(ex.map(lambda i: status(client, 20 + i, version), range(5)))
    assert all(t.startswith(STATUS_HEAD) for t in texts)
    assert server._pool is pool
    assert tool_call_count(db_commit) == 8


def test_get_delete_no_server_error(client):
    """Stateless server: GET (no SSE accepted) and DELETE are refused without a 5xx."""
    # With `text/event-stream` accepted the SDK holds a GET stream open; TestClient would block.
    r = client.get("/mcp", headers={"Accept": "application/json"})
    assert r.status_code < 500 and not r.is_redirect
    r = client.delete("/mcp")
    assert r.status_code < 500 and not r.is_redirect
