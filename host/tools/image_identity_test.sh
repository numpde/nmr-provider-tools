#!/usr/bin/env bash
# Prove that the shared local build boundary separates runnable identity from provenance.
set -euo pipefail
umask 077

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
bundle=${HUB_RELEASE_ROOT:?Run through make tests/images/identity}
source "$bundle/tools/package.sh"
source "$bundle/tools/container_operation.sh"
operation_begin --exclusive "$root" test images-identity result.json

run=$operation_record_run
source_root=$run/inputs/repository
fixture=$run/inputs/identity-fixture
mkdir -p "$fixture" "$run/outputs/identity"
run_nonce=${run##*/}

# Use one committed source revision for the declaration and the canonical shell
# owner. package_project remains the authenticated installed release projection.
package_project source "$root" "$run" compose/images.yaml host/tools/image_build.sh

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
base_image=$(python3 -I -S -B "$bundle/hub/image_build.py" acquired-image \
    "$root" "$NMR_SELECTED_DOCKER_ENDPOINT" "$base_reference")

# Load released package projection before the committed canonical build owner.
source "$source_root/host/tools/image_build.sh"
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
    local plan_name=$1
    local output_alias="nmr-provider-tools/identity:${run##*/}-$plan_name"
    image_build_run identity "$plan_name.json"
    # image.id is written only after the exact loaded candidate is inspected and
    # admitted. Bind it immediately so operation_finish owns its removal.
    local admitted_image
    read -r admitted_image < "$run/inputs/image.id"
    operation_bind_image "$admitted_image" "$output_alias"
    cp -- "$run/inputs/scratch/build-result.json" \
        "$run/outputs/identity/$plan_name.metadata.json"
    printf '%s\n' "$admitted_image" > "$run/outputs/identity/$plan_name.image-id"
    cp -- "$run/logs/build.log" "$run/outputs/identity/$plan_name.build.log"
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

assert_payload() {
    local name=$1 expected=$2 image_id
    read -r image_id < "$run/outputs/identity/$name.image-id"
    operation_run 60 --pull never --network none --read-only --cap-drop ALL \
        --security-opt no-new-privileges:true --pids-limit 64 --memory 128m \
        --user 65534:65534 --tmpfs /tmp:rw,nosuid,nodev,noexec,size=16m \
        --entrypoint cat "$image_id" /identity-sentinel
    cmp -s "$operation_log_directory/stdout.log" <(printf '%s\n' "$expected") || {
        printf 'Image %s did not contain its expected sentinel payload.\n' "$name" >&2
        return 2
    }
}

assert_payload same-a "$same_payload"
assert_payload changed "$changed_payload"

printf -v operation_success 'Runnable image identity and retained native provenance passed.\n'
