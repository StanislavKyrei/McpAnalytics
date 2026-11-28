#!/usr/bin/env bash
# Load the last DAYS of posts again (app/cli/refetch.py in the mcp container). Run as deploy
# on the server:
#   ops/refetch.sh DAYS     DAYS >= 1
# Moves last_collected_id of every active channel back, in one transaction, to the newest
# stored post older than DAYS (none: the oldest post of the window minus 1; no posts: the
# channel is left alone), then wakes the collector; its next pass loads those posts again
# (upsert, no duplicates). Read marks are not touched: posts at or below a channel's read mark
# come back as read (search, channel_posts, get_posts show them; fetch_new does not).
# Prints `rewound <name>: <old> -> <new>, read up to <read mark>` per channel and
# `N channels rewound`; a failure prints `ERROR: refetch failed (<Class>)`, exit 1.
set -euo pipefail

cd "$(dirname "$0")/.."
exec docker compose exec -T mcp python -m app.cli.refetch "$@"
