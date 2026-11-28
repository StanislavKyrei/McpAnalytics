# app/common — shared helpers for the collector, the MCP server and the CLI

## Purpose
Config, DB connections, migration runner, `state` access, channel target parser, ref / cursor / date helpers and `ToolError`. Imports nothing from `app/collector`, `app/mcp`, `app/cli` and no Telethon; holds no tool or collector logic.

## Files
- `config.py` — `Config` (frozen; `database_url`, `tg_api_hash`, `healthcheck_url` out of `repr`), `load(env)`: `DATABASE_URL` required, empty values count as unset.
- `db.py` — `make_pool` (closed pool, `POOL_MIN` 1, `POOL_MAX` 4, `check=check_connection`: a connection killed by a DB restart is replaced before hand-out, N41), `connect` (one connection outside the pool: migrations, `LISTEN`, CLI, healthcheck).
- `migrate.py` — `files`, `pending` (read-only), `migrate` (`LOCK_ID` 7301, `CREATE_TABLE` for `schema_migrations`); run by `app/mcp/__main__.py` and `python -m app.common.migrate`.
- `state.py` — `DEFAULTS` (every key), `get_state`, `set_state`; `PAGE_MIN` (2000, a check of `page_chars`, not a key) and `get_page_chars` (the one reader of `page_chars`: below `PAGE_MIN` → `ToolError(server_error)`, N34).
- `targets.py` — `Target`, `parse`, `invite_hash`, `add_target`; SQL `FIND`, `ADD`, `SET_SIDE`, `ADD_GROUP`; `NOTIFY`; regexes `LINK`, `USERNAME`, `HASH`.
- `refs.py` — `ref_of`, `find_refs`, `resolve_ref`, `resolve_channel`; `GLOBAL` (`_global` → `None`); `BY_USERNAME` (current username, then `old_usernames`).
- `cursor.py` — `encode_cursor(marks, page, kind, group, channels)`, `read_cursor(cursor, kind)` → `Cursor` (marks, page, kind, group, channels; refuses the other kind: `WRONG_KIND`), `decode_cursor` (marks only, no kind check); keys `PAGE`, `KIND`, `GROUP`, `CHANNELS`.
- `dates.py` — `local_tz` (`state.timezone`), `parse_local`, `show`, `show_short`, `show_day`.
- `errors.py` — `ToolError`, `CODES`; re-exported by `app/mcp/errors.py`, also used by `app/cli/memory.py`. `trace(e)`: class name + `traceback.format_tb` frames, no exception text or chained causes (crash logs: `app/collector/__main__.py`).

## Contracts
- Ref format (`username/N`, `c/<tg_id>/N`) and cursor format (module docstrings) are kept in memory rows and open chats: old forms must keep parsing (a cursor without `p` is accepted; one without `k`, issued before P5, is of either kind and has no filter, N29). Concept «MCP-сервер» → «Общие правила».
- `CODES` = the concept code list; `ToolError` with another code raises `ValueError`. `server_error` = a server fault the user fixes (`page_chars` below `PAGE_MIN`).
- `DEFAULTS` = the concept key list (`tests/test_schema.py` `test_defaults_cover_concept_keys`); meanings: `docs/architecture/database.md` «`state` keys».
- `NOTIFY` (`channel_changed`) = `app/collector/poll.py` `CHANNEL`; lock 7301 here, 7302 is `poll.LOCK_ID`; the collector starts only when `pending()` is empty.
- Connections: `POOL_MAX` per process (mcp, collector) + collector `LISTEN` + test workers must fit postgres `max_connections=20` (`docker-compose.yml`).
- `state` readers (r) and writers (w); only `flood_until`, `join_flood_until`, `last_pass`, `last_recheck_at`, `guide`, `backup_pulled_at` are written by code, tunables only by hand SQL:
  - collector: `tg.py` `Tg.create` r `request_gap_s`, `flood_wait_max_s`, `flood_extra_s`, `flood_retries`, `flood_until`, `join_flood_until`, w (`_stop`) `flood_until`, `join_flood_until`; `poll.py` r `poll_minutes`, `batch_size`; `joins.py` r `history_days`, `batch_size`, `join_per_pass`, `join_per_day`, `resolve_per_pass`, `recheck_hours` (pending join requests, N24); `recheck.py` r `recheck_hours`, `recheck_days`, r/w `last_recheck_at`; `dedup.py` r `dup_window_days`, `dup_similarity`; `store.py` `write_last_pass` w `last_pass`; `health.py` r `last_pass`, `pass_stale_min`.
  - mcp: `page_chars` (via `get_page_chars`) — `status`, `fetch_new`, `posts`, `search`, `channels`, `memory_read`, `remember`, `guide`; `mode_chars` — `fetch_new`, `posts`, `status`; `part_chars`, `parts_max` — `status`; `page_per_channel` — `fetch_new`; `join_per_day` — `channels`, `status`; `join_per_pass` — `channels`; `join_flood_until` (r only) — `channels`, `status`; `status` r `last_pass`, `flood_until`, `backup_pulled_at`, `pass_stale_min`, `gap_days`, `topic_soft`, `dossier_channel_max`; `memory_read` r `topic_soft`, `dossier_channel_max`, `topic_similar`; `remember` `_limits` r `entry_max`, `ref_entries_max`, `topic_similar`, `topic_soft`, `topic_max`, `dossier_warn`, `dossier_channel_max`; `memory_rewrite` r `card_max`, `head_max`, `topic_max`; `memory_common.py` `forecast_scores` r `forecast_min`; `tools/guide.py` r `guide`.
  - `dates.local_tz` r `timezone`; `app/cli/guide.py` r/w/delete `guide`; `app/cli/memory.py` r `topic_soft`, `dossier_channel_max`; `ops/pull-backup.sh` w `backup_pulled_at` (`psql`).

