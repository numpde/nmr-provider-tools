#!/usr/bin/env bash
# One selected engine owns BuildKit cache; project image retirement is separate.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
[[ $(id -u) != 0 ]] || { printf '%s\n' 'Run engine cache GC as the nonroot engine owner.' >&2; exit 2; }
action=${1:?Select install or run}
shift
case "$action" in
    install)
        [[ $# == 0 && -v DOCKER_CONTEXT_INPUT_ORIGIN && $DOCKER_CONTEXT_INPUT_ORIGIN == 'command line' \
            && -v DOCKER_CONTEXT_INPUT && -n $DOCKER_CONTEXT_INPUT \
            && -v ENGINE_CONFIG_INPUT_ORIGIN && $ENGINE_CONFIG_INPUT_ORIGIN == 'command line' \
            && -v ENGINE_CONFIG_INPUT && -n $ENGINE_CONFIG_INPUT ]] || {
            printf '%s\n' 'Use make engine/cache/gc/install DOCKER_CONTEXT=<context> ENGINE_CONFIG=/absolute/daemon.json.' >&2; exit 2;
        }
        source "$root/bootstrap/acquisition/tools/docker_context.sh"
        select_docker_context
        exec python3 -I -S -B "$root/operations/docker/engine_cache_gc.py" install "$root" \
            "$DOCKER_CONTEXT_INPUT" "$NMR_SELECTED_DOCKER_ENDPOINT" "$ENGINE_CONFIG_INPUT"
        ;;
    run)
        [[ $# == 3 ]] || exit 2
        export DOCKER_CONTEXT_INPUT_ORIGIN='command line' DOCKER_CONTEXT_INPUT=$1
        expected_endpoint=$2 native_config=$3
        unset NMR_SELECTED_DOCKER_ENDPOINT
        source "$root/bootstrap/acquisition/tools/docker_context.sh"
        select_docker_context
        [[ $NMR_SELECTED_DOCKER_ENDPOINT == "$expected_endpoint" ]] || {
            printf '%s\n' 'Cache GC context now selects another engine; reinstall the timer for the intended engine.' >&2; exit 2;
        }
        policy=$(python3 -I -S -B "$root/operations/docker/engine_cache_gc.py" policy "$native_config")
        if [[ $policy == disabled ]]; then exit; fi
        mapfile -t limits <<< "$policy"
        [[ ${#limits[@]} == 3 ]] || exit 2
        source "$root/operations/docker/adapters/cache_gc.sh"
        # Cache pruning shares the ordinary private client, retained command
        # evidence and cancellation owner; the native daemon owns cache policy.
        source "$root/bootstrap/acquisition/tools/container_operation.sh"
        operation_begin "$root" cache-gc engine result.json
        prune_arguments=()
        docker_prune_all_cache_arguments prune_arguments default "${limits[0]}" "${limits[1]}" "${limits[2]}"
        operation_call --effect 'engine BuildKit cache GC' 300 stdio "${engine[@]}" "${prune_arguments[@]}"
        operation_effect_pending=false
        ;;
    *) exit 2 ;;
esac
