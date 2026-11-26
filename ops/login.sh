#!/usr/bin/env bash
# Log the collector's Telegram account in. Run as deploy on the server, in a terminal:
#   ops/login.sh
# Asks for the phone, the code from Telegram and the 2FA password (code and
# password are not echoed). Saves the session to /session/tg.session (mode 600)
# in the volume mounted only into the collector. Already logged in -> asks nothing.
# The collector is stopped first (no second session while logging in) and always
# started again afterwards, so it makes its first pass with the new session at
# once; a failed start is only a warning. Exit code = the login's.
# Also after a dead session (status `FAILED: ...`, collector unhealthy).
# Before the first login: stop the old system's worker and end its session
# (docs/CHECKLIST.md).
set -euo pipefail

APP_DIR=$(cd "$(dirname "$0")/.." && pwd)

step() { echo "==> $*"; }

cd "$APP_DIR"
step "stop collector"
docker compose stop collector

step "login"
code=0
docker compose run --rm collector python -m app.collector.login || code=$?

step "start collector"
docker compose start collector ||
  echo "WARNING: collector did not start; run: docker compose up -d collector" >&2
exit "$code"
