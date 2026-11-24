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
| `app/common/` (ref, cursor, dates) | — |
| `app/collector/` | — |
| `app/mcp/server.py` (instructions, `/healthz`) | `tests/test_mcp_server.py` |
| `app/mcp/calllog.py`, `app/mcp/tools/diag.py`, tool registration | `tests/test_mcp_diag.py` |
| `app/mcp/` reading tools | — |
| `app/mcp/` memory tools | — |
| `app/mcp/formatters.py` (snapshots) | — |
| `ops/`, docs | — |

## Fake samples
- Telethon: a `FakeClient` returning normalized message objects from fixtures; FloodWait raised on demand — sample to be named here after item 2.
- MCP tools are tested as plain functions against the test DB; transport is tested once (`ping`, `echo`).
- MCP through `Client(mcp)`: set `DATABASE_URL` to `db_commit` first (fixture `mcp_db` in `tests/test_mcp_diag.py`), read `tool_calls` with `app.common.db.connect(db_commit)`. `logged` alone: `async with make_pool(db_commit)` + `monkeypatch.setattr(server, "_pool", pool)`.

## Invariants
- Schema via migrations only. No network, no real Telegram, no server.
- Response formats: snapshot files in `tests/snapshots/`; update the snapshot only together with the concept section.

## Traps
- Code with its own pool or `LISTEN` misses the rolled-back fixture: use the committing fixture and clean up.
- Times: store UTC, assert displayed times in Asia/Tbilisi.
- HTTP routes: `with TestClient(build_app())` (Starlette; `httpx2` comes with `mcp`) runs the lifespan; set `DATABASE_URL` to `db_commit` first and build a new app per test (a session manager runs once).
