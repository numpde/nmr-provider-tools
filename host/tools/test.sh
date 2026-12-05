#!/usr/bin/env bash
# Run one declared offline test service against captured source and an exact
# built image. The common operation owner retains logs and joins the worker.
set -euo pipefail
umask 077
[[ $# == 6 ]] || { printf '%s\n' 'Usage: test.sh ROOT ENDPOINT PROFILE SUITE PATTERN WORKERS' >&2; exit 2; }
test_tools=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
repository_root=$1 endpoint=$2 image_profile=$3 suite=$4 pattern=$5 workers=$6
case $workers in 1|2|3|4) ;; *) printf '%s\n' 'TEST_WORKERS must be 1 through 4.' >&2; exit 2 ;; esac
export NMR_SELECTED_DOCKER_ENDPOINT=$endpoint
source "$test_tools/container_operation.sh"
operation_begin "$repository_root" test "$image_profile/$suite" tests.json
repository_root=$operation_project_root
test_run=$operation_record_run

# Capture may run Git children. Let that existing synchronous tree finish on
# cancellation; the controller then returns the signal before any test starts.
operation_call --controller 'capture test source' untimed stdio \
    bash -c 'trap "" HUP INT TERM; umask 022; exec "$@"' bash \
    python3 -I -S -B "$test_tools/image_build.py" test-source \
    "$repository_root" "$test_run" "$image_profile" "$endpoint" \
    > "$test_run/logs/source-capture.log" 2>&1
read -r test_image < "$test_run/inputs/test-image.id"
operation_metadata "$test_run/inputs/test-image.json" image inspect --format \
    '{"id":{{json .Id}},"user":{{json (index .Config "User")}}}' "$test_image"
operation_host_identity "$(dirname -- "$test_tools")" "$test_image" python "$(id -u)" "$(id -g)"
export TEST_CHECKOUT=$test_run/inputs/repository TEST_IMAGE=$test_image
export TEST_UID=$operation_host_uid TEST_GID=$operation_host_gid
export TEST_PATTERN=$pattern TEST_WORKERS=$workers
operation_call 'render test service' 30 stdio "${engine[@]}" compose --env-file /dev/null \
    --project-directory "$TEST_CHECKOUT" -f "$TEST_CHECKOUT/compose/test.yml" config --format json \
    > "$test_run/inputs/test-compose.json" 2> "$test_run/logs/compose.log"
operation_call 'project test grants' 30 stdio python3 -I -S -B \
    "$test_tools/image_build.py" test-arguments "$test_run" "$suite"
mapfile -d '' -t options < "$test_run/inputs/test.options"
mapfile -d '' -t grants < "$test_run/inputs/test.grants"
mapfile -d '' -t application < "$test_run/inputs/test.application"
mapfile -d '' -t volumes < "$test_run/inputs/test.volumes"
for volume in "${volumes[@]}"; do
    operation_metadata "$test_run/inputs/volume.json" volume inspect --format '{{json .Name}}' "$volume"
done
# The shared projector emits a numeric container user. The service owns all
# other grants; the suite engine is the one additional read-only code input.
[[ ${options[0]} == --container-user && ${#options[@]} == 2 ]] || exit 2
operation_run untimed --pull never --network none --user "${options[1]}" "${grants[@]}" \
    --mount "type=bind,src=$test_run/inputs/test_suite.py,dst=/shared-test-suite.py,readonly" \
    "$test_image" "${application[@]}"
