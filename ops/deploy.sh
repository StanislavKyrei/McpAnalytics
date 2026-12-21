#!/usr/bin/env bash
# Deploy tg-reader on the server. Run as deploy:
#   cd /srv/tg-reader && ops/deploy.sh [--no-ci-check]   (or: bash ops/deploy.sh)
# Order: secrets check in .env (lengths and the OAUTH_KEY format only, values
# never printed) -> git
# fetch, clean main: no local changes, on branch main, HEAD an ancestor of the
# upstream commit (@{u}) -> CI gate: that commit needs a successful `ci` push
# run on GitHub (public API, no token) -> DB dump to backups/ (if postgres
# runs) -> git merge --ff-only <that commit>, HEAD must equal it -> up -d
# --build -> wait until healthy -> remove dangling images (old builds; a
# failure only warns).
# --no-ci-check: skip the gate with a WARNING (emergency: GitHub down); the
# clean-main checks still run.
# Never `down`, never `-v`: data volumes are not touched.
set -euo pipefail

APP_DIR=$(cd "$(dirname "$0")/.." && pwd)
ENV_FILE=.env
# An empty POSTGRES_PASSWORD makes compose silently use `local-only`;
# an empty MCP_PATH_SECRET would open //mcp.
SECRETS="POSTGRES_PASSWORD MCP_PATH_SECRET MCP_TOKEN"
SECRET_MIN=32
# Fernet key (urlsafe base64 of 32 bytes) = app/oauth/config.py KEY_RE; without it OAuth login is off.
OAUTH_KEY_RE='^[A-Za-z0-9_-]{43}=$'
BACKUP_DIR=backups
BACKUP_KEEP=5 # pre-deploy dumps kept; nightly dumps (ops/backup.sh, host cron) are separate
DB_USER=tgreader
DB_NAME=tgreader
WAIT_TIMEOUT_S=180

die() {
  echo "ERROR: $*" >&2
  exit 1
}
step() { echo "==> $*"; }

# Value of NAME in .env as compose sees it (last line wins, quotes and CR
# stripped). Only ever compared or measured, never printed.
env_value() {
  local v
  v=$(sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1)
  v=${v%$'\r'}
  case $v in
  \"*\") v=${v:1:${#v}-2} ;;
  \'*\') v=${v:1:${#v}-2} ;;
  esac
  printf '%s' "$v"
}

