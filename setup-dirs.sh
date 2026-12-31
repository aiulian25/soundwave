#!/bin/bash
set -euo pipefail
umask 077

fail() {
    echo "Directory setup failed: $1" >&2
    exit 1
}

mounts=(./audio ./cache ./data)
for dir in "${mounts[@]}"; do
    if [[ -L "$dir" || ( -e "$dir" && ! -d "$dir" ) ]]; then
        fail "expected a directory at $dir"
    fi
done
if [[ -L ./cookies.txt || ( -e ./cookies.txt && ! -f ./cookies.txt ) ]]; then
    fail "expected a regular cookies.txt"
fi
if [[ -f ./cookies.txt && $(stat -c %h ./cookies.txt) != 1 ]]; then
    fail "cookies.txt must not be hard-linked"
fi

mkdir -p "${mounts[@]}"
if [[ ! -e ./cookies.txt ]]; then
    if [[ -f ./cookies.txt.example && ! -L ./cookies.txt.example ]]; then
        (set -C; cat ./cookies.txt.example > ./cookies.txt)
    else
        (set -C; : > ./cookies.txt)
    fi
    echo "Created cookies.txt. Add your YouTube cookies before downloading."
fi

sudo chmod 600 ./cookies.txt
sudo chown 1000:1000 "${mounts[@]}" ./cookies.txt
sudo chmod u+rwx "${mounts[@]}"
for dir in "${mounts[@]}"; do
    [[ $(stat -c '%u:%g:%A' "$dir") == 1000:1000:drw[xs]* ]] || fail "check permissions on $dir"
done
[[ $(stat -c '%u:%g:%a' ./cookies.txt) == 1000:1000:600 ]] || fail "check cookies.txt permissions"

echo "Directories created successfully!"
echo "You can now start SoundWave with docker compose up -d"
