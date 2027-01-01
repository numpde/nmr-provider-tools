#!/usr/bin/env bash
# Check the issued publisher offline or build it from that same checked selection.
set -euo pipefail
[[ $# == 1 && ( $1 == check || $1 == build || $1 == prepare ) ]] || exit 2

admit_delivery_release() {
    package_project source "$root" "$package_run" requirements/delivery-release.json operations/delivery/build_inputs.py
    operation_call 'issued delivery release admission' 30 stdio python3 -I -S -B \
        "$package_stage/repository/operations/delivery/build_inputs.py" \
        --pin "$package_stage/repository/requirements/delivery-release.json" \
        --checked "$package_stage/checked.json" > "$package_run/logs/delivery-release.json"
}

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
source "$HUB_RELEASE_ROOT/tools/operator.sh" "$root"
source "$HUB_RELEASE_ROOT/tools/docker_context.sh"

if [[ $1 == check ]]; then
    select_wheelhouse
    require_wheelhouse_pool
    select_docker_context
    source "$HUB_RELEASE_ROOT/tools/package.sh"
    package_begin check "$root" "$NMR_SELECTED_DOCKER_ENDPOINT" "$wheelhouse_directory" --profile delivery
    package_check
    admit_delivery_release
    operation_success=$'complete\n'
    exit 0
fi

select_docker_context
select_wheelhouse
if [[ $1 == prepare ]]; then mkdir -p -- "$wheelhouse_directory"; fi
require_wheelhouse_pool
uid=$(id -u) gid=$(id -g)
[[ $uid != 0 && $gid != 0 && ! $root =~ [[:cntrl:],] ]] || {
    printf '%s\n' 'Run delivery assembly as a nonzero caller with a mountable checkout path.' >&2; exit 2;
}
if [[ $1 == prepare ]]; then
    package_route=$(choose_network_interface "${NETWORK_INTERFACE_INPUT-}" "${NETWORK_INTERFACE_INPUT_ORIGIN-}")
fi
source "$HUB_RELEASE_ROOT/tools/image_build.sh"
package_begin build "$root" "$NMR_SELECTED_DOCKER_ENDPOINT" "$wheelhouse_directory" --profile delivery
if [[ $1 == prepare ]]; then
    package_worker online "$package_base" true acquire -B /stage/wheelhouse.pyz acquire --lock /stage/wheelhouse.lock --pool /pool
fi
package_install
admit_delivery_release
operation_call 'delivery Bake plan' 30 stdio "${engine[@]}" buildx bake \
    -f "$package_stage/declaration/compose/images.yaml" --print delivery > "$package_stage/target.json"
package_project contexts "$root" "$package_run" delivery
image_build_run delivery
