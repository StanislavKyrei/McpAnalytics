"""MCP over the real ASGI app: JSON-RPC POSTs to `/mcp` through `build_app()` and its lifespan;
auth wiring (401, legacy Bearer and its kill switch, metadata, public routes)."""

import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest
from mcp import Client
from mcp.server.auth.provider import AccessToken
from mcp.types import LATEST_PROTOCOL_VERSION
from psycopg.types.json import Jsonb
from starlette.testclient import TestClient

from app.common.db import connect
from app.mcp import calllog, server
from app.mcp.server import build_app
from app.oauth import config, metadata, store
from app.oauth.scopes import OFFLINE, READ, TG_SCOPES
from tests.oauth_util import BASE_URL, bearer, mint_token

# `status` answers on any DB; its first line starts with the current time.
STATUS_HEAD = "now "
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
LEGACY_VALUE = "l" * 32
PRM_URL = f"{BASE_URL}{metadata.PRM_PATH}"


@pytest.fixture
def app_client(db_commit, monkeypatch):
    """A fresh app (its session manager runs once) with the lifespan pool on a fresh DB; no
    token sent."""
    monkeypatch.setenv("DATABASE_URL", db_commit)
    with TestClient(build_app(), base_url=BASE_URL, follow_redirects=False) as c:
        yield c


@pytest.fixture
def client(app_client, db_commit):
    """`app_client` sending an OAuth access token with all `tg:*` scopes."""
    app_client.headers.update(bearer(mint_token(db_commit, list(TG_SCOPES))))
    return app_client


@pytest.fixture
def legacy(monkeypatch):
    """`MCP_TOKEN` = `LEGACY_VALUE` (only its digest is kept, as at import)."""
    monkeypatch.setattr(config, "LEGACY_DIGEST", store.digest(LEGACY_VALUE))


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


def call_identities(url: str) -> tuple[list[tuple], str]:
    """`(client_id, subject)` of every `tool_calls` row by `at`, and all rows as one text."""

    async def run() -> tuple[list[tuple], str]:
        async with await connect(url) as conn:
            cur = await conn.execute("SELECT client_id, subject FROM tool_calls ORDER BY at")
            rows = await cur.fetchall()
            cur = await conn.execute(
                "SELECT coalesce(string_agg(t::text, ' '), '') FROM tool_calls t"
            )
            return rows, (await cur.fetchone())[0]

    return asyncio.run(run())


def set_state(url: str, key: str, value) -> None:
    async def run() -> None:
        async with await connect(url) as conn:
            await conn.execute(
                "INSERT INTO state (key, value) VALUES (%s, %s)"
                " ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
                (key, Jsonb(value)),
            )
            await conn.commit()

    asyncio.run(run())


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
    # The caller's identity is logged (`mint_token`: client `c1`, subject `1`), never the token.
    rows, text = call_identities(db_commit)
    assert rows == [("c1", "1")]
    assert client.headers["Authorization"].removeprefix("Bearer ") not in text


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


def assert_401(r) -> None:
    """The SDK refusal that starts claude.ai discovery: 401 pointing at the PRM."""
    assert r.status_code == 401
    assert r.headers["www-authenticate"].startswith('Bearer error="invalid_token"')
    assert f'resource_metadata="{PRM_URL}"' in r.headers["www-authenticate"]


def test_no_token_is_401_with_resource_metadata(app_client, db_commit):
    assert_401(app_client.post("/mcp", headers=HEADERS, json={"jsonrpc": "2.0", "id": 1}))
    bad = {**HEADERS, **bearer("x" * 43)}
    assert_401(app_client.post("/mcp", headers=bad, json={"jsonrpc": "2.0", "id": 1}))
    assert tool_call_count(db_commit) == 0


def test_token_for_another_resource_is_401(app_client, db_commit, monkeypatch):
    monkeypatch.setattr("tests.oauth_util.RESOURCE", "https://elsewhere.example/mcp")
    app_client.headers.update(bearer(mint_token(db_commit, list(TG_SCOPES))))
    assert_401(app_client.post("/mcp", headers=HEADERS, json={"jsonrpc": "2.0", "id": 1}))


def test_legacy_bearer_and_kill_switch(app_client, db_commit, legacy):
    app_client.headers.update(bearer(LEGACY_VALUE))
    assert status(app_client, 3, initialize(app_client)).startswith(STATUS_HEAD)
    rows, text = call_identities(db_commit)
    assert rows == [("legacy", "legacy")]
    assert LEGACY_VALUE not in text
    set_state(db_commit, "legacy_enabled", False)
    assert_401(app_client.post("/mcp", headers=HEADERS, json={"jsonrpc": "2.0", "id": 4}))
    set_state(db_commit, "legacy_enabled", True)
    set_state(db_commit, "legacy_until", "2000-01-01T00:00:00+00:00")
    assert_401(app_client.post("/mcp", headers=HEADERS, json={"jsonrpc": "2.0", "id": 5}))


