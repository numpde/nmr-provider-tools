#!/usr/bin/env bash
# Derive the offline host pair and both release pins from one Git commit.
set -euo pipefail
[[ $# == 2 ]] || { echo "Usage: $0 CONTAINER_TOOLS_CHECKOUT COMMIT" >&2; exit 2; }
source_repo=$(realpath -e -- "$1")
revision=$(git -C "$source_repo" rev-parse --verify --end-of-options "$2^{commit}")
cd -- "$(dirname -- "$0")/../.."
pin=container-tools.json
scripts=(tools/inference_native.sh tools/docker_client.sh)
stage=$(mktemp -d .container-tools.XXXXXXXX)
trap 'rm -rf -- "$stage"' EXIT
umask 022

printf '{\n  "revision": "%s"' "$revision" > "$stage/$pin"
for script in "${scripts[@]}"; do
    git -C "$source_repo" cat-file blob "$revision:$script" > "$stage/${script##*/}"
    checksum=$(sha256sum < "$stage/${script##*/}")
    printf ',\n  "%s": "%s"' "$script" "${checksum%% *}" >> "$stage/$pin"
done
printf '\n}\n' >> "$stage/$pin"

# Preflight the entire change. Atomic replacements leave either the old
# file or the requested bytes, so an interrupted adoption can be repeated.
files=("${scripts[@]/#/host/}" "requirements/$pin")
git ls-files --error-unmatch -- "${files[@]}" > /dev/null
git diff --cached --exit-code --stat -- "${files[@]}" || { echo "Cannot adopt $revision over staged changes" >&2; exit 1; }
updates=()
for path in "${files[@]}"; do
    if [[ -f $path && ! -L $path ]] && cmp -s -- "$stage/${path##*/}" "$path"; then continue; fi
    if ! git diff --quiet -- "$path"; then
        echo "Cannot adopt $revision over local changes to $path" >&2
        exit 1
    fi
    updates+=("$path")
done
for path in "${updates[@]}"; do
    mv -T -- "$stage/${path##*/}" "$path"
done
