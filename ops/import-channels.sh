#!/usr/bin/env bash
# Import the channel list. Run as deploy on the server, after ops/login.sh:
#   ops/import-channels.sh channels.csv
# CSV `target,groups,side` (sample: ops/channels.example.csv): target = @name, name,
# t.me/name, https://t.me/+hash or t.me/joinchat/hash; groups split by `;`.
# New channels get status `new` and the collector is woken; reruns add no duplicates.
# Any bad row -> nothing is imported. Invite links are never printed.
set -euo pipefail

if [ "$#" -ne 1 ] || [ ! -f "$1" ]; then
  echo "usage: ops/import-channels.sh channels.csv" >&2
  exit 1
fi
csv="$(realpath "$1")"
cd "$(dirname "$0")/.."
docker compose exec -T mcp python -m app.cli.import_channels < "$csv"
