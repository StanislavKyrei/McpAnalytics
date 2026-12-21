#!/usr/bin/env bash
# Smoke test of the prod stack. CI job smoke runs it; locally from Git Bash too:
#   bash ci/smoke.sh [BASE]
# BASE: the commit to upgrade from (PR base, previous main); empty = start
# clean. Compose project tg-reader-smoke only (never the local tg-reader one),
# profile prod, a temp env file with fresh random secrets (never printed) and
# empty TG vars (the collector waits and stays healthy). With BASE: the stack
# of BASE (a detached git worktree) comes up first, then HEAD on the same
# volumes, as ops/deploy.sh upgrades the server. Checks: postgres, mcp,
# collector healthy, caddy running; the highest applied migration = the
# highest db/migrations/NNN; /healthz 200 inside mcp; Caddy access rules over
# https://localhost (curl -4 -k): both secrets reach mcp (the path secret even
# with a client Bearer), /mcp without a valid token is 401 with
# resource_metadata=, both OAuth metadata documents 200, /authorize and /login
# reach the app, POST /login counts the real client IP (never X-Forwarded-For),
# other routes 404, http redirects (308); a caddy with ALLOWED_IPS outside the
# client gives 404 except /authorize; a short MCP_TOKEN stops caddy (A20); the
# logs of caddy and mcp hold no secret, code= or state=. On exit: on failure ps and the last log lines (secrets masked), then
# the smoke project is removed with its volumes.
# Needs bash, git, openssl, Docker; free ports 80 and 443; builds the prod
# image (minutes). Every failed check prints "FAIL: <what>" and exits 1.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
WAIT_TIMEOUT_S=300
DB_USER=tgreader
DB_NAME=tgreader
# Shell variables override env files in compose; make the temp file the only source.
ENV_NAMES="COMPOSE_PROFILES MCP_DOMAIN ALLOWED_IPS MCP_PATH_SECRET MCP_TOKEN OAUTH_KEY POSTGRES_PASSWORD TG_API_ID TG_API_HASH HEALTHCHECK_URL"
# No MSYS_NO_PATHCONV here: compose reads the -f / --env-file paths on the host,
# so Git Bash must convert them; no container paths are passed.

die() {
  echo "ERROR: $*" >&2
  exit 1
}
step() { echo "==> $*"; }
fail() {
  echo "FAIL: $*" >&2
  exit 1
}

