# tests — pytest, real PostgreSQL 18; Telegram faked; no network

Keep the table below current: the `/auto` checker and the implementer pick test files of touched modules from it.

## Fixtures (`tests/conftest.py`)
- Run in the `dev` service (root `AGENTS.md` «Commands»); it sets `TEST_ADMIN_URL` and `PYTEST_XDIST_AUTO_NUM_WORKERS=4` (postgres `max_connections=20`).
- Coverage: `pytest-cov` (dev group); `--cov=app --cov-report=term:skip-covered` prints a `TOTAL` line; no threshold; the data file `.coverage` lands in the repo root, git- and docker-ignored.
- Per process / xdist worker a template DB migrated once from `db/migrations/` (never a hand-written schema) and clones of it; the working DB is never touched; temp DBs are dropped `WITH (FORCE)`.
- `db`: an `AsyncConnection` in one transaction, rolled back after the test. Async tests: `pytestmark = pytest.mark.anyio` (no pytest-asyncio).
- `db_commit`: the URL of a fresh clone, for code that commits, opens its own pool or uses `LISTEN/NOTIFY`.
- `small_pages`: `PAGE_MIN` = 0, so a test may set `page_chars` below 2000 (else `server_error`, N34).
- `snapshot(name, text)`: compares with `tests/snapshots/<name>.txt`; a missing file fails; `UPDATE_SNAPSHOTS=1` rewrites (only together with the concept section).

## Modules and test files (all in `tests/`)
| Area | Module → test file |
|---|---|
| fixtures | `conftest.py` → `test_conftest.py` |
| query plans | heavy SQL of `status`, `fetch_new`, `mark_read`, `channels`, `posts`, `search`, `dedup`, `calllog.USED` → `test_query_plans.py` (~12 s: 50 000 posts) |
| `app/common/` | `config.py`, `db.py`, `migrate.py` → `test_migrate.py`; `state.py`, `db/migrations/*.sql`, concept keys and codes → `test_schema.py`; `refs.py`, `cursor.py`, `dates.py`, `errors.py` → `test_refs.py`; `targets.py` → `test_import_channels.py` |
| `app/collector/` Telegram side | `tg.py` (wrapper, whitelist guard) → `test_tg.py`; `normalize.py`, `login.py` → `test_normalize.py`; `joins.py` → `test_joins.py` |
| `app/collector/` pass and DB | `poll.py` → `test_poll.py`; `store.py` → `test_store.py`; `recheck.py` → `test_recheck.py`; `readmarks.py` → `test_readmarks.py`; `ads.py`, `dedup.py` → `test_ads_dedup.py`; `health.py` → `test_collector_health.py`; `__main__.py` → `test_collector_main.py` |
| `app/mcp/` server | `server.py` (instructions vs concept, `/healthz`) → `test_mcp_server.py`; HTTP `/mcp`, lifespan pool → `test_mcp_http.py`; `calllog.py`, `tools/diag.py`, registration and annotations → `test_mcp_transport.py`; `formatters.py`, `errors.py` → `test_formatters.py`; `parts.py` → `test_parts.py` |
| `app/mcp/tools/` reading | `status.py` → `test_status.py`; `fetch_new.py` → `test_fetch_new.py`; `mark_read.py` → `test_mark_read.py`; `posts.py` → `test_posts.py`; `search.py` → `test_search.py`; `channels.py` → `test_channels_tool.py`; `guide.py` → `test_guide.py` |
| `app/mcp/` memory | `memory_common.py` → `test_memory_common.py`; `tools/memory_read.py` → `test_memory_read.py`; `tools/remember.py` → `test_remember.py`; `tools/memory_rewrite.py` → `test_memory_rewrite.py` |
| `app/cli/` | `import_channels.py` → `test_import_channels.py`; `memory.py` → `test_cli_memory.py`; `guide.py` → `test_guide.py`; `refetch.py` → `test_cli_refetch.py`; `oauth.py` (+ `app/oauth/login.py` `add_user`, `reset_user`, `unlock`) → `test_cli_oauth.py` |
| `app/oauth/` | `store.py` → `test_oauth_store.py`; `scopes.py` → `test_oauth_scopes.py`; `config.py`, `provider.py` → `test_oauth_provider.py` (helper `oauth_util.py`); `provider.py` codes and tokens → `test_oauth_tokens.py`; `config.py` Fernet key, `secret.py` → `test_oauth_secret.py`; `login.py` → `test_oauth_login.py`; `pages.py` → `test_oauth_pages.py`; `metadata.py` → `test_oauth_metadata.py`; the full cycle (DCR → authorize → login → consent → token → access → refresh → revoke, any of them) → `test_oauth_flow.py` |
| no tests | `app/mcp/__main__.py`, `ops/`, `ci/`, `Caddyfile` (checked by `ci/static.sh`, `ci/smoke.sh`), docs |

