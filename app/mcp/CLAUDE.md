# app/mcp — MCP server: transport, call log, formats and the 11 tools for Claude chat

## Purpose
`python -m app.mcp` (container `mcp`): reads posts and memory, writes only read marks, digests, memory rows and channel fields. Never talks to Telegram, never deletes a channel or memory row; dangerous actions are `ops/` scripts. Details: `docs/architecture/` `mcp-tools.md`, `memory.md`, `guide.md`.

## Files
- `server.py` — `mcp` (`MCPServer`, `INSTRUCTIONS`), `lifespan` + `pool()` (one `make_pool`), `mcp.add_tool(logged("<name>")(fn), annotations=…, structured_output=False)` with `READ_ONLY`, `WRITES`, `CHANNEL_ADMIN`; `healthz` (`HEALTHZ_TIMEOUT_S`); `build_app` (stateless JSON). `__main__.py`: `migrate()`, then uvicorn on `PORT` without access log.
- `calllog.py` — `logged`, `strip_texts` (drops `TEXT_KEYS` also in nested dicts, a `target` or `targets` element that is not a username → `HIDDEN`, an invite hash in any other string → `<hidden>` by `INVITE_RE` via `_scrub`, recursively), `_insert`. `errors.py` — `tool_errors`, re-exports `ToolError`, `CODES`.
- `formatters.py` — pure, no DB: `post_head`, `post_block`, `post_text`, `cut`, `media_of`, `count`, `spaced`, `page_header`, `Page` (budget `state.page_chars`), `ok`, `SEP`.
- `parts.py` — pure, no DB: the plan of parts for `status` (plan P3 «План»): `layout(channels, mode, part_chars)` → `Part` (chars, labels, ids, alone), `plan_lines(channels, mode, part_chars, max_parts)` (none for one part or nothing unread; «does not fit» lists every mode in `chars` key order); input = `Channel` protocol (`status.Unread` fits); `NO_GROUP`.
- `memory_common.py` — `norm_topic`, `FORECASTS`/`SHIFTS` + `virtual_topic`, `topic_sizes` (`_SIZES`), `dossier_size`, `forecast_scores`, `score_text`, `forecast_heads`.
- `tools/guide.py` `guide` — `source` (`state.guide`, else `FILE` = `guide.md`), `split` by `HEADING`, `SECTIONS`, `render`, `TAIL`.
- `tools/status.py` `status(mode, max_parts)` — `render(conn, now, mode, max_parts)` (`_head`, `_joins`, `_unread`, `parts.plan_lines`, …; `bad_args` for an unknown mode or `max_parts < 1`); `unread_channels` → `Unread` (per channel: posts, ads, groups, estimated `fetch_new` `chars` per mode; `MODES`, layout constants `POST_LINE_CHARS`, `CHANNEL_LINE_CHARS`); SQL `QUEUE_SIZE`, `UNREAD`, `ERRORS`, `OVERDUE`, `TOPIC_SIZES`; shared `READER`, `NAME`, `READABLE`, `POST_KEY`, `DUP_HIDDEN`, `JOINED_24H` (`channels`), join queue `QUEUED` + `REQUESTED` (copy of `app/collector/joins.py` `REQUESTED`, checked by `test_list_queue_waits`); `BACKUP_REMIND_DAYS`.
- `tools/fetch_new.py` `fetch_new` — `render`, `_selected`, `_channels`, `_info` (resonance: `MEDIAN_SPAN`, `FRESH_AGE`), `_links`, `_block`; SQL `FRESH`, `INFO`, `LINKS`.
- `tools/mark_read.py` `mark_read` — `ADVANCE` (forward-only `read_state` upsert + count), `_save_digest`.
- `tools/posts.py` `get_posts`, `channel_posts` — `render_channel`; SQL `GET`, `ALSO`, `PERIOD`; `REFS_MAX`, `MIN_BLOCK`.
- `tools/search.py` `search` — `render`, `_fuzzy_terms`; SQL `SEARCH`, `HEADLINE`; `FUZZY_BELOW`, `FRESH_DAYS`.
- `tools/memory_read.py` `memory_read` — `render`, `_card`, `_index`, `_topic`, `_shifts`, `_forecasts`, `_digest`, `_listed` + `_left` (the `left` line ≤ `TAIL_MAX`, then `… and K more`); SQL `NAMES`, `CARDS`, `TOPIC_ROWS`; `CHANNELS_MAX`, `TAIL_MAX`, `CALL`.
- `tools/remember.py` `remember` — `save` → `_item` → `_dossier` / `_forecast` / `_outcome`; `_post`, `_topic`, `_limits`; `FIELDS`, `ITEMS_MAX`, `STATEMENT_MAX`.
- `tools/memory_rewrite.py` `memory_rewrite` — `rewrite` → `_card` (version check, `_lost` refs) / `_topic` (new summary row); `FIELDS`, `SHORTEN`.
- `tools/channels.py` `channels` — `ACTIONS`, `MOVES` (+ `resume` of a `paused` non-member → `new`), `STATUSES`, `_list(conn, now)` (subscription segment, `_wait`), `_add` / `_add_many` (`targets`, ≤ `TARGETS_MAX`, numbered lines) over `_target` (`add_target`, `history_days` ≤ `HISTORY_DAYS_MAX` only for a new row) + `NOTIFY`, `_move`, `_queued` (`_place`, `_left`; also answered for an `error`/`archived` row resumed while still `member`, which is not in `QUEUED`). `tools/diag.py` `echo` — `ECHO_MAX`; diagnostics until P1 1.12, builds its `ERROR` line by hand.

