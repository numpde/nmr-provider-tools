#!/usr/bin/env bash
# Exercise the cold identity adapter against its exact released dependency.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
shared=${HUB_RELEASE_ROOT:?Run through make}/tools
source "$shared/docker_context.sh"
select_docker_context
source "$shared/container_operation.sh"
operation_begin "$root" test acquisition-identity tests.json
operation_call 'qualify host source capture' untimed stdio \
    python3 -I -S -B "$root/tests/acquisition_identity/test_source_capture.py" "$root"
# Use the ordinary build's complete bootstrap environment. This test neither
# reparses a dependency lock nor creates an unrecorded image of its own.
bootstrap_image=$(python3 -I -S -B "$HUB_RELEASE_ROOT/hub/image_build.py" selected-image \
    "$root" acquisition-bootstrap "$NMR_SELECTED_DOCKER_ENDPOINT")
operation_run 60 --pull never --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges:true --pids-limit 64 --memory 128m \
    --tmpfs /tmp:rw,nosuid,nodev,noexec,size=16m \
    --mount "type=bind,src=$root/packages/acquisition/acquisition_tool,dst=/source/acquisition_tool,readonly" \
    --mount "type=bind,src=$root/tests/acquisition_identity,dst=/tests,readonly" \
    --entrypoint python "$bootstrap_image" -I -B /tests/run_tests.py
