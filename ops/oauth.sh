#!/usr/bin/env bash
# OAuth owner, login window, legacy access, reports (app/cli/oauth.py in the mcp container).
# Run as deploy on the server:
#   ops/oauth.sh user-create <login>     the owner (reader 1): password typed twice, then the
#                                        otpauth:// URI and base32 TOTP secret, printed once
#   ops/oauth.sh user-reset              new password and TOTP (tokens stay: run revoke-all)
#   ops/oauth.sh open [min]              open /login, /consent for min minutes (default state)
#   ops/oauth.sh close                   close the login window
#   ops/oauth.sh unlock                  clear the login attempt limits
#   ops/oauth.sh legacy on|off|until <YYYY-MM-DD>   path secret and MCP_TOKEN access
#   ops/oauth.sh clients | tokens | events          reports
#   ops/oauth.sh revoke-all              revoke every token, code and pending authorization
#   ops/oauth.sh after-restore           revoke-all + close, prints legacy and the last reset
# user-create and user-reset run with a tty (getpass); the rest with exec -T.
# A refused command prints `ERROR …` and writes nothing.
set -euo pipefail

cd "$(dirname "$0")/.."
case "${1:-}" in
  user-create | user-reset) exec docker compose exec mcp python -m app.cli.oauth "$@" ;;
  *) exec docker compose exec -T mcp python -m app.cli.oauth "$@" ;;
esac
