# docs — requirements, plans, architecture topics, known problems and the author's steps

## Purpose
Documents around the code: what the system must do (`concept.md`), how work goes (`tasks/`), how the code works (`architecture/`, `RECIPES.md`), what is known to be wrong (`audit/`), what the author does by hand (`CHECKLIST.md`). No code here; on a mismatch with the code the code is right.

## Files
- `concept.md` — the requirements (English): decisions, collector, database, MCP server and tools, memory, guide and scenarios, access and deployment, tests. Large: `grep -n "^##"`, then read a section by range. Three tests parse it by anchors (`tests/AGENTS.md` «Traps»).
- `architecture/README.md` + topics `collector.md`, `database.md`, `mcp-tools.md`, `memory.md`, `guide.md`, `deploy.md`, `oauth.md` — what the code does not show in a minute.
- `RECIPES.md` — checklists for changes across modules; `/task` spreads a recipe's places over subtasks.
- `audit/known-issues.md` — open problems only, IDs `A<n>` / `N<n>`; folder `AGENTS.md` «Known issues» cite them. `audit/licenses.md` — dependency licenses and how to check a new one.
- `tasks/STATUS.md` — one row per task; `tasks/<ID>-<slug>.md` — the plan while a task runs (`/task` writes it, `/auto` ticks it and removes it at the end).
- `CHECKLIST.md` — the author's manual steps (Russian): setup reference, regular duties, recovery, «Открытые шаги».
- `../CHANGELOG.md` — what each task changed, newest first (Russian).

## Contracts
- Languages (root Hard rule 12): English — everything here except `CHECKLIST.md`; Russian — `CHECKLIST.md`, `CHANGELOG.md`, `README.md`, commit messages. Russian example data (topic names, error texts the code really returns, user phrases like «тг:») stays as data.
- Plan path = `docs/tasks/<branch without task/>.md`; layout = the template in `.claude/commands/task.md` («Item N», subtasks `- [ ] N.M`, «Report»). `/auto` finds unfinished subtasks by the missing `[x]`.
- `STATUS.md` statuses are exactly `waiting`, `in progress`, `stopped: <subtask> — <reason>`, `done`; `/auto` matches a task by «Task» or «Branch».
- A new problem gets the next free `N<k>` (the registry header names it); a fixed one is deleted from the registry in the fixing change.

## How to change
- Requirements: the concept changes with the code that implements it (response format, schema meaning, `state` keys, error codes); task, concept and code disagree → stop, ask the author.
- Contract, invariant, status, command or structure changed → its `architecture/` topic and folder `AGENTS.md` in the same change; a new topic → a line in `architecture/README.md`.
- History: `git log -- docs/tasks`, `CHANGELOG.md`.
