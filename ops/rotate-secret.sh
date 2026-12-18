#!/usr/bin/env bash
# Replace one MCP access secret and restart Caddy. Run as deploy on the server:
#   ops/rotate-secret.sh path     new MCP_PATH_SECRET (secret in the URL)
#   ops/rotate-secret.sh token    new MCP_TOKEN (Authorization: Bearer header)
# Writes a fresh random value into .env (nothing else changes), recreates only
# the caddy container (it reads the secrets from env at start), then prints the
# new address or header ONCE with the steps in claude.ai. The old value stops
# working right away. Reason to run: a leak or foreign calls in tool_calls.
set -euo pipefail

APP_DIR=$(cd "$(dirname "$0")/.." && pwd)
ENV_FILE=.env
WAIT_TIMEOUT_S=60

die() {
  echo "ERROR: $*" >&2
  exit 1
}
step() { echo "==> $*"; }

case "${1:-}" in
path) NAME=MCP_PATH_SECRET ;;
token) NAME=MCP_TOKEN ;;
*) die "usage: $0 path|token" ;;
esac

cd "$APP_DIR"
# Shell variables override .env in compose; make .env the only source.
unset MCP_PATH_SECRET MCP_TOKEN
[ -f "$ENV_FILE" ] || die "$APP_DIR/$ENV_FILE not found"
grep -q "^$NAME=" "$ENV_FILE" || die "no $NAME= line in $ENV_FILE"
domain=$(sed -n 's/^MCP_DOMAIN=//p' "$ENV_FILE" | tail -n 1)
domain=${domain%$'\r'}
[ -n "$domain" ] || die "MCP_DOMAIN is empty in $ENV_FILE"

step "new $NAME in $ENV_FILE"
# Lowercase hex: sed-safe, and Caddy's path matcher ignores case anyway.
new=$(openssl rand -hex 24)
# The value never goes into argv (ps, /proc/*/cmdline): printf is a builtin and
# sed, grep read their script and pattern from a pipe. GNU sed keeps mode 600.
sed -i -f <(printf 's/^%s=.*/%s=%s/\n' "$NAME" "$NAME" "$new") "$ENV_FILE"
grep -qxF -f <(printf '%s=%s\n' "$NAME" "$new") "$ENV_FILE" || die "$ENV_FILE was not updated"

# A changed env value changes the service config, so compose would recreate
# caddy anyway; --force-recreate makes it explicit, --no-deps leaves mcp and
# postgres alone. The certificate stays in the caddydata volume.
step "restart caddy"
docker compose up -d --no-deps --force-recreate --wait --wait-timeout "$WAIT_TIMEOUT_S" caddy ||
  die "caddy did not start; see: docker compose logs --tail 50 caddy"

echo
echo "Shown once; copy it now, then clear the screen (clear)."
if [ "$NAME" = MCP_PATH_SECRET ]; then
  echo "  New connector URL: https://$domain/$new/mcp"
  echo
  echo "In claude.ai: Settings -> Connectors -> remove the tg-reader connector ->"
  echo "Add custom connector -> name tg-reader, the URL above, no authentication."
else
  echo "  New header: Authorization: Bearer $new"
  echo
  echo "In claude.ai: Settings -> Connectors -> remove the tg-reader connector ->"
  echo "Add custom connector -> name tg-reader, URL https://$domain/mcp,"
  echo "Request headers: the header above."
fi
echo "Then check in a new chat: call status. The other secret is unchanged;"
echo "after a leak of the whole setup rotate it too: $0 $([ "$1" = path ] && echo token || echo path)"