[ $# -le 1 ] || die "usage: $0 [BASE]"
BASE=${1:-}
command -v docker >/dev/null || die "docker not found"
command -v openssl >/dev/null || die "openssl not found"
cd "$ROOT"
if [ -n "$BASE" ]; then
  git rev-parse --verify --quiet "$BASE^{commit}" >/dev/null || die "BASE $BASE is not a commit"
fi
# shellcheck disable=SC2086 # ENV_NAMES is a fixed list of names, split on purpose
unset $ENV_NAMES

TMP=$(mktemp -d)
ENV_FILE=$TMP/smoke.env
WORKTREE=$TMP/base
# --env-file also stops compose from reading the project directory's .env.
dc() { docker compose -p tg-reader-smoke --env-file "$ENV_FILE" "$@"; }
# MCP_PATH_SECRET, MCP_TOKEN, OAUTH_KEY, read from ENV_FILE once it exists; never printed.
PATH_SECRET=
TOKEN=
FERNET_KEY=
# Replaces the secrets with their roles (logs printed on failure).
mask() {
  if [ -n "$PATH_SECRET" ] && [ -n "$TOKEN" ] && [ -n "$FERNET_KEY" ]; then
    sed -e "s/$PATH_SECRET/<path secret>/g" -e "s/$TOKEN/<token>/g" -e "s/$FERNET_KEY/<oauth key>/g"
  else
    cat
  fi
}

cleanup() {
  local rc=$?
  set +e
  if [ "$rc" -ne 0 ] && [ -f "$ENV_FILE" ]; then
    dc ps -a
    dc logs --no-color --tail 80 2>&1 | mask
  fi
  if [ -d "$WORKTREE" ]; then
    git worktree remove --force "$WORKTREE"
  fi
  git worktree prune
  [ -f "$ENV_FILE" ] && docker compose -p tg-reader-smoke --env-file "$ENV_FILE" down -v --remove-orphans
  rm -rf "$TMP"
  exit "$rc"
}
trap cleanup EXIT

(
  umask 077
  {
    echo "COMPOSE_PROFILES=prod"
    echo "MCP_DOMAIN=localhost"
    echo "ALLOWED_IPS=0.0.0.0/0"
    echo "MCP_PATH_SECRET=$(openssl rand -hex 24)"
    echo "MCP_TOKEN=$(openssl rand -hex 24)"
    echo "OAUTH_KEY=$(openssl rand -base64 32 | tr '+/' '-_')"
    echo "POSTGRES_PASSWORD=$(openssl rand -hex 24)"
    echo "TG_API_ID="
    echo "TG_API_HASH="
    echo "HEALTHCHECK_URL="
  } >"$ENV_FILE"
)
PATH_SECRET=$(sed -n 's/^MCP_PATH_SECRET=//p' "$ENV_FILE")
TOKEN=$(sed -n 's/^MCP_TOKEN=//p' "$ENV_FILE")
FERNET_KEY=$(sed -n 's/^OAUTH_KEY=//p' "$ENV_FILE")

if [ -n "$BASE" ]; then
  step "stack of BASE $(git rev-parse --short "$BASE") (up to ${WAIT_TIMEOUT_S}s)"
  git worktree add --quiet --detach "$WORKTREE" "$BASE"
  dc --project-directory "$WORKTREE" -f "$WORKTREE/docker-compose.yml" \
    up -d --build --wait --wait-timeout "$WAIT_TIMEOUT_S" ||
    fail "stack of BASE $BASE not healthy in ${WAIT_TIMEOUT_S}s"
  git worktree remove --force "$WORKTREE"
fi

step "stack of HEAD (up to ${WAIT_TIMEOUT_S}s)"
dc up -d --build --wait --wait-timeout "$WAIT_TIMEOUT_S" ||
  fail "stack of HEAD not healthy in ${WAIT_TIMEOUT_S}s"
dc ps

step "services"
for service in postgres mcp collector caddy; do
  want="running healthy"
  [ "$service" = caddy ] && want="running " # no healthcheck: empty Health
  got=$(dc ps --format '{{.State}} {{.Health}}' "$service")
  [ "$got" = "$want" ] || fail "$service is '$got', expected '$want'"
done

step "migrations"
top=$(printf '%s\n' db/migrations/*.sql |
  sed -n 's|^db/migrations/\([0-9][0-9][0-9]\)_[^/]*\.sql$|\1|p' | sort | tail -n 1)
[ -n "$top" ] || die "no migrations in db/migrations"
applied=$(dc exec -T postgres psql -U "$DB_USER" -d "$DB_NAME" -tAc "SELECT max(version) FROM schema_migrations")
applied=${applied%$'\r'}
[ "$applied" = "$((10#$top))" ] || fail "highest applied migration is '$applied', expected $((10#$top))"

step "/healthz inside mcp"
code=$(dc exec -T mcp python -c \
  "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status)") ||
  fail "/healthz request failed inside mcp"
code=${code%$'\r'}
[ "$code" = 200 ] || fail "/healthz answered '$code', expected 200"

# One request to Caddy; prints the status code (000: no answer), the body goes
# to $TMP/body, the headers to $TMP/headers. Retries while Caddy starts (no
# answer, 502, 503). Silent: curl errors would name the URL, which may hold a
# secret.
req() {
  curl -4 -k -s --max-time 20 --retry 5 --retry-delay 2 --retry-all-errors \
    -D "$TMP/headers" -o "$TMP/body" -w '%{http_code}' "$@" || true
}
# POST one JSON-RPC body to https://localhost<path>, MCP headers as tests/test_mcp_http.py.
mcp_post() {
  local path=$1 body=$2
  shift 2
  req -H "Accept: application/json, text/event-stream" -H "Content-Type: application/json" \
    --data-binary "$body" "$@" "https://localhost$path"
}
# expect <role> <status code> <wanted code> [text the body must hold]
expect() {
  [ "$2" = "$3" ] || fail "$1 answered $2, expected $3"
  [ -z "${4:-}" ] || grep -qF "$4" "$TMP/body" || fail "$1 answer lacks $4"
}
# The last answer (req) carries a header holding <text> (case-insensitive).
expect_header() {
  grep -qiF "$2" "$TMP/headers" || fail "$1 answer lacks the header $2"
}
# The logs of caddy and mcp hold no secret and no query (code=, state=); caddy
# logged requests (the check is not empty).
logs_clean() {
  dc logs --no-color caddy mcp >"$TMP/logs" 2>&1
  grep -qF '"logger":"http.log.access' "$TMP/logs" || fail "caddy logged no request"
  if grep -qF -e "$PATH_SECRET" -e "$TOKEN" -e "$FERNET_KEY" "$TMP/logs"; then
    fail "a secret is in the logs of caddy or mcp"
  fi
  if grep -qF -e "code=" -e "state=" "$TMP/logs"; then
    fail "code= or state= is in the logs of caddy or mcp"
  fi
}
# Paths of the OAuth checks; the /authorize query carries state= (logs_clean).
PRM=/.well-known/oauth-protected-resource/mcp
ASM=/.well-known/oauth-authorization-server
AUTHORIZE="/authorize?response_type=code&client_id=smoke-unknown&redirect_uri=https%3A%2F%2Fexample.invalid%2Fcb&code_challenge=$(openssl rand -hex 22)&code_challenge_method=S256&state=smoke-state"

step "access through Caddy"
version=$(dc exec -T mcp python -c "from mcp.types import LATEST_PROTOCOL_VERSION as v; print(v)") ||
  fail "protocol version not read from the mcp image"
version=${version%$'\r'}
init='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"'$version'","capabilities":{},"clientInfo":{"name":"smoke","version":"0"}}}'
list='{"jsonrpc":"2.0","id":2,"method":"tools/list"}'
expect "initialize via path secret" "$(mcp_post "/$PATH_SECRET/mcp" "$init")" 200 '"serverInfo"'
expect "initialize via token" "$(mcp_post /mcp "$init" -H "Authorization: Bearer $TOKEN")" 200 '"serverInfo"'
# Later requests carry the negotiated version (initialize's answer), as tests/test_mcp_http.py.
version=$(sed -n 's/.*"protocolVersion":"\([^"]*\)".*/\1/p' "$TMP/body")
[ -n "$version" ] || fail "initialize answer lacks protocolVersion"
expect "tools/list via path secret" \
  "$(mcp_post "/$PATH_SECRET/mcp" "$list" -H "MCP-Protocol-Version: $version")" 200 '"name":"status"'
# Caddy replaces a client Authorization on the path-secret route.
expect "path secret with Bearer evil" \
  "$(mcp_post "/$PATH_SECRET/mcp" "$init" -H "Authorization: Bearer evil")" 200 '"serverInfo"'
expect "wrong path secret" "$(mcp_post "/$(openssl rand -hex 24)/mcp" "$init")" 404
expect "/mcp without token" "$(mcp_post /mcp "$init")" 401
expect_header "/mcp without token" "resource_metadata="
expect "/mcp with wrong token" "$(mcp_post /mcp "$init" -H "Authorization: Bearer $(openssl rand -hex 24)")" 401
expect_header "/mcp with wrong token" "resource_metadata="
expect "protected resource metadata" "$(req "https://localhost$PRM")" 200 '"resource":"https://localhost/mcp"'
expect "authorization server metadata" "$(req "https://localhost$ASM")" 200 '"issuer":"https://localhost"'
# The app answers (400: unknown client), not Caddy's empty 404.
expect "/authorize" "$(req "https://localhost$AUTHORIZE")" 400 "not found"
# The app's 404 (body "Not Found"), not Caddy's empty one; code= for logs_clean.
expect "/login while closed" "$(req "https://localhost/login?tx=smoke&code=smoke-code")" 404 "Not Found"
expect "/healthz" "$(req https://localhost/healthz)" 404
expect "/" "$(req https://localhost/)" 404
expect "http://localhost/" "$(req http://localhost/)" 308
logs_clean

step "POST /login counts the real client IP, not X-Forwarded-For"
dc exec -T mcp python -m app.cli.oauth open 5 >/dev/null || fail "oauth open 5 failed"
# The window is open, so count_attempt runs before the Origin, cookie and pending checks: no Origin → 400.
expect "POST /login with X-Forwarded-For" \
  "$(req -H "X-Forwarded-For: 1.2.3.4" --data-binary "login=smoke" https://localhost/login)" 400
keys=$(dc exec -T postgres psql -U "$DB_USER" -d "$DB_NAME" -tAc \
  "SELECT string_agg(key, ' ' ORDER BY key = 'global', key) FROM login_attempts")
keys=${keys%$'\r'}
ip=${keys% global}
case $ip in
1.2.3.4) fail "login_attempts counted X-Forwarded-For 1.2.3.4" ;;
"" | *[!0-9a-f.:/]*) fail "login_attempts keys are '$keys', expected '<client IP> global'" ;;
esac

