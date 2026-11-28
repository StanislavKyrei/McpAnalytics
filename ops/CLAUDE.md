# ops — bash scripts the author runs on the server (one from WSL); Claude never runs them

## Purpose
Server setup, deploy, backups, restore, secret rotation, Telegram login and thin wrappers over `app/cli/`. The dangerous actions MCP must not do (Hard rule 4) live here. No Python logic: anything worth testing goes to `app/cli/`. Details: `docs/architecture/deploy.md`; author's steps: `docs/CHECKLIST.md`.

## Files
The header comment of each script is its usage doc. None was ever run live; every one is checked only by `bash -n`.

| Script | Where, as whom | Touches | Checked by |
| --- | --- | --- | --- |
| `server-setup.sh` | VPS, root, once (`bash`; re-run `sudo bash` as `deploy`) | user `deploy` uid 1000, sudoers, `/swapfile`, Docker apt repo, ufw, `/srv/tg-reader`, sshd drop-in `00-tg-reader.conf` (last) | `bash -n` |
| `deploy.sh` | server, `deploy`, `/srv/tg-reader` | `.env` lengths only (`SECRETS`, `SECRET_MIN`), `backups/predeploy-*` (keeps 5), `git pull --ff-only`, `up -d --build`, `--wait`, `docker image prune -f` (failure only warns) | `bash -n` |
| `backup.sh` | server, `deploy` crontab (line in header) | `backups/nightly-*` (keeps 7) | `bash -n` |
| `pull-backup.sh` | PC, WSL, repo dir; `deploy@<server>` or `TG_READER_SSH` | newest `backups/*.dump` → `$TG_READER_BACKUP_DIR`; `state.backup_pulled_at` via `psql` over SSH | `bash -n`; reader `status` — `tests/test_status.py` |
| `restore.sh` | server, `deploy`, terminal (type the DB name) | DB `tg_restore_check` (default) or `tgreader` (stops `collector`, `mcp`, then `up --wait`); exit 1: `pg_restore failed` first, else `restore done; services not healthy` | `bash -n` |
| `rotate-secret.sh path\|token` | server, `deploy` | one line of `.env` (`MCP_PATH_SECRET` / `MCP_TOKEN`), recreates `caddy` only | `bash -n` |
| `login.sh` | server, `deploy`, terminal | `stop collector` → `docker compose run --rm collector python -m app.collector.login` → `/session/tg.session` in `tgsession` → `start collector` always (failure only warns); exits with the login's code | `bash -n`; `login.py` — `tests/test_normalize.py` |
| `import-channels.sh <csv>` | server, `deploy` | `app.cli.import_channels` in `mcp`: `channels`, `channel_groups`, `NOTIFY` | `bash -n`; `tests/test_import_channels.py` |
| `memory.sh` | server, `deploy` | `app.cli.memory` in `mcp`: cards, topics, summaries; `export` → host dir | `bash -n`; `tests/test_cli_memory.py` |
| `guide.sh` | server, `deploy` | `app.cli.guide` in `mcp`: `state.guide` | `bash -n`; `tests/test_guide.py` |
| `refetch.sh DAYS` | server, `deploy`, once after the P6 deploy | `app.cli.refetch` in `mcp`: `channels.last_collected_id` of `active` channels moved back, `NOTIFY`; read marks untouched | `bash -n`; `tests/test_cli_refetch.py` |

`channels.example.csv` — sample `target,groups,side` for `import-channels.sh`; the real `channels.csv` is in `.gitignore`. Python side and command contracts of the last four: `app/cli/CLAUDE.md`.

## Contracts
- Names shared with other files: app dir `/srv/tg-reader` (`server-setup.sh` `APP_DIR`, `pull-backup.sh` `REMOTE_DIR`), DB user and name `tgreader` (`DB_USER`, `DB_NAME`, `LIVE_DB` = `docker-compose.yml` `POSTGRES_USER`, `POSTGRES_DB`), services `postgres`, `mcp`, `collector`, `caddy`, uid 1000 = `Dockerfile` `USER`.
- Dump names `<kind>-<UTC>.dump`: `pull-backup.sh` accepts only that pattern; `backups/` is in `.gitignore`.
- `state.backup_pulled_at` is written only by `pull-backup.sh` as an ISO 8601 UTC string; `status` `_at` parses it with `fromisoformat` and reminds after `BACKUP_REMIND_DAYS`.
- Secrets: `openssl rand -hex 24` (lowercase: Caddy's path matcher ignores case); Caddy reads them from env only at start (`Caddyfile`), hence the `caddy` recreate in `rotate-secret.sh`.
- Secret length 32 (`deploy.sh` `SECRET_MIN`) is repeated in the `caddy` `entrypoint` of `docker-compose.yml` (`MCP_PATH_SECRET`, `MCP_TOKEN`; A20): change both together. A short secret makes `caddy` exit 1 on every start, also after `rotate-secret.sh`, `restore.sh` or a manual `up`.

## Invariants
- Hard rule 2: `deploy.sh` `env_value` only measures values; `rotate-secret.sh` prints the new secret once by design; invites never printed (`app/cli/import_channels.py`). Claude never reads `.env` or `backups/`.
- Data stays: no `docker compose down`, no `-v`; dumps under umask 077 as `.part`, then renamed; `restore.sh` asks to type the DB name and runs `pg_restore --single-transaction`.
- Shell variables override `.env` in compose: `deploy.sh`, `rotate-secret.sh` `unset` the secrets first.
- Lockout guards in `server-setup.sh`: the `deploy` key is verified before sudo, ufw and sshd; sshd hardening is last, dropped if `sshd -t` fails.

## How to change
- No recipe, no test. Shape sample: `rotate-secret.sh` (`set -euo pipefail`, `APP_DIR`, `die`, `step`). Check: `MSYS_NO_PATHCONV=1 docker compose exec -T dev bash -n ops/<name>.sh`.
- Logic → `app/cli/` with a test: sample `guide.sh` + `app/cli/guide.py` `main` + `tests/test_guide.py` `test_main_prints_class_name_only`; a `state` key → recipe 2.
- Update the script header and `docs/architecture/deploy.md` (wrappers: `app/cli/CLAUDE.md`). `Caddyfile`: `deploy.md` «Checking the Caddyfile» (`caddy validate`).

## Traps
- `server-setup.sh` has git mode 644 (copied by `scp`, run with `bash`); the others are 755.
- `deploy.sh` runs inside `main`: `git pull` may rewrite the file while bash reads it.
- `import-channels.sh`, `guide.sh set` `realpath` the host file before `cd`, then pipe it to `docker compose exec -T mcp` (the container cannot see host paths); `memory.sh export` writes `/tmp/memory-md` in the container, then `docker compose cp`.
- Pre-deploy (5) and nightly (7) dumps are rotated separately; `pull-backup.sh` takes the newest of either.
- `login.sh` uses `docker compose run`, which also starts `postgres` and `mcp` (not the stopped `collector`: it is not a dependency); `start` needs an existing container, so before the first `deploy.sh` it only warns; restoring `tgreader` makes `mcp` apply newer migrations on start.
- `pull-backup.sh` writes `state` with raw SQL, bypassing `set_state`: keep the value format `status` parses.

## Known issues
- A18 rotation reason «foreign calls» invisible in `tool_calls`
- A22 checked only by `bash -n`; none ever run live
- A23 the external MCP monitor is a manual step of the author (`docs/CHECKLIST.md`), nothing in the repo checks MCP from outside; no cleanup of `tool_calls`, `digests`
- A24 not in `tests/` or CI; `Caddyfile` only `caddy validate`
