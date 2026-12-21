# Typical changes: what not to forget

Checklists for changes that cross several modules. Each point is a place that is easy to miss; details live in the named folder's `AGENTS.md`, the `docs/architecture/` topic or `docs/concept.md`. `/task` spreads these places over subtasks; the implementer checks them before the report. A change that fits no recipe needs none. A recipe that no longer matches the code is fixed in the same change.

## 1. Table or column
- New file `db/migrations/NNN_<what>.sql` (next number, forward-only, one transaction, no `BEGIN`/`COMMIT`); never edit an applied migration (`db/migrations/AGENTS.md`).
- SQL lives as constants in the module that runs it (e.g. `app/collector/store.py` `UPSERT_POST`, `app/mcp/tools/posts.py` `GET`, `app/cli/memory.py`): `git grep -n '<table>' app/` finds every reader and writer; shown columns → the tool's answer builder (recipe 4) and `app/mcp/formatters.py`.
- Tests in `tests/test_schema.py` (sample `test_cards_checks_unique_and_history`): defaults, each `CHECK` and unique index. Every test DB is migrated from a clean template, so the full suite checks the migration on a clean DB.
- `docs/architecture/database.md` «Tables» and `db/migrations/AGENTS.md`; the concept section «Database» if the meaning changed.
- The column holds a secret (invite, token) → never returned by MCP, never logged (`app/mcp/calllog.py` `strip_texts`); add a test that the tool output lacks it.

## 2. `state` key
- Default in `app/common/state.py` `DEFAULTS`; read with `get_state`, write with `set_state`; migrations insert no `state` rows. Write only where the concept says (collector, MCP or `ops/`).
- `DEFAULTS` must equal the concept list «`state` keys» (`tests/test_schema.py` `test_defaults_cover_concept_keys`): add the key there too.
- Meaning, default, who reads and writes: `docs/architecture/database.md` «`state` keys».
- No secrets in `state`.

## 3. MCP tool or tool argument
- `async def <name>(conn, …) -> str` in `app/mcp/tools/<name>.py`, decorated `@tool_errors` (`app/mcp/errors.py`) if it can raise `ToolError`; the docstring is the English description (1–3 sentences, under 200 chars). `logged` passes `conn` and hides it from the argument schema.
- Register in `app/mcp/server.py`: `mcp.add_tool(logged("<name>")(<module>.<fn>), annotations=READ_ONLY | WRITES | CHANNEL_ADMIN, structured_output=False)`.
- Output within `state.page_chars` through `app/mcp/formatters.py` (`Page`, `cut`); errors by `ToolError(code, what, todo)` with a code from `app/common/errors.py` `CODES` (new code → `CODES` and the concept list in «General rules»).
- Logged to `tool_calls` by `logged`; a new free-text argument → `app/mcp/calllog.py` `TEXT_KEYS`.
- Tests: the tool's file (snapshot via the `snapshot` fixture, each error code; sample `tests/test_status.py` `test_full_snapshot`); the tool set, annotations and argument names in `tests/test_mcp_transport.py` `test_tools_and_annotations` and `EVERY_TOOL`; the `tools/list` set in `tests/test_mcp_http.py` `test_initialize_list_call`; a new test file → a row in `tests/AGENTS.md`.
- `app/mcp/guide.md`: the sections that tell Claude when to call it; the concept «Tools» table; `docs/architecture/mcp-tools.md`.
- Tool count changes → the count in `test_tools_and_annotations`, root `AGENTS.md` Map, `app/mcp/AGENTS.md` and the concept.

## 4. Response format change
- The function that builds the answer and its snapshot in `tests/snapshots/` in the same change; `UPDATE_SNAPSHOTS=1` only together with the concept section. Builders: `render` in `status`, `fetch_new`, `search`, `memory_read`, `guide`; `posts.get_posts` and `posts.render_channel`; `mark_read` inline; `remember.save`; `memory_rewrite.rewrite`; `channels._list`, `_add`, `_move`; shared pieces in `app/mcp/formatters.py`.
- Examples in the concept section «MCP server», `docs/architecture/mcp-tools.md` and `app/mcp/guide.md` if they show the format.
- `ref` (`app/common/refs.py`) and `cursor` (`app/common/cursor.py`) formats are contracts: changing them breaks memory refs and open chats. Avoid it; if unavoidable, accept the old form too.

