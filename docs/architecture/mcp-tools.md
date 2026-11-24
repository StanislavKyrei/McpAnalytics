# MCP server and tools

Source: concept «MCP-сервер». On a mismatch the code (`app/mcp/`) is right; fix this topic in the same subtask.

## Server and transport
- `app/mcp/server.py`: `mcp = MCPServer(name="tg-reader", instructions=INSTRUCTIONS, lifespan=lifespan)` (SDK `mcp==2.3.0`, `mcp.server.mcpserver`). `INSTRUCTIONS` is the concept block «Инструкции сервера» verbatim (checked by `tests/test_mcp_server.py`).
- `build_app()` returns a fresh Starlette app from `mcp.streamable_http_app(stateless_http=True, json_response=True, transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))`. The options belong to `streamable_http_app`, not the constructor. Host/Origin are controlled by Caddy, so the SDK's DNS-rebinding check is off. Each app's session manager can run only once, so tests build a new app per test.
- Stateless: no session state between calls; everything is in the DB. Responses are plain JSON (no SSE).
- Routes: `POST /mcp` (Streamable HTTP), `GET /healthz`. Caddy proxies only `/mcp` from outside.
- `python -m app.mcp` (`app/mcp/__main__.py`): `migrate()` first, then `uvicorn.run(build_app(), host="0.0.0.0", port=8000, proxy_headers=True, forwarded_allow_ips="*", access_log=False)`. No access log: request paths may contain the secret.

## DB pool
- `lifespan` opens `make_pool()` (`DATABASE_URL`, min 1 / max 4, connects in the background) and closes it on exit; `server.pool()` returns it and raises outside the lifespan.
- Over HTTP the session manager enters the lifespan once at ASGI startup; the in-memory `Client(mcp)` enters it once per client (tests set `DATABASE_URL` to the test DB first).

## `/healthz`
- `GET /healthz` → `SELECT 1` through the pool, waiting at most `HEALTHZ_TIMEOUT_S` (3 s) for a connection: `200 ok`; DB unreachable → `503 db unavailable`; pool not open → `503 db pool not open`. No error text in the body.
- Compose healthcheck of `mcp`: `python -c` with `urllib.request.urlopen('http://127.0.0.1:8000/healthz')` every 30 s (a 503 raises → unhealthy).

## Tools
- A tool is `async def fn(conn, **args) -> str` in `app/mcp/tools/`; its docstring is the English description (1–3 sentences) sent to the client. `server.py` registers it: `mcp.add_tool(logged("<name>")(fn), annotations=READ_ONLY, structured_output=False)` (`READ_ONLY = ToolAnnotations(read_only_hint=True)` for reading tools). `structured_output=False`: a `str` return would otherwise also go out as `structuredContent`, doubling every answer.
- Tests call the function directly with a test connection; the transport (`Client(mcp)`) is tested in `tests/test_mcp_diag.py`.
- Errors: one line `ERROR <code>: <what>. <what to do>`, codes from concept «MCP-сервер» → «Общие правила». Until `errors.py` (3.2) the tool returns the line itself. Unexpected exceptions: the SDK answers `Error executing tool <name>` with `isError` and no exception text.

## Call log (`app/mcp/calllog.py`)
- `logged(tool)` wraps a tool: takes one pool connection (`server.pool()`), runs the tool in its transaction and inserts a `tool_calls` row (`tool, args, ms, out_chars, ok`) in the same commit. `ok = not out.startswith("ERROR")`; `ms` is the tool's own time.
- `args` pass through `strip_texts`: keys `text`, `digest`, `head`, `statement`, `note` are dropped, also inside the dicts of `items`.
- The tool raises → its writes are rolled back, a row with `ok=false`, `out_chars` NULL is committed, the exception propagates.
- The wrapper's `__signature__` drops `conn`, so the MCP argument schema shows only the tool's arguments. Calls rejected by the SDK's argument validation (wrong type) never reach the wrapper and are not logged.

## Diagnostic tools (plan item 1, removed in 3.10)
- `ping` → `pong 2026-11-24 14:05` (now in `state.timezone`, Asia/Tbilisi).
- `echo(n)` → exactly `n` Cyrillic letters (alphabet repeated), for measuring how long an answer the chat accepts (20/40/80k). Deliberately ignores `page_chars`; bound `1 ≤ n ≤ ECHO_MAX` (200 000, a module constant of `tools/diag.py`), else `ERROR bad_args: n=<n> is out of range. Pass n from 1 to 200000.`
- Both `read_only_hint`. Not in `guide.md` or the concept tool table: they are temporary.
