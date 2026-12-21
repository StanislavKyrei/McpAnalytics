# app/common — shared helpers for the collector, the MCP server and the CLI

## Purpose
Config, DB connections, migration runner, `state` access, channel target parser, ref / cursor / date helpers, `ToolError`. Imports nothing from `app/collector`, `app/mcp`, `app/cli` and no Telethon; holds no tool or collector logic.

## Files
- `config.py` — `Config` (frozen; secrets out of `repr`), `load(env)`: `DATABASE_URL` required, empty values count as unset.
- `db.py` — `make_pool` (closed pool, `POOL_MIN` 1, `POOL_MAX` 4, dead connections replaced on hand-out, N41), `connect` (one connection outside the pool).
- `migrate.py` — `files`, `pending`, `migrate` (advisory lock 7301); run on `mcp` start and by `python -m app.common.migrate`.
- `state.py` — `DEFAULTS` (every key), `get_state`, `set_state`, `get_page_chars` (the one reader of `page_chars`; below `PAGE_MIN` 2000 → `server_error`, N34).
- `targets.py` — `parse`, `invite_hash`, `add_target`, `NOTIFY`: channel input for `channels add` and the CSV import.
- `refs.py` — `ref_of`, `find_refs`, `resolve_ref`, `resolve_channel`, `GLOBAL`.
- `cursor.py` — `encode_cursor`, `read_cursor` (checks the kind), `decode_cursor` (marks only).
- `dates.py` — `local_tz`, `parse_local`, `show`, `show_short`, `show_day`.
- `errors.py` — `ToolError`, `CODES`, `trace(e)` (class name + frames, no exception text).

## Contracts
- Ref (`username/N`, `c/<tg_id>/N`) and cursor formats (module docstrings) live in memory rows and open chats: old forms keep parsing (a cursor without `p`; one without `k` is of either kind with no filter, N29). Recipe 4.
- `CODES` = the concept code list (`tests/test_schema.py` `test_codes_match_concept`); `ToolError` with another code raises `ValueError`. The error line `ERROR <code>: <what>. <todo>.` is built only here (`echo` excepted).
- `DEFAULTS` = the concept «`state` keys» list (`test_defaults_cover_concept_keys`). Meanings, readers and writers: `docs/architecture/database.md` «`state` keys». Code writes only `flood_until`, `join_flood_until`, `last_pass`, `last_recheck_at`, `guide`, `backup_pulled_at`, `oauth_login_until`, `legacy_enabled`, `legacy_until`; tunables change by hand SQL.
- `NOTIFY` (`channel_changed`) = `app/collector/poll.py` `CHANNEL`; lock 7301 here, 7302 is `poll.LOCK_ID`; the collector starts only when `pending()` is empty.
- Connections: `POOL_MAX` per process (mcp, collector) + the collector's `LISTEN` + test workers fit postgres `max_connections=20`.
- Hard rules here: secrets never in `repr` (2); `parse`, `resolve_ref`, `resolve_channel` never echo unparsed input (3); `add_target` finds by `lower(username)` or invite hash, keeps status and `history_days`, only adds groups, a concurrent add counts as known (6, N23); one transaction per migration file (7); `dates` shows `state.timezone`, returns UTC, a naive datetime is UTC (9).

## Traps
- `get_state`: an unknown key without a row → `KeyError`; a row wins over the default; keys defaulting to `None` (`flood_until`, `join_flood_until`, `last_pass`, `last_recheck_at`, `backup_pulled_at`, `guide`, `oauth_login_until`, `legacy_until`) need a `None` check; times come back as ISO strings.
- `get_state` / `set_state` never commit: inside a failed `logged` call the write rolls back.
- `add_target` sends no `NOTIFY`: the caller runs `NOTIFY` in its transaction (delivered at commit).
- `migrate.files` silently skips `.sql` files not named `NNN_name.sql`; a duplicate number raises `ValueError`.
- `app/mcp/calllog.py` keeps a channel arg in `tool_calls` only if `parse` sees a username; `REF` is built on `USERNAME`: widening `USERNAME` changes logging and refs.
- `make_pool` returns a closed pool (`async with` or `open()`); without `url` it reads the env.

## Tests
`tests/test_refs.py`, `test_schema.py`, `test_migrate.py`, `test_import_channels.py` (sample `test_parse_rejects_without_echo`); a contract change → full suite.

## Known issues
- A1 `page_chars` 40 000 not checked against the real chat limit.
- A3 default page sizes give ~9 `full` pages a day.
