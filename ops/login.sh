#!/usr/bin/env bash
# Log the collector's Telegram account in. Run as deploy on the server, in a terminal:
#   ops/login.sh
# Asks for the phone, the code from Telegram and the 2FA password (code and
# password are not echoed). Saves the session to /session/tg.session (mode 600)
# in the volume mounted only into the collector. Already logged in -> asks nothing.
# Before it: stop the old system's worker and end its session (docs/CHECKLIST.md).
set -euo pipefail

cd "$(dirname "$0")/.."
docker compose run --rm collector python -m app.collector.login
