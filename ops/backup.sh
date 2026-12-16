#!/usr/bin/env bash
# Nightly database dump. Run as deploy on the server from cron, e.g. (crontab -e):
#   30 2 * * * /srv/tg-reader/ops/backup.sh >>"$HOME/backup.log" 2>&1
# pg_dump -Fc inside the postgres container -> backups/nightly-<UTC>.dump
# (dir 700, file 600, written as .part then renamed); keeps the newest 7.
# Pre-deploy dumps (ops/deploy.sh) are separate and not counted.
# Exit code != 0 on failure; ops/pull-backup.sh warns when the newest dump is old.
set -euo pipefail

APP_DIR=$(cd "$(dirname "$0")/.." && pwd)
BACKUP_DIR=backups
BACKUP_KEEP=7
DB_USER=tgreader
DB_NAME=tgreader

die() {
  echo "ERROR: $*" >&2
  exit 1
}

cd "$APP_DIR"
umask 077
docker compose ps --status running --services | grep -qx postgres ||
  die "postgres is not running; no dump"
install -d -m 700 "$BACKUP_DIR"
dump="$BACKUP_DIR/nightly-$(date -u +%Y%m%dT%H%M%SZ).dump"
docker compose exec -T postgres pg_dump -U "$DB_USER" -d "$DB_NAME" -Fc >"$dump.part" || {
  rm -f "$dump.part"
  die "pg_dump failed"
}
mv "$dump.part" "$dump"
echo "$dump ($(du -h "$dump" | cut -f1))"
# shellcheck disable=SC2012 # own names <kind>-<UTC>.dump; ls -t gives the mtime order
ls -1t "$BACKUP_DIR"/nightly-*.dump | tail -n +"$((BACKUP_KEEP + 1))" | xargs -r rm --
