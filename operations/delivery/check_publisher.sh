#!/usr/bin/env bash
# The same complete-lock check admits the issued publisher artifact offline.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
[[ $# == 0 ]] || exit 2
source "$root/bootstrap/acquisition/tools/operator.sh" "$root"
select_wheelhouse
require_wheelhouse_pool
exec bash "$root/operations/delivery/check_cache.sh" "$wheelhouse_directory"