def test_no_oauth_key_login_404_legacy_works(app_client, legacy, monkeypatch):
    monkeypatch.setattr(config, "fernet", None)
    assert app_client.get("/login", params={"tx": "x"}).status_code == 404
    app_client.headers.update(bearer(LEGACY_VALUE))
    assert status(app_client, 3, initialize(app_client)).startswith(STATUS_HEAD)


def test_metadata_at_well_known_paths(app_client):
    """The own documents shadow the SDK ones (theirs list `client_secret_*` and no scopes)."""
    r = app_client.get(metadata.AS_PATH)
    assert r.status_code == 200
    assert r.json() == metadata.auth_server(config.ISSUER).model_dump(
        mode="json", exclude_none=True
    )
    assert r.json()["token_endpoint_auth_methods_supported"] == ["none"]
    assert r.json()["scopes_supported"] == [*TG_SCOPES, OFFLINE]
    r = app_client.get(metadata.PRM_PATH)
    assert r.status_code == 200
    assert r.json()["resource"] == config.RESOURCE == f"{BASE_URL}/mcp"
    assert r.json()["authorization_servers"] == [config.ISSUER]


def test_public_routes_need_no_token(app_client):
    """`/healthz` (the compose healthcheck) and the auth routes answer without a Bearer."""
    r = app_client.get("/healthz")
    assert (r.status_code, r.text) == (200, "ok")
    assert app_client.post("/register", json={}).status_code == 400
    assert app_client.get("/authorize").status_code == 400


def logged_calls(url: str) -> list[tuple]:
    async def run() -> list[tuple]:
        async with await connect(url) as conn:
            cur = await conn.execute("SELECT tool, args->>'action', ok FROM tool_calls ORDER BY at")
            return await cur.fetchall()

    return asyncio.run(run())


def test_read_only_token_gets_insufficient_scope(app_client, db_commit):
    """A `tg:read` token reads; a write tool and a write `channels` action answer the
    `insufficient_scope` line (not an MCP error), run nothing and are logged `ok=false`; the
    scope is checked before the write limit (all 0 here)."""
    set_state(db_commit, "write_limits", {"remember": 0, "channels": 0})
    app_client.headers.update(bearer(mint_token(db_commit, [READ])))
    version = initialize(app_client)
    assert status(app_client, 2, version).startswith(STATUS_HEAD)
    texts = []
    for i, (name, args) in enumerate(
        [
            ("channels", {"action": "list"}),
            ("remember", {"items": [{"type": "note", "topic": "Интересы", "text": "Слова."}]}),
            ("channels", {"action": "add", "target": "@econ_x"}),
        ]
    ):
        res = rpc(app_client, 3 + i, "tools/call", {"name": name, "arguments": args}, version)
        assert res["isError"] is False
        texts.append(res["content"][0]["text"])
    assert not texts[0].startswith("ERROR")
    assert texts[1:] == [
        "ERROR insufficient_scope: remember needs tg:write."
        " Tell the user to reconnect tg-reader and allow tg:write.",
        "ERROR insufficient_scope: channels add needs tg:write."
        " Tell the user to reconnect tg-reader and allow tg:write.",
    ]
    assert logged_calls(db_commit) == [
        ("status", None, True),
        ("channels", "list", True),
        ("remember", None, False),
        ("channels", "add", False),
    ]

    async def written() -> tuple:
        async with await connect(db_commit) as conn:
            cur = await conn.execute(
                "SELECT (SELECT count(*) FROM channels), (SELECT count(*) FROM dossier)"
            )
            return await cur.fetchone()

    assert asyncio.run(written()) == (0, 0)


def seed_calls(url: str, rows: list[tuple]) -> None:
    """`tool_calls` rows `(subject, tool, args, writes, hours ago)`."""

    async def run() -> None:
        async with await connect(url) as conn:
            for subject, tool, args, writes, hours in rows:
                await conn.execute(
                    "INSERT INTO tool_calls (at, tool, args, writes, subject)"
                    " VALUES (now() - make_interval(hours => %s), %s, %s, %s, %s)",
                    (hours, tool, Jsonb(args), writes, subject),
                )
            await conn.commit()

    asyncio.run(run())


def call(client: TestClient, id_: int, name: str, args: dict, version: str) -> str:
    res = rpc(client, id_, "tools/call", {"name": name, "arguments": args}, version)
    assert res["isError"] is False
    return res["content"][0]["text"]


