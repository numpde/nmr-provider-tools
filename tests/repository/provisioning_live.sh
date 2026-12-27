#!/usr/bin/env bash
# Exercise cold acquisition and offline admission through the real owners.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
if [[ ! -v DOCKER_CONTEXT_INPUT_ORIGIN || $DOCKER_CONTEXT_INPUT_ORIGIN != 'command line' || ! -v DOCKER_CONTEXT_INPUT || -z $DOCKER_CONTEXT_INPUT ]]; then
    printf '%s\n' 'Select DOCKER_CONTEXT explicitly for live checker provisioning: make tests/repository/provisioning/live DOCKER_CONTEXT=<name> NETWORK_INTERFACE=<system|interface>.' >&2
    exit 2
fi
source "${HUB_RELEASE_ROOT:?Run through make}/tools/operator.sh" "$root"
interface=$(choose_network_interface "${NETWORK_INTERFACE_INPUT-}" "${NETWORK_INTERFACE_INPUT_ORIGIN-}")
pool=$(mktemp -d "${TMPDIR:-/tmp}/checker-pool.XXXXXXXX")
printf 'Disposable checker pool (retained on failure): %s\n' "$pool"
args=(--no-print-directory -C "$root" PROFILE=checker "DOCKER_CONTEXT=$DOCKER_CONTEXT_INPUT" "WHEELHOUSE=$pool")
for action in tool acquire; do
    make "${args[@]}" "packages/$action" "NETWORK_INTERFACE=$interface"
done
make "${args[@]}" packages/check
rm -r -- "$pool"