# <owner>/<repo> of origin: https://github.com/o/r(.git) or git@github.com:o/r(.git).
# Fails on any other form (the URL itself is never printed).
github_repo() {
  local url
  url=$(git remote get-url origin) || return 1
  url=${url%.git}
  case $url in
  https://github.com/*) url=${url#https://github.com/} ;;
  git@github.com:*) url=${url#git@github.com:} ;;
  *) return 1 ;;
  esac
  [[ $url =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || return 1
  printf '%s' "$url"
}

# "total_count" of a GitHub API list response on stdin; fails if absent.
total_count() {
  grep -o '"total_count"[[:space:]]*:[[:space:]]*[0-9][0-9]*' | head -n 1 | grep -o '[0-9][0-9]*$'
}

# Everything runs from main: git merge may rewrite this file while bash reads it.
main() {
  local ci_check=1
  if [ "$#" -eq 1 ] && [ "$1" = --no-ci-check ]; then
    ci_check=0
  elif [ "$#" -ne 0 ]; then
    die "usage: ops/deploy.sh [--no-ci-check]"
  fi
  cd "$APP_DIR"
  # Shell variables override .env in compose; make .env the only source.
  # shellcheck disable=SC2086 # SECRETS is a fixed list of names, split on purpose
  unset $SECRETS OAUTH_KEY

  step "secrets in $ENV_FILE"
  [ -f "$ENV_FILE" ] || die "$APP_DIR/$ENV_FILE not found; create it (docs/CHECKLIST.md, server and first deploy)"
  local name value
  for name in $SECRETS; do
    value=$(env_value "$name")
    [ "${#value}" -ge "$SECRET_MIN" ] ||
      die "$name in $ENV_FILE is shorter than $SECRET_MIN characters; set it (openssl rand -hex 24) and re-run"
  done
  value=$(env_value OAUTH_KEY)
  [[ $value =~ $OAUTH_KEY_RE ]] ||
    die "OAUTH_KEY in $ENV_FILE is missing or not a Fernet key (44 characters, urlsafe base64); set it (openssl rand -base64 32 | tr '+/' '-_') and re-run"

  # Deploy only pushed commits: a clean checkout of main, HEAD an ancestor of upstream.
  step "clean main"
  git fetch --quiet
  [ -z "$(git status --porcelain)" ] ||
    die "local changes in the checkout (git status); deploy only a clean main"
  local branch
  branch=$(git symbolic-ref --short -q HEAD) || branch=
  [ "$branch" = main ] || die "not on main"
  # The commit checked here is the one merged below, whatever is pushed meanwhile.
  local sha short upstream
  sha=$(git rev-parse '@{u}')
  short=$(git rev-parse --short "$sha")
  upstream=$(git rev-parse --abbrev-ref '@{u}')
  git merge-base --is-ancestor HEAD "$sha" ||
    die "local commits not in $upstream; deploy only commits pushed to main"

  step "CI of the upstream commit"
  if [ "$ci_check" -eq 0 ]; then
    echo "WARNING: --no-ci-check: deploying $short without checking its CI" >&2
  else
    local repo json count
    repo=$(github_repo) ||
      die "cannot parse <owner>/<repo> of the origin remote; expected https://github.com/<owner>/<repo> or git@github.com:<owner>/<repo>"
    json=$(curl -fsS --max-time 20 -H 'Accept: application/vnd.github+json' \
      "https://api.github.com/repos/$repo/actions/workflows/ci.yml/runs?head_sha=$sha&event=push&status=success&per_page=1") ||
      die "cannot reach the GitHub API; retry, or ops/deploy.sh --no-ci-check"
    count=$(total_count <<<"$json") || count=0
    [ "$count" -gt 0 ] || die "CI of $short is not green (yet): https://github.com/$repo/actions"
    echo "CI green: $short"
  fi

  step "database dump"
  if docker compose ps --status running --services | grep -qx postgres; then
    install -d -m 700 "$BACKUP_DIR"
    local dump
    dump="$BACKUP_DIR/predeploy-$(date -u +%Y%m%dT%H%M%SZ).dump"
    umask 077
    docker compose exec -T postgres pg_dump -U "$DB_USER" -d "$DB_NAME" -Fc >"$dump.part" || {
      rm -f "$dump.part"
      die "pg_dump failed; nothing deployed"
    }
    mv "$dump.part" "$dump"
    echo "$dump ($(du -h "$dump" | cut -f1))"
    # shellcheck disable=SC2012 # own names <kind>-<UTC>.dump; ls -t gives the mtime order
    ls -1t "$BACKUP_DIR"/predeploy-*.dump | tail -n +"$((BACKUP_KEEP + 1))" | xargs -r rm --
  else
    echo "postgres is not running (first deploy?): no dump"
  fi
  # Back from the dump's 077: files git writes are copied into the image owned by root,
  # and the app (uid 1000) must read them (a 600 file -> PermissionError in mcp/collector).
  umask 022

  step "git merge --ff-only $short"
  git merge --ff-only "$sha"
  [ "$(git rev-parse HEAD)" = "$sha" ] || die "HEAD is not $short after the merge; nothing built"

  step "build and start"
  docker compose up -d --build

  step "wait until healthy (up to ${WAIT_TIMEOUT_S}s)"
  docker compose up -d --wait --wait-timeout "$WAIT_TIMEOUT_S" || {
    docker compose ps
    die "not healthy in ${WAIT_TIMEOUT_S}s; see: docker compose logs --tail 50 mcp"
  }
  docker compose ps

  step "remove dangling images"
  docker image prune -f ||
    echo "WARNING: image prune failed; run: docker image prune -f" >&2
  echo
  echo "Deployed $(git log -1 --format='%h %s')"
}

main "$@"
exit
