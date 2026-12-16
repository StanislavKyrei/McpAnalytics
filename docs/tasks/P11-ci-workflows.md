# P11 — git workflows, CI on PRs, smoke tests, deploy of a green main
Branch: task/P11-ci-workflows

## Goal
Every change reaches `main` only through a PR whose CI is green; CI checks, beyond lint and pytest: ops/CI scripts, the workflow file, the Caddyfile, the migration rule (Hard rule 7), and the real prod stack (all four services, upgrade from the previous `main`, Caddy access rules, no secrets in logs); pytest reports coverage; `ops/deploy.sh` deploys only a commit whose CI on `main` is green.

## Context
- Root `AGENTS.md`: Simplicity, Stack, Hard rules 2, 4, 7, 10, 12, Commands, Done when.
- `docs/concept.md`: «Decisions» row «Development», «Access, security, deployment» → «Deploy», «Tests».
- `docs/architecture/deploy.md` («Access to MCP», «Deploy», «Compose services», «Profiles», «Env», «Checking the Caddyfile», «CI»); `ops/AGENTS.md`; `tests/AGENTS.md`; `docs/audit/known-issues.md` A20, A22, A24.
- Key files: `.github/workflows/ci.yml`, `ops/deploy.sh`, `docker-compose.yml`, `Caddyfile`, `Dockerfile`, `pyproject.toml`, `.claude/commands/auto.md`, `.claude/settings.json`.

