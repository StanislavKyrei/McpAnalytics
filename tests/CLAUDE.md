# tests — pytest, real PostgreSQL 18; Telegram faked; no network

Keep this file current: the `/auto` checker and the implementer pick test files of touched modules from the table below.

## Entry points
- Run in the `dev` service (root `CLAUDE.md` «Commands»); it sets `TEST_ADMIN_URL` and `PYTEST_XDIST_AUTO_NUM_WORKERS=4` (`-n auto` capped: postgres `max_connections=20`).
- `tests/conftest.py`: per process / xdist worker, temp databases through `TEST_ADMIN_URL`: `test_<worker>_<pid>_tpl` (template, migrated once by `app.common.migrate.migrate()` from `db/migrations/`, never a hand-written schema; nobody connects) and clones of it. The working database is never touched; temp databases are dropped `WITH (FORCE)`.
- `db`: async `psycopg.AsyncConnection` inside one transaction, rolled back after the test. Async tests: `pytestmark = pytest.mark.anyio` (backend asyncio; no pytest-asyncio).
- `db_commit`: URL (conninfo string) of a fresh clone, dropped after the test; for code that commits, opens its own connections/pool or uses `LISTEN/NOTIFY`. Runner tests (`tests/test_migrate.py`) use a temp migrations dir with numbers `9xx`.
- `small_pages`: sets `app.common.state.PAGE_MIN` to 0, so a test may set `page_chars` below 2000 to page a little data (without it every reader answers `server_error`, N34).
- `snapshot(name, text)`: compares with `tests/snapshots/<name>.txt`; a missing file fails; `UPDATE_SNAPSHOTS=1` rewrites.

## Modules and test files (all in `tests/`)
| Area | Module → test file |
|---|---|
| fixtures | `tests/conftest.py` → `test_conftest.py` |
| query plans | heavy SQL of `status`, `fetch_new`, `mark_read`, `channels`, `posts`, `search`, `dedup` (and the shared `DUP_HIDDEN`) → `test_query_plans.py` (~12 s: fills 50 000 posts) |
| `app/common/` | `config.py`, `db.py`, `migrate.py` → `test_migrate.py`; `state.py`, `db/migrations/*.sql` → `test_schema.py`; `refs.py`, `cursor.py`, `dates.py`, `errors.py` → `test_refs.py`; `targets.py` → `test_import_channels.py` |
| `app/collector/` Telegram side | `tg.py` (request wrapper, whitelist guard) → `test_tg.py`; `normalize.py`, `login.py` → `test_normalize.py`; `joins.py` (identify, join limits, history, leave archived) → `test_joins.py` |
| `app/collector/` pass and DB | `poll.py` (pass, `serve`, `main`) → `test_poll.py`; `store.py` → `test_store.py`; `recheck.py` → `test_recheck.py`; `readmarks.py` → `test_readmarks.py`; `ads.py`, `dedup.py` → `test_ads_dedup.py`; `health.py` → `test_collector_health.py`; `__main__.py` (crash log, `errors.trace`) → `test_collector_main.py` |
| `app/mcp/` server and transport | `server.py` (instructions, `/healthz`) → `test_mcp_server.py`; `server.py` HTTP (`/mcp`, lifespan pool) → `test_mcp_http.py`; `calllog.py`, `tools/diag.py`, registration and annotations of every tool → `test_mcp_transport.py`; `formatters.py`, `errors.py` → `test_formatters.py`; `parts.py` (no DB) → `test_parts.py` |
| `app/mcp/tools/` reading | `status.py` → `test_status.py`; `fetch_new.py` → `test_fetch_new.py`; `mark_read.py` → `test_mark_read.py`; `posts.py` → `test_posts.py`; `search.py` → `test_search.py`; `channels.py` → `test_channels_tool.py`; `guide.py` → `test_guide.py` |
| `app/mcp/` memory | `memory_common.py` → `test_memory_common.py`; `tools/memory_read.py` → `test_memory_read.py`; `tools/remember.py` → `test_remember.py`; `tools/memory_rewrite.py` → `test_memory_rewrite.py`; texts kept out of `tool_calls` → `test_mcp_transport.py` |
| `app/cli/` | `import_channels.py` → `test_import_channels.py`; `memory.py` → `test_cli_memory.py`; `guide.py` → `test_guide.py` |
| no tests | `app/mcp/__main__.py`, `ops/`, `Caddyfile`, docs |

