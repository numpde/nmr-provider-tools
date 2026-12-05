#!/usr/bin/env bash
# Assemble the issued delivery service from the common checked environment.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
acquire=false
if [[ $# == 1 && $1 == --acquire ]]; then acquire=true; elif [[ $# != 0 ]]; then exit 2; fi
source "$root/bootstrap/acquisition/tools/docker_context.sh"
select_docker_context
source "$root/bootstrap/acquisition/tools/operator.sh" "$root"
select_wheelhouse
if "$acquire"; then mkdir -p -- "$wheelhouse_directory"; fi
require_wheelhouse_pool
uid=$(id -u) gid=$(id -g)
[[ $uid != 0 && $gid != 0 && ! $root =~ [[:cntrl:],] ]] || {
    printf '%s\n' 'Run delivery assembly as a nonzero caller with a mountable checkout path.' >&2; exit 2;
}
if "$acquire"; then
    source "$root/bootstrap/acquisition/tools/operator.sh" "$root"
    route=$(choose_network_interface "${NETWORK_INTERFACE_INPUT-}" "${NETWORK_INTERFACE_INPUT_ORIGIN-}")
fi
source "$root/bootstrap/acquisition/tools/image_build.sh"
package_begin build "$root" "$NMR_SELECTED_DOCKER_ENDPOINT" "$wheelhouse_directory" --profile delivery
if "$acquire"; then
    package_route=$route
    package_worker online "$package_base" true acquire -B /stage/wheelhouse.pyz acquire --lock /stage/wheelhouse.lock --pool /pool
fi
package_install
package_project source "$root" "$package_run" requirements/delivery-release.json operations/delivery/build_inputs.py
operation_call 'issued delivery release admission' 30 stdio python3 -I -S -B \
    "$package_stage/repository/operations/delivery/build_inputs.py" \
    --pin "$package_stage/repository/requirements/delivery-release.json" \
    --checked "$package_stage/checked.json" > "$package_run/logs/delivery-release.json"
operation_call 'delivery Bake plan' 30 stdio "${engine[@]}" buildx bake \
    -f "$package_stage/declaration/compose/images.yaml" --print delivery > "$package_stage/target.json"
package_project contexts "$root" "$package_run" delivery
image_build_run delivery