## Shared decisions
- Workflow `.github/workflows/ci.yml`, `name: ci`. Triggers: `pull_request` (branches `[main]`), `push` (branches `[main]`), `workflow_dispatch`. `permissions: contents: read`. `concurrency: { group: ci-${{ github.ref }}, cancel-in-progress: ${{ github.event_name == 'pull_request' }} }` (runs on `main` are never cancelled: the deploy gate needs them).
- Jobs, names fixed (= required checks of the branch protection): `static`, `test`, `smoke`; `runs-on: ubuntu-latest`, `actions/checkout@v5`; `static` and `smoke` with `fetch-depth: 0`.
- `BASE` = the commit to compare with / upgrade from: PR → `github.event.pull_request.base.sha`; push → `github.event.before` (empty if all zeros); dispatch → empty. Passed to the scripts as the first argument; empty = skip the guard / start clean.
- Folder `ci/` (root): bash scripts that CI runs and the author or agents run locally from Git Bash (Docker only, no Python on the host): `ci/static.sh [BASE]`, `ci/smoke.sh [BASE]`. Shape of `ops/rotate-secret.sh` (`set -euo pipefail`, `die`, `step`, header comment = usage), git mode 755. Every failed check prints `FAIL: <what>` and the script exits 1. Paths given to `docker run` need `MSYS_NO_PATHCONV=1`.
- Tool images (exact; bumps are a separate task): `koalaman/shellcheck:v0.11.0` (v0.12.0 is under two weeks old), `rhysd/actionlint:1.7.12`. The Caddy image is read from `docker-compose.yml` (`image: caddy:…`), never repeated.
- Python dev dependency: `pytest-cov==7.1.0` (dev group, `uv.lock`). Coverage run: `pytest -q -n auto --cov=app --cov-report=term:skip-covered`; no threshold; `.coverage` in `.gitignore` and `.dockerignore`.
- Smoke compose project: always `docker compose -p tg-reader-smoke --env-file <temp file>` (never the local `tg-reader` project and its `pgdata`). The temp env file (umask 077, deleted on exit): `COMPOSE_PROFILES=prod`, `MCP_DOMAIN=localhost`, `ALLOWED_IPS=0.0.0.0/0`, `MCP_PATH_SECRET` and `MCP_TOKEN` = fresh `openssl rand -hex 24` (never printed), `POSTGRES_PASSWORD` = fresh too, TG vars empty (the collector waits and is healthy). Shell variables of these names are `unset` first (they override env files). On exit (trap): on failure `ps` + `logs --tail 80`, then `down -v --remove-orphans` of `tg-reader-smoke` — the only `-v` in the repo, written next to the literal project name.
- Requests to Caddy: `curl -4 -k` (Caddy's local CA for `localhost`; `-4` because an IPv6 peer is outside `0.0.0.0/0`). MCP request headers as `tests/test_mcp_http.py` `HEADERS`; `protocolVersion` taken from the image: `python -c "from mcp.types import LATEST_PROTOCOL_VERSION as v; print(v)"` in `mcp`.
- Deploy gate: `ops/deploy.sh` deploys the commit `@{u}` after `git fetch` only if `GET https://api.github.com/repos/<owner>/<repo>/actions/workflows/ci.yml/runs?head_sha=<sha>&event=push&status=success&per_page=1` has `"total_count"` > 0 (grep, no `jq`; no token: the repo is public). `<owner>/<repo>` parsed from `git remote get-url origin` (https or ssh form). `--no-ci-check` skips the gate with a `WARNING:` line (emergency: GitHub down). Then `git merge --ff-only <sha>` instead of `git pull` (the checked commit is the deployed one).
- PR template `.github/pull_request_template.md` in Russian (like commit messages). Branch protection is a GitHub setting: an author STOP step, nothing in the repo sets it.

## Assumptions
- CD stays manual (author's choice): no SSH from Actions, no secrets in GitHub, no image registry.
- No Dependabot (bumps stay separate tasks).
- PR-only: plain pushes of a task branch no longer run CI; `workflow_dispatch` runs it by hand. `/auto` keeps committing locally; the author pushes and opens the PR.
- The smoke tests the upgrade path (BASE stack first, then HEAD on the same volumes) — the deploy path; migrations on a clean DB stay covered by the pytest template DB.
- `ops/deploy.sh` itself is not executed in CI (needs the server, `.env`, a clone with upstream); it gets `bash -n` + shellcheck and a live check by the author.
- Existing shellcheck findings in `ops/*.sh` are fixed without behaviour change or disabled inline with a reason (`# shellcheck disable=SCnnnn # <why>`).
- A local `bash ci/smoke.sh` needs free ports 80 and 443 and builds the prod image (minutes).

## Don't
- No secrets in GitHub, no auto-deploy, no registry, no Dependabot, no coverage threshold, no Python deps beyond `pytest-cov`.
- Never touch the `tg-reader` project's containers or volumes from `ci/`; no `-v` outside the smoke project.
- No changes in `app/`, response formats, migrations or `docker-compose.yml` semantics.
- Claude never runs `ops/*.sh` (only `bash -n` / shellcheck on them); no `git push`.

## Item 1. Static checks and coverage on PRs
Result: CI runs on PRs and `main` with jobs `static` and `test`; `ci/static.sh` checks scripts, the workflow, the Caddyfile and the migration rule; pytest prints coverage. | Item check: `bash ci/static.sh origin/main` → exit 0; full suite with `--cov` prints `TOTAL`; lint green.
- [x] 1.1 Coverage in the dev image
  Files: `pyproject.toml`, `uv.lock`, `.gitignore`, `.dockerignore`, `AGENTS.md`, `tests/AGENTS.md` | Do: `pytest-cov==7.1.0` in the dev group; `docker compose exec -T dev uv lock`; rebuild `dev`; ignore `.coverage`; a Commands line for the coverage run.
  Sample: no sample | Recipe: none
  Read: root `AGENTS.md` «Commands», `tests/AGENTS.md` «Fixtures»
  Done when: `dev` rebuilt; full suite with `--cov=app --cov-report=term:skip-covered` green and prints `TOTAL`; lint green | Docs: root `AGENTS.md` Commands, `tests/AGENTS.md`
- [x] 1.2 `ci/static.sh`: scripts and workflow lint
  Files: `ci/static.sh` (new), `ops/*.sh` (shellcheck fixes only), `.claude/settings.json` | Do: steps `bash -n` of `ops/*.sh` and `ci/*.sh`; shellcheck image over the same files; actionlint image over `.github/workflows/`. Fix findings in `ops/` without behaviour change (or inline disable with a reason). Allow `Bash(bash ci/static.sh*)`, `Bash(bash ci/smoke.sh*)` in `.claude/settings.json`.
  Sample: `ops/rotate-secret.sh` (shape) | Recipe: none
  Read: `ops/AGENTS.md`, `ops/rotate-secret.sh`, `docs/architecture/deploy.md` «Deploy»
  Done when: `bash ci/static.sh` exit 0; every `ops/` diff hunk named in the report with its SC code | Docs: `ops/AGENTS.md` «How to change» (check = `bash ci/static.sh`)
- [x] 1.3 Caddyfile and migration guard in `ci/static.sh`
  Files: `ci/static.sh` | Do: Caddy (image from `docker-compose.yml`): `caddy validate` with dummy 48-char secrets and the default `ALLOWED_IPS` (as `deploy.md` «Checking the Caddyfile»), and a `caddy fmt` no-diff check (find the flag with `caddy fmt --help` in the image). With BASE: `git diff --name-status --diff-filter=DMRT "$BASE" HEAD -- 'db/migrations/*.sql'` non-empty → FAIL listing files (Hard rule 7); each added file's number > the highest number at BASE (`git ls-tree --name-only "$BASE" db/migrations/`).
  Sample: `ci/static.sh` from 1.2 | Recipe: none
  Read: `Caddyfile`, `docs/architecture/deploy.md` «Checking the Caddyfile», `db/migrations/AGENTS.md`
  Done when: `bash ci/static.sh origin/main` exit 0; a throwaway commit editing `001_init.sql` in a `git worktree` under the scratch dir fails the guard (worktree removed after) | Docs: `deploy.md` «Checking the Caddyfile», `db/migrations/AGENTS.md`
- [x] 1.4 Workflow: triggers, jobs `static` and `test`
  Files: `.github/workflows/ci.yml` | Do: triggers, permissions, concurrency, BASE per Shared decisions; job `static` → `bash ci/static.sh "$BASE"`; job `test` = current steps with the coverage run, then `docker compose exec -T dev coverage report --format=markdown >> "$GITHUB_STEP_SUMMARY"`; keep the `docker build --target prod` step until 2.3; header comment updated.
  Sample: current `ci.yml` | Recipe: none
  Read: `.github/workflows/ci.yml`, `docs/architecture/deploy.md` «CI»
  Done when: `bash ci/static.sh` exit 0 (actionlint) | Docs: `deploy.md` «CI», root `AGENTS.md` Map (`ci/`, `.github/`)

## Item 2. Prod stack smoke: health, upgrade from BASE, Caddy access rules
Result: job `smoke` brings up the full prod profile from BASE, then from HEAD on the same volumes, and checks health, migrations, every Caddy route and that no secret reaches the logs. | Item check: `bash ci/smoke.sh origin/main` locally → exit 0; no `tg-reader-smoke_*` volume left; local `tg-reader` volumes untouched; static green.
- [x] 2.1 `ci/smoke.sh`: stack up and health
  Files: `ci/smoke.sh` (new) | Do: project, env file, trap per Shared decisions. With BASE: `git worktree add --detach <tmp> "$BASE"`, `up -d --build --wait --wait-timeout 300` with `--project-directory <tmp> -f <tmp>/docker-compose.yml`, remove the worktree. Then HEAD `up -d --build --wait --wait-timeout 300`. Checks: `postgres`, `mcp`, `collector` healthy, `caddy` running; max `schema_migrations.version` = highest `db/migrations/NNN` (`psql` in `postgres`); `/healthz` 200 inside `mcp` (python urllib, as its healthcheck).
  Sample: `ops/deploy.sh` (`up --wait`, `ps` on failure) | Recipe: none
  Read: `docker-compose.yml`, `docs/architecture/deploy.md` «Compose services», «Profiles», «Env»
  Done when: `bash ci/smoke.sh` and `bash ci/smoke.sh origin/main` exit 0; `docker volume ls` has no `tg-reader-smoke_*`; `bash ci/static.sh` exit 0 | Docs: none (2.3)
- [x] 2.2 `ci/smoke.sh`: access rules through Caddy
  Files: `ci/smoke.sh` | Do: curl per Shared decisions. Expect: `initialize` POST to `/<path secret>/mcp` → 200 with `"serverInfo"`; the same to `/mcp` with `Authorization: Bearer <token>` → 200; `tools/list` → 200 with `"name":"status"`; wrong path secret, `/mcp` without or with a wrong token, `/healthz`, `/` → 404; `http://localhost/` → 308. Recreate `caddy` (`up -d --no-deps --force-recreate --wait caddy`) with `ALLOWED_IPS=192.0.2.0/24` → right secret 404. `run --rm --no-deps caddy` with a short `MCP_TOKEN` → exit ≠ 0 and `shorter than 32 characters` (A20). `logs caddy mcp` contain neither secret (`grep -F`).
  Sample: `tests/test_mcp_http.py` `initialize`, `HEADERS` | Recipe: none
  Read: `Caddyfile`, `docs/architecture/deploy.md` «Access to MCP», «Logs»
  Done when: `bash ci/smoke.sh` exit 0; one expectation flipped by hand fails it (reverted) | Docs: none (2.3)
- [x] 2.3 Job `smoke` and docs
  Files: `.github/workflows/ci.yml`, `docs/architecture/deploy.md`, `tests/AGENTS.md`, `ops/AGENTS.md`, `docs/audit/known-issues.md`, `docs/concept.md` «Tests», root `AGENTS.md` | Do: job `smoke` (`fetch-depth: 0`, BASE, `timeout-minutes: 30`, `bash ci/smoke.sh "$BASE"`); drop `docker build --target prod` from `test` (smoke builds it). A24: Caddy matchers and `ops` lint now in CI (left: real Telegram, volume, claude.ai); A22: shellcheck in CI (left: `restore.sh`, `server-setup.sh` live); A20 live step stays. Root `AGENTS.md` Commands: `bash ci/static.sh origin/main`, `bash ci/smoke.sh origin/main`.
  Sample: none | Recipe: none
  Read: files listed
  Done when: `bash ci/static.sh` exit 0; lint green; `grep -rn "not in CI\|CI does not\|CI runs lint" docs ops tests AGENTS.md` shows no stale statement | Docs: listed

## Item 3. PR flow and deploy of a green `main`
Result: `ops/deploy.sh` refuses a commit without a green `ci` push run; PR template; `/auto` and docs describe the PR flow; the author has enabled the branch protection. | Item check: static green; author's STOP 3.4 confirmed.
- [x] 3.1 CI gate in `ops/deploy.sh`
  Files: `ops/deploy.sh`, `docs/architecture/deploy.md` «Deploy», `ops/AGENTS.md`, `docs/concept.md` «Deploy» | Do: argument `--no-ci-check` (anything else → usage error). New step after secrets, before the dump: `git fetch --quiet`, `sha=$(git rev-parse '@{u}')`, gate per Shared decisions (`curl -fsS --max-time 20 -H 'Accept: application/vnd.github+json'`); curl error → `die "cannot reach the GitHub API; retry, or ops/deploy.sh --no-ci-check"`; count 0 → `die "CI of <short sha> is not green (yet): https://github.com/<repo>/actions"`; ok → `CI green: <short sha>`. Step «git pull» → `git merge --ff-only "$sha"`. Header comment updated.
  Sample: `ops/deploy.sh` itself | Recipe: none
  Read: `ops/deploy.sh`, `ops/AGENTS.md`, `docs/architecture/deploy.md` «Deploy»
  Done when: `bash ci/static.sh` exit 0 | Docs: listed
- [x] 3.2 PR template and the agents' workflow
  Files: `.github/pull_request_template.md` (new, Russian: что сделано; проверки — `static`, `test`, `smoke` зелёные; миграции; шаги автора в CHECKLIST), `.claude/commands/auto.md`, `.claude/commands/task.md`, `docs/tasks/STATUS.md` (header), root `AGENTS.md` «Done when» | Do: `auto.md` §3.3 adds `bash ci/static.sh origin/main` to the full-suite step and `bash ci/smoke.sh origin/main` once per item if `Dockerfile`, `docker-compose.yml`, `Caddyfile`, `db/migrations/`, `ops/` or `ci/` changed; §5 offers: the author pushes the branch, opens a PR, merges after green checks, deploys after green `main`. `task.md`: «merging into `main` is the author's, through a PR with green CI». «Done when»: + `ci/static.sh` green.
  Sample: none | Recipe: none
  Read: `.claude/commands/auto.md`, `.claude/commands/task.md`, root `AGENTS.md`
  Done when: `bash ci/static.sh` exit 0 | Docs: listed
- [x] 3.3 Concept and the author's routine
  Files: `docs/concept.md` «Decisions» row «Development», `docs/CHECKLIST.md` «Регулярно» | Do: concept: «CI on PRs and `main`: static checks, tests with coverage, prod stack smoke; `main` only through PRs; deploy only of a green `main`». CHECKLIST (Russian), «Выпуск изменений»: `git push -u origin <ветка>` → PR → три зелёные проверки → merge → зелёный `ci` на `main` → `ops/deploy.sh`; GitHub недоступен → `ops/deploy.sh --no-ci-check`.
  Sample: none | Recipe: none
  Read: `docs/concept.md` lines 5–25, `docs/CHECKLIST.md` «Регулярно»
  Done when: `bash ci/static.sh` exit 0; `pytest -q tests/test_schema.py tests/test_mcp_server.py` green (they parse the concept) | Docs: listed
- [ ] 3.4 **STOP** — the author on GitHub and the server
  Do: push `task/P11-ci-workflows`, open a PR to `main`: `static`, `test`, `smoke` green (else send the failed step's log). Settings → Branches → rule for `main`: require a pull request; require status checks `static`, `test`, `smoke`. Settings → General → «Automatically delete head branches». After the merge: wait for the green `ci` on `main`, then on the server `ops/deploy.sh` → line `CI green: <sha>`, services healthy.
  Done when: the author confirms all three.

## Done when (whole plan)
Full suite (with coverage) and lint green; `bash ci/static.sh origin/main` and `bash ci/smoke.sh origin/main` exit 0; migrations apply on a clean DB; `git diff main` checked against Hard rules (no secrets, no `-v` outside `tg-reader-smoke`, no Telegram, no `app/` changes); docs (`deploy.md`, `ops/AGENTS.md`, `tests/AGENTS.md`, known-issues A22/A24, concept, CHECKLIST) match the code; STOP 3.4 confirmed. Merging into `main` is the author's.

## Report   (after each item and at the end: subtasks → commits, checked, simplified, doubts)
