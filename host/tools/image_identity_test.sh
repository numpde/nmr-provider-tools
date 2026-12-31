#!/usr/bin/env bash
# Prove that the shared local build boundary separates runnable identity from provenance.
set -euo pipefail
umask 077

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
: "${HUB_RELEASE_ROOT:?Run through make tests/images/identity}"
# Qualify one committed candidate owner set. Released tools remain the admitted
# worker dependency, rather than supplying an older half of the shell/Python API.
candidate_revision=$(git -C "$root" rev-parse --verify HEAD)
candidate_packages=(packages/acquisition packages/type-requirements/src packages/provider-core/src)
require_committed_candidate() {
    local candidate_status observed_revision
    candidate_status=$(git -C "$root" status --porcelain --untracked-files=all -- host "${candidate_packages[@]}")
    observed_revision=$(git -C "$root" rev-parse --verify HEAD)
    [[ -z $candidate_status && $observed_revision == "$candidate_revision" ]] || {
        printf '%s\n' 'Cannot qualify image owners: the candidate tools and source dependencies must remain committed and unchanged during this check.' >&2
        return 2
    }
}
require_committed_candidate
source "$root/host/tools/package.sh"
source "$root/host/tools/container_operation.sh"
package_project() {
    # Isolated Python must use the same package roots the candidate check admits.
    operation_call 'candidate package/build projection' untimed stdio python3 -I -S -B -c '
import pathlib
import runpy
import sys

root = pathlib.Path(sys.argv[1])
script = root / "host/hub/image_build.py"
separator = sys.argv.index("--", 2)
sys.path[:0] = [str(root / path) for path in sys.argv[2:separator]]
sys.argv = [str(script), *sys.argv[separator + 1:]]
runpy.run_path(str(script), run_name="__main__")
' "$root" "${candidate_packages[@]}" -- "$@"
}
source "$root/host/tools/image_build.sh"
if [[ ${1-} == --shared-owner ]]; then
    # A second real checkout owns the same runnable bytes through its own
    # stable reference. Its normal finish path must release only that claim.
    operation_begin --exclusive "$2" build identity images.json
    operation_retired_receipt=$5
    cp -- "$3" "$operation_record_run/inputs/shared.json"
    printf '%s\0' "$4" > "$operation_record_run/inputs/borrowed-contexts.argv"
    image_build_run identity shared.json
    require_committed_candidate
    exit 0
fi
operation_begin --exclusive "$root" test images-identity result.json
[[ $operation_source_revision == "$candidate_revision" ]] || {
    printf '%s\n' 'Cannot qualify image owners: the source revision changed before the operation captured its candidate.' >&2
    exit 2
}

