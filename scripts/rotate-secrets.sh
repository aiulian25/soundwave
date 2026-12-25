#!/usr/bin/env bash
#
# Rotate SoundWave service secrets (DEP-01) on a RUNNING deployment.
#
# Why a script: for Postgres the password is only set on first
# volume init, so editing .env alone makes the app use a new password while the
# datastore still holds the old one — auth breaks. This applies the new secrets to
# the LIVE services (Postgres ALTER USER, Redis recreate)
# AND updates .env, so rotation completes without data loss.
#
# Usage:
#   scripts/rotate-secrets.sh [-f docker-compose.prod.yml] [--dry-run] [--yes]
#
set +x  # Never trace credential assignments, even when invoked with bash -x.
set -euo pipefail

cd "$(dirname "$0")/.."

COMPOSE_FILE="docker-compose.prod.yml"
DRY_RUN=0
ASSUME_YES=0

while [ $# -gt 0 ]; do
  case "$1" in
    -f) COMPOSE_FILE="$2"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    --yes|-y) ASSUME_YES=1; shift ;;
    -h|--help) grep '^#' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

[ -f .env ] || { echo "ERROR: .env not found in $(pwd)"; exit 1; }
[ -f "$COMPOSE_FILE" ] || { echo "ERROR: compose file '$COMPOSE_FILE' not found"; exit 1; }

if [ "$DRY_RUN" -eq 1 ]; then
  echo "DRY-RUN> Rotate the Postgres password."
  echo "DRY-RUN> Back up .env and update the Postgres and Redis passwords."
  echo "DRY-RUN> Recreate containers. No changes will be made."
  exit 0
fi

DC=(docker compose -f "$COMPOSE_FILE")

# Compose and psql diagnostics can echo credentials. Report only the failed stage.
run_compose() {
  local failure="$1"
  shift
  "${DC[@]}" "$@" >/dev/null 2>&1 || {
    local status=$?
    echo "ERROR: $failure" >&2
    return "$status"
  }
}

getenv() { grep -E "^$1=" .env | head -1 | cut -d= -f2- || true; }

gen_secret() {
  if command -v openssl >/dev/null 2>&1; then openssl rand -hex 24
  else head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n'; fi
}

PG_USER="$(getenv POSTGRES_USER)"; PG_USER="${PG_USER:-soundwave}"
PG_DB="$(getenv POSTGRES_DB)"; PG_DB="${PG_DB:-soundwave}"
OLD_PG="$(getenv POSTGRES_PASSWORD)"

NEW_PG="$(gen_secret)"
NEW_REDIS="$(gen_secret)"

echo "This will rotate Postgres and Redis passwords on the running"
echo "stack ($COMPOSE_FILE) and update .env. A timestamped .env backup is kept."
if [ "$ASSUME_YES" -ne 1 ]; then
  read -r -p "Continue? [y/N] " ans
  case "$ans" in y|Y) ;; *) echo "Aborted."; exit 0 ;; esac
fi

run_compose "soundwave-pg not running" ps soundwave-pg || exit 1

echo "==> Rotating Postgres password"
# Forward the current password by name and send the new hex value on stdin.
PGPASSWORD="$OLD_PG" run_compose "Postgres password rotation failed" \
  exec -T -e PGPASSWORD soundwave-pg \
  psql -X -w -v ON_ERROR_STOP=1 -h 127.0.0.1 -U "$PG_USER" -d "$PG_DB" <<SQL
ALTER USER SESSION_USER WITH PASSWORD '$NEW_PG';
SQL

echo "==> Backing up .env and writing new secrets"
cp .env ".env.bak.$(date +%Y%m%d%H%M%S)"
sed -i.tmp -f - .env <<SED
s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$NEW_PG|
s|^REDIS_PASSWORD=.*|REDIS_PASSWORD=$NEW_REDIS|
SED
rm -f .env.tmp
chmod 600 .env 2>/dev/null || true

echo "==> Recreating containers to pick up the new secrets"
# Postgres ignores the *_PASSWORD env on an existing volume and keeps the
# value we just set above; Redis takes its password from the environment at start; the app reconnects.
run_compose "Could not recreate containers after updating .env" up -d

echo "Done. Old passwords are now rejected. Backup: .env.bak.* (delete once verified)."