## 5. Channel status
- `CHECK` on `channels.status` (from `db/migrations/001_init.sql`) via a new migration; `tests/test_schema.py` `test_channel_checks_and_username_unique`.
- Collector transitions and selections: `app/collector/joins.py` (`PENDING`, `IDENTIFIED`, `ACTIVATE`, `ARCHIVED`), `app/collector/poll.py` (`ACTIVE`, `_fail`), `app/collector/recheck.py` (`CHECKED`, `SEEN`, `FORBIDDEN`), `app/collector/readmarks.py` `DUE`, `app/collector/store.py` `set_channel_error`, `app/cli/refetch.py` (`active` only).
- MCP: `app/mcp/tools/channels.py` `MOVES`, `_move`, `STATUSES`; `app/mcp/tools/status.py` `_WAITING` (→ `QUEUED`, `TO_IDENTIFY`), `ERRORS` (`<> 'archived'`), `READABLE` (statuses whose posts can be unread: `UNREAD`, `fetch_new.py` `FRESH`, `channels.py` `LIST`, `mark_read.py` `ADVANCE`).
- Transition list in `docs/architecture/collector.md`, `app/collector/AGENTS.md` and the concept «Channel states».
- Every `status = '…'` / `status IN (…)` / `status <> '…'` in `app/`: the new status lands in the right selections.

## 6. Telegram call
- Only inside `app/collector/`, only through `app/collector/tg.py` `Tg.call` (pauses, FloodWait); a read call → its class name in `READS`. `except FloodStop: raise` before any broad `except`.
- Read calls only: the 5 allowed write calls (`JOIN_WRITES` + `ReadHistoryRequest`) are fixed in root `AGENTS.md` Hard rule 3 and `tests/test_tg.py` `test_whitelist`; adding a write call is not allowed.
- Fake: a handler `client.handlers["<Name>Request"]` in the test or an extension of `tests/fakes.py` `FakeClient`; no network in tests. `docs/architecture/collector.md` «Request wrapper».

## 7. Memory entry type or limit
- Checks live in `app/mcp/tools/remember.py` (`_item` keys, `_dossier`, `_forecast`, `_outcome`, `_topic`; `_limits` only loads the limits) and `app/mcp/tools/memory_rewrite.py` (`_card`, `_topic`). A limit is a `state` key (recipe 2) or a code constant such as `STATEMENT_MAX`, in one place: card lengths only in `state` (`card_max`, `head_max`; no DB `CHECK` since `005`); `forecasts.statement` ≤ 400 is a DB `CHECK` mirrored by `STATEMENT_MAX`.
- The «only the author's words with a ref» rule: the DB `CHECK` on `dossier` requires `post_id` on channel rows, and the foreign keys `(channel_id, post_id)` → `posts (channel_id, id)` on `dossier` and `forecasts` (`005`) require a post of that channel; the code checks first for a readable error (`remember._post`, `ref_wrong_channel`). Tests: `tests/test_remember.py` `test_item_errors`, `tests/test_schema.py` `test_dossier_checks`, `test_memory_ref_must_be_a_post_of_its_channel`.
- Topic size has three copies: `status.TOPIC_SIZES`, `memory_common._SIZES`, `memory_read.TOPIC_ROWS`; change all three.
- `app/mcp/guide.md` section `memory`, `docs/architecture/memory.md` and the concept «Memory».

## 8. Index or heavy query
- A new index is a migration (recipe 1): a plain `CREATE INDEX` (`CONCURRENTLY` cannot run in the runner's transaction) that blocks writes to the table while it builds; name it in `docs/architecture/database.md` and `db/migrations/AGENTS.md`.
- Plans are asserted by `tests/test_query_plans.py`: ~50 000 posts in 30 channels, `ANALYZE`, plain `EXPLAIN` of each heavy constant, no `Seq Scan on posts`. A new or changed heavy query → add it there; a full scan → change the query (a `LATERAL` per channel, a scalar subquery instead of a hashable `EXISTS`), never `enable_seqscan`. Name the plan seen in the report.
- Test the result, not the speed: the module's tests (snapshot and cases the change touches) must return the same rows. Real volume and server-side generic plans are checked only live (A24).
- Current heavy places (all in `test_query_plans.py`): `status.UNREAD`, `status.GAPS` (`LATERAL` per channel: `posts_ch_date_idx`), `fetch_new.FRESH` (`LATERAL` + `OFFSET 0`), `channels.LIST`, `mark_read.ADVANCE` (`before`: `posts_ch_date_idx`), the shared `status.DUP_HIDDEN` (scalar subquery by `posts_pkey`); `search.SEARCH` (CTE `base` `NOT MATERIALIZED`: `posts_tsv_idx`, `posts_trgm_idx`; a fuzzy word in ~10 % of posts rightly reads all of `posts`); `dedup.MATCHES` (one query per new post; candidates via `posts_norm_trgm_idx`); `posts_dup_idx` in `fetch_new.LINKS`, `posts.ALSO`, `dedup.MERGE`; `posts_grouped_idx` in `fetch_new.CAPTION`; `calllog.USED` (`tool_calls_subject_at_idx`).
