# app/cli — Python side of `ops/` scripts: channel import, memory rollback and export, guide override, refetch, OAuth owner and switches

## Purpose
Commands the author runs over SSH: an `ops/*.sh` script calls `docker compose exec -T mcp python -m app.cli.<module>` (`oauth user-create` / `user-reset` without `-T`: getpass needs a tty). They hold what MCP must not do (Hard rule 4): bulk import, card restore, summary revoke, topic merge, export, `state.guide` edits, rewinding the collection point. No Telegram, no MCP call, no `tool_calls` row. Details: `docs/architecture/memory.md` «Rollback and export», `guide.md`, `collector.md` «Refetch», «Channel import».

## Files
- `import_channels.py` — `ops/import-channels.sh`: CSV `target,groups,side` on stdin (sample `ops/channels.example.csv`), every row checked first, then `add_target` per row, `NOTIFY` if any added. No argparse.
- `memory.py` — `ops/memory.sh`: `card-history`, `card-restore`, `summary-revoke`, `topic-merge`, `export`.
- `guide.py` — `ops/guide.sh`: `show`, `set <file>`, `clear` of `state.guide`.
- `refetch.py` — `ops/refetch.sh DAYS`: moves `last_collected_id` of `active` channels back before the window, then `NOTIFY`.
- `oauth.py` — `ops/oauth.sh`: `user-create <login>`, `user-reset`, `open [min]`, `close`, `unlock`, `legacy on|off|until <YYYY-MM-DD>`, reports `clients`, `tokens`, `events`, `revoke-all`, `after-restore` (`docs/architecture/oauth.md` «ops»). Its `users` / `login_attempts` SQL lives in `app/oauth/login.py`, the rest (window, revoke, report queries) in `store.py`.

## Contracts
- Command names and arguments = the `ops/` script headers and the concept «Rollback and export», «Editing the rules». Exit code: 0 done, 1 refused or failed, 2 argparse usage.
- One transaction per command: `run` works inside `async with await connect(url)`, so `Refused` or `ToolError` leaves nothing written.
- `run` signatures (tests call them): `import_channels.run(src, url, out)` (`src` a text stream); `memory.run(argv, url, out)`; `guide.run(argv, url, out, stdin, err)`; `refetch.run(argv, url, out, now)`; `oauth.run(argv, url, out, stdin)`. `main` reads `DATABASE_URL` and prints only `ERROR: … failed (<class name>)` (the URL holds the password).
- CSV: one bad row → `ERROR line N: …`, nothing imported, the target never quoted. A known channel keeps its status, a non-empty `side` replaces, groups are only added (Hard rule 6).
- `guide set` accepts only `SECTIONS` of `app/mcp/tools/guide.py`, each once, nothing before the first `## `.
- `card-restore` writes the old text as `version + 1`; the replaced version goes to `card_history` by the trigger `cards_history_trg`. `summary-revoke` only sets `revoked_at`. `topic-merge` revokes summaries where both topics are read, drops repeat rows, moves the rest (may exceed `ref_entries_max`), deletes the source topic.
- `refetch` never touches `read_state`: posts at or below the mark come back as read; safe to repeat.
- Hard rule 9: times shown via `app/common/dates.py`.
- `oauth.py`: the password (getpass on a tty typed twice, else one stdin line, ≥ `PASSWORD_MIN` 16) is never printed; `user-create` / `user-reset` refuse without `OAUTH_KEY` before reading it and print the `otpauth://` URI and base32 once, after the commit (`run` prints lines only then). Both act on reader 1 (`status.READER`). `legacy` writes `legacy_enabled` and `legacy_until` together; `until D` = the start of D in `state.timezone` as an ISO UTC timestamp with offset (the provider compares it `::timestamptz > now()`).
- `oauth.py` reports: each list is at most `ROWS` (50) rows, then `... N more not shown`. `tokens` shows only the first 8 hex chars of a hash (`store.PREFIX`, cut in SQL: the whole hash never leaves the DB). `events` = the newest rows, failed events of 24 h by `event`, keys with `fails > 0` in `login_attempts` (every admitted attempt; failed `login` events cover only attempts that reached the password check; a row lives about an hour past its window, so these are recent failures, not a 24 h count), refused registrations by `detail` (`auth_method=…`). Stored client texts (`detail`) are printed with non-printable chars as `?`. `revoke-all` = `store.revoke_all` (tokens, unused codes, live pending); `after-restore` = `revoke-all` + `close`, then the legacy state and the last `users.reset_at` (no user → `user-create` hint).

## Traps
- Private imports from `app/mcp` (list in `app/mcp/AGENTS.md` «Traps»): renaming there breaks only the CLI tests.
- Card key 0 = `_global` (`COALESCE(channel_id, 0)`); a channel argument goes through `resolve_channel`, whose `ToolError` line `run` prints as is.
- `card-restore` checks neither `card_max`/`head_max` nor refs (no DB length limit since `005`).
- A deploy keeps `state.guide`: an edited `app/mcp/guide.md` is served only after `ops/guide.sh clear`.
- Tests use the `db` fixture for command functions, `db_commit` for `run`.

## How to change and test
- New memory command: sample `summary_revoke` + `tests/test_cli_memory.py` `test_summary_revoke`; add it to `_parser` and `COMMANDS`, raise `Refused` for a refusal; document it in the `ops/` script header and the concept.
- Error output: `test_main_prints_class_name_only` in `tests/test_cli_memory.py`, `test_cli_refetch.py`, `test_guide.py`, `test_import_channels.py`, `test_cli_oauth.py`.
- Run those five files (`test_cli_oauth.py` too after a change in `app/oauth/login.py`, `secret.py`, `store.py`); a change in `app/mcp/tools/memory_read.py`, `memory_common.py`, `tools/guide.py`, `tools/status.py` or `app/common/targets.py` → run them too.

## Known issues
- A22 `ops/` wrappers are checked only by `bash -n`.
