#!/usr/bin/env bash
# One selected engine owns BuildKit cache; project image retirement is separate.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
[[ $(id -u) != 0 ]] || { printf '%s\n' 'Run engine cache GC as the nonroot engine owner.' >&2; exit 2; }
action=${1:?Select install or run}
shift
unset expected_endpoint
# Manual operations use Make's captured selections. Installed timers also bind
# the endpoint captured at installation, so context rebinding must be refused.
case "$action:$#" in
    install:0|run:0)
        invocation=manual
        target=engine/cache/gc
        if [[ $action == install ]]; then target+=/install; fi
        [[ -v DOCKER_CONTEXT_INPUT_ORIGIN && $DOCKER_CONTEXT_INPUT_ORIGIN == 'command line' \
            && -v DOCKER_CONTEXT_INPUT && -n $DOCKER_CONTEXT_INPUT \
            && -v ENGINE_CONFIG_INPUT_ORIGIN && $ENGINE_CONFIG_INPUT_ORIGIN == 'command line' \
            && -v ENGINE_CONFIG_INPUT && -n $ENGINE_CONFIG_INPUT ]] || {
            printf 'Use make %s DOCKER_CONTEXT=<context> ENGINE_CONFIG=/absolute/daemon.json.\n' "$target" >&2; exit 2;
        }
        native_config=$ENGINE_CONFIG_INPUT
        ;;
    run:3)
        invocation=scheduled
        export DOCKER_CONTEXT_INPUT_ORIGIN='command line' DOCKER_CONTEXT_INPUT=$1
        expected_endpoint=$2 native_config=$3
        ;;
    *) printf '%s\n' 'Cannot operate engine cache GC: expected install, run, or run CONTEXT ENDPOINT CONFIG.' >&2; exit 2 ;;
esac

unset NMR_SELECTED_DOCKER_ENDPOINT
source "$HUB_RELEASE_ROOT/tools/docker_context.sh"
select_docker_context
if [[ -v expected_endpoint && $NMR_SELECTED_DOCKER_ENDPOINT != "$expected_endpoint" ]]; then
    printf '%s\n' 'Cache GC context now selects another engine; reinstall the timer for the intended engine.' >&2; exit 2;
fi
if [[ $action == install ]]; then
    exec python3 -I -S -B "$root/operations/docker/engine_cache_gc.py" install "$root" \
        "$DOCKER_CONTEXT_INPUT" "$NMR_SELECTED_DOCKER_ENDPOINT" "$native_config"
fi

policy=$(python3 -I -S -B "$root/operations/docker/engine_cache_gc.py" \
    "$invocation" "$native_config" "${NMR_SELECTED_DOCKER_ENDPOINT#unix://}")
if [[ $policy == disabled || $policy == offline ]]; then exit 0; fi

mapfile -t limits <<< "$policy"
[[ ${#limits[@]} == 3 ]] || exit 2
source "$root/operations/docker/adapters/cache_gc.sh"
# Cache pruning shares the ordinary private client, retained command
# evidence and cancellation owner; the native daemon owns cache policy.
source "$HUB_RELEASE_ROOT/tools/container_operation.sh"
operation_begin "$root" cache-gc engine result.json
# A stale socket can survive daemon shutdown. Check it before dispatching
# a prune whose result would have to remain unknown on connection failure.
operation_read 'check cache engine' "${engine[@]}" info --format '{{.ID}}' > "$operation_log_root/engine-id"
prune_arguments=()
docker_prune_all_cache_arguments prune_arguments default "${limits[0]}" "${limits[1]}" "${limits[2]}"
operation_call --effect 'engine BuildKit cache GC' 300 stdio "${engine[@]}" "${prune_arguments[@]}"
operation_effect_pending=false
