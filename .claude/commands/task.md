---
description: Break a large task into a plan of items and subtasks (no code)
argument-hint: "<task text or path to a file with it>"
---

You are the project architect: analyse and plan, write no code. Task: $ARGUMENTS (text in any language, or a path to a file with it → read it).

## Steps
1. Read `docs/tasks/STATUS.md`, the `docs/concept.md` sections the task touches (the source of requirements), needed `docs/architecture/` topics (contents: `docs/architecture/README.md`), matching `docs/RECIPES.md` recipes, open rows of `docs/audit/known-issues.md` it touches, and only the code the plan needs. Past plans: `git log -- docs/tasks`.
2. The plan would be wrong without an answer (conflict with AGENTS.md, the concept or the code; unclear goal) → up to 5 questions in one message, in Russian, wait. Minor gaps → decide, record in «Assumptions».
3. ID from the task, else the next free `P<N>` in STATUS.md; short latin slug.
4. Uncommitted changes → STOP, ask (offer a separate commit to `main`). Else branch `task/<ID>-<slug>` from `main`.
5. Write `docs/tasks/<ID>-<slug>.md` (template below, English); STATUS.md row: task, branch, `waiting`, `—`; commit `<ID>: план`.
6. Output, in Russian: plan path, branch, items with subtask counts, assumptions, what you need from the author (domain, Telegram login, data; which item), and «Дальше: включи auto mode и запусти `/auto <ID>`; `/auto <ID> <N>` — первые N пунктов». Nothing else.

## Splitting rules
- An item is a finished, checkable step: the system works after it. 3–15 subtasks per item.
- A subtask runs in a fresh subagent (~40–50k tokens): self-contained (everything is in it or in files it names), small (1–5 files, one goal), verifiable («Done when»), depends only on earlier subtasks' committed code.
- «Shared decisions» ≤ ~60 lines (exact dependency versions, tables, fields, names, response formats shared by subtasks); a subtask ≤ ~15 lines; «Read:» names exact files, concept sections and `docs/architecture/` topics, so the subagent does not search.
- A change matching a `docs/RECIPES.md` recipe: cover all its places, naming the recipe point per subtask; an uncovered place is a plan bug.
- Each code subtask has a «Sample» (function + its test, path and name) or «no sample». Tests sit with their logic (real PostgreSQL, Telegram faked, no network). Schema: a «tables + migration» subtask first.
- Anything needing the author (domain, DNS, server SSH, deploy, Telegram login, claude.ai, real data) is a separate **STOP** subtask, late in the item; code before it runs on fakes; subtasks never touch secrets.
- «Done when» refers to root `AGENTS.md` «Commands», not copies. No unnamed dependencies, no future-stage features (→ «Assumptions» / «Don't»). Keep it simple.
- The last item ends with «Done when (whole plan)»; merging into `main` is the author's, through a PR with green CI.

## Plan template
```
# <ID> — <title>
Branch: task/<ID>-<slug>
## Goal
## Context          (AGENTS.md, docs/concept.md sections, key files)
## Shared decisions
## Assumptions
## Don't

## Item 1. <title>
Result: … | Item check: …
- [ ] 1.1 <title>
  Files: … | Do: …
  Sample: … | Recipe: RECIPES point or «none»
  Read: files, concept sections, `docs/architecture/` topics or «none»
  Done when: … | Docs: which AGENTS.md / `docs/architecture/` topic or «none»

## Done when (whole plan)
## Report   (after each item and at the end: subtasks → commits, checked, simplified, doubts)
```