step "caddy with ALLOWED_IPS outside the client"
(umask 077 && sed 's|^ALLOWED_IPS=.*|ALLOWED_IPS=192.0.2.0/24|' "$ENV_FILE" >"$TMP/blocked.env")
docker compose -p tg-reader-smoke --env-file "$TMP/blocked.env" \
  up -d --no-deps --force-recreate --wait caddy || fail "caddy with ALLOWED_IPS 192.0.2.0/24 did not start"
expect "path secret from outside ALLOWED_IPS" "$(mcp_post "/$PATH_SECRET/mcp" "$init")" 404
expect "/mcp from outside ALLOWED_IPS" "$(mcp_post /mcp "$init")" 404
expect "protected resource metadata from outside ALLOWED_IPS" "$(req "https://localhost$PRM")" 404
expect "authorization server metadata from outside ALLOWED_IPS" "$(req "https://localhost$ASM")" 404
# The browser pages are public: the app answers (400: unknown client), not Caddy's 404.
expect "/authorize from outside ALLOWED_IPS" "$(req "https://localhost$AUTHORIZE")" 400 "not found"
logs_clean

step "caddy refuses a short MCP_TOKEN (A20)"
(umask 077 && sed 's|^MCP_TOKEN=.*|MCP_TOKEN=short|' "$ENV_FILE" >"$TMP/short.env")
# timeout: a caddy that does start would run in the foreground.
if out=$(timeout 120 docker compose -p tg-reader-smoke --env-file "$TMP/short.env" \
  run --rm --no-deps -T caddy 2>&1); then
  fail "caddy started with a short MCP_TOKEN"
fi
case $out in
*"MCP_TOKEN is shorter than 32 characters"*) ;;
*) fail "caddy refused a short MCP_TOKEN without the A20 message" ;;
esac

echo "smoke checks passed"
