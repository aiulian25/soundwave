# Source this from a Bash shell in the checkout after activating the Python environment.
# Keep the host SQLite database and credentials separate from the Compose configuration.
DATA_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/data/standalone"
export DATA_DIR
export MEDIA_ROOT="$DATA_DIR/audio"
export EXPORT_SCRATCH_DIR="$DATA_DIR/export-scratch"
export UPLOAD_TEMP_DIR="$DATA_DIR/upload-tmp"
export YT_COOKIES_FILE="$DATA_DIR/cookies.txt"
export SW_HOST=http://127.0.0.1:3000
export CORS_ALLOWED_ORIGINS="$SW_HOST"
export REDIS_HOST=127.0.0.1

python3 - <<'PY' || return 1
import os
import secrets
from pathlib import Path

os.umask(0o077)
for name in ('DATA_DIR', 'MEDIA_ROOT', 'EXPORT_SCRATCH_DIR'):
    Path(os.environ[name]).mkdir(parents=True, exist_ok=True)
key = Path(os.environ['DATA_DIR']) / 'django.key'
cookies = Path(os.environ['YT_COOKIES_FILE'])
for path in (key, cookies):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise SystemExit(f'Expected a regular file at {path}')
    if not path.exists():
        with path.open('x') as output:
            if path == key:
                output.write(secrets.token_hex(32))
    path.chmod(0o600)
if not key.read_text().strip():
    raise SystemExit(f'Empty Django key at {key}')
PY
DJANGO_SECRET_KEY=$(<"$DATA_DIR/django.key") || return 1
export DJANGO_SECRET_KEY
