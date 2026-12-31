#!/usr/bin/env bash
# Rotate the running SoundWave PostgreSQL and Redis credentials together with .env.
# Keep rotate_secrets.py beside this launcher. See docs/BACKUP_RESTORE.md for recovery.
set +x
set -euo pipefail
cd "$(dirname "$0")/.."
exec python3 -I scripts/rotate_secrets.py "$@"