## Invariants
- Hard rule 2: secrets never in `repr` (`Config` fields, `Target.invite`).
- Hard rule 3: invite text never in errors — `parse` raises `ValueError(BAD)` without the input; `resolve_ref` / `resolve_channel` never echo unparsed input.
- Hard rule 6: `add_target` finds by `lower(username)` or invite hash, keeps status and `history_days` (written only to a new row; the CSV import passes none), only adds groups; a row a concurrent add commits between `FIND` and `ADD` counts as known (`ADD … ON CONFLICT DO NOTHING`, then `FIND` again; N23); `migrate` records each version once.
- Hard rule 7: `migrate` runs each file in its own transaction; a failing file rolls back whole, earlier ones stay.
- Hard rule 9: `dates` parses and shows `state.timezone`, returns UTC; a naive datetime counts as UTC.
- MCP tool error line `ERROR <code>: <what>. <todo>.` is built only by `ToolError` (`app/mcp/tools/diag.py` `echo` writes its own).

## How to change
- `state` key: `DEFAULTS` + reader with `get_state`; sample test `tests/test_schema.py` `test_state_defaults_and_set`; recipe 2.
- Ref / cursor / dates / error code: sample `resolve_channel` + `tests/test_refs.py` `test_resolve_channel_by_name`; formats — recipe 4; new code — recipe 3.
- Targets: `parse` + `tests/test_import_channels.py` `test_parse_rejects_without_echo`. Migrate, config, pool: `tests/test_migrate.py`.
- Run `tests/test_refs.py`, `tests/test_schema.py`, `tests/test_migrate.py`, `tests/test_import_channels.py`; a contract change → full suite.

## Traps
- `get_state`: unknown key without a row → `KeyError`; a row wins over the default; keys defaulting to `None` (`flood_until`, `join_flood_until`, `last_pass`, `last_recheck_at`, `backup_pulled_at`, `guide`) need a `None` check; times come back as ISO strings.
- `get_state` / `set_state` never commit: inside a failed `logged` call the write is rolled back.
- `add_target` sends no `NOTIFY`: the caller executes `NOTIFY` in its transaction (delivered at commit).
- `migrate.files` silently skips `.sql` files not named `NNN_name.sql`; a duplicate number raises `ValueError`.
- `app/mcp/calllog.py` keeps a channel arg in `tool_calls` only if `parse` sees a username; `REF` is built on `USERNAME`. Widening `USERNAME` changes logging and refs.
- `make_pool` returns a closed pool (`async with` or `open()`); without `url` it calls `load()` and reads the env.

## Known issues
- A1 `page_chars` 40 000 not checked against the real chat limit
- A3 default page sizes give ~9 `full` pages a day
