# tests — pytest, real PostgreSQL 18; Telegram faked; no network

Target conventions; plan item 1 creates `tests/conftest.py`, later subtasks fill the table and samples. Keep this file current: the `/auto` checker picks test files from the table below.

## Entry points (to be created in item 1)
- `tests/conftest.py`: a temporary database per test process, migrated with `db/migrations/` (never a hand-written schema); a per-test fixture that rolls everything back; a fixture with real commits for code that opens its own connections or uses `LISTEN/NOTIFY`.
- The working database is never touched; temp databases are dropped `WITH (FORCE)`.

| Module | Tests |
|---|---|
| `app/common/` (db, migrate, ref, cursor, dates) | — |
| `app/collector/` | — |
| `app/mcp/` reading tools | — |
| `app/mcp/` memory tools | — |
| `app/mcp/formatters.py` (snapshots) | — |
| `ops/`, docs | — |

## Fake samples
- Telethon: a `FakeClient` returning normalized message objects from fixtures; FloodWait raised on demand — sample to be named here after item 2.
- MCP tools are tested as plain functions against the test DB; transport is tested once (`ping`, `echo`).

## Invariants
- Schema via migrations only. No network, no real Telegram, no server.
- Response formats: snapshot files next to their tests; update the snapshot only together with the concept section.

## Traps
- Code with its own pool or `LISTEN` misses the rolled-back fixture: use the committing fixture and clean up.
- Times: store UTC, assert displayed times in Asia/Tbilisi.