## Fakes and samples
- Telethon: `tests/fakes.py` `FakeClient` (used by `test_tg.py`, `test_poll.py`, `test_joins.py`, `test_recheck.py`, `test_readmarks.py`, `test_normalize.py`, `test_cli_refetch.py`, `test_posts.py` for rich posts). It answers `GetHistoryRequest` (Telegram order, newest first), `channels.GetMessagesRequest` (missing ids as `MessageEmpty`), `GetChannelsRequest` (from `client.channels`), the session probe `users.GetUsersRequest`, `ReadHistoryRequest`; other requests need `client.handlers["XRequest"] = fn`. Floods: `client.floods`, `client.floods_by`; link failures: `disconnect_after`, `connect_fails`; every call is logged in `client.calls`. The docstrings of `fakes.py` hold the details.
- `message()` builds a real Telethon `Message` offline (rich posts via `rich(...)`); `tg_channel()` a `Channel`. Time: `FakeClock` → `Tg.create(client, pool, sleep=clock.sleep, clock=clock, now=…)`. Sample: `test_tg.py`; handler class sample: `Telegram` in `test_joins.py`.
- MCP tools are tested as plain functions; transport once (`test_mcp_transport.py`). A new tool → `test_tools_and_annotations`, `EVERY_TOOL` and the `tools/list` set in `test_mcp_http.py` `test_initialize_list_call`.
- HTTP (`test_mcp_http.py`): `TestClient(build_app(), base_url=BASE_URL)` on `db_commit`, a new app per test; fixture `client` sends a minted token (`mint_token`, `bearer`), `app_client` none, `legacy` patches `config.LEGACY_DIGEST`; send `Accept: application/json` (an SSE GET blocks `TestClient`).
- OAuth HTTP: `tests/oauth_util.py` `make_app(make_pool(db_commit))` (`metadata.routes`, SDK auth routes over `Provider` + `pages.routes`; the app lifespan opens the pool, so use `with TestClient(..., base_url=BASE_URL)`), `register(client, **meta)`, `pkce()`; sample `test_oauth_provider.py`; a code without the pages: `test_oauth_tokens.py` `code_for`.
- CLI `main`: `sys.argv`, `DATABASE_URL` via `monkeypatch`, output via `capsys`; sample `test_main_prints_class_name_only` (`test_guide.py`, `test_cli_memory.py`, `test_cli_refetch.py`, `test_import_channels.py`, `test_cli_oauth.py`).

## Traps
- Code with its own pool or `LISTEN` misses the rolled-back `db`: use `db_commit` and clean up.
- Times: store UTC, assert displayed times in Asia/Tbilisi.
- Three tests parse `docs/concept.md` by anchors (`**\`state\` keys`, `- **Errors**` … `Codes:`, `**Server instructions**`): renaming those lines breaks them.
- The whitelist guard sees only `*Request` names; Telethon client methods would pass it.

## Not covered
Real Telegram semantics (only `FakeClient`), speed on real volume and server-side generic plans, `ops/*.sh` (`bash -n` and shellcheck only), the claude.ai client. Caddy matchers and the prod stack are checked outside pytest by `ci/smoke.sh`. CI (`.github/workflows/ci.yml`): job `static` (`ci/static.sh`), job `test` (lint, this suite with coverage), job `smoke` (`ci/smoke.sh`).

## Known issues
- A2 collector paging semantics defined only by the fake.
- A22 ops scripts checked only by `bash -n` and shellcheck.
- A24 no real Telegram, volume or client tests (Caddy matchers: `ci/smoke.sh`).
- A27 `echo` is part of the tool set the tests fix.
