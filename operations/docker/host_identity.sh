#!/usr/bin/env bash
# Map the calling host identity into the selected local engine.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
[[ $# == 1 ]] || exit 2
source "$root/operations/docker/sdk_operation.sh"
sdk_operation_begin
operation_host_identity "$root/bootstrap/acquisition" "$1" /usr/local/bin/python3 "$(id -u)" "$(id -g)"
printf '%s:%s\n' "$operation_host_uid" "$operation_host_gid"
