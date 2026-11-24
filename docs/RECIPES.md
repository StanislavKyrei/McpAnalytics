# Typical changes: what not to forget

Checklists for changes that cross several modules. Each point is a place that is easy to miss; details are in the named folder's `CLAUDE.md`, the `docs/architecture/` topic or `docs/spec/concept-v2.md`. `/task` spreads these places over subtasks, the implementer checks them before the report. A change that fits no recipe needs none. Paths are the target layout; adjust a recipe in the same subtask when the code settles differently.

## 1. Table or column
- New file `db/migrations/NNN_<what>.sql` (next number, forward-only, one transaction); never edit an applied migration.
- Queries in `app/common/` that read or write the table; MCP formatters if the column is shown.
- Tests: defaults, each `CHECK` and unique index, migration on a clean DB.
- `docs/architecture/` topic for the table; the concept section «База данных» if the meaning changed.
- The column holds a secret (invite, token) → never returned by MCP, never logged; add a test that the tool output lacks it.

## 2. `state` key
- Read with a default in the reader's code; write only where the concept says (collector, MCP or `ops/`).
- The value is needed at once → insert in a migration with `ON CONFLICT (key) DO NOTHING`.
- A row in the `state` keys list (concept «База данных» and its `docs/architecture/` topic): meaning, default, who reads and writes.
- No secrets in `state`.

## 3. MCP tool or tool argument
- Function in `app/mcp/tools/`, English description of 1–3 sentences, `readOnlyHint` if it does not write.
- Output through `app/mcp/formatters.py`, within `state.page_chars`; errors as `ERROR <code>: …` with a code from the concept list (new code → add it there).
- Logged to `tool_calls` (no texts in `args`).
- Snapshot test of the output; tests for each error code it can return.
- `app/mcp/guide.md`: the sections that tell Claude when to call it; the concept table «Инструменты».
- Tool count changes → update root `CLAUDE.md` Map and the concept.

## 4. Response format change
- `app/mcp/formatters.py` and its snapshot tests in the same subtask.
- Examples in the concept section «MCP-сервер» and in `app/mcp/guide.md` if they show the format.
- `ref` and `cursor` formats are contracts: changing them breaks memory refs and open chats — avoid; if unavoidable, accept the old form too.

## 5. Channel status
- `CHECK` on `channels.status` via a new migration.
- Collector transitions (`app/collector/`), `channels` tool actions, `status` output.
- Transition list in the concept «Коллектор» and its `docs/architecture/` topic.
- Every `WHERE status = …` / `status IN (…)`: the new status lands in the right selections.

## 6. Telegram call
- Only inside `app/collector/`, only through the request wrapper (pauses, FloodWait).
- Read calls only; the 4 allowed write calls are fixed in root `CLAUDE.md` Hard rule 3 — adding a write call is not allowed.
- Fake in `tests/` extended for the new call; no network in tests.

## 7. Memory entry type or limit
- `remember` / `memory_rewrite` validation, DB `CHECK`, `state` limit key (recipe 2).
- The «only author's words with a ref» rule: enforced in code and `CHECK`, tested with a wrong-channel ref.
- `app/mcp/guide.md` section `memory` and the concept «Память».
