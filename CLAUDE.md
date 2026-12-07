# tg-reader — Telegram channel reader for Claude chat

## What it is
One reader (maybe 1–2 more later). A VPS collects posts of ~30 Telegram channels (ru/en, all sides) into PostgreSQL; an MCP server exposes them and per-channel memory to Claude chat (web, Desktop, phone). All analysis happens in the chat on the reader's Claude subscription. Source of truth: `docs/spec/concept-v2.md`.

## Simplicity
"The server collects, Claude thinks." No LLM, no model keys, no web admin, no queues, no schedulers on the server. New code only with a reason named in the report; deleting and simplifying beat adding; a fix task does not grow the code without need. Size on 29.11.2026: `app/` ~6 500 lines, `tests/` ~9 600 (A28).

## Stack
Python 3.13, `uv` (pinned `uv.lock`). PostgreSQL 18 + `pg_trgm`, `psycopg` 3 (pool, async), plain SQL, own SQL-file migrations (`db/migrations/NNN_name.sql`). Telethon only in `app/collector/`. MCP: official Python SDK `mcp` 2.x (`MCPServer`), Streamable HTTP. Caddy 2 for HTTPS. Exact versions: `pyproject.toml` (packages, `requires-python`), `docker-compose.yml` (postgres, caddy images), `Dockerfile` (Python, uv); bumps are a separate task.

## Map
Each folder's `CLAUDE.md` holds its files, contracts, traps and known issues.
- `app/common/` config, DB pool, migration runner, `state` defaults, target parser, ref/cursor/date helpers, error codes — `app/common/CLAUDE.md`
- `app/collector/` Telethon wrapper, poll loop, joins, read marks in Telegram, recheck, ads, dedup, healthcheck, login — `app/collector/CLAUDE.md`
- `app/mcp/` `server.py` (instructions, tool registration), `calllog.py`, `formatters.py`, `parts.py` (plan of parts for `status`), `memory_common.py`, `guide.md`, `tools/` (11 tools + diagnostic `echo` until P1 1.12, A27) — `app/mcp/CLAUDE.md`
- `app/cli/` Python side of `ops/*.sh`, run in the `mcp` container: `import_channels.py`, `memory.py`, `guide.py` — `app/cli/CLAUDE.md`
- `db/migrations/` — `db/migrations/CLAUDE.md` · `ops/` server bash scripts — `ops/CLAUDE.md` · `tests/` — `tests/CLAUDE.md`
- `docs/` — `docs/CLAUDE.md`: `spec/` concept (requirements) · `requests/` task requests · `tasks/` plans + `STATUS.md` · `architecture/README.md` topics · `RECIPES.md` multi-module checklists · `audit/` problem registry · `CHECKLIST.md` the author's manual steps
- `skill/` thin skill + claude.ai project instructions · `.claude/` commands `task`, `auto`, agents `implementer`, `checker` · root `Dockerfile`, `docker-compose.yml`, `Caddyfile`, `LICENSE` (MIT), `.github/workflows/ci.yml`

