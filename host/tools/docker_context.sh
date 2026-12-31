#!/usr/bin/env bash
# Keep the selected endpoint and private directory prefix local to this caller.
source "$(dirname -- "${BASH_SOURCE[0]}")/docker_client.sh"

select_docker_context() {
    docker_select_endpoint NMR_SELECTED_DOCKER_ENDPOINT || return "$?"
    export NMR_SELECTED_DOCKER_ENDPOINT
}

docker_client_prepare() {
    docker_prepare_local_client NMR_SELECTED_DOCKER_ENDPOINT /tmp/nmrnet-docker-client "$@" || return "$?"
    export NMR_SELECTED_DOCKER_ENDPOINT
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    set -euo pipefail
    [[ $# == 1 && $1 == --endpoint ]] || exit 2
    select_docker_context
    printf '%s\n' "$NMR_SELECTED_DOCKER_ENDPOINT"
fi
