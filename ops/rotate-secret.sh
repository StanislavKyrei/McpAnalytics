#!/usr/bin/env bash
# Replace one legacy MCP access secret and restart the containers reading it.
# Run as deploy on the server:
#   ops/rotate-secret.sh path     new MCP_PATH_SECRET (secret in the URL); recreates caddy
#   ops/rotate-secret.sh token    new MCP_TOKEN (Authorization: Bearer header, also sent by
#                                 Caddy on the path-secret route); recreates mcp and caddy
# Writes a fresh random value into .env (nothing else changes), recreates the
# containers (they read the secrets from env at start), then prints the new
# legacy address or header ONCE with the steps in claude.ai. The old value stops
# working right away. The OAuth connector (sign-in, no secret in the URL) is not
# affected: revoke its tokens with ops/oauth.sh revoke-all. Reason to run: a leak
# or foreign calls in tool_calls.
set -euo pipefail

APP_DIR=$(cd "$(dirname "$0")/.." && pwd)
ENV_FILE=.env
# mcp turns healthy only after its first healthcheck (interval 30s).
WAIT_TIMEOUT_S=120

die() {
  echo "ERROR: $*" >&2
  exit 1
}
step() { echo "==> $*"; }

case "${1:-}" in
path)
  NAME=MCP_PATH_SECRET
  SERVICES=(caddy)
  ;;
token)
  NAME=MCP_TOKEN
  SERVICES=(mcp caddy)
  ;;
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
# them anyway; --force-recreate makes it explicit, --no-deps leaves postgres and
# collector alone. MCP_TOKEN is read by both mcp (the legacy check, a digest made
# at start) and caddy (header_up); MCP_PATH_SECRET by caddy only. The
# certificate stays in the caddydata volume.
step "restart ${SERVICES[*]}"
docker compose up -d --no-deps --force-recreate --wait --wait-timeout "$WAIT_TIMEOUT_S" \
  "${SERVICES[@]}" ||
  die "${SERVICES[*]} did not start; see: docker compose logs --tail 50 ${SERVICES[*]}"

echo
echo "Shown once; copy it now, then clear the screen (clear)."
if [ "$NAME" = MCP_PATH_SECRET ]; then
  echo "  New legacy connector URL: https://$domain/$new/mcp"
  echo
  echo "In claude.ai, only if you use the legacy connector (path secret):"
  echo "Settings -> Connectors -> remove it -> Add custom connector -> name tg-reader,"
  echo "the URL above, no authentication."
else
  echo "  New legacy header: Authorization: Bearer $new"
  echo
  echo "In claude.ai, only if you use the legacy connector with this header:"
  echo "Settings -> Connectors -> remove it -> Add custom connector -> name tg-reader,"
  echo "URL https://$domain/mcp, Request headers: the header above."
fi
echo "Legacy access works only while ops/oauth.sh legacy is on (not past its end date)."
echo "The OAuth connector (URL https://$domain/mcp, sign-in) keeps working; after a"
echo "leak also run ops/oauth.sh revoke-all and the runbook in docs/architecture/oauth.md."
echo "Then check in a new chat: call status. The other secret is unchanged;"
echo "after a leak of the whole setup rotate it too: $0 $([ "$1" = path ] && echo token || echo path)"
