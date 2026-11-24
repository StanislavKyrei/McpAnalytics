# Access and deployment

Source: concept «Доступ, безопасность, развёртывание». On a mismatch the code (`Caddyfile`, `docker-compose.yml`, `ops/`) is right; fix this topic in the same subtask.

## Access to MCP (`Caddyfile`)
- One site `{$MCP_DOMAIN}`; Caddy gets and renews the TLS certificate itself (state in the `caddydata` volume) and redirects HTTP to HTTPS.
- A request is proxied to `mcp:8000` only if it comes from `{$ALLOWED_IPS}` (Caddy's `remote_ip`, the direct peer; no trusted proxies) and carries a secret:
  - path secret: `/<MCP_PATH_SECRET>/mcp` → `uri strip_prefix` → `mcp:8000/mcp`;
  - header secret: `/mcp` with `Authorization: Bearer <MCP_TOKEN>` (exact match) → `mcp:8000/mcp`.
- Everything else, including a wrong IP, a wrong secret, `/healthz` and `/`, gets the same empty `404`.
- Each IP check sits inside the named matcher of its route (not a separate `handle`): the Caddyfile sorts `handle` blocks by path length, so a standalone deny block would run after the path-secret block.
- Both ways stay until acceptance (plan item 1.12) keeps one.
- Caddy's path matcher ignores case: a mixed-case path secret loses entropy; `openssl rand -hex 24` (lowercase hex) does not.
- An empty `MCP_PATH_SECRET` would open `//mcp`; `ops/deploy.sh` refuses to run (before dump, pull or build) if `MCP_PATH_SECRET` or `MCP_TOKEN` in `.env` is shorter than 32 characters.

## Logs
- Site access log and the global `default` log both use `format filter` deleting `request>uri` and `request>headers>Authorization`. The global one is needed: error entries (`http.log.error.*`, e.g. a 502 when `mcp` is down) carry the request too and go to the default log, not the site log.
- The app has no access log (`access_log=False`, see `mcp-tools.md`). Who called what is in `tool_calls`.

## Server (`ops/server-setup.sh`)
- Ubuntu LTS, run once as root (re-run: `sudo bash` as `deploy`; idempotent). The author's steps: `docs/CHECKLIST.md` «Пункт 1».
- User `deploy` (uid 1000 = the prod image user), locked password, keys copied from `/root/.ssh/authorized_keys` (only `type base64`; options such as a provider's `command="…"` and comments are dropped), passwordless `sudo` (the only root access afterwards; the `docker` group is root-equivalent anyway), member of `docker`.
- Swap: `/swapfile` 2 GB in `/etc/fstab`, skipped if ≥ ~1.8 GiB swap is already active.
- Docker Engine + compose and buildx plugins from Docker's apt repository (versions not pinned; updates are manual).
- `/srv/tg-reader` owned by `deploy`: the repository clone, `.env` (mode 600) lives there.
- ufw: deny incoming; allow OpenSSH (22), 80/tcp, 443/tcp. Docker-published ports bypass ufw, so only `caddy` publishes ports.
- sshd hardening goes last, in `/etc/ssh/sshd_config.d/00-tg-reader.conf` (first file wins): `PasswordAuthentication no`, `KbdInteractiveAuthentication no`, `PermitRootLogin no`. Lockout guards: stop right after creating `deploy` (before sudo, ufw, sshd) if it has no key or misses a root key; stop if sshd is not on port 22 or `sshd_config` lacks the `sshd_config.d` include; remove the drop-in if `sshd -t` fails; check `sshd -T` shows both `no` values before reload.

## Deploy (`ops/deploy.sh`)
- Run as `deploy` in `/srv/tg-reader` (`ops/deploy.sh`; the git mode is 755, fallback `bash ops/deploy.sh`). Steps, each stops the script on failure:
  1. secrets: `MCP_PATH_SECRET`, `MCP_TOKEN` read from `.env` (last line wins, quotes and CR stripped), length ≥ 32; values are never printed. Shell variables of the same names are unset first: compose prefers them over `.env`.
  2. dump: if `postgres` is running, `pg_dump -Fc` (inside the container, local socket) → `backups/predeploy-<UTC>.dump` (dir 700, file 600, written as `.part` then renamed); the last 5 pre-deploy dumps are kept. First deploy: no dump.
  3. `git pull --ff-only`.
  4. `docker compose up -d --build`, then `docker compose up -d --wait --wait-timeout 180` (healthy where a healthcheck exists, running otherwise); on timeout prints `docker compose ps` and exits 1.
- No `down`, no `-v` anywhere. The body runs inside `main()`, so a `git pull` that changes the script does not affect the running copy.
- `backups/` is in `.gitignore`.

## Secret rotation (`ops/rotate-secret.sh path|token`)
- `path` → `MCP_PATH_SECRET`, `token` → `MCP_TOKEN`. New value `openssl rand -hex 24`, written with `sed -i` (GNU sed keeps mode 600); the other secret is unchanged.
- `docker compose up -d --no-deps --force-recreate --wait caddy`: Caddy reads the secrets from env only at container start. A changed env value already changes the service config hash (compose would recreate), `--force-recreate` makes it unconditional, `--no-deps` leaves `mcp` and `postgres` running. The certificate stays in `caddydata`.
- Prints the new URL (`https://<MCP_DOMAIN>/<secret>/mcp`) or header (`Authorization: Bearer <token>`) once, plus the claude.ai steps: remove the connector, add it again, check with `ping` in a new chat. The old value stops working at once.

## Compose services
| Service | Image | Profile | Volumes | Ports | Memory |
| --- | --- | --- | --- | --- | --- |
| `postgres` | `postgres:18.7` | — | `pgdata` | none | 512m |
| `mcp` | project image, target `prod` | — | none | `8000` internal only | 256m |
| `caddy` | `caddy:2.11.9` | `prod` | `./Caddyfile` (ro), `caddydata:/data` | 80, 443 (TCP) | 128m |
| `dev` | project image, target `dev` | `dev` | `.:/app` | none | — |

- Logs of all services: driver `local`, `max-size 10m`, `max-file 5`.
- `caddy` depends on `mcp` (started, not healthy): until `mcp` answers, Caddy returns 502.
- `docker compose down` never with `-v`.

## Profiles
- No profile (local, no `.env`): `postgres` + `mcp`. `--profile dev` adds `dev` for tests and lint.
- `prod` (server, `COMPOSE_PROFILES=prod` in `.env`): adds `caddy` (and the collector later). Locally `caddy` is not needed: no domain.
- Compose interpolates the whole file regardless of profiles, so `caddy` env uses `${VAR:-default}` (not `${VAR:?}`): `docker compose config` must work without `.env`.

## Env (`.env.example` lists names)
| Name | Used by | Note |
| --- | --- | --- |
| `COMPOSE_PROFILES` | compose | `prod` on the server |
| `POSTGRES_PASSWORD` | postgres, mcp, dev | `DATABASE_URL` is built by compose |
| `MCP_DOMAIN` | caddy | e.g. `mcp.example.com`; default `localhost` |
| `ALLOWED_IPS` | caddy | space-separated CIDRs; default `160.79.104.0/21` (Anthropic) |
| `MCP_PATH_SECRET` | caddy | 32+ chars, `openssl rand -hex 24` |
| `MCP_TOKEN` | caddy | 32+ chars, `openssl rand -hex 24` |
| `TG_API_ID`, `TG_API_HASH`, `HEALTHCHECK_URL` | collector (item 2) | |

## Checking the Caddyfile
`MSYS_NO_PATHCONV=1 docker run --rm -e MCP_DOMAIN=localhost -e MCP_PATH_SECRET=<32 chars> -e MCP_TOKEN=<32 chars> -e ALLOWED_IPS=127.0.0.1/32 -v "$PWD/Caddyfile":/etc/caddy/Caddyfile caddy:2.11.9 caddy validate --config /etc/caddy/Caddyfile` → `Valid configuration`. Also keep `caddy fmt` clean (validate warns otherwise).
