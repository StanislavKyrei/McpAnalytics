# app/mcp — MCP server: transport, call log, formats and the 11 tools for Claude chat

## Purpose
`python -m app.mcp` (container `mcp`): reads posts and memory, writes only read marks, digests, memory rows and channel fields. Never talks to Telegram, never deletes a channel or memory row; dangerous actions are `ops/` scripts. Details: `docs/architecture/` `mcp-tools.md`, `memory.md`, `guide.md`.

## Files
- `server.py` — `mcp` (`MCPServer`, `INSTRUCTIONS`), `lifespan` + `pool()` (one `make_pool`), `mcp.add_tool(logged("<name>")(fn), annotations=…, structured_output=False)` with `READ_ONLY`, `WRITES`, `CHANNEL_ADMIN`; `healthz` (`HEALTHZ_TIMEOUT_S`); `build_app` (stateless JSON). `__main__.py`: `migrate()`, then uvicorn on `PORT` without access log.
- `calllog.py` — `logged`, `strip_texts` (drops `TEXT_KEYS`, a `target` that is not a username → `HIDDEN`), `_insert`. `errors.py` — `tool_errors`, re-exports `ToolError`, `CODES`.
- `formatters.py` — pure, no DB: `post_head`, `post_block`, `post_text`, `cut`, `media_of`, `count`, `spaced`, `page_header`, `Page` (budget `state.page_chars`), `ok`, `SEP`.
- `memory_common.py` — `norm_topic`, `FORECASTS`/`SHIFTS` + `virtual_topic`, `topic_sizes` (`_SIZES`), `dossier_size`, `forecast_scores`, `score_text`, `forecast_heads`.
- `tools/guide.py` `guide` — `source` (`state.guide`, else `FILE` = `guide.md`), `split` by `HEADING`, `SECTIONS`, `render`, `TAIL`.
- `tools/status.py` `status` — `render`; SQL `UNREAD`, `ERRORS`, `OVERDUE`, `TOPIC_SIZES`; shared `READER`, `NAME`, `POST_KEY`, `DUP_HIDDEN`; `BACKUP_REMIND_DAYS`.
- `tools/fetch_new.py` `fetch_new` — `render`, `_selected`, `_channels`, `_info` (resonance: `MEDIAN_SPAN`, `FRESH_AGE`), `_links`, `_block`; SQL `FRESH`, `INFO`, `LINKS`.
- `tools/mark_read.py` `mark_read` — `ADVANCE` (forward-only `read_state` upsert + count), `_save_digest`.
- `tools/posts.py` `get_posts`, `channel_posts` — `render_channel`; SQL `GET`, `ALSO`, `PERIOD`; `REFS_MAX`, `MIN_BLOCK`.
- `tools/search.py` `search` — `render`, `_fuzzy_terms`; SQL `SEARCH`, `HEADLINE`; `FUZZY_BELOW`, `FRESH_DAYS`.
- `tools/memory_read.py` `memory_read` — `render`, `_card`, `_index`, `_topic`, `_shifts`, `_forecasts`, `_digest`; SQL `NAMES`, `CARDS`, `TOPIC_ROWS`; `CHANNELS_MAX`.
- `tools/remember.py` `remember` — `save` → `_item` → `_dossier` / `_forecast` / `_outcome`; `_post`, `_topic`, `_limits`; `FIELDS`, `ITEMS_MAX`, `STATEMENT_MAX`.
- `tools/memory_rewrite.py` `memory_rewrite` — `rewrite` → `_card` (version check, `_lost` refs) / `_topic` (new summary row); `FIELDS`, `SHORTEN`.
- `tools/channels.py` `channels` — `ACTIONS`, `MOVES`, `STATUSES`, `_list`, `_add` (`add_target` + `NOTIFY`), `_move`, `_queued`. `tools/diag.py` `echo` — `ECHO_MAX`; diagnostics until P1 1.12, builds its `ERROR` line by hand.