run=$operation_record_run
source_root=$run/inputs/repository
fixture=$run/inputs/identity-fixture
mkdir -p "$fixture" "$run/outputs/identity"
run_nonce=${run##*/}

# Context and recipe bytes come from the same committed candidate as its owners.
package_project source "$root" "$run" compose/images.yaml host/images/python.Dockerfile tests/repository/fixtures/image_cache.py

# diagnostics-runtime declares the same immutable Python base used by the small
# standard-library fixture. Resolve that captured reference only from this
# endpoint's completed acquisition history; this lane never pulls it.
operation_call 'render captured image declaration' 30 stdio "${engine[@]}" compose \
    --project-directory "$source_root" --env-file /dev/null \
    -f "$source_root/compose/images.yaml" config --no-path-resolution --format json \
    > "$run/inputs/identity-compose.json"
python3 -I -S -B - "$run/inputs/identity-compose.json" > "$run/inputs/identity-base.ref" <<'PY'
import json
import sys

compose = json.load(open(sys.argv[1], encoding='utf-8'))
print(compose['x-build-targets']['diagnostics-runtime']['image'])
PY
IFS= read -r base_reference < "$run/inputs/identity-base.ref"
package_project acquired-image "$root" "$NMR_SELECTED_DOCKER_ENDPOINT" "$base_reference" > "$run/inputs/identity-base.id"
read -r base_image < "$run/inputs/identity-base.id"

cat > "$fixture/Dockerfile" <<'EOF_DOCKERFILE'
ARG PYTHON_BASE
FROM ${PYTHON_BASE}
COPY sentinel /identity-sentinel
EOF_DOCKERFILE
chmod 0644 "$fixture/Dockerfile"
same_payload="same payload $run_nonce"
changed_payload="changed payload $run_nonce"
printf '%s\n' "$same_payload" > "$fixture/sentinel"
chmod 0644 "$fixture/sentinel"

write_plan() {
    local plan_name=$1
    python3 -I -S -B - "$run/inputs/$plan_name.json" "$fixture" "$base_image" <<'PY'
import json
import sys

path, context, base = sys.argv[1:]
with open(path, 'w', encoding='utf-8') as output:
    json.dump({'target': {'identity': {
        'context': context,
        'dockerfile': context + '/Dockerfile',
        'args': {'PYTHON_BASE': base},
        'tags': [],
    }}}, output)
PY
}

build_and_retain() {
    local plan_name=$1 result_group=${2-identity}
    image_build_run identity "$plan_name.json"
    # Exercise normal retention. A test-only tag would mask a Buildx load
    # discarding the previous image before retirement can check its borrowers.
    local admitted_image
    read -r admitted_image < "$run/inputs/image.id"
    cp -- "$run/inputs/scratch/build-result.json" \
        "$run/outputs/$result_group/$plan_name.metadata.json"
    printf '%s\n' "$admitted_image" > "$run/outputs/$result_group/$plan_name.image-id"
    cp -- "$run/logs/build.log" "$run/outputs/$result_group/$plan_name.build.log"
}

write_plan same-a
build_and_retain same-a
write_plan same-b
build_and_retain same-b
printf '%s\n' "$changed_payload" > "$fixture/sentinel"
write_plan changed
build_and_retain changed

python3 -I -S -B - "$run" <<'PY'
import json
import pathlib
import sys

run = pathlib.Path(sys.argv[1])
metadata = {
    name: json.loads((run / 'outputs/identity' / f'{name}.metadata.json').read_text())
    for name in ('same-a', 'same-b', 'changed')
}
ids = {
    name: (run / 'outputs/identity' / f'{name}.image-id').read_text().strip()
    for name in ('same-a', 'same-b', 'changed')
}
if ids['same-a'] != ids['same-b']:
    raise SystemExit('Cannot qualify local image identity: identical inputs produced different admitted image IDs')
if ids['changed'] == ids['same-a']:
    raise SystemExit('Cannot qualify local image identity: changed contents did not change the admitted image ID')
for name, result in metadata.items():
    provenance = result.get('identity', {}).get('buildx.build.provenance')
    if not provenance:
        raise SystemExit(f'Cannot qualify local image identity: {name} did not retain Buildx provenance in its metadata')
PY

image_probe() {
    local image_id=$1 entrypoint=$2
    shift 2
    operation_run 60 --pull never --network none --read-only --cap-drop ALL \
        --security-opt no-new-privileges:true --pids-limit 64 --memory 128m \
        --user 65534:65534 --tmpfs /tmp:rw,nosuid,nodev,noexec,size=16m \
        --entrypoint "$entrypoint" "$image_id" "$@"
}

assert_payload() {
    local name=$1 expected=$2 image_id
    read -r image_id < "$run/outputs/identity/$name.image-id"
    image_probe "$image_id" cat /identity-sentinel
    cmp -s "$operation_log_directory/stdout.log" <(printf '%s\n' "$expected") || {
        printf 'Image %s did not contain its expected sentinel payload.\n' "$name" >&2
        return 2
    }
}

assert_payload same-a "$same_payload"
assert_payload changed "$changed_payload"

mkdir -p -- "$run/outputs/cache"
image_probe "$base_image" python -I -B -c 'import sysconfig; print(sysconfig.get_platform().replace("-", "_").replace(".", "_"))'
read -r native_platform < "$operation_log_directory/stdout.log"
# Generate a real Debian input inside the same pinned base, with no host package tools.
image_probe "$base_image" sh -ec '
    mkdir -p /tmp/probe/DEBIAN
    printf "%s\n" "Package: cache-probe" "Version: 1" "Architecture: all" \
        "Maintainer: Fixture <fixture@example.invalid>" "Description: Cache probe" > /tmp/probe/DEBIAN/control
    dpkg-deb --build --root-owner-group /tmp/probe /tmp/probe.deb >/dev/null
    base64 /tmp/probe.deb' >/dev/null
cp -- "$operation_log_directory/stdout.log" "$run/inputs/probe.b64"
python3 -I -S -B "$source_root/tests/repository/fixtures/image_cache.py" prepare "$run" \
    "$source_root/host/images/python.Dockerfile" "$base_image" "$native_platform"
for scenario_name in cache-baseline cache-portable cache-platform cache-debian; do
    package_project export "$root" "$run/inputs/$scenario_name" "$run/inputs/$scenario_name/pool"
    build_and_retain "$scenario_name" cache
done
python3 -I -S -B "$source_root/tests/repository/fixtures/image_cache.py" check "$run"

read -r shared_image < "$run/outputs/cache/cache-debian.image-id"
read -r installed_image < "$run/outputs/cache/cache-portable.image-id"
shared_owner=$run/inputs/shared-owner
mkdir -p -- "$shared_owner/compose" "$shared_owner/hub" "$run/outputs/shared-owner"
cp -- "$root/hub/release.json" "$shared_owner/hub/release.json"
# No declared current profile keeps the second producer's temporary claim.
printf 'services: {}\n' > "$shared_owner/compose/images.yaml"
operation_call --controller --acquisition-receipt "$run/inputs/shared-owner.retired" \
    'shared image ownership qualification' untimed stdio \
    bash "$root/host/tools/image_identity_test.sh" --shared-owner "$shared_owner" \
    "$run/inputs/cache-debian.json" "$run/inputs" "$run/inputs/shared-owner.retired" \
    > "$run/outputs/shared-owner/build.log" 2>&1
operation_read 'inspect shared image references' "${engine[@]}" image inspect \
    --format '{"Id":{{json .Id}},"RepoTags":{{json .RepoTags}},"RepoDigests":{{json .RepoDigests}}}' \
    "$shared_image" > "$run/outputs/shared-owner/image.json"
operation_call 'verify shared reference retirement' untimed stdio python3 -I -S -B \
    "$source_root/tests/repository/fixtures/image_cache.py" shared "$root" "$run" "$shared_image"
# Probing earlier would keep the image borrowed during the retirement assertion.
image_probe "$shared_image" dpkg-query --show cache-probe
image_probe "$installed_image" python -I -B -c \
    'import sys,cache_native_probe,cache_portable_probe; assert cache_native_probe.VALUE==sys.argv[1]; assert cache_portable_probe.VALUE==sys.argv[2]' \
    "$run_nonce:native-a" "$run_nonce:portable-b"
require_committed_candidate

printf -v operation_success 'Runnable identity, provenance, Debian and portable update cache reuse and shared-reference retirement passed.\n'
