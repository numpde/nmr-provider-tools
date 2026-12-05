#!/usr/bin/env bash
# Check the declared complete environment and its issued SDK artifact offline.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
[[ $# == 1 ]] || exit 2
source "$root/bootstrap/acquisition/tools/docker_context.sh"
select_docker_context
source "$root/bootstrap/acquisition/tools/package.sh"
package_begin check "$root" "$NMR_SELECTED_DOCKER_ENDPOINT" "$1" --profile delivery
package_check
package_project source "$root" "$package_run" requirements/delivery-release.json operations/delivery/build_inputs.py
operation_call 'issued delivery release admission' 30 stdio python3 -I -S -B \
    "$package_stage/repository/operations/delivery/build_inputs.py" \
    --pin "$package_stage/repository/requirements/delivery-release.json" \
    --checked "$package_stage/checked.json" > "$package_run/logs/delivery-release.json"
operation_success=$'complete\n'
