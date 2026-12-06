#!/usr/bin/env bash
# Capture the checker's declared Debian/installer bytes inside one common run.
# Application image construction and Python environments use shared build lanes.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
shared=$HUB_RELEASE_ROOT/tools
action=${1:?Supply download, check or capture}
case "$action" in download|check|capture) ;; *) printf 'Unknown checker dependency operation: %s\n' "$action" >&2; exit 2 ;; esac
source "$shared/operator.sh" "$root"
source "$shared/docker_context.sh"
select_docker_context
pool=$(realpath -m -- "$(choose WHEELHOUSE)")
route=none
if [[ $action == download ]]; then route=$(choose_network_interface "${NETWORK_INTERFACE_INPUT-}" "${NETWORK_INTERFACE_INPUT_ORIGIN-}"); fi
source "$shared/container_operation.sh"
record_operation=checker-$action
if [[ $action == capture ]]; then record_operation=checker-dependencies; fi
operation_begin --exclusive "$root" "$record_operation" checker
operation_call 'capture checker dependency policy' 30 stdio python3 -I -S -B "$HUB_RELEASE_ROOT/hub/image_build.py" source \
    "$root" "$operation_record_run" operations/checker/image/dependencies.py requirements/checker-dependencies.json requirements/installer-release.json
captured=$operation_record_run/inputs/repository
image=$(python3 -I -S -B "$HUB_RELEASE_ROOT/hub/image_build.py" selected-image "$root" checker-bootstrap "$NMR_SELECTED_DOCKER_ENDPOINT")
operation_host_identity "$operation_record_run/inputs/hub" "$image" /usr/local/bin/python "$(id -u)" "$(id -g)"
mkdir -p -- "$operation_record_run/outputs/dependencies"
worker=(--read-only --cap-drop ALL --security-opt no-new-privileges --cpus 2 --memory 512m --pids-limit 64
    --tmpfs /tmp:rw,nosuid,nodev,noexec,size=64m --env NMR_PROVIDER_TOOLS_IN_CONTAINER=1 --workdir /opt/provider-tools
    --mount "type=bind,src=$captured/operations/checker/image/dependencies.py,dst=/opt/provider-tools/operations/checker/image/dependencies.py,readonly"
    --mount "type=bind,src=$captured/requirements,dst=/intent,readonly" --entrypoint python)
arguments=(-B -m operations.checker.image.dependencies "$action" --declaration /intent/checker-dependencies.json --directory /wheelhouse --installer /intent/installer-release.json)
if [[ $action == download ]]; then
    mkdir -p -- "$pool"
    worker+=(--mount "type=bind,src=$pool,dst=/wheelhouse")
    operation_call --controller --acquisition-receipt "$operation_record_run/logs/download.retired" 'checker dependency acquisition' untimed stdio \
        bash "$shared/acquire.sh" "$NMR_SELECTED_DOCKER_ENDPOINT" "$image" "$route" \
        --retired-receipt "$operation_record_run/logs/download.retired" "${worker[@]}" -- "${arguments[@]}"
else
    worker+=(--mount "type=bind,src=$pool,dst=/wheelhouse,readonly")
    if [[ $action == capture ]]; then
        worker+=(--mount "type=bind,src=$operation_record_run/outputs/dependencies,dst=/capture")
        arguments+=(--destination /capture)
    fi
    operation_run untimed --pull never --network none --user "$operation_host_uid:$operation_host_gid" "${worker[@]}" "$image" "${arguments[@]}"
fi
