# app/mcp — MCP server: transport, call log, formats and the 11 tools for Claude chat

## Purpose
`python -m app.mcp` (container `mcp`): applies migrations, then serves Streamable HTTP. Reads posts and memory; writes only read marks, digests, memory rows, channel rows and groups. Never talks to Telegram, never deletes a channel or memory row; dangerous actions are `ops/` scripts. Details: `docs/architecture/mcp-tools.md`, `memory.md`, `guide.md`.

## Files
- `server.py` — `INSTRUCTIONS`, `PROVIDER` / `AUTH` (OAuth, `docs/architecture/oauth.md` «Server wiring»), tool registration with `READ_ONLY` / `WRITES` / `CHANNEL_ADMIN`, the pool, `/healthz`, the pages via `custom_route`, `build_app` (auth asserted, metadata routes first). `__main__.py` — migrate, then uvicorn.
- `calllog.py` — `logged` (every call → `tool_calls`, with the token's `client_id`, `subject`; scope and write-limit checks), `_over` + SQL `USED` under `LOCK` (hourly `state.write_limits`), `_writes` (what a call counts), `strip_texts` (texts and invites out of `args`), `ERROR_LINE`. `errors.py` — `tool_errors`.
- `formatters.py` — pure: post head and block, `cut`, `Page` (budget `page_chars`), `ok`.
- `parts.py` — pure: the plan of parts for `status`.
- `memory_common.py` — topic names (`norm_topic`, virtual `FORECASTS` / `SHIFTS`), `topic_sizes`, `similar_titles`, `dossier_size`, forecast scores.
- `guide.md` — the rules Claude reads through `guide` (four `## ` sections).
- `tools/` — one file per tool: `status`, `fetch_new`, `mark_read`, `posts` (`get_posts`, `channel_posts`), `search`, `memory_read`, `remember`, `memory_rewrite`, `channels`, `guide`; `diag.py` `echo` (diagnostic, A27).

## Contracts
- Tool set, arguments, annotations: `tests/test_mcp_transport.py` `test_tools_and_annotations`, `EVERY_TOOL`; `tests/test_mcp_http.py` `test_initialize_list_call`. Docstring = tool description; `INSTRUCTIONS` = the concept block (`tests/test_mcp_server.py` `test_instructions_match_concept`).
- Answers = `tests/snapshots/*.txt` + the concept «MCP server» examples. Ref / cursor formats and `CODES`: `app/common/AGENTS.md`.
- One unread rule (reader 1 `READER`, albums once by `POST_KEY`, no ads, deleted or `DUP_HIDDEN`, only `READABLE` = `active`/`error`) for `status` `UNREAD`, `fetch_new` `FRESH`, `channels` `LIST` and `mark_read` `ADVANCE`. `DUP_HIDDEN` takes the SQL parameter `only` (A12): every query pasting it passes it.
- The `status` volume estimate mirrors the `fetch_new` page layout (`tests/test_status.py` `test_volume_matches_fetch_new`).
- `tools/guide.py` `SECTIONS` = the `## ` sections of `guide.md`; `app/cli/guide.py` refuses a `state.guide` with others.
- Hard rule 4: writes only in `mark_read`, `remember`, `memory_rewrite`, `channels` (`DROP_GROUPS` is the one `DELETE`: `set_groups` replaces the list). Hard rule 5: `remember._post` (`ref_wrong_channel`); a `note` goes only to `_global`.
- Hard rule 6: `ADVANCE` only forward; `memory_rewrite._card` checks `version`; repeated items, digests, cards and summaries write nothing (parallel digest repeats wait on `mark_read.READER_LOCK`); `ref_limit` caps rows per post in a topic (code only).
- Hard rule 8: answers fit `page_chars` by `Page` or `cut`, read only by `state.get_page_chars`; `mark_read`, `memory_rewrite` answer short lines; `echo` excepted.
- Logging: `strip_texts` drops texts, hides invites (Hard rule 3); a tool exception reaches the `mcp` log only as class and frames (`errors.trace`) and the client as `RuntimeError("<name> failed (<Class>)")` without a cause chain (N19).

## Traps
- `/mcp` over HTTP needs a Bearer (OAuth or legacy) and HTTP tests send one (`tests/oauth_util.py` `mint_token`, `bearer`); the in-memory `Client(mcp)` bypasses auth (no token). `custom_route` routes are public: a new one must check access itself.
- `logged` checks the OAuth scope before the tool (`app/oauth/scopes.py` `require_scope`; missing → the `insufficient_scope` line, `ok=false`, the tool does not run); `channels` is skipped there and checks per action right after `action in ACTIONS`: a new tool or action needs its entry in `scopes.TOOLS` / `CHANNELS` (`tests/test_oauth_scopes.py`). The in-memory `Client(mcp)` has no token, so every scope passes.
- Then `logged` checks the hourly write limit (`_over`, `state.write_limits` per token `subject`: the sum of `tool_calls.writes` in the last hour, under a per-subject advisory lock held until the row commits; over → the `limit` line, `ok=false`, the tool does not run; `docs/architecture/oauth.md` «Write limits»). Each row stores `writes` = `_writes` (reads 0, `channels add` its targets, else 1), 0 when the answer is a whole-call `ERROR`; a batch with some item errors counts. No token = no limit; a new write tool needs its `write_limits` key to be limited.
- Order is `logged(name)(tool_errors(fn))`: a `ToolError` is an answer, so the call commits (writes before the raise stay) with `ok=false`; another exception rolls back. Validate before writing. `ok` is false for any `ERROR` line (`ERROR_LINE`, A14).
- `remember.save` runs each item in a savepoint: a `ToolError` or `psycopg.Error` rolls back only that item (`server_error`, N39); a broken connection fails every later item.
- `logged` imports `server.pool` late (circular) and drops `conn` from the schema; without `structured_output=False` every answer goes out twice.
- Private helpers cross modules: `fetch_new._selected` (`mark_read`, `search`), `_Channel`, `_Post`, `_info`, `_links`, `_block` (`posts`); `posts.MIN_BLOCK` (`search`); `memory_read.TOPIC_ROWS` (`memory_rewrite`); `status._at`, `_clock`, `JOINED_24H` (`channels`); `status.READER` (`app/cli/refetch.py`, `app/cli/oauth.py`); `memory_read` `CARDS`, `NAMES`, `_card`, `_index`, `_topic`, `_forecasts` (`app/cli/memory.py`); `tools/guide.py` `HEADING`, `SECTIONS`, `source`, `split` (`app/cli/guide.py`). Renaming one breaks its users.
- `NAME`, `READABLE`, `POST_KEY`, `DUP_HIDDEN`, `QUEUED`, `TO_IDENTIFY` are pasted by f-string and need aliases `c`, `p`; `DUP_HIDDEN` stays a scalar subquery and `FRESH` keeps `OFFSET 0` (`tests/test_query_plans.py`).
- Topic live size has three copies: `status.TOPIC_SIZES`, `memory_common._SIZES`, `memory_read.TOPIC_ROWS`; change all three.
- `status.REQUESTED` copies `app/collector/joins.py` `REQUESTED` (`test_list_queue_waits`).
- Tools pass the current UTC time to `render` / `save`; tests pass a fixed `now`. A deploy keeps `state.guide`: an edited `guide.md` is served after `ops/guide.sh clear`.

## How to change and test
- Tool or argument: recipe 3; sample `status` + `tests/test_status.py` `test_full_snapshot`. Format: recipe 4; sample `post_head` + `tests/test_formatters.py` `test_post_head_snapshot`; `UPDATE_SNAPSHOTS=1` only with the concept section. Memory: recipe 7; `_dossier` + `tests/test_remember.py` `test_item_errors`.
- Run the tool's test file (`tests/AGENTS.md`) and `tests/test_mcp_transport.py`; `formatters`, `memory_common`, shared SQL fragments → full suite.

## Known issues
- A1 `page_chars` and the transport flags not measured against the claude.ai answer limit.
- A3 ~600 posts a day give ~9 `full` pages.
- A19 a post text can drive `channels` writes without confirmation.
- A27 `echo` still registered, ignores `page_chars`.
- N35 `status`, `channels`, `remember` are cut, not paged.
- N49 scopes are hygiene, not a boundary (`channels` is one tool, legacy has all scopes).
