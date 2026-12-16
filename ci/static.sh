#!/usr/bin/env bash
# Static checks of the repo. CI job static runs it; locally from Git Bash too:
#   bash ci/static.sh [BASE]
# BASE: the commit to compare with (PR base, previous main); empty = no
# comparison. Steps: bash -n of ops/*.sh and ci/*.sh, shellcheck over the
# same files, actionlint over .github/workflows/, caddy validate (dummy
# secrets, default ALLOWED_IPS) and caddy fmt of the Caddyfile (Caddy image
# and ALLOWED_IPS default read from docker-compose.yml); with BASE the
# migration guard (Hard rule 7): no file in db/migrations/ deleted, modified,
# renamed or retyped since BASE, each added NNN_name.sql numbered above the
# highest at BASE. Needs bash, git, diff and Docker only (tools run as pinned
# images; bumps are a separate task). Every failed check prints
# "FAIL: <what>"; the script runs all checks, then exits 1.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
SHELLCHECK_IMAGE=koalaman/shellcheck:v0.11.0
ACTIONLINT_IMAGE=rhysd/actionlint:1.7.12
# Git Bash would rewrite the container paths given to docker run.
export MSYS_NO_PATHCONV=1

die() {
  echo "ERROR: $*" >&2
  exit 1
}
step() { echo "==> $*"; }
failed=0
fail() {
  echo "FAIL: $*" >&2
  failed=1
}

[ $# -le 1 ] || die "usage: $0 [BASE]"
BASE=${1:-}
command -v docker >/dev/null || die "docker not found"
cd "$ROOT"
scripts=(ops/*.sh ci/*.sh)
CADDY_IMAGE=$(sed -n 's/^ *image: *\(caddy:[^ ]*\) *$/\1/p' docker-compose.yml)
[ -n "$CADDY_IMAGE" ] || die "no caddy image in docker-compose.yml"
# shellcheck disable=SC2016 # ${ALLOWED_IPS:-...} is literal text to match, not to expand
ALLOWED_IPS_DEFAULT=$(sed -n 's/^ *ALLOWED_IPS: *\${ALLOWED_IPS:-\(.*\)} *$/\1/p' docker-compose.yml)
[ -n "$ALLOWED_IPS_DEFAULT" ] || die "no ALLOWED_IPS default in docker-compose.yml"

step "bash -n: ${#scripts[@]} scripts"
for f in "${scripts[@]}"; do
  bash -n "$f" || fail "bash -n $f"
done

step "shellcheck ($SHELLCHECK_IMAGE)"
docker run --rm -v "$ROOT:/mnt:ro" -w /mnt "$SHELLCHECK_IMAGE" "${scripts[@]}" ||
  fail "shellcheck (findings above)"

step "actionlint ($ACTIONLINT_IMAGE)"
docker run --rm -v "$ROOT:/repo:ro" -w /repo "$ACTIONLINT_IMAGE" .github/workflows/*.yml ||
  fail "actionlint (findings above)"

step "caddy validate ($CADDY_IMAGE)"
dummy=$(printf '%048d' 0)
docker run --rm -e MCP_DOMAIN=localhost -e MCP_PATH_SECRET="$dummy" -e MCP_TOKEN="$dummy" \
  -e ALLOWED_IPS="$ALLOWED_IPS_DEFAULT" -v "$ROOT/Caddyfile:/etc/caddy/Caddyfile:ro" \
  "$CADDY_IMAGE" caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile ||
  fail "caddy validate (output above)"

step "caddy fmt"
# fmt --diff exits 0 and prints the whole file: diff the formatted output instead.
docker run --rm -v "$ROOT/Caddyfile:/etc/caddy/Caddyfile:ro" "$CADDY_IMAGE" \
  caddy fmt /etc/caddy/Caddyfile | diff -u Caddyfile - ||
  fail "caddy fmt: Caddyfile not formatted (diff above; caddy fmt --overwrite fixes it)"

if [ -z "$BASE" ]; then
  step "migration guard: skipped (no BASE)"
elif ! git rev-parse --verify --quiet "$BASE^{commit}" >/dev/null; then
  fail "migration guard: BASE $BASE is not a commit"
else
  step "migration guard against $BASE"
  changed=$(git diff --name-status --diff-filter=DMRT "$BASE" HEAD -- 'db/migrations/*.sql')
  [ -z "$changed" ] ||
    fail "migrations changed since $BASE (Hard rule 7: add a new file instead):"$'\n'"$changed"
  top=$(git ls-tree --name-only "$BASE" db/migrations/ |
    sed -n 's|^db/migrations/\([0-9][0-9][0-9]\)_[^/]*\.sql$|\1|p' | sort | tail -n 1)
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    name=${f#db/migrations/}
    if [[ ! $name =~ ^([0-9]{3})_[^/]+\.sql$ ]]; then
      fail "migration $f not named NNN_name.sql (the runner skips it)"
    elif ((10#${BASH_REMATCH[1]} <= 10#${top:-0})); then
      fail "migration $f: number not above ${top:-000}, the highest at $BASE"
    fi
  done < <(git diff --name-only --diff-filter=A "$BASE" HEAD -- 'db/migrations/*.sql')
fi

if [ "$failed" -ne 0 ]; then
  echo "static checks failed" >&2
  exit 1
fi
echo "static checks passed"
