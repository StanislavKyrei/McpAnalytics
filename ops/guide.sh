#!/usr/bin/env bash
# Quick edit of the rules without a deploy (app/cli/guide.py in the mcp container). Run as
# deploy on the server:
#   ops/guide.sh show > guide.md     the served guide (state.guide or app/mcp/guide.md);
#                                    the source line goes to stderr
#   ops/guide.sh set guide.md        store the file in state.guide, served from the next call;
#                                    refused (ERROR …, nothing written) unless its '## '
#                                    sections are digest, channel, deep, memory, each once
#   ops/guide.sh clear               delete state.guide: the file in the image is served again
# A deploy does not clear state.guide: after editing app/mcp/guide.md run `clear`.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"

if [ "${1:-}" != set ]; then
  cd "$root"
  exec docker compose exec -T mcp python -m app.cli.guide "$@"
fi

if [ "$#" -ne 2 ] || [ ! -f "$2" ]; then
  echo "usage: ops/guide.sh set <file>" >&2
  exit 1
fi
file="$(realpath "$2")"
cd "$root"
exec docker compose exec -T mcp python -m app.cli.guide set < "$file"
