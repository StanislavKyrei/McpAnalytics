# Access and deployment

Source: concept «Access, security, deployment». On a mismatch the code (`Caddyfile`, `docker-compose.yml`, `ops/`) is right; fix this topic in the same change. `A<n>`/`N<n>` = a row of `docs/audit/known-issues.md`. Script table: `ops/AGENTS.md`; the scripts have no tests, only `bash -n` and shellcheck in CI (A22).

## Access to MCP (`Caddyfile`)
- One site `{$MCP_DOMAIN}`; Caddy gets and renews the TLS certificate itself (state in the `caddydata` volume) and redirects HTTP to HTTPS.
- A request is proxied to `mcp:8000` only if it comes from `{$ALLOWED_IPS}` (Caddy's `remote_ip`, the direct peer; no trusted proxies) and carries a secret (the IPs are shared by all claude.ai users, so the secret is the real guard, A18):
  - path secret: `/<MCP_PATH_SECRET>/mcp` → `uri strip_prefix` → `mcp:8000/mcp`;
  - header secret: `/mcp` with `Authorization: Bearer <MCP_TOKEN>` (exact match) → `mcp:8000/mcp`.
- Everything else, including a wrong IP, a wrong secret, `/healthz` and `/`, gets the same empty `404`.
- Each IP check sits inside the named matcher of its route (not a separate `handle`): the Caddyfile sorts `handle` blocks by path length, so a standalone deny block would run after the path-secret block.
- Both ways stay until the live answer-size measurement picks one (A1); then the other route, its secret and its `.env` name go.
- Caddy's path matcher ignores case: a mixed-case path secret loses entropy; `openssl rand -hex 24` (lowercase hex) does not.
- An empty `MCP_PATH_SECRET` would open `//mcp`; `ops/deploy.sh` refuses to run (before CI gate, dump, merge or build) if `POSTGRES_PASSWORD`, `MCP_PATH_SECRET` or `MCP_TOKEN` in `.env` is shorter than 32 characters (an empty `POSTGRES_PASSWORD` would make compose silently use `local-only`). The `caddy` service checks its two secrets itself on every start (`entrypoint`, «Compose services»), so `restore.sh`, `rotate-secret.sh` and a manual `docker compose up` cannot start Caddy with a short `MCP_PATH_SECRET` or `MCP_TOKEN` (A20); `POSTGRES_PASSWORD` is checked only by `deploy.sh`.

## Logs
- Site access log and the global `default` log both use `format filter` deleting `request>uri` and `request>headers>Authorization`. The global one is needed: error entries (`http.log.error.*`, e.g. a 502 when `mcp` is down) carry the request too and go to the default log, not the site log.
- The app has no access log (`access_log=False`, see `mcp-tools.md`). Who called what is in `tool_calls`.

## Server (`ops/server-setup.sh`)
- Ubuntu LTS, run once as root (re-run: `sudo bash` as `deploy`; idempotent). The author's steps: `docs/CHECKLIST.md` «Сервер и первый деплой».
- User `deploy` (uid 1000 = the prod image user), locked password, keys copied from `/root/.ssh/authorized_keys` (only `type base64`; options such as a provider's `command="…"` and comments are dropped), passwordless `sudo` (the only root access afterwards; the `docker` group is root-equivalent anyway), member of `docker`.
- Swap: `/swapfile` 2 GB in `/etc/fstab`, skipped if ≥ ~1.8 GiB swap is already active.
- Docker Engine + compose and buildx plugins from Docker's apt repository (versions not pinned; updates are manual).
- `/srv/tg-reader` owned by `deploy`: the repository clone, `.env` (mode 600) lives there.
- ufw: deny incoming; allow OpenSSH (22), 80/tcp, 443/tcp. Docker-published ports bypass ufw, so only `caddy` publishes ports.
- sshd hardening goes last, in `/etc/ssh/sshd_config.d/00-tg-reader.conf` (first file wins): `PasswordAuthentication no`, `KbdInteractiveAuthentication no`, `PermitRootLogin no`. Lockout guards: stop right after creating `deploy` (before sudo, ufw, sshd) if it has no key or misses a root key; stop if sshd is not on port 22 or `sshd_config` lacks the `sshd_config.d` include; remove the drop-in if `sshd -t` fails; check `sshd -T` shows both `no` values before reload.

## Deploy (`ops/deploy.sh`)
- Run as `deploy` in `/srv/tg-reader` (`ops/deploy.sh [--no-ci-check]`; the git mode is 755, fallback `bash ops/deploy.sh`; any other argument → usage error). Steps, each stops the script on failure:
  1. secrets: `POSTGRES_PASSWORD`, `MCP_PATH_SECRET`, `MCP_TOKEN` read from `.env` (last line wins, quotes and CR stripped), length ≥ 32; values are never printed. Shell variables of the same names are unset first: compose prefers them over `.env`.
  2. clean main (also with `--no-ci-check`; deploy only commits pushed to `main`): `git fetch --quiet`; `git status --porcelain` not empty (ignored files such as `.env`, `backups/` do not count) → `ERROR: local changes in the checkout (git status); deploy only a clean main`; `git symbolic-ref --short -q HEAD` not `main` (incl. a detached HEAD) → `ERROR: not on main`; `sha` = `git rev-parse @{u}` (the upstream, `origin/main`); `git merge-base --is-ancestor HEAD <sha>` fails → `ERROR: local commits not in <upstream>; deploy only commits pushed to main`.
  3. CI gate of `sha`: `<owner>/<repo>` is parsed from `git remote get-url origin` (`https://github.com/o/r[.git]` or `git@github.com:o/r[.git]`; any other form → error, the URL is not printed). `curl -fsS --max-time 20` of `GET https://api.github.com/repos/<owner>/<repo>/actions/workflows/ci.yml/runs?head_sha=<sha>&event=push&status=success&per_page=1` (public repo, no token; unauthenticated limit 60 requests/hour per IP); `"total_count"` read with `grep` (no `jq`). curl error (network, HTTP ≥ 400 incl. the rate limit) → `ERROR: cannot reach the GitHub API; retry, or ops/deploy.sh --no-ci-check`; count 0 or absent → `ERROR: CI of <short sha> is not green (yet): https://github.com/<owner>/<repo>/actions`; else `CI green: <short sha>`. `--no-ci-check` skips the API call with `WARNING: --no-ci-check: deploying <short sha> without checking its CI` (emergency: GitHub down).
  4. dump: if `postgres` is running, `pg_dump -Fc` (inside the container, local socket) → `backups/predeploy-<UTC>.dump` (dir 700, file 600, written as `.part` then renamed); the last 5 pre-deploy dumps are kept. First deploy: no dump.
  5. `git merge --ff-only <sha>` (the commit checked in steps 2–3, not whatever is pushed meanwhile), then `git rev-parse HEAD` must equal `sha` (else `ERROR: HEAD is not <short sha> after the merge; nothing built`); under `umask 022` (set right after the dump's 077: files git writes then are 600, root-owned in the image and unreadable for uid 1000 → `PermissionError`, the collector restarting; seen live 28.11.2026). The `prod` image also runs `chmod -R a+rX /app`, so a checkout made by hand under a strict umask still works.
  6. `docker compose up -d --build`, then `docker compose up -d --wait --wait-timeout 180` (healthy where a healthcheck exists, running otherwise); on timeout prints `docker compose ps` and exits 1.
  7. `docker image prune -f`: removes dangling images (the previous builds; N42); a failure only warns.
- No `down`, no `-v` anywhere. The body runs inside `main()`, so a `git merge` that changes the script does not affect the running copy.
- `backups/` is in `.gitignore`.

## Refetch (`ops/refetch.sh DAYS`)
- Run as `deploy` when stored posts must be loaded again, e.g. after the P6 deploy (rich posts read from then on; `DAYS` = days since July 2026, when the skipped rich posts began). Safe to repeat. Wraps `docker compose exec -T mcp python -m app.cli.refetch DAYS`: `last_collected_id` of `active` channels moves back to before the window, one transaction, then `NOTIFY` wakes the collector; the next pass loads the window again (no duplicates). Read marks stay: posts at or below a channel's mark come back as read. Then wait for the pass and check `status`. Details: `collector.md` «Refetch», `app/cli/AGENTS.md`.

## Backups (`ops/backup.sh`, `ops/pull-backup.sh`, `ops/restore.sh`)
- `backup.sh`: host cron as `deploy`, e.g. `30 2 * * * /srv/tg-reader/ops/backup.sh >>"$HOME/backup.log" 2>&1` (the exact line goes to `docs/CHECKLIST.md`). `pg_dump -Fc` inside the `postgres` container → `backups/nightly-<UTC>.dump` (umask 077: dir 700, file 600, `.part` then rename); keeps the newest 7 `nightly-*`; pre-deploy dumps are counted separately. Postgres not running or `pg_dump` failing → exit 1.
- `pull-backup.sh deploy@<server>` (or `TG_READER_SSH`): weekly from WSL on the PC. Newest `backups/*.dump` (nightly or pre-deploy) → `$TG_READER_BACKUP_DIR` (default `~/tg-reader-backups`, umask 077), downloaded via `ssh cat` as `.part`, sha256 compared with the server copy, then renamed. Warns if the newest dump is ≥ 48 h old (cron not running). Then sets `state.backup_pulled_at` (ISO 8601 UTC string) with `psql` in the `postgres` container over SSH; the only writer of this key. Local copies are never deleted.
- `restore.sh <dump> [db]` on the server: the database defaults to the check database `tg_restore_check`; `postgres` and `template*` are refused. Asks to type the database name. Creates it if missing, then `pg_restore --clean --if-exists --single-transaction` (an error leaves the database unchanged), prints the counts of `channels` and `posts`.
  - Live database (`tgreader`): `docker compose stop collector mcp` before, `docker compose up -d --wait` after (also after a failed restore; on timeout prints `docker compose ps`); `mcp` applies newer migrations on start. Data written after the dump is lost; the prompt suggests `ops/backup.sh` first.
  - Any other database (check): services keep running (they do not use it); the script prints the `dropdb` command to remove it afterwards.
  - Exit 1 (N44): a failed `pg_restore` is reported first, `ERROR: pg_restore failed; <db> is unchanged (one transaction)`, followed by `services not healthy either` if the start also timed out; a successful `pg_restore` with unhealthy services → `ERROR: restore done; services not healthy: see docker compose ps / logs` (no counts printed).

## Secret rotation (`ops/rotate-secret.sh path|token`)
- `path` → `MCP_PATH_SECRET`, `token` → `MCP_TOKEN`. New value `openssl rand -hex 24`, written with `sed -i -f <(printf …)` (GNU sed keeps mode 600) and checked with `grep -qxF -f <(printf …)`: the value never appears in any process argv (`ps`, `/proc/*/cmdline`), since `printf` is a builtin; the other secret is unchanged.
- `docker compose up -d --no-deps --force-recreate --wait caddy`: Caddy reads the secrets from env only at container start. A changed env value already changes the service config hash (compose would recreate), `--force-recreate` makes it unconditional, `--no-deps` leaves `mcp` and `postgres` running. The certificate stays in `caddydata`.
- Prints the new URL (`https://<MCP_DOMAIN>/<secret>/mcp`) or header (`Authorization: Bearer <token>`) once, plus the claude.ai steps: remove the connector, add it again, check with `status` in a new chat. The old value stops working at once.

## Compose services
| Service | Image | Profile | Volumes | Ports | Memory |
| --- | --- | --- | --- | --- | --- |
| `postgres` | `postgres:18.7` | — | `pgdata` | none | 512m |
| `mcp` | project image, target `prod` | — | none | `8000` internal only | 256m |
| `collector` | project image, target `prod` | `prod` | `tgsession:/session` (only here) | none | 256m |
| `caddy` | `caddy:2.11.9` | `prod` | `./Caddyfile` (ro), `caddydata:/data` | 80, 443 (TCP) | 128m |
| `dev` | project image, target `dev` | `dev` | `.:/app` | none | — |

- `postgres`: `command` sets `shared_buffers=128MB`, `work_mem=8MB`, `max_connections=20` (fits the 512m limit; the pool is small), `log_error_verbosity=terse` (no DETAIL/HINT/QUERY/CONTEXT in the DB log: a «Failing row contains» DETAIL could hold `channels.invite`); healthcheck `pg_isready -U tgreader -d tgreader`.
- `restart: unless-stopped` on `postgres`, `mcp`, `collector`, `caddy`; not on `dev`.
- `dev` env: `DATABASE_URL`, `TEST_ADMIN_URL` (the `postgres` database, for creating test databases), `PYTEST_XDIST_AUTO_NUM_WORKERS=4` (`-n auto` uses 4 workers).

- Logs of all services: driver `local`, `max-size 10m`, `max-file 5` (size only, no age limit; N1).
- `mcp` healthcheck: `GET /healthz` (`SELECT 1` through the pool) every 30 s, inside the server only; the external check of MCP is a manual HTTP monitor set up by the author (`docs/CHECKLIST.md`), nothing in the repo does it; `tool_calls`, `digests` growth is not handled (A23).
- `caddy` depends on `mcp` (started, not healthy): until `mcp` answers, Caddy returns 502.
- `caddy` `entrypoint` is `sh -c <check> caddy-entrypoint`: it exits 1 with `caddy: <NAME> is shorter than 32 characters; set it in .env (openssl rand -hex 24) and run ops/deploy.sh` if `MCP_PATH_SECRET` or `MCP_TOKEN` is under 32 chars (= `deploy.sh` `SECRET_MIN`), else `exec "$@"`, i.e. `command` = the image's CMD `caddy run --config /etc/caddy/Caddyfile --adapter caddyfile` (copied from `caddy:2.11.9`; re-check on an image bump). `$$` in compose defers the check to the container, so `docker compose config` and the local `up` (no `caddy`) work without `.env`. With `restart: unless-stopped` a short secret makes Caddy restart in a loop, MCP stays closed; `docker compose logs caddy` shows the line.
- `collector` depends on `postgres` and `mcp` healthy (`mcp` applies migrations). Healthcheck `python -m app.collector.health` every 5 min (`start_period: 1m`, `start_interval: 5s`: checks every 5 s right after a start, so `up --wait` does not wait 5 min; the key needs Docker Engine ≥ 25, which already defaults to 5 s; N43): exit 1 if `state.last_pass` has `fatal` (the connect or the session probe failed: `unhealthy: last pass failed: <ClassName>`); else exit 0 if `state.last_pass` is younger than `state.pass_stale_min` (60) minutes, or if there is no `last_pass` yet (fresh install waiting for `ops/login.sh`: an unhealthy collector would fail `up --wait` in `ops/deploy.sh`); else 1. A pass skipped by `flood_until` writes no `last_pass`, so a long flood pause turns it unhealthy. A dead session (revoked key) makes every pass fail the probe: the collector stays unhealthy, so `ops/deploy.sh` (`up --wait`) fails until `ops/login.sh` is run; `deploy.sh` itself does not change. Prints one line; a DB error prints the class name only.
- `ops/login.sh` = `stop collector` → `docker compose run --rm collector python -m app.collector.login` → `start collector` (always; a failed start only warns), exit code = the login's: same image, env and volume as the service; `run` also starts `postgres` and `mcp`. After a dead session it is what makes `ops/deploy.sh` pass `--wait` again.
- The prod image creates `/session` owned by uid 1000, mode 700; a new `tgsession` volume copies that, so the collector can write `/session/tg.session`.
- `docker compose down` never with `-v`.

## Profiles
- No profile (local, no `.env`): `postgres` + `mcp`. `--profile dev` adds `dev` for tests and lint.
- `prod` (server, `COMPOSE_PROFILES=prod` in `.env`): adds `caddy` and `collector`. Locally `caddy` is not needed: no domain.
- Compose interpolates the whole file regardless of profiles, so `caddy` env uses `${VAR:-default}` (not `${VAR:?}`): `docker compose config` must work without `.env`.

## Env (`.env.example` lists names)
| Name | Used by | Note |
| --- | --- | --- |
| `COMPOSE_PROFILES` | compose | `prod` on the server |
| `POSTGRES_PASSWORD` | postgres, mcp, collector, dev | 32+ chars, `openssl rand -hex 24`; default `local-only` (local only). `DATABASE_URL` is built by compose. Applied only when the `pgdata` volume is first initialised; to change it later: `docker compose exec postgres psql -U tgreader -d tgreader`, there `\password tgreader` (= `ALTER USER`, the password stays out of shell history), then edit `.env` and run `ops/deploy.sh` (recreates the services with the new value and checks the secrets, A20; its dump uses the local socket). Editing `.env` alone is not enough: it only locks `mcp` and `collector` out (`docs/CHECKLIST.md` «`.env`») |
| `MCP_DOMAIN` | caddy | e.g. `mcp.example.com`; default `localhost` |
| `ALLOWED_IPS` | caddy | space-separated CIDRs; default `160.79.104.0/21 153.61.208.0/20` (Anthropic outbound IPv4, [platform.claude.com/docs/en/api/ip-addresses](https://platform.claude.com/docs/en/api/ip-addresses), checked 2026-11-25; no IPv6). Debugging a refused connector: `docs/CHECKLIST.md`, step «Подключение коннектора claude.ai» |
| `MCP_PATH_SECRET` | caddy | 32+ chars, `openssl rand -hex 24` |
| `MCP_TOKEN` | caddy | 32+ chars, `openssl rand -hex 24` |
| `TG_API_ID`, `TG_API_HASH`, `HEALTHCHECK_URL` | collector | default empty: the collector waits (one log line) until `TG_API_ID`/`TG_API_HASH` and the session exist; `HEALTHCHECK_URL` empty → no ping |

## Checking the Caddyfile
`bash ci/static.sh` does both checks below (image and `ALLOWED_IPS` default read from `docker-compose.yml`, dummy 48-char secrets): `caddy validate`, and `caddy fmt` output diffed against the file (`caddy fmt --diff` exits 0 even on a diff); a difference → `FAIL`, fix with `caddy fmt --overwrite`. By hand:
`MSYS_NO_PATHCONV=1 docker run --rm -e MCP_DOMAIN=localhost -e MCP_PATH_SECRET=<32 chars> -e MCP_TOKEN=<32 chars> -e ALLOWED_IPS="160.79.104.0/21 153.61.208.0/20" -v "$PWD/Caddyfile":/etc/caddy/Caddyfile caddy:2.11.9 caddy validate --config /etc/caddy/Caddyfile` → `Valid configuration`. Also keep `caddy fmt` clean (validate warns otherwise). This checks syntax only; the IP and secret matchers are exercised by `bash ci/smoke.sh` («CI»).

Through the compose service (also runs the secret check of the entrypoint; dummy values, no ports published): `MSYS_NO_PATHCONV=1 MCP_PATH_SECRET=<32 chars> MCP_TOKEN=<32 chars> docker compose --profile prod run --rm caddy caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile` → `Valid configuration`; `MCP_PATH_SECRET=short docker compose --profile prod run --rm caddy` → exit 1 with the `shorter than 32 characters` line. `run` also starts `postgres` and `mcp` and creates the `caddydata` volume.

## CI (`.github/workflows/ci.yml`)
Workflow `ci`. Triggers: `pull_request` and `push` to `main`, `workflow_dispatch` (plain pushes of a task branch run nothing). `permissions: contents: read`; concurrency group `ci-<ref>`, only PR runs are cancelled by a newer one (runs on `main` feed the deploy gate). Job names are the required checks of the `main` branch protection:
- `static` (`fetch-depth: 0`): `bash ci/static.sh "$BASE"` — `bash -n` and shellcheck of `ops/*.sh`, `ci/*.sh`; actionlint of the workflows; `caddy validate` and `caddy fmt` of the `Caddyfile`; the migration guard against BASE (Hard rule 7). BASE: PR → the base commit; push → `github.event.before` (all zeros → empty); dispatch → empty (guard skipped). GitHub context values reach `run:` only through `env:`.
- `test`: `docker compose --profile dev up -d --build dev`, lint (`ruff check`, `ruff format --check`), `pytest -q -n auto --cov=app --cov-report=term:skip-covered` (no threshold), `coverage report --format=markdown` into the job summary.
- `smoke` (`fetch-depth: 0`, `timeout-minutes: 30`): `bash ci/smoke.sh "$BASE"`, BASE as in `static` (empty → clean start). Compose project `tg-reader-smoke` only, profile `prod`, a temp env file with fresh random secrets (never printed) and empty TG vars. With BASE the stack of BASE (a detached `git worktree`) comes up first, then HEAD on the same volumes, as `ops/deploy.sh` upgrades the server. Checks: `postgres`, `mcp`, `collector` healthy, `caddy` running; the highest applied migration = the highest `db/migrations/NNN`; `/healthz` 200 inside `mcp`; through Caddy (`curl -4 -k https://localhost`): both secrets reach `mcp` (`initialize`, `tools/list`), every other route 404, HTTP → 308, an `ALLOWED_IPS` outside the client → 404, a short `MCP_TOKEN` stops `caddy` (A20); the logs of `caddy` and `mcp` hold no secret. Builds the prod image (the only build of it in CI). On exit `down -v` of `tg-reader-smoke` (the only `-v` in the repo); on failure `ps` and the last log lines first, secrets masked. Locally: free ports 80, 443; minutes.

No secrets in GitHub: `test` runs on the compose defaults, `smoke` makes fresh random ones per run. Not in CI: `restore.sh` / `server-setup.sh` runs (A22), `ops/deploy.sh` itself, real Telegram, speed on real volume, the claude.ai client (A24).