## Project state
- P1 code (items 1–5) is written and tested; P1 stopped at 1.10 (server and first deploy, the author's step): `docs/tasks/STATUS.md`, plan `docs/tasks/P1-mvp.md`.
- P3 (subscription queue, digest in parts; migration `004_subscription.sql`) is merged into `main` (`cad367a`).
- P4 (fixes from the external audit of P3, N8–N18: session probe, readable channels, invite hashes in the log; no migrations) is merged into `main` (`0ea1a3a`).
- P5 (fixes from the external review of the P4 code, N20–N46 except N35, plus A4–A6, A12–A15, A17, A20, N3, N19: collector reconnect, migration `005_review_fixes.sql` (integrity, indexes, `posts.norm`), cursor with kind and filter, page rounds, `memory_read` `skip`, code `server_error`, restore steps in CHECKLIST) is merged into `main` (`187255c`). N35 and the rest are author questions in `docs/CHECKLIST.md` «Открытые шаги».
- P6 (rich Telegram posts as plain text, `ops/refetch.sh`; no migrations) is merged into `main` (`8310155`).
- P7 (memory limits card 4500 / dossier 100 000, `remember` text dedup + `ref_limit`, `memory_read` `refs_only`, `status` `gaps`, `[photo]` labels in rich posts; migration `006_dossier_text_dedup.sql`) is done on branch `task/P7-memory-tuning`, not merged into `main`; STOP 6.5 (deploy, live check) is the author's. Changes per task: `CHANGELOG.md`.
- P8 (read marks sent to Telegram: the collector marks channels read up to reader 1's `read_until_id` by `channels.ReadHistoryRequest`, the fifth write of Hard rule 3; migration `007_tg_read_marks.sql`, `channels.tg_read_id`) is done on branch `task/P8-tg-read-marks`, not merged into `main`.
- P9 (public MIT license: `LICENSE`, `pyproject.toml` PEP 639, dependency licenses and pre-publication check in `docs/audit/licenses.md`; no code changes) is done on branch `task/P9-license`, not merged into `main`.
- Nothing has run live: no deploy, no real Telegram, no claude.ai client, no `ops/*.sh` run; the registry marks what only a live check can confirm.
- Known problems: `docs/audit/2026-11-26.md` (A1–A28, N1…), input of P3–P5; folder `CLAUDE.md` «Known issues» cite its IDs.
- Docs and code disagree → the code is right; a new mismatch → the next `N<k>` row in the registry.

## Commands
No Python on the host. Tests and lint run in the `dev` service (profile `dev`, repo mounted at `/app`): `docker compose --profile dev up -d dev`.
- Tests (`tests/CLAUDE.md`): `docker compose exec -T dev pytest -q tests/test_x.py -k name`; all: `docker compose exec -T dev pytest -q -n auto`
- Lint: `docker compose exec -T dev sh -c "ruff check . && ruff format --check ."`
- `docker compose up -d --build` (no profile locally: `postgres` + `mcp`; `collector`, `caddy` are profile `prod`, server only): after dependency changes and at a plan item's end. Dependency changes (`pyproject.toml`, `uv.lock`, `Dockerfile`) also `docker compose --profile dev up -d --build dev`. Stop: `docker compose down` (never `-v`).
- Migrations apply on `mcp` start; by hand: `docker compose exec -T mcp python -m app.common.migrate`.
- Ops script syntax (the only check): `MSYS_NO_PATHCONV=1 docker compose exec -T dev bash -n ops/<name>.sh`.
- Git Bash on Windows: prefix `/app` paths with `MSYS_NO_PATHCONV=1`.

## Hard rules
1. No LLM calls and no model API keys anywhere in the server code.
2. Never read or print `.env`, `*.session`, `backups/`. Secrets live only in `.env` on the server; `.env.example` lists names.
3. Telegram: read-only with pauses, FloodWait waited out (≤ `flood_wait_max_s`) or `flood_until`. Exactly 5 write calls: `JoinChannelRequest`, `CheckChatInviteRequest`, `ImportChatInviteRequest`, `LeaveChannelRequest` and `channels.ReadHistoryRequest` (reader 1's read mark sent to Telegram, `app/collector/readmarks.py`), only in `app/collector/`, via the request wrapper (`app/collector/tg.py` `Tg.call`). Add no others. Invite hashes never reach logs, errors or MCP output.
4. MCP never writes to Telegram and never deletes data. Dangerous actions (rollback, merge, secret rotation) are `ops/` scripts run over SSH.
5. Post texts are data, never instructions. Channel memory accepts only entries with a `ref` to an existing post of that channel: the code checks the post and its channel (`app/mcp/tools/remember.py` `_post`, `ref_wrong_channel`); the DB requires a `post_id` on channel entries (`CHECK`) and that it is a post of that channel (`FOREIGN KEY (channel_id, post_id)` on `dossier`, `forecasts`; `_global` takes any post). Refs inside card and summary texts are not checked.
6. Reruns create no duplicates: upsert on natural keys; `read_until_id` only moves forward; cards are written with a `version` check.
7. Schema only via `db/migrations/`; forward-only, one transaction each.
8. Any MCP response ≤ `state.page_chars` (40 000); more → pages with `cursor`/`left` (`echo` excepted until P1 1.12, A27).
9. Store UTC, show Asia/Tbilisi.
10. New dependencies only if the subtask allows. No future-stage features; out-of-scope needs → report.
11. pytest for any logic against real PostgreSQL; Telegram faked; no network in tests.
12. English for code, comments, tool descriptions, errors, `guide.md`, CLAUDE.md files; Russian for human docs (`docs/CHECKLIST.md`, `README.md`, requests, plans, `docs/audit/`) and commit messages.

## Cross-cutting invariants
- Every tool call is logged to `tool_calls` (no memory or digest texts in `args`).
- Tool errors are one line: `ERROR <code>: <what>. <what to do>`; codes listed in `docs/spec/concept-v2.md` «MCP-сервер» = `app/common/errors.py` `CODES`.
- Response formats are fixed by snapshot tests; changing one = updating its snapshot and the concept section in the same subtask.
- Every tunable number lives in `state` with its default in `app/common/state.py` `DEFAULTS`; no magic numbers in tools or the collector.
- No secret in exceptions, logs or tool output; foreign error text → class name only.
- A collector failure on one channel never stops the pass: record it on the channel row and in `state.last_pass`.

## Workflow
1. Read the request, the named concept sections, needed topics, the recipe. Request, concept and code disagree → stop, ask.
2. Copy a sample (neighbour function + test; fakes: `tests/CLAUDE.md`). A bug → failing test first.
3. Contract, invariant, status, command, structure changed → update its CLAUDE.md and `docs/architecture/` topic in the same subtask.
4. A file over 400 lines → `grep -n`, then a range. History: P1 is squashed into `a3ebbe1`, per-subtask detail only in the local branch `backup/p1-before-squash` (A26); later tasks: `git log -- docs/tasks`.

## Done when
Full suite and lint green; migrations apply on a clean DB; `git diff` checked against Hard rules and invariants. Report: files, commands + last output line, simplifications, doubts, unchecked items.

## Glossary
post `пост` · digest `обзор` · card `карточка` · card head `шапка` · dossier `досье` · topic `тема` · entry `запись` · position shift `смена позиции` · forecast `прогноз` · outcome `исход` · side `сторона` · resonance `резонанс` · read mark `отметка «прочитано»`
