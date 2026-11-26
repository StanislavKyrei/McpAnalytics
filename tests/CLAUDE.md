# tests — pytest, real PostgreSQL 18; Telegram faked; no network

Target conventions; plan item 1 creates `tests/conftest.py`, later subtasks fill the table and samples. Keep this file current: the `/auto` checker picks test files from the table below.

## Entry points
- `tests/conftest.py`: per test process / xdist worker, two temp databases created through `TEST_ADMIN_URL` (set in the `dev` service): `test_<worker>_<pid>_tpl` (template, nobody connects) and `test_<worker>_<pid>` (cloned from it). The template is migrated once by `app.common.migrate.migrate()` with `db/migrations/` (never a hand-written schema). Runner tests use a temp migrations dir with numbers `9xx` on `db_commit`.
- `db`: async `psycopg.AsyncConnection` inside one transaction, rolled back after the test. Async tests: `pytestmark = pytest.mark.anyio` (backend asyncio; no pytest-asyncio).
- `db_commit`: URL (conninfo string) of a fresh database cloned from the template and dropped after the test; for code that commits, opens its own connections/pool or uses `LISTEN/NOTIFY`.
- `snapshot(name, text)`: compares with `tests/snapshots/<name>.txt`; a missing file fails; `UPDATE_SNAPSHOTS=1` rewrites.
- The working database is never touched; temp databases are dropped `WITH (FORCE)`.
- `pytest -n auto` is capped at 4 workers by `PYTEST_XDIST_AUTO_NUM_WORKERS` in the `dev` service (postgres `max_connections=20`).

| Module | Tests |
|---|---|
| `tests/conftest.py` fixtures | `tests/test_conftest.py` |
| `app/common/` (config, db, migrate) | `tests/test_migrate.py` |
| `db/migrations/`, `app/common/state.py` | `tests/test_schema.py` |
| `app/common/` (`refs.py`, `cursor.py`, `dates.py`, `errors.py`) | `tests/test_refs.py` |
| `app/collector/tg.py` (request wrapper, whitelist guard) | `tests/test_tg.py` |
| `app/collector/normalize.py` (Message -> Post), `app/collector/login.py` | `tests/test_normalize.py` |
| `app/collector/store.py` (posts upsert, channel progress/errors/usernames, `last_pass`), `002_collector.sql` | `tests/test_store.py` |
| `app/collector/poll.py` (poll loop, `python -m app.collector`) | `tests/test_poll.py` |
| `app/collector/health.py` (healthcheck, `pass_stale_min`) | `tests/test_collector_health.py` |
| `app/collector/joins.py` (identify, join limits, history, leave archived) | `tests/test_joins.py` |
| `app/common/targets.py` (target parser, `add_target`), `app/cli/import_channels.py` (CSV import, `ops/import-channels.sh`) | `tests/test_import_channels.py` |
| `app/collector/ads.py`, `app/collector/dedup.py` (`is_ad`, `dup_of` via `upsert_posts`) | `tests/test_ads_dedup.py` |
| `app/collector/recheck.py` (edits, deletions, views; `last_recheck_at`) | `tests/test_recheck.py` |
| `app/collector/` (other modules) | — |
| `app/mcp/server.py` (instructions, `/healthz`) | `tests/test_mcp_server.py` |
| `app/mcp/server.py` HTTP transport (`/mcp`, lifespan pool) | `tests/test_mcp_http.py` |
| `app/mcp/calllog.py`, `app/mcp/tools/diag.py` (`echo`), tool registration (exact set: 11 tools + `echo` until 1.12, annotations, every tool logged) | `tests/test_mcp_transport.py` |
| `app/mcp/tools/status.py` (snapshots `status_*`) | `tests/test_status.py` |
| `app/mcp/tools/fetch_new.py` (selection, pages, cursor, channel lines with the forecasts line, albums, duplicates, resonance; snapshot `fetch_new_page`) | `tests/test_fetch_new.py` |
| `app/mcp/tools/mark_read.py` (cursor / `before_date` marks, forward only, count, digest, call log) | `tests/test_mark_read.py` |
| `app/mcp/tools/posts.py` (`get_posts`, `channel_posts`: snapshots `get_posts`, `channel_posts_page`, pages, period, errors) | `tests/test_posts.py` |
| `app/mcp/tools/search.py` (`search`: snapshot `search`, phrase, minus, OR, fuzzy fill-up, no ads, filters, offset pages, errors) | `tests/test_search.py` |
| `app/mcp/tools/channels.py` (`channels`: snapshot `channels_list`, add via `targets.add_target`, queue / join limit, NOTIFY at commit, status moves, groups, side, errors, invite never in output or `tool_calls`) | `tests/test_channels_tool.py` |
| `app/mcp/` reading tools (others) | — |
| `app/mcp/memory_common.py` (`norm_topic`, virtual topics, topic / dossier sizes, forecast score, `forecast_heads`), `003_memory.sql` (unique indexes) | `tests/test_memory_common.py` |
| `app/mcp/tools/memory_read.py` (`memory_read`: snapshots `memory_read`, `memory_read_topics`, card full / head / none with version and the forecasts line, index, topics (summary line with its id; summary hides older entries, not shifts; revoked rows), virtual topics, forecasts open / all with score, digests, `page_chars` budget and `left` line, errors) | `tests/test_memory_read.py` |
| `app/mcp/tools/remember.py` (`remember` entry / shift / note / forecast / outcome: snapshots `remember`, `remember_forecasts`, a line per item, every error code, similar topic / `new_topic`, `topic_full`, repeats, post-day dates, warnings, `page_chars`, outcome closes only an open forecast and updates the overdue and head lines; texts out of `tool_calls`: `tests/test_mcp_transport.py`) | `tests/test_remember.py` |
| `app/mcp/tools/memory_rewrite.py` (`memory_rewrite` kind=card: snapshot `memory_rewrite`, first write without version, head kept when left out, `version_conflict`, history by the trigger, `lost refs`, `too_long` at `card_max` / `head_max`, `bad_args`; kind=topic: snapshot `memory_rewrite_topic`, summary row with `covers_until`, old rows kept, shifts and forecasts still read, `lost refs` against the visible topic, `_global`, `topic_max`, repeat, errors; texts out of `tool_calls`: `tests/test_mcp_transport.py`) | `tests/test_memory_rewrite.py` |
| `app/mcp/` memory tools (others) | — |
| `app/mcp/tools/guide.py` (`guide`: sections of the file, `state.guide` override, snapshots `guide_all`, `guide_all_left`, `all` within `page_chars` with the `left` line, cut, errors), `app/cli/guide.py` (`ops/guide.sh` set / show / clear, section check, class name only) | `tests/test_guide.py` |
| `app/cli/memory.py` (`ops/memory.sh`: card-history, card-restore with the trigger, summary-revoke, topic-merge with repeats and summaries, Markdown export, one transaction, errors, class name only) | `tests/test_cli_memory.py` |
| `app/mcp/formatters.py` (snapshots), `app/mcp/errors.py` | `tests/test_formatters.py` |
| `ops/`, docs | — |