def test_write_limits(client, db_commit, legacy, snapshot):
    """Stored `writes` of the last hour per subject: `channels` counts write actions, `add` by
    targets; over the limit → the `limit` line, nothing written, `ok=false`; legacy counts
    under `legacy`."""
    limits = {"mark_read": 20, "remember": 2, "memory_rewrite": 60, "channels": 4}
    set_state(db_commit, "write_limits", limits)
    add2 = {"action": "add", "target": None, "targets": ["a_chan", "hidden"]}
    seed_calls(
        db_commit,
        [
            ("1", "remember", {}, 1, 0),
            ("1", "remember", {}, 1, 2),  # older than an hour
            ("1", "remember", {}, 0, 0),  # refused
            ("1", "remember", {}, None, 0),  # logged before `writes` existed
            ("legacy", "remember", {}, 1, 0),
            ("1", "channels", {"action": "list"}, 0, 0),
            ("1", "channels", add2, 2, 0),
            ("1", "channels", {"action": "pause", "target": "a_chan"}, 1, 0),
        ],
    )
    note = {"items": [{"type": "note", "topic": "Интересы", "text": "Слова."}]}
    version = initialize(client)
    assert call(client, 2, "remember", note, version).startswith("1. OK: note saved")
    lines = [call(client, 3, "remember", note, version)]
    lines.append(
        call(client, 4, "channels", {"action": "add", "targets": ["@b_chan", "@c_chan"]}, version)
    )
    assert not call(client, 5, "channels", {"action": "list"}, version).startswith("ERROR")
    added = call(client, 6, "channels", {"action": "add", "target": "@econ_x"}, version)
    assert added.startswith("OK: econ_x added")
    lines.append(call(client, 7, "channels", {"action": "pause", "target": "econ_x"}, version))
    client.headers.update(bearer(LEGACY_VALUE))
    assert call(client, 8, "remember", note, version).startswith("1. OK: note already saved")
    lines.append(call(client, 9, "remember", note, version))
    snapshot("limit_error", "\n".join(lines) + "\n")
    assert logged_calls(db_commit)[8:] == [
        ("remember", None, True),
        ("remember", None, False),
        ("channels", "add", False),
        ("channels", "list", True),
        ("channels", "add", True),
        ("channels", "pause", False),
        ("remember", None, True),
        ("remember", None, False),
    ]

    async def channels() -> list[tuple]:
        async with await connect(db_commit) as conn:
            cur = await conn.execute("SELECT username, status FROM channels")
            return await cur.fetchall()

    assert asyncio.run(channels()) == [("econ_x", "new")]


def test_write_limit_counts_partly_failed_batch(client, db_commit):
    """A batch with an item error is `ok=false` but wrote: it counts (`remember` one call,
    `channels add` every target); a call refused whole counts nothing."""
    set_state(db_commit, "write_limits", {"remember": 1, "channels": 2})
    version = initialize(client)
    note = {"type": "note", "topic": "Интересы", "text": "Слова."}
    out = call(client, 2, "remember", {"items": [note, {"type": "bogus"}]}, version)
    assert out.startswith("1. OK") and "\n2. ERROR" in out
    assert call(client, 3, "remember", {"items": [note]}, version).startswith("ERROR limit:")
    assert call(client, 4, "channels", {"action": "pause"}, version).startswith("ERROR bad_args")
    out = call(client, 5, "channels", {"action": "add", "targets": ["@b_chan", "-"]}, version)
    assert "\n1. b_chan added" in out and "\n2. ERROR" in out
    out = call(client, 6, "channels", {"action": "add", "target": "@c_chan"}, version)
    assert out.startswith("ERROR limit: channels add allows 2 writes an hour, 2 used")

    async def rows() -> list[tuple]:
        async with await connect(db_commit) as conn:
            cur = await conn.execute("SELECT tool, ok, writes FROM tool_calls ORDER BY at")
            return await cur.fetchall()

    assert asyncio.run(rows()) == [
        ("remember", False, 1),
        ("remember", False, 0),
        ("channels", False, 0),
        ("channels", False, 2),
        ("channels", False, 0),
    ]


@pytest.mark.anyio
async def test_write_limit_check_waits_for_parallel_call(db_commit, monkeypatch):
    """Parallel writes of one subject: the second check waits until the first call commits
    its row, then counts it."""
    token = AccessToken(token="t", client_id="c1", subject="1", scopes=list(TG_SCOPES))
    monkeypatch.setattr(calllog, "get_access_token", lambda: token)
    async with await connect(db_commit) as a, await connect(db_commit) as b:
        await a.execute(
            "INSERT INTO state (key, value) VALUES ('write_limits', %s)",
            (Jsonb({"mark_read": 1}),),
        )
        await a.commit()
        assert await calllog._over(a, "mark_read", {}) is None
        second = asyncio.create_task(calllog._over(b, "mark_read", {}))
        await asyncio.sleep(0.3)
        assert not second.done()
        await calllog._insert(a, "mark_read", {}, 0, 2, True, 1)
        await a.commit()
        assert (await second).startswith("ERROR limit: mark_read allows 1 writes an hour, 1 used")


@pytest.mark.anyio
async def test_no_token_no_write_limit(db_commit, monkeypatch):
    """The in-memory `Client(mcp)` has no token, so no subject: no write limit (as no scope)."""
    monkeypatch.setenv("DATABASE_URL", db_commit)
    async with await connect(db_commit) as conn:
        await conn.execute(
            "INSERT INTO state (key, value) VALUES ('write_limits', %s)",
            (Jsonb({"remember": 0, "channels": 0}),),
        )
        await conn.commit()
    note = {"items": [{"type": "note", "topic": "Интересы", "text": "Слова."}]}
    async with Client(server.mcp) as c:
        res = await c.call_tool("remember", note)
        assert res.content[0].text.startswith("1. OK: note saved")
        res = await c.call_tool("channels", {"action": "add", "target": "@econ_x"})
        assert res.content[0].text.startswith("OK: econ_x added")
