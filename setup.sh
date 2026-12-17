#!/usr/bin/env bash
# Build and start the source checkout. The image entrypoint owns migrations and first login.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

for tool in python3 npm docker; do
    command -v "$tool" >/dev/null || { echo "Install $tool before running setup." >&2; exit 1; }
done
docker compose version >/dev/null

for file in .env cookies.txt; do
    if [[ -L "$file" || ( -e "$file" && ! -f "$file" ) ]]; then
        echo "$file must be a regular file. Check the existing path before retrying." >&2
        exit 1
    fi
done

# Keep credentials private from creation. Never rotate an existing installation on restart.
(
    umask 077
    if [[ ! -f .env ]]; then
        python3 - <<'PY'
from pathlib import Path
from secrets import token_hex

template = Path('.env.example').read_text()
for name in ('SW_PASSWORD', 'POSTGRES_PASSWORD', 'REDIS_PASSWORD', 'DJANGO_SECRET_KEY'):
    template = template.replace(f'\n{name}=\n', f'\n{name}={token_hex(32)}\n')
with Path('.env').open('x') as output:
    output.write(template)
PY
    fi
    chmod 600 .env
    if [[ ! -f cookies.txt ]]; then
        : > cookies.txt
    fi
)

# Only the writable bind mounts need the container user's ownership.
mounts=(audio cache data backend/staticfiles)
for dir in "${mounts[@]}"; do
    if [[ -L "$dir" ]]; then
        echo "Expected a directory at $dir, found a symbolic link." >&2
        exit 1
    fi
done
mkdir -p "${mounts[@]}"
as_root=()
if [[ $EUID != 0 && ( $EUID != 1000 || $(id -g) != 1000 ) ]]; then
    as_root=(sudo)
fi
"${as_root[@]}" chown 1000:1000 "${mounts[@]}" cookies.txt
"${as_root[@]}" chmod u+rwx "${mounts[@]}"
"${as_root[@]}" chmod 600 cookies.txt

docker compose config --quiet
# The source Compose file mounts this host build over the image's bundled frontend.
(cd frontend && npm ci && npm run build)
docker compose up -d --build --wait --wait-timeout 180
binding=$(docker compose port soundwave 8888)
port=${binding##*:}
if [[ ! $port =~ ^[0-9]+$ ]]; then
    echo 'Could not determine the published SoundWave port.' >&2
    exit 1
fi

echo "SoundWave is available at http://localhost:$port"
echo 'For the first login, use SW_USERNAME and SW_PASSWORD from the private .env file.'
echo 'Choose a new password when prompted. Restarts keep your chosen password.'
