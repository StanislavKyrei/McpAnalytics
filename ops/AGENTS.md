# ops — bash scripts the author runs on the server (one from WSL); Claude never runs them

## Purpose
Server setup, deploy, backups, restore, secret rotation, Telegram login and thin wrappers over `app/cli/`. The dangerous actions MCP must not do (Hard rule 4) live here. No Python logic: anything worth testing goes to `app/cli/`. Details: `docs/architecture/deploy.md`; the author's steps: `docs/CHECKLIST.md`.

## Files
The header comment of each script is its usage doc. No tests: `bash -n` and shellcheck (`bash ci/static.sh`) are the only checks here (A22).
- `server-setup.sh` — VPS, root, once (re-run `sudo bash` as `deploy`): user `deploy` uid 1000, swap, Docker, ufw, `/srv/tg-reader`, sshd hardening last. Git mode 644; the others 755.
- `deploy.sh [--no-ci-check]` — server, `deploy`: secret lengths and the `OAUTH_KEY` format, `git fetch` + clean main (empty `git status --porcelain`, branch `main`, HEAD an ancestor of `@{u}`; also with `--no-ci-check`), CI gate (`@{u}` needs a successful `ci` push run, GitHub API; `--no-ci-check` skips it with a `WARNING:`), pre-deploy dump (keeps 5), `git merge --ff-only <checked sha>` + HEAD = that sha, `up -d --build`, `--wait`, `docker image prune -f`.
- `backup.sh` — host cron as `deploy`: `backups/nightly-*` (keeps 7).
- `pull-backup.sh deploy@<server>` — PC, WSL: newest dump → `$TG_READER_BACKUP_DIR`, then `state.backup_pulled_at` via `psql` over SSH.
- `restore.sh <dump> [db]` — default DB `tg_restore_check`; `tgreader` stops `collector`, `mcp` first, after a healthy start runs `app.cli.oauth after-restore` in `mcp`.
- `rotate-secret.sh path|token` — one `.env` line (legacy access); `path` recreates `caddy`, `token` recreates `mcp caddy` (both read `MCP_TOKEN`). The OAuth connector is not affected.
- `login.sh` — stop `collector`, `docker compose run --rm collector python -m app.collector.login`, start `collector`.
- `import-channels.sh <csv>`, `memory.sh`, `guide.sh`, `refetch.sh DAYS` — wrappers over `app/cli/` in `mcp` (`app/cli/AGENTS.md`). `refetch.sh` is safe to repeat.
- `oauth.sh <command>` — wrapper over `app/cli/oauth.py` in `mcp`: `user-create`, `user-reset` via `docker compose exec` with a tty (getpass), the rest with `exec -T`; commands: `docs/architecture/oauth.md` «ops».
- `channels.example.csv` — sample `target,groups,side`; the real `channels.csv` is in `.gitignore`.

## Contracts
- Shared names: app dir `/srv/tg-reader`, DB user and name `tgreader` (= `docker-compose.yml`), services `postgres`, `mcp`, `collector`, `caddy`, uid 1000 = `Dockerfile` `USER`.
- Dump names `<kind>-<UTC>.dump`; `pull-backup.sh` accepts only that pattern; `backups/` is in `.gitignore`.
- `state.backup_pulled_at` is written only by `pull-backup.sh` (raw SQL, ISO 8601 UTC); `status` parses it with `fromisoformat` and reminds after `BACKUP_REMIND_DAYS`.
- Secrets: `openssl rand -hex 24` (lowercase: Caddy's path matcher ignores case). Length 32 (`deploy.sh` `SECRET_MIN`) is repeated in the `caddy` `entrypoint` of `docker-compose.yml` (A20): change both.
- Hard rule 2: `deploy.sh` only measures secret values (and matches `OAUTH_KEY` against its format); `rotate-secret.sh` prints the new secret once by design and never puts it in argv (`sed -f`, `grep -f` from a builtin `printf`); invites never printed. Claude never reads `.env` or `backups/`.
- Data stays: no `docker compose down`, no `-v`; dumps under umask 077 as `.part`, then renamed; `restore.sh` asks to type the DB name and runs `pg_restore --single-transaction`.

## Traps
- Shell variables override `.env` in compose: `deploy.sh`, `rotate-secret.sh` `unset` the secrets first.
- `deploy.sh` runs inside `main`: `git merge` may rewrite the file while bash reads it.
- `deploy.sh` gate: `<owner>/<repo>` comes from the `origin` URL (https or ssh GitHub form only); the merged commit is the checked `sha`, not a fresh `@{u}`, and HEAD must equal it after the merge; local changes, another branch or unpushed local commits stop the deploy before the gate (otherwise the build would ship code CI never checked); `total_count` is grepped (no `jq` on the server).
- `import-channels.sh`, `guide.sh set` `realpath` the host file before `cd`, then pipe it into `docker compose exec -T mcp`; `memory.sh export` writes `/tmp/memory-md` in the container, then `docker compose cp`.
- `login.sh` `run` also starts `postgres` and `mcp`; `start` needs an existing container, so before the first deploy it only warns.
- `server-setup.sh` lockout guards: the `deploy` key is verified before sudo, ufw and sshd; the sshd drop-in is removed if `sshd -t` fails.

## How to change
- Shape sample: `rotate-secret.sh` (`set -euo pipefail`, `APP_DIR`, `die`, `step`). Check: `bash ci/static.sh` (`bash -n` + shellcheck of `ops/*.sh`, `ci/*.sh`); a finding is fixed without behaviour change or disabled on its line: `# shellcheck disable=SCnnnn # <why>`.
- Logic → `app/cli/` with a test (sample `app/cli/guide.py` `main` + `tests/test_guide.py` `test_main_prints_class_name_only`).
- Update the script header and `docs/architecture/deploy.md`; `Caddyfile` → `deploy.md` «Checking the Caddyfile».

## Known issues
- A22 scripts have no tests, only `bash -n` and shellcheck in CI; `restore.sh`, `server-setup.sh` checked live only.
- A23 external MCP monitor is a manual step; no cleanup of `tool_calls`, `digests`.
- A24 Caddy matchers are checked by `ci/smoke.sh` (CI job `smoke`), not by pytest.
- N52 legacy access (path secret, `MCP_TOKEN`) stays until P14: all scopes, no expiry; `ops/oauth.sh legacy` switches it.
