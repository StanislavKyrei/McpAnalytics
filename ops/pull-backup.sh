#!/usr/bin/env bash
# Copy the newest server dump to this PC, weekly. Run in WSL from the repository:
#   ops/pull-backup.sh deploy@<server>      (or set TG_READER_SSH=deploy@<server>)
# Takes the newest backups/*.dump on the server (nightly or pre-deploy), saves it
# to $TG_READER_BACKUP_DIR (default ~/tg-reader-backups; dir 700, file 600),
# checks the sha256 against the server copy, then sets state.backup_pulled_at
# (ISO 8601 UTC) so that `status` stops reminding. Local copies are never deleted.
set -euo pipefail

HOST=${1:-${TG_READER_SSH:-}}
REMOTE_DIR=/srv/tg-reader
LOCAL_DIR=${TG_READER_BACKUP_DIR:-$HOME/tg-reader-backups}
STALE_H=48 # newest dump older than this -> warning (nightly cron not running?)
DB_USER=tgreader
DB_NAME=tgreader

die() {
  echo "ERROR: $*" >&2
  exit 1
}
step() { echo "==> $*"; }

[ -n "$HOST" ] || die "usage: $0 deploy@<server> (or set TG_READER_SSH)"
umask 077

step "newest dump on $HOST"
# shellcheck disable=SC2029 # REMOTE_DIR, remote, DB_* expand here on purpose (fixed or checked values)
remote=$(ssh "$HOST" "ls -1t $REMOTE_DIR/backups/*.dump 2>/dev/null | head -n 1")
[[ $remote =~ ^$REMOTE_DIR/backups/[a-z]+-[0-9]{8}T[0-9]{6}Z\.dump$ ]] ||
  die "no dump in $REMOTE_DIR/backups; check the backup.sh cron line on the server"
# shellcheck disable=SC2029 # REMOTE_DIR, remote, DB_* expand here on purpose (fixed or checked values)
info=$(ssh "$HOST" "stat -c %Y '$remote' | tr '\n' ' ' && sha256sum '$remote'")
read -r mtime sum _ <<<"$info"
age_h=$((($(date +%s) - mtime) / 3600))
echo "$remote (${age_h}h old)"
[ "$age_h" -lt "$STALE_H" ] ||
  echo "WARNING: the newest dump is ${age_h}h old; check the backup.sh cron line on the server" >&2

step "download to $LOCAL_DIR"
install -d -m 700 "$LOCAL_DIR"
local_file="$LOCAL_DIR/$(basename "$remote")"
# shellcheck disable=SC2029 # REMOTE_DIR, remote, DB_* expand here on purpose (fixed or checked values)
ssh "$HOST" "cat '$remote'" >"$local_file.part" || {
  rm -f "$local_file.part"
  die "download failed"
}
[ "$(sha256sum "$local_file.part" | cut -d' ' -f1)" = "$sum" ] || {
  rm -f "$local_file.part"
  die "checksum mismatch; run again"
}
mv "$local_file.part" "$local_file"
echo "$local_file ($(du -h "$local_file" | cut -f1))"

step "state.backup_pulled_at"
# shellcheck disable=SC2029 # REMOTE_DIR, remote, DB_* expand here on purpose (fixed or checked values)
ssh "$HOST" "cd $REMOTE_DIR && docker compose exec -T postgres psql -X -q -v ON_ERROR_STOP=1 -U $DB_USER -d $DB_NAME" <<'SQL'
INSERT INTO state (key, value)
VALUES ('backup_pulled_at',
        to_jsonb(to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"+00:00"')))
ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value;
SQL
echo "Done."
