# app/cli — Python side of `ops/` scripts: channel import, memory rollback and export, guide override, refetch

## Purpose
Commands the author runs over SSH: an `ops/*.sh` script calls `docker compose exec -T mcp python -m app.cli.<module>`. They hold the actions MCP must not do (Hard rule 4): bulk import, card restore, summary revoke, topic merge, export, `state.guide` edits, rewinding the collection point (refetch). No Telegram, no MCP call, no `tool_calls` row. Details: `docs/architecture/` `memory.md`, `guide.md`, `collector.md` «Refetch».

## Files
- `import_channels.py` — `ops/import-channels.sh` (CSV on stdin, sample `ops/channels.example.csv`): `read_rows` (every row checked first, `Row`), `run` (`add_target` per row, `NOTIFY` if any added), `main`.
- `memory.py` — `ops/memory.sh`: `card_history`, `card_restore`, `summary_revoke`, `topic_merge`, `export` (`_markdown`, `_file_name`); `_parser`, `COMMANDS`, `run`, `main`, `Refused`; SQL `CARD_NOW`, `HISTORY`, `OLD_CARD`, `RESTORE`, `SUMMARY`, `TOPIC`, `MIXED`, `REVOKE_MIXED`, `DROP_REPEATS`, `WITH_MEMORY`, `USERNAMES`.
- `guide.py` — `ops/guide.sh`: `set` (`check`, `set_guide`), `clear`, `show` (`source` line to stderr); `_parser`, `run`, `main`, `Refused`.
- `refetch.py` — `ops/refetch.sh DAYS`: `rewind(conn, days, now)` (one SQL `REWIND`), `_parser` (`_days`: DAYS ≥ 1), `run`, `main`.

## Contracts
- Command names and arguments = the `ops/` script headers and concept «Память» → «Откат и экспорт», «Скил и проект в claude.ai» → «Правка правил». Exit code: 0 done, 1 refused or failed, 2 argparse usage.
- CSV `target,groups,side`: optional `target` header, groups split by `;`, ≤ 3 columns; one bad row → `ERROR line N: …`, nothing imported. A known channel (`add_target`) keeps its status, a non-empty `side` replaces, groups are only added.
- `guide set` accepts only the `SECTIONS` of `app/mcp/tools/guide.py`, each once, nothing before the first `## ` (`check`); `clear` deletes the `state` row; `show` prints what the `guide` tool serves (`source`).
- `card-restore` writes the old text as `version + 1`; the replaced version goes to `card_history` by the trigger `cards_history_trg`, not by code. `summary-revoke` only sets `revoked_at`.
- `topic-merge`: in channels where both topics are read (`MIXED`) their summaries are revoked; repeats of target rows (same channel, post and text, any `kind`) dropped (`DROP_REPEATS`, else `dossier_ref_text_uq` blocks the move); the rest moved, so a post may end with more than `state.ref_entries_max` rows in the topic (the limit holds only in `remember`); the source topic deleted.
- `refetch DAYS` (DAYS ≥ 1, else argparse exit 2): for each `active` channel the point `n` = newest stored post (deleted included) with `date < now − DAYS`, none → oldest post − 1, no posts → untouched; `UPDATE channels SET last_collected_id = n` only when `n < last_collected_id` (a direct update: `advance_collected` never moves back); any rewound → `NOTIFY`. Output: `rewound <@username|#id>: <old> -> <new>, read up to <read_until_id>` per channel, `N channels rewound`, and with N > 0 `posts at or below the read mark come back as read`. `read_state` is not touched: refetched posts at or below the mark stay read (not in `fetch_new`); the collector re-upserts stored ones (`UPSERT_POST`: text, media, counters; no `edited_at`).
- `export <dir>` = `memory_read` output (full card, index, every topic, all forecasts), unpaged; files `_global.md`, `<username>.md`, `channel-<id>.md`. `ops/memory.sh export` writes inside the container, then `docker compose cp`.

## Invariants
- One transaction per command: `run` does all work inside `async with await connect(url)` — commit on exit, rollback on any exception, so `Refused` (and `ToolError`) leave nothing written.
- No secrets in output (Hard rule 2, 3): `main` prints `ERROR: … failed (<class name>)` only (the URL holds the password); import errors never quote the target (`parse` raises without the input); channels are named by username or `#id`, never by invite.
- Hard rule 6: import reruns add no channels or groups (`add_target`, `ADD_GROUP`); `summary-revoke` again → «already revoked»; `card-restore` of the current version → «nothing changed».
- Hard rule 9: times shown via `local_tz` + `show` (`app/common/dates.py`).

## How to change
- New memory command: sample `summary_revoke` + `tests/test_cli_memory.py` `test_summary_revoke`; add it to `_parser` and `COMMANDS`, raise `Refused` for a refusal; document it in the `ops/` script header and concept «Откат и экспорт». No recipe fits; a `state` key → recipe 2.
- Entry point and error output: sample `main` + `test_main_prints_class_name_only` (in `tests/test_cli_memory.py`, `tests/test_guide.py`, `tests/test_import_channels.py`).
- Import: `tests/test_import_channels.py` `test_bad_rows_import_nothing`; guide: `tests/test_guide.py` `test_cli_set_show_clear`.
- Run those three files and `tests/test_cli_refetch.py`; a change in `app/mcp/tools/memory_read.py`, `app/mcp/memory_common.py`, `app/mcp/tools/guide.py`, `app/mcp/tools/status.py`, `app/collector/poll.py` or `app/common/targets.py` → run them too.

## Traps
- Private imports from `app/mcp`: `memory.py` uses `memory_read` `CARDS`, `NAMES`, `_card`, `_index`, `_topic`, `_forecasts` and `memory_common`; `guide.py` uses `HEADING`, `SECTIONS`, `source`, `split`; both use `formatters` `SEP`, `spaced`; `refetch.py` uses `tools/status` `READER`. Renaming there breaks only the CLI tests.
- Card key 0 = `_global` (`COALESCE(channel_id, 0)` as in `cards_channel_uq`); a channel argument goes through `resolve_channel`, whose `ToolError` line `run` prints as is.
- `card-restore` checks neither `card_max`/`head_max` nor refs: the old text goes back as stored (no DB length limit since `005`).
- A deploy keeps `state.guide`: an edited `app/mcp/guide.md` is served only after `ops/guide.sh clear`.
- `run` takes `url` and `out` (guide also `stdin`, `err`) for tests; `main` reads `DATABASE_URL`. Tests use `db` for command functions, `db_commit` for `run`.

## Known issues
- A22 `ops/` wrappers checked only by `bash -n`, never run live