## Contracts
- Tool set, names, arguments and annotations: `tests/test_mcp_transport.py` `test_tools_and_annotations`, `EVERY_TOOL`; `tests/test_mcp_http.py` `test_initialize_list_call`. Docstring = tool description; `INSTRUCTIONS` = concept block (`tests/test_mcp_server.py` `test_instructions_match_concept`).
- Answers = `tests/snapshots/*.txt` + concept «MCP-сервер» examples. Ref / cursor formats, `CODES`: `app/common/CLAUDE.md`; `limit` is in `CODES`, no tool raises it.
- Unread rule (`READER`, albums once by `POST_KEY`, no ads, deleted or `DUP_HIDDEN`, only `READABLE` channels = `active`/`error`) is one for `status` (`UNREAD`), `fetch_new` (`FRESH` `marks`), `channels list` (`LIST`: `unread 0` otherwise) and `mark_read(before_date)` (`ADVANCE`); `new`/`joining` are left out while history loads (N8), `paused`/`archived` by choice (A11). The `ADVANCE` cursor branch is not filtered (a cursor holds only `fetch_new` channels). The `status` volume estimate mirrors the `fetch_new` page layout: a layout change there → check `tests/test_status.py` `test_volume_matches_fetch_new`.
- `SECTIONS` = the `## ` sections of `guide.md`; `app/cli/guide.py` refuses a `state.guide` with others. `/healthz` is the `mcp` Docker healthcheck.

## Invariants
- Hard rule 4: no Telegram import; writes only in `mark_read`, `remember`, `memory_rewrite`, `channels` (`DROP_GROUPS` is the one `DELETE`: `set_groups` replace). Hard rule 5: `remember._post` (`ref_wrong_channel`); a `note` goes only to `_global`.
- Hard rule 6: `ADVANCE` moves only forward; `memory_rewrite._card` checks `version`; repeated `remember` items, digests and summaries write nothing.
- Hard rule 8: reading tools, `remember`, `channels` stay within `page_chars` by `Page` or `cut`; `mark_read`, `memory_rewrite` answer short `OK` lines; `echo` excepted. Hard rule 9: dates only via `app/common/dates.py`.
- Every call → `tool_calls` by `logged` with `strip_texts` (no texts, invites in `target`/`targets` → `hidden`, an invite hash in any other argument → `<hidden>`; Hard rule 3); the SDK hides exception text from the client, psycopg errors included (`test_exception_text_hidden`, `test_db_error_text_hidden`), but logs the full traceback (N19).

