#!/usr/bin/env bash
# Channel memory rollback and export (app/cli/memory.py in the mcp container). Run as deploy
# on the server; `_global` = the memory about everything:
#   ops/memory.sh card-history econ_x            card versions, newest first
#   ops/memory.sh card-restore econ_x 6          v6 becomes the current card again (as a new
#                                                version; the current one stays in the history)
#   ops/memory.sh summary-revoke 123             cancel a topic summary: the previous summary
#                                                and its entries are read again
#   ops/memory.sh topic-merge "Ключевая ставка" "Ставка ЦБ"   move the first topic into the second
#   ops/memory.sh export /backup/memory-md       Markdown, a file per channel, into a host folder
# A refused command prints `ERROR …` and writes nothing.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"

if [ "${1:-}" != export ]; then
  cd "$root"
  exec docker compose exec -T mcp python -m app.cli.memory "$@"
fi

# export: the files are written inside the container, then copied to the host folder.
if [ "$#" -ne 2 ]; then
  echo "usage: ops/memory.sh export <dir>" >&2
  exit 1
fi
mkdir -p "$2"
dest="$(realpath "$2")"
tmp=/tmp/memory-md
cd "$root"
docker compose exec -T mcp rm -rf "$tmp"
docker compose exec -T mcp python -m app.cli.memory export "$tmp"
docker compose cp "mcp:$tmp/." "$dest"
docker compose exec -T mcp rm -rf "$tmp"
echo "Copied to $dest"