## Contracts
- Tool set, names, arguments and annotations: `tests/test_mcp_transport.py` `test_tools_and_annotations`, `EVERY_TOOL`; `tests/test_mcp_http.py` `test_initialize_list_call`. Docstring = tool description; `INSTRUCTIONS` = concept block (`tests/test_mcp_server.py` `test_instructions_match_concept`).
- Answers = `tests/snapshots/*.txt` + concept «MCP-сервер» examples. Ref / cursor formats, `CODES`: `app/common/CLAUDE.md`; `limit` is in `CODES`, no tool raises it.
- Unread rule (`READER`, albums once by `POST_KEY`, no ads, deleted or `DUP_HIDDEN`) is one for `status`, `fetch_new`, `mark_read`, `channels`.
- `SECTIONS` = the `## ` sections of `guide.md`; `app/cli/guide.py` refuses a `state.guide` with others. `/healthz` is the `mcp` Docker healthcheck.

## Invariants
- Hard rule 4: no Telegram import; writes only in `mark_read`, `remember`, `memory_rewrite`, `channels` (`DROP_GROUPS` is the one `DELETE`: `set_groups` replace). Hard rule 5: `remember._post` (`ref_wrong_channel`); a `note` goes only to `_global`.
- Hard rule 6: `ADVANCE` moves only forward; `memory_rewrite._card` checks `version`; repeated `remember` items, digests and summaries write nothing.
- Hard rule 8: reading tools, `remember`, `channels` stay within `page_chars` by `Page` or `cut`; `mark_read`, `memory_rewrite` answer short `OK` lines; `echo` excepted. Hard rule 9: dates only via `app/common/dates.py`.
- Every call → `tool_calls` by `logged` with `strip_texts` (no texts, invites → `hidden`); the SDK hides exception text (`test_exception_text_hidden`).

## How to change
- Tool or argument: recipe 3; sample `status` + `tests/test_status.py` `test_full_snapshot`; register in `server.py`, add to `test_tools_and_annotations`, `EVERY_TOOL` and the `tools/list` set in `tests/test_mcp_http.py`; `guide.md` sections. Run the tool's file (`tests/CLAUDE.md`) + `tests/test_mcp_transport.py`.
- Format: recipe 4; sample `post_head` + `tests/test_formatters.py` `test_post_head_snapshot`; `UPDATE_SNAPSHOTS=1` only with the concept section. Memory: recipe 7; `_dossier` + `tests/test_remember.py` `test_item_errors`. Shared fragments, `formatters`, `memory_common` → full suite.

## Traps
- Order is `logged(name)(tool_errors(fn))`: a `ToolError` is an answer, so the call commits (writes before the raise stay) with `ok=false`; another exception rolls back and logs `ok=false`. Validate before writing.
- `logged` imports `server.pool` late (circular) and drops `conn` from the schema via `__signature__`; calls the SDK rejects are not logged. Without `structured_output=False` every answer goes out twice.
- Private helpers cross modules: `fetch_new._selected` (`mark_read`, `search`), `_Channel`, `_Post`, `_info`, `_links`, `_block` (`posts`); `posts.MIN_BLOCK` (`search`); `memory_read.TOPIC_ROWS` (`memory_rewrite`); `app/cli/memory.py` uses `memory_read` `CARDS`, `NAMES`, `_card`, `_index`, `_topic`, `_forecasts`; `app/cli/guide.py` uses `split`, `source`.
- `NAME`, `POST_KEY`, `DUP_HIDDEN` are pasted by f-string and need aliases `c`, `p`. Topic live size exists twice: `status.TOPIC_SIZES` and `memory_common._SIZES` — change both.
- Tools pass the current UTC time to `render` / `save`; tests call those with a fixed `now`. A deploy keeps `state.guide`: an edited `guide.md` is served after `ops/guide.sh clear`.

## Known issues
- A1 `page_chars` and claude.ai transport never checked live
- A3 ~600 posts a day give ~9 `full` pages
- A4 `SEARCH` CTE `base` is materialized: indexes unused
- A6 `LINKS`, `ALSO` scan `posts`: no index on `dup_of`
- A9 `channels resume` silently marks the channel's unread read
- A11 `paused`/`archived` channels still counted and fetched
- A12 group reading hides duplicates of other groups' originals
- A13 `remember` schema shows items without fields
- A14 `tool_calls.ok` true when `remember` rejects items
- A15 `card_max`/`head_max` above DB `CHECK` break writes
- A16 `status` ignores `unread_warn`; threshold lives in `guide.md`
- A17 refs inside cards and summaries are not checked
- A19 post text can drive `channels` writes without confirmation
- A27 `echo` still registered, ignores `page_chars`
- N3 parallel identical notes or summaries are both written
