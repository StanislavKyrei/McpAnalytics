# P12 — fixes from the S01–S19 audit
Branch: task/P12-audit-fixes

## Goal
Fix the confirmed findings of the external audit S01–S19 (S04, S05, S10, S11, S19) with the
smallest changes; record S01 as N48; the rest are rejected or already registered (Report table).

## Context
Root AGENTS.md Hard rules 2, 3, 6; concept «MCP server» → «`mark_read`», «`remember`»;
`docs/architecture/deploy.md` («Deploy», «Secret rotation», «Compose services»),
`docs/architecture/mcp-tools.md`; `ops/AGENTS.md`, `app/mcp/AGENTS.md`.

## Shared decisions
- S10: in `remember._item`, a `type` that is not a `str` gets the same answer as an unknown one:
  `ERROR bad_args: type is missing or unknown. Pass type as one of: entry, shift, note, forecast, outcome.`
  Other items of the batch are saved. No new code path, no new error code.
- S11: `_save_digest` first runs `READER_LOCK = "SELECT 1 FROM readers WHERE id = %s FOR NO KEY UPDATE"`
  (reader 1). It serializes digest saves of one reader; `FOR NO KEY UPDATE` does not block the
  `FOR KEY SHARE` FK checks of `read_state`/`digests` inserts. No migration.
- S04: `deploy.sh`, after `git fetch` and before the CI gate (also with `--no-ci-check`):
  `git status --porcelain` must be empty → else
  `ERROR: local changes in the checkout (git status); deploy only a clean main`;
  `git symbolic-ref --short HEAD` must be `main` → else `ERROR: not on main`;
  `git merge-base --is-ancestor HEAD "$sha"` must succeed → else
  `ERROR: local commits not in <upstream>; deploy only commits pushed to main`.
  After `git merge --ff-only`: `[ "$(git rev-parse HEAD)" = "$sha" ]` → else die.
- S19: `rotate-secret.sh` writes via `sed -i -f <(printf 's/^%s=.*/%s=%s/\n' "$NAME" "$NAME" "$new")`
  and checks via `grep -qxF -f <(printf '%s=%s\n' "$NAME" "$new")` (printf is a builtin: no argv).
- S05: postgres `command` gets `-c log_error_verbosity=terse` (no DETAIL/HINT/QUERY/CONTEXT in
  the DB log: a «Failing row contains» line could hold `channels.invite`).
- N48 (S01): «All services connect as the image's superuser `tgreader`; a compromised mcp or
  collector gets `COPY … PROGRAM` and DDL. Where: docker-compose.yml DATABASE_URL. medium.
  Next step: separate owner / mcp / collector roles if the threat model grows».

## Assumptions
- Rejected findings (S03, S08, S09, S12, S14–S17) get no code and no registry row; S02/S13 = A19,
  S06/S07 = A1, S18 = A27 stay as they are.
- `ops/*.sh` have no tests (A22): S04, S19 are checked by `ci/static.sh` and the author's deploy.

## Don't
- No DB roles, Docker networks, SQL timeouts, size limits, cursor signing, call-log allowlist.
- No migration; no change of answer formats or snapshots.

## Item 1. Audit fixes
Result: the five confirmed findings are fixed, N48 registered | Item check: full suite, lint,
`bash ci/static.sh origin/main` green.

- [x] 1.1 remember: a non-string type fails only its item (S10)
  Files: app/mcp/tools/remember.py, tests/test_remember.py | Do: failing test first — a batch
  [valid entry, {"type": ["entry"]}, {"type": {"a": 1}}, valid entry] answers OK / bad_args /
  bad_args / OK and saves both entries; then `if not isinstance(kind, str) or kind not in HANDLERS`.
  Sample: `_item` + tests/test_remember.py `test_item_errors` | Recipe: 7 (checks in `_item`)
  Read: app/mcp/tools/remember.py 400-445, tests/test_remember.py `test_item_errors`
  Done when: `pytest -q tests/test_remember.py` green, lint green | Docs: none