## How to change
- Tool or argument: recipe 3; sample `status` + `tests/test_status.py` `test_full_snapshot`; register in `server.py`, add to `test_tools_and_annotations`, `EVERY_TOOL` and the `tools/list` set in `tests/test_mcp_http.py`; `guide.md` sections. Run the tool's file (`tests/CLAUDE.md`) + `tests/test_mcp_transport.py`.
- Format: recipe 4; sample `post_head` + `tests/test_formatters.py` `test_post_head_snapshot`; `UPDATE_SNAPSHOTS=1` only with the concept section. Memory: recipe 7; `_dossier` + `tests/test_remember.py` `test_item_errors`. Shared fragments, `formatters`, `memory_common` → full suite.

## Traps
- Order is `logged(name)(tool_errors(fn))`: a `ToolError` is an answer, so the call commits (writes before the raise stay) with `ok=false`; another exception rolls back and logs `ok=false`. Validate before writing.
- `logged` imports `server.pool` late (circular) and drops `conn` from the schema via `__signature__`; calls the SDK rejects are not logged. Without `structured_output=False` every answer goes out twice.
- Private helpers cross modules: `fetch_new._selected` (`mark_read`, `search`), `_Channel`, `_Post`, `_info`, `_links`, `_block` (`posts`); `posts.MIN_BLOCK` (`search`); `memory_read.TOPIC_ROWS` (`memory_rewrite`); `status._at`, `_clock`, `JOINED_24H` (`channels`); `app/cli/memory.py` uses `memory_read` `CARDS`, `NAMES`, `_card`, `_index`, `_topic`, `_forecasts`; `app/cli/guide.py` uses `split`, `source`.
- `NAME`, `READABLE`, `POST_KEY`, `DUP_HIDDEN`, `QUEUED` are pasted by f-string and need aliases `c`, `p`. `DUP_HIDDEN` joins its own `channels c` (the original's, `READABLE`) inside its subquery, shadowing the outer `c` on purpose: it may refer only to `p`. It stays a scalar subquery (not `EXISTS`, which the planner may hash over all of `posts`); `FRESH` `fresh` keeps `OFFSET 0` in its `LATERAL` (flattened, the planner reads all of `posts`): `tests/test_query_plans.py`. Topic live size exists twice: `status.TOPIC_SIZES` and `memory_common._SIZES` — change both.
- Tools pass the current UTC time to `render` / `save`; tests call those with a fixed `now`. A deploy keeps `state.guide`: an edited `guide.md` is served after `ops/guide.sh clear`.

## Known issues
- A1 `page_chars` and claude.ai transport never checked live
- A3 ~600 posts a day give ~9 `full` pages
- A12 group reading hides duplicates of other groups' originals
- A13 `remember` schema shows items without fields
- A14 `tool_calls.ok` true when `remember` rejects items
- A19 post text can drive `channels` writes without confirmation
- A27 `echo` still registered, ignores `page_chars`
- N3 parallel identical notes or summaries are both written
- N19 tool exception traceback with DB data in the `mcp` log
- N28 `fetch_new` takes only `page_per_channel` per channel
- N29 cursor keeps no kind or filter: parts mix
- N30 post text can fake post or channel lines
- N31 `xN.N` from views measured on a young post
- N32 album tail after the mark loses caption, first ref
- N33 `status` idle before 1st pass; unidentified queued
- N34 small `page_chars` makes `room` negative
- N35 `status`/`channels`/`remember` cut, not paged
- N36 `memory_read` repeats the same first blocks
- N37 unknown topic shown empty, no similar names
- N38 repeated card write gets `version_conflict`
- N39 DB error in `remember` rolls back the whole batch
- N40 `+HASH`, `tg://join` hashes reach `tool_calls`
