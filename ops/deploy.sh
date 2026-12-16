#!/usr/bin/env bash
# Deploy tg-reader on the server. Run as deploy:
#   cd /srv/tg-reader && ops/deploy.sh      (or: bash ops/deploy.sh)
# Order: secrets check in .env (lengths only, values never printed) -> DB dump
# to backups/ (if postgres runs) -> git pull --ff-only -> up -d --build ->
# wait until healthy -> remove dangling images (old builds; a failure only
# warns). Never `down`, never `-v`: data volumes are not touched.
set -euo pipefail

APP_DIR=$(cd "$(dirname "$0")/.." && pwd)
ENV_FILE=.env
# An empty POSTGRES_PASSWORD makes compose silently use `local-only`;
# an empty MCP_PATH_SECRET would open //mcp.
SECRETS="POSTGRES_PASSWORD MCP_PATH_SECRET MCP_TOKEN"
SECRET_MIN=32
BACKUP_DIR=backups
BACKUP_KEEP=5 # pre-deploy dumps kept; nightly dumps (ops/backup.sh, host cron) are separate
DB_USER=tgreader
DB_NAME=tgreader
WAIT_TIMEOUT_S=180

die() {
  echo "ERROR: $*" >&2
  exit 1
}
step() { echo "==> $*"; }

# Value of NAME in .env as compose sees it (last line wins, quotes and CR
# stripped). Only ever compared or measured, never printed.
env_value() {
  local v
  v=$(sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1)
  v=${v%$'\r'}
  case $v in
  \"*\") v=${v:1:${#v}-2} ;;
  \'*\') v=${v:1:${#v}-2} ;;
  esac
  printf '%s' "$v"
}

# Everything runs from main: git pull may rewrite this file while bash reads it.
main() {
  cd "$APP_DIR"
  # Shell variables override .env in compose; make .env the only source.
  unset $SECRETS

  step "secrets in $ENV_FILE"
  [ -f "$ENV_FILE" ] || die "$APP_DIR/$ENV_FILE not found; create it (docs/CHECKLIST.md, server and first deploy)"
  local name value
  for name in $SECRETS; do
    value=$(env_value "$name")
    [ "${#value}" -ge "$SECRET_MIN" ] ||
      die "$name in $ENV_FILE is shorter than $SECRET_MIN characters; set it (openssl rand -hex 24) and re-run"
  done

  step "database dump"
  if docker compose ps --status running --services | grep -qx postgres; then
    install -d -m 700 "$BACKUP_DIR"
    local dump
    dump="$BACKUP_DIR/predeploy-$(date -u +%Y%m%dT%H%M%SZ).dump"
    umask 077
    docker compose exec -T postgres pg_dump -U "$DB_USER" -d "$DB_NAME" -Fc >"$dump.part" || {
      rm -f "$dump.part"
      die "pg_dump failed; nothing deployed"
    }
    mv "$dump.part" "$dump"
    echo "$dump ($(du -h "$dump" | cut -f1))"
    ls -1t "$BACKUP_DIR"/predeploy-*.dump | tail -n +"$((BACKUP_KEEP + 1))" | xargs -r rm --
  else
    echo "postgres is not running (first deploy?): no dump"
  fi
  # Back from the dump's 077: files git writes are copied into the image owned by root,
  # and the app (uid 1000) must read them (a 600 file -> PermissionError in mcp/collector).
  umask 022

  step "git pull"
  git pull --ff-only

  step "build and start"
  docker compose up -d --build

  step "wait until healthy (up to ${WAIT_TIMEOUT_S}s)"
  docker compose up -d --wait --wait-timeout "$WAIT_TIMEOUT_S" || {
    docker compose ps
    die "not healthy in ${WAIT_TIMEOUT_S}s; see: docker compose logs --tail 50 mcp"
  }
  docker compose ps

  step "remove dangling images"
  docker image prune -f ||
    echo "WARNING: image prune failed; run: docker image prune -f" >&2
  echo
  echo "Deployed $(git log -1 --format='%h %s')"
}

main "$@"
exit