- [x] 1.2 mark_read: one digest under parallel calls (S11)
  Files: app/mcp/tools/mark_read.py, tests/test_mark_read.py | Do: failing test first — two
  connections save the same digest at once (first holds its transaction, second waits on the lock,
  then reuses the id): one `digests` row, both answers `digest #<same id> saved`; then `READER_LOCK`
  (Shared decisions) at the start of `_save_digest`; module docstring: «parallel repeats wait».
  Sample: tests/test_remember.py `test_parallel_notes_one_row` (fixture `db_commit`) | Recipe: none
  Read: app/mcp/tools/mark_read.py, tests/test_mark_read.py (head and a digest test)
  Done when: `pytest -q tests/test_mark_read.py tests/test_query_plans.py` green, lint green
  Docs: docs/architecture/mcp-tools.md `mark_read` (digest repeat under a lock); app/mcp/AGENTS.md
  Contracts Hard rule 6 line

- [x] 1.3 deploy.sh: deploy exactly the checked commit from a clean main (S04)
  Files: ops/deploy.sh | Do: the checks and the post-merge HEAD check of Shared decisions; header
  comment order updated | Sample: the existing `die` checks in `main()` | Recipe: none
  Read: ops/deploy.sh, ops/AGENTS.md, docs/architecture/deploy.md «Deploy»
  Done when: `bash ci/static.sh origin/main` green | Docs: docs/architecture/deploy.md «Deploy»
  (new step between 2 and 3), ops/AGENTS.md `deploy.sh` line and gate trap

- [x] 1.4 rotate-secret.sh: the new secret never in argv (S19)
  Files: ops/rotate-secret.sh | Do: Shared decisions S19 | Sample: none | Recipe: none
  Read: ops/rotate-secret.sh, docs/architecture/deploy.md «Secret rotation»
  Done when: `bash ci/static.sh origin/main` green; in a scratch dir a fake `.env` with
  `MCP_TOKEN=old` gets the new line via the same two commands (`bash -c`), mode kept
  Docs: docs/architecture/deploy.md «Secret rotation», ops/AGENTS.md Hard rule 2 line

- [x] 1.5 postgres: terse error log (S05)
  Files: docker-compose.yml | Do: `-c log_error_verbosity=terse` in postgres `command` | Sample:
  the existing `-c` flags | Recipe: none | Read: docker-compose.yml, docs/architecture/deploy.md
  «Compose services»
  Done when: `docker compose up -d` then
  `docker compose exec -T postgres psql -U tgreader -d tgreader -tAc 'SHOW log_error_verbosity'`
  → `terse`; full suite green | Docs: docs/architecture/deploy.md «Compose services» postgres line

- [x] 1.6 Registry, changelog
  Files: docs/audit/known-issues.md, CHANGELOG.md, docs/CHECKLIST.md | Do: N48 row (Shared
  decisions), «next: N49»; CHANGELOG `## P12` in Russian: the five fixes and the rejected list
  with reasons (Report table); CHECKLIST «Открытые шаги»: after the P12 deploy run
  `SHOW log_error_verbosity` on the server | Sample: CHANGELOG `## P11` | Recipe: none
  Read: docs/audit/known-issues.md, CHANGELOG.md head, docs/CHECKLIST.md «Открытые шаги»
  Done when: `bash ci/static.sh origin/main` green | Docs: these

- [ ] 1.7 STOP — author: PR with green CI (`static`, `test`, `smoke`), merge, `ops/deploy.sh` on
  the server (the new checks pass on a clean main), `SHOW log_error_verbosity` = `terse`.

## Done when (whole plan)
Full suite (`pytest -q -n auto`), lint, `bash ci/static.sh origin/main`, `bash ci/smoke.sh
origin/main` green; migrations unchanged; `git diff main` checked against Hard rules; merging into
`main` is the author's, through a PR with green CI.

## Report
(after each item and at the end: subtasks → commits, checked, simplified, doubts)
Rejected: S03 (SDK 4 MiB body limit), S08/S09 (by design), S12 (no extra power), S14 (no hang
found), S15, S16, S17 (no exposure); S02/S13 = A19, S06/S07 = A1, S18 = A27.
