#!/usr/bin/env bash
# Restores a backup made by scripts/backup-instance.sh onto an EMPTY instance, and proves every file
# came back byte for byte. It refuses to overwrite existing data: move that aside yourself first.
# See docs/BACKUP_RESTORE.md for the order of steps around this script.
#
# Usage: scripts/restore-instance.sh [-f docker-compose.prod.yml] BACKUP_DIR
set -euo pipefail

compose_file=""
backup_dir=""
while [ $# -gt 0 ]; do
  case "$1" in
    -f) compose_file="$2"; shift 2 ;;
    *) backup_dir="$1"; shift ;;
  esac
done
[ -n "$backup_dir" ] || { echo "Usage: $0 [-f compose-file] BACKUP_DIR" >&2; exit 2; }

compose=(docker compose)
if [ -n "${COMPOSE_COMMAND:-}" ]; then
  read -r -a compose <<< "$COMPOSE_COMMAND"
elif [ -n "$compose_file" ]; then
  compose+=(-f "$compose_file")
fi
helper=("${compose[@]}" run --rm --no-deps -T --entrypoint)

file_helper=$(cat "$(dirname "${BASH_SOURCE[0]}")/instance_files.py")
files() { "${helper[@]}" python soundwave -c "$file_helper" "$@"; }
pg=("${compose[@]}" exec -T soundwave-pg sh -ec)

refuse() { echo "Refusing: $*" >&2; exit 1; }

require_stopped() {
  local running
  running=$("${compose[@]}" ps --all --status running --status restarting --status paused -q soundwave) ||
    refuse "cannot check SoundWave status."
  [ -z "$running" ] || refuse "Use a separate, stopped restore destination."
}

require_empty_db() {
  local objects
  # Include non-table objects, other user schemas and large objects, even without public tables.
  objects=$("${pg[@]}" 'psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At' <<'SQL'
SELECT (EXISTS (SELECT FROM pg_database WHERE datname = current_database() AND datistemplate)
  OR NOT EXISTS (SELECT FROM pg_namespace WHERE nspname = 'public')
  OR EXISTS (
    SELECT FROM pg_namespace n
    WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
      AND (n.nspname <> 'public' OR EXISTS (
        SELECT FROM pg_depend WHERE refclassid = 'pg_namespace'::regclass AND refobjid = n.oid
      ))
  )
  OR EXISTS (SELECT FROM pg_largeobject_metadata)
  OR EXISTS (SELECT FROM pg_extension WHERE extname <> 'plpgsql'))::int;
SQL
  ) || refuse "cannot verify the destination database."
  [ "$objects" = 0 ] || refuse "the destination database must be empty."
}

umask 077
scratch=$(mktemp -d "${TMPDIR:-/tmp}/sw_restore_XXXXXXXXXXXX")
stage=${scratch##*/}
previous=${stage}_previous
staged_files=0
staged_db=0
swapping=0

cleanup() {
  local status=$? state
  trap - EXIT
  rm -f "$scratch/archives" "$scratch/inventory" && rmdir "$scratch" ||
    echo "Could not clean up the private inventory in $scratch." >&2
  if [ "$swapping" = 1 ]; then
    # A lost connection can hide a successful COMMIT. Never withdraw files on an
    # ambiguous result. Only an unchanged pair of database names permits rollback.
    state=$("${pg[@]}" 'psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At \
      -v stage="$1" -v previous="$2"' sh "$stage" "$previous" <<'SQL'
SELECT (EXISTS (SELECT FROM pg_database WHERE datname = :'stage')
    AND NOT EXISTS (SELECT FROM pg_database WHERE datname = :'previous'))::int;
SQL
    ) || state=unknown
    if [ "$state" != 1 ]; then
      echo "Check database names $stage and $previous before recovery. Files left in place." >&2
      exit 1
    fi
  fi
  if [ "$staged_files" = 1 ]; then
    files rollback "$stage" || echo "Check restore staging directories for $stage before retrying." >&2
  fi
  if [ "$staged_db" = 1 ]; then
    "${pg[@]}" 'dropdb -U "$POSTGRES_USER" "$1"' sh "$stage" ||
      echo "Could not remove temporary database $stage." >&2
  fi
  exit "$status"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

echo "==> Checking the backup itself"
(
  cd "$backup_dir"
  for file in VERSION database.dump files.tar MANIFEST.sha256 ARCHIVES.sha256; do
    [ -f "$file" ] && [ ! -L "$file" ] || refuse "missing or invalid backup file $file."
  done
  [ -s database.dump ] && [ -s files.tar ] || refuse "empty database dump or archive."
  # Recompute the fixed inventory instead of trusting paths supplied by the backup.
  if grep -qx 'backup_format=2' VERSION; then
    sha256sum database.dump files.tar MANIFEST.sha256
  elif grep -q '^backup_format=' VERSION; then
    refuse "unsupported backup format."
  else
    # Older backups protected just the dump and tar. Verify their entire
    # unhashed file manifest against the staged archive below.
    sha256sum database.dump files.tar
  fi
) > "$scratch/archives"
cmp -s "$scratch/archives" "$backup_dir/ARCHIVES.sha256" || refuse "archive checksums do not match."
cat "$backup_dir/VERSION"
require_stopped

echo "==> Staging and verifying every media and data file"
files stage "$stage" < "$backup_dir/files.tar" > "$scratch/inventory"
staged_files=1
cmp -s "$scratch/inventory" "$backup_dir/MANIFEST.sha256" || refuse "file inventory does not match."

echo "==> Checking the destination and importing into a temporary database"
"${compose[@]}" up -d --no-recreate --wait soundwave-pg >/dev/null
require_stopped
require_empty_db
files check "$stage"
"${pg[@]}" 'createdb -U "$POSTGRES_USER" -T template0 "$1"' sh "$stage"
staged_db=1
"${pg[@]}" 'pg_restore --single-transaction --exit-on-error --no-owner -U "$POSTGRES_USER" -d "$1"' \
  sh "$stage" < "$backup_dir/database.dump"

echo "==> Promoting the verified files and database with SoundWave offline"
require_stopped
files promote "$stage" < "$scratch/inventory"
require_stopped
require_empty_db
swapping=1
"${pg[@]}" '
  maintenance=postgres
  if [ "$POSTGRES_DB" = postgres ]; then maintenance=template1; fi
  psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$maintenance" \
    -v target="$POSTGRES_DB" -v stage="$1" -v previous="$2"
' sh "$stage" "$previous" <<'SQL'
BEGIN;
ALTER DATABASE :"target" RENAME TO :"previous";
ALTER DATABASE :"stage" RENAME TO :"target";
COMMIT;
SQL
staged_db=0 staged_files=0 swapping=0
files finish "$stage" || {
  echo "Database switch committed. Inspect .$stage in both mounts before starting. Do not retry." >&2
  exit 1
}
echo "Restored. The original empty database is retained as $previous."
echo "Start SoundWave with the same Compose configuration and check readiness as described in docs/BACKUP_RESTORE.md."
