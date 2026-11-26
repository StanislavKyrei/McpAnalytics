#!/usr/bin/env bash
# Restore a pg_dump -Fc file. Run as deploy on the server, in a terminal:
#   ops/restore.sh backups/nightly-<UTC>.dump              check database tg_restore_check
#   ops/restore.sh backups/nightly-<UTC>.dump tgreader     the live database
# Asks to type the database name. Created if missing; then pg_restore --clean
# --if-exists in one transaction (an error leaves the database as it was).
# Live database only: collector and mcp are stopped first and started again
# afterwards (mcp applies newer migrations on start). The check database is not
# used by the services, so they keep running. Never `down`, never `-v`.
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

if [ "$db" = "$LIVE_DB" ]; then
  step "start again (up to ${WAIT_TIMEOUT_S}s)"
  docker compose up -d --wait --wait-timeout "$WAIT_TIMEOUT_S" || {
    docker compose ps
    die "not healthy in ${WAIT_TIMEOUT_S}s; see: docker compose logs --tail 50 mcp"
  }
fi
[ "$ok" = 1 ] || die "pg_restore failed; $db is unchanged (one transaction)"

psql -d "$db" -c "SELECT (SELECT count(*) FROM channels) AS channels, (SELECT count(*) FROM posts) AS posts"
if [ "$db" != "$LIVE_DB" ]; then
  echo "Remove the check database when done:"
  echo "  docker compose exec -T postgres dropdb -U $DB_USER $db"
fi
