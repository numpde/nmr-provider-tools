#!/usr/bin/env bash
# The common owner retains one lease through acquisition and image assembly.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
[[ $# == 0 ]] || exit 2
exec bash "$root/operations/delivery/build_image.sh" --acquire