## Fake samples
- Telethon (`tests/fakes.py`, sample `tests/test_tg.py`): `FakeClient(messages={channel_id: [message(channel_id, msg_id, text, **fields)]})` is awaited like `TelegramClient`; `GetHistoryRequest` answers from the fixtures in Telegram order (newest first, `offset_id`/`add_offset`/`limit`/`min_id`/`max_id`) as an object with `.messages`; `channels.GetMessagesRequest` answers the asked ids in order, missing ones as `MessageEmpty` (= deleted); other requests → `client.handlers["XRequest"] = fn(request)`; `client.floods = [10, 31]` raises `FloodWaitError` on the next calls; `client.calls` / `client.names` log every request. `message()` builds a real Telethon `Message` offline, `tg_channel(tg_id, username, left=)` a `Channel` for `.chats` answers (sample handlers: class `Telegram` in `tests/test_joins.py`). Time: `FakeClock` → `Tg.create(client, pool, sleep=clock.sleep, clock=clock, now=lambda: NOW)`; `clock.sleeps` records waits, `clock.t += x` simulates work. `pool` = `make_pool(db_commit)` (`flood_until` is committed).
- MCP tools are tested as plain functions against the test DB; transport is tested once (`tests/test_mcp_transport.py`: tool set, one call of every tool, `echo`). A new tool → add it to `test_tools_and_annotations` and `EVERY_TOOL` there and to the `tools/list` set in `tests/test_mcp_http.py`.
- MCP over HTTP (`tests/test_mcp_http.py`): fixture `client` = `TestClient(build_app(), follow_redirects=False)` on `db_commit`; `rpc()` POSTs JSON-RPC with `Accept: application/json, text/event-stream` and `MCP-Protocol-Version` from `initialize`. Parallel calls: `ThreadPoolExecutor` on one `TestClient`. A GET accepting `text/event-stream` opens an endless SSE stream and blocks `TestClient`: send `Accept: application/json`.
- MCP through `Client(mcp)`: set `DATABASE_URL` to `db_commit` first (fixture `mcp_db` in `tests/test_mcp_transport.py`), read `tool_calls` with `app.common.db.connect(db_commit)`. `logged` alone: `async with make_pool(db_commit)` + `monkeypatch.setattr(server, "_pool", pool)`.

## Invariants
- Schema via migrations only. No network, no real Telegram, no server.
- Response formats: snapshot files in `tests/snapshots/`; update the snapshot only together with the concept section.

## Traps
- Code with its own pool or `LISTEN` misses the rolled-back fixture: use the committing fixture and clean up.
- Times: store UTC, assert displayed times in Asia/Tbilisi.
- HTTP routes: `with TestClient(build_app())` (Starlette; `httpx2` comes with `mcp`) runs the lifespan; set `DATABASE_URL` to `db_commit` first and build a new app per test (a session manager runs once).
