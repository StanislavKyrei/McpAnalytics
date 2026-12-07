# docs — requirements, requests, plans, architecture topics and the problem registry

## Purpose
Human and agent documents around the code: what to build (`spec/`, `requests/`), how the work goes (`tasks/`), how the code works (`architecture/`, `RECIPES.md`), what is known to be wrong (`audit/`), what the author does by hand (`CHECKLIST.md`). No code here; on a mismatch with the code the code is right.

## Files
- `spec/README.md` — index of `spec/` (Russian).
- `spec/concept-v2.md` — the concept, agreed 24.11.2026; the only source of requirements (Russian). Its «Промпт для `/task`» section is obsolete. Large: `grep -n "^##"`, then read a section by range.
- `spec/review-v1.md` — review of the first concept version with the reasons behind decisions (Russian). Reference only; `concept-v2.md` wins.
- `requests/<ID>-<slug>.md` — task requests (Russian), written by the author; input of `/task` (`P1-mvp.md`, `P2-claude-files.md`).
- `tasks/<ID>-<slug>.md` — plans (Russian), written by `/task`; `/auto` ticks subtasks `[x]` in its per-subtask commits and `git rm`s the plan when done (history in git).
- `tasks/STATUS.md` — one row per task: «Задание», «Ветка», «Статус», «Коммит» (Russian); `/task` adds the row, `/auto` moves the status.
- `architecture/README.md` + topics `collector.md`, `database.md`, `mcp-tools.md`, `memory.md`, `guide.md`, `deploy.md` — what the code does not show in a minute (English). Updated by the subtask that changes the contract.
- `RECIPES.md` — numbered checklists for changes across modules (English); `/task` spreads a recipe's places over subtasks, the implementer checks them.
- `audit/2026-11-26.md` — registry of known problems (Russian): table `## Находки` with IDs A1–A28 from the audit and N1… found later, `## Группировка для P3`. P3 and folder `CLAUDE.md` «Known issues» cite these IDs.
- `audit/licenses.md` — licenses of direct, dev dependencies and images with their source (`## Лицензии зависимостей`) and the pre-publication check of files and git history, values masked (`## Перед публикацией`), Russian; written in P9.
- `CHECKLIST.md` — the author's manual steps (setup, server and deploy, collector start, claude.ai project, regular backups), Russian; `/auto` appends leftover steps to «Открытые шаги» at a plan's end.
- `../CHANGELOG.md` (repo root) — what each task changed, newest first (Russian, started in P7).
- `CLAUDE.md` — this file.

## Contracts
- Plan path = `docs/tasks/<branch without task/>.md` (not for P1: «Ветка» `main`, plan `tasks/P1-mvp.md`, N4); layout = template in `.claude/commands/task.md` («Пункт N», subtasks `- [ ] N.M`, «Отчёт»). `/auto` finds unfinished subtasks by the missing `[x]`.
- `STATUS.md` statuses are exactly «ожидает», «в работе», «остановлено: <подзадача> — <причина>», «выполнено»; `/auto` matches a task by «Задание» or «Ветка».
- A new registry finding is the next `N<k>` with «Суть» starting «новое:», and each ID sits in exactly one P3 group.
- Languages follow root Hard rule 12: Russian — `spec/`, `requests/`, `tasks/`, `audit/`, `CHECKLIST.md`; English — `architecture/`, `RECIPES.md`, this file.

## How to change
- Requirements: the author edits `spec/concept-v2.md` (separate commit, `spec/README.md`); a subtask edits a concept section only where root invariants or `RECIPES.md` require it (response format, schema meaning). Request, concept and code disagree → stop, ask.
- New task: the author writes `requests/<ID>-<slug>.md`, runs `/task`, then `/auto <ID>`; plan checkboxes and `STATUS.md` change only through `/task` and `/auto`.
- Contract, invariant, status, command or structure changed → its `architecture/` topic and folder `CLAUDE.md` in the same subtask; a new topic → a line in `architecture/README.md`.
- History: P1 is squashed into `a3ebbe1`; per-subtask detail lives only in the local branch `backup/p1-before-squash` (A26); later tasks: `git log -- docs/tasks`.