## Fake samples
- Telethon (`tests/fakes.py`; used by `test_tg.py`, `test_poll.py`, `test_joins.py`, `test_recheck.py`, `test_normalize.py`): `FakeClient(messages={channel_id: [message(channel_id, msg_id, text, **fields)]})` is awaited like `TelegramClient`. `GetHistoryRequest` answers from the fixtures in Telegram order (newest first; `offset_id`/`add_offset`/`limit`/`min_id`/`max_id`) as an object with `.messages`; `channels.GetMessagesRequest` answers the asked ids in order, missing ones as `MessageEmpty` (= deleted); `GetChannelsRequest` answers `.chats` from `client.channels = {tg_id: tg_channel(...) | ChannelForbidden(...)}` (unknown ids left out); `users.GetUsersRequest` (the session probe opening every pass, so it is first in `client.calls`) answers one stub `User`; `ReadHistoryRequest` (a read mark) answers `True`; handlers override these; other requests → `client.handlers["XRequest"] = fn(request)`, else `NotImplementedError`; `client.floods = [10, 31]` raises `FloodWaitError` on the next calls, `client.floods_by = {"JoinChannelRequest": [3600]}` on the next calls of that class; `client.calls` / `client.names` log every request; link: `client.connected` (`is_connected()`), `client.disconnect_after = N` (N more calls answered, then every call raises `ConnectionError`), `client.connect_fails = [OSError()]` (raised by the next `connect()`, else the link is restored), `client.connects` counts `connect()`.
- `message()` builds a real Telethon `Message` offline (a rich post: `message(ch, id, "", rich_message=rich("para", PageBlockTitle(...), photos=[...]))`, a `str` block = paragraph); `tg_channel(tg_id, username, left=)` a `Channel` for `.chats` answers (sample handlers: class `Telegram` in `test_joins.py`). Time: `FakeClock` → `Tg.create(client, pool, sleep=clock.sleep, clock=clock, now=lambda: NOW)`; `clock.sleeps` records waits, `clock.t += x` simulates work. `pool` = `make_pool(db_commit)` (`flood_until` is committed). Sample: `test_tg.py`.
- MCP tools are tested as plain functions against the test DB; transport once (`test_mcp_transport.py`). A new tool → `test_tools_and_annotations` and `EVERY_TOOL` there and the `tools/list` set in `test_mcp_http.py` `test_initialize_list_call`.
- HTTP (`test_mcp_http.py`): fixture `client` = `TestClient(build_app(), follow_redirects=False)` on `db_commit`; `rpc()` POSTs JSON-RPC with `Accept: application/json, text/event-stream` and `MCP-Protocol-Version` from `initialize`. Parallel calls: `ThreadPoolExecutor` on one `TestClient`.
- Through `Client(mcp)`: set `DATABASE_URL` to `db_commit` first (fixture `mcp_db` in `test_mcp_transport.py`), read `tool_calls` with `app.common.db.connect(db_commit)`. `logged` alone: `async with make_pool(db_commit)` + `monkeypatch.setattr(server, "_pool", pool)`.
- CLI `main`: `sys.argv` and `DATABASE_URL` via `monkeypatch`, output via `capsys`; sample `test_main_prints_class_name_only` (`test_guide.py`, `test_cli_memory.py`, `test_import_channels.py`).

## Invariants
- Schema via migrations only. No network, no real Telegram, no server.
- Response formats: snapshot files in `tests/snapshots/`; update the snapshot only together with the concept section.

## Traps
- Code with its own pool or `LISTEN` misses the rolled-back fixture: use the committing fixture and clean up.
- Times: store UTC, assert displayed times in Asia/Tbilisi.
- HTTP routes: `with TestClient(build_app())` runs the lifespan; set `DATABASE_URL` to `db_commit` first and build a new app per test (a session manager runs once). A GET accepting `text/event-stream` opens an endless SSE stream and blocks `TestClient`: send `Accept: application/json`.
- The whitelist guard (`test_tg.py` `test_guard_collector_requests`) sees only `*Request` names in `app/collector/`; Telethon client methods would pass it.

## Not covered
- Real Telegram API: the semantics of `GetHistoryRequest` (new posts and history) exist only in `FakeClient._history`.
- Caddy rules: only a manual `caddy validate` (`docs/architecture/deploy.md`), not the IP and secret matchers.
- Speed on real volume and server-side generic plans (`test_query_plans.py` checks only plain `EXPLAIN` plans on 50 000 synthetic posts); `ops/*.sh` (only `bash -n`); the claude.ai client and connector.
- CI (`.github/workflows/ci.yml`) runs lint, this suite and the image build only.

## Known issues
- A2 Collector paging semantics defined only by the fake
- A22 Ops scripts checked only with `bash -n`
- A24 No real Telegram, Caddy matchers, volume or client tests
- A27 `echo` is part of the tool set the tests fix
- A28 Tests ~8 700 lines, more than the code
