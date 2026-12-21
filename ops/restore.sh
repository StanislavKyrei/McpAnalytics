#!/usr/bin/env bash
# Restore a pg_dump -Fc file. Run as deploy on the server, in a terminal:
#   ops/restore.sh backups/nightly-<UTC>.dump              check database tg_restore_check
#   ops/restore.sh backups/nightly-<UTC>.dump tgreader     the live database
# Asks to type the database name. Created if missing; then pg_restore --clean
# --if-exists in one transaction (an error leaves the database as it was).
# Live database only: collector and mcp are stopped first and started again
# afterwards (mcp applies newer migrations on start), then OAuth after-restore
# runs in mcp: every token, code and pending login revoked, the login window
# closed, the legacy state and the last user reset printed. The check database
# is not used by the services, so they keep running. Never `down`, never `-v`.
# Exit 1: a failed pg_restore is reported first ("pg_restore failed; ...
# unchanged"); a successful one with unhealthy services after the start ->
# "restore done; services not healthy: see docker compose ps / logs"; a failed
# after-restore -> "restore done; after-restore failed: run ops/oauth.sh after-restore".
set -euo pipefail

APP_DIR=$(cd "$(dirname "$0")/.." && pwd)
DB_USER=tgreader
LIVE_DB=tgreader
CHECK_DB=tg_restore_check
WAIT_TIMEOUT_S=180

die() {
  echo "ERROR: $*" >&2
  exit 1
}
step() { echo "==> $*"; }

[ "$#" -ge 1 ] && [ "$#" -le 2 ] && [ -f "$1" ] || die "usage: $0 <dump> [database, default $CHECK_DB]"
dump=$(realpath "$1")
db=${2:-$CHECK_DB}
[[ $db =~ ^[a-z_][a-z0-9_]*$ ]] && [ "$db" != postgres ] && [[ $db != template* ]] ||
  die "bad database name '$db'"
cd "$APP_DIR"
docker compose ps --status running --services | grep -qx postgres || die "postgres is not running"

echo "Dump:     $dump"
echo "Database: $db (its current content is replaced)"
if [ "$db" = "$LIVE_DB" ]; then
  echo "LIVE database: collector and mcp stop for the restore. Data written after"
  echo "the dump is lost; to keep a copy, run ops/backup.sh first."
fi
read -r -p "Type the database name to continue: " answer
[ "$answer" = "$db" ] || die "not confirmed; nothing changed"

psql() { docker compose exec -T postgres psql -X -q -v ON_ERROR_STOP=1 -U "$DB_USER" "$@"; }

if [ "$(psql -d postgres -tA -c "SELECT 1 FROM pg_database WHERE datname = '$db'")" != 1 ]; then
  step "create database $db"
  docker compose exec -T postgres createdb -U "$DB_USER" "$db"
fi

if [ "$db" = "$LIVE_DB" ]; then
  step "stop collector and mcp"
  docker compose stop collector mcp
fi

step "pg_restore into $db"
ok=1
docker compose exec -T postgres pg_restore -U "$DB_USER" -d "$db" --clean --if-exists \
  --single-transaction <"$dump" || ok=0

healthy=1
if [ "$db" = "$LIVE_DB" ]; then
  step "start again (up to ${WAIT_TIMEOUT_S}s)"
  docker compose up -d --wait --wait-timeout "$WAIT_TIMEOUT_S" || {
    healthy=0
    docker compose ps
  }
fi
# The pg_restore result comes first: it says whether the database was replaced.
if [ "$ok" != 1 ]; then
  echo "ERROR: pg_restore failed; $db is unchanged (one transaction)" >&2
  [ "$healthy" = 1 ] ||
    echo "ERROR: services not healthy either: see docker compose ps / logs" >&2
  exit 1
fi
[ "$healthy" = 1 ] || die "restore done; services not healthy: see docker compose ps / logs"

if [ "$db" = "$LIVE_DB" ]; then
  # The dump brings back tokens and a login window of its time: revoke and close them.
  step "OAuth after-restore"
  docker compose exec -T mcp python -m app.cli.oauth after-restore ||
    die "restore done; after-restore failed: run ops/oauth.sh after-restore"
fi

psql -d "$db" -c "SELECT (SELECT count(*) FROM channels) AS channels, (SELECT count(*) FROM posts) AS posts"
if [ "$db" != "$LIVE_DB" ]; then
  echo "Remove the check database when done:"
  echo "  docker compose exec -T postgres dropdb -U $DB_USER $db"
fi
