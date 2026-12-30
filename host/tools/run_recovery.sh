#!/usr/bin/env bash
# Reuse the current exclusive owner; never infer the original effect result.
recovery_tools=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)

recovery_retry_wrappers() {
    local root=$operation_project_root run=$operation_record_run pending_run evidence_directory
    local -a pending_runs=()
    operation_call 'select interrupted operations' 30 stdio python3 -I -S -B \
        "$recovery_tools/../hub/run_recovery.py" pending "$run" > "$operation_directory/pending-runs"
    mapfile -t pending_runs < "$operation_directory/pending-runs"
    if [[ ${#pending_runs[@]} != 0 ]]; then mkdir -m 700 -- "$run/inputs/recovery"; fi
    for pending_run in "${pending_runs[@]}"; do
        evidence_directory="$run/inputs/recovery/$pending_run"
        mkdir -m 700 -- "$evidence_directory"
        recovery_abandon_wrapper "$root" "$NMR_SELECTED_DOCKER_ENDPOINT" "$pending_run" "$evidence_directory"
    done
}

recovery_abandon_wrapper() {
    local recovery_root=$1 recovery_endpoint=$2 recovery_target=$3 recovery_evidence=$4
    local recovery_run=$operation_record_run
    local pass inspect_status
    local -a recovery_containers=()
    for pass in first retry; do
        operation_read 'inventory wrapper input borrowers' "${engine[@]}" ps --all --quiet --no-trunc \
            > "$recovery_evidence/container-ids"
        mapfile -t recovery_containers < "$recovery_evidence/container-ids"
        inspect_status=0
        : > "$recovery_evidence/containers.jsonl"
        if [[ ${#recovery_containers[@]} != 0 ]]; then
            operation_read 'inspect wrapper input borrowers' "${engine[@]}" container inspect --format \
                '{"Id":{{json .Id}},"Labels":{{json .Config.Labels}},"Mounts":{{json .Mounts}}}' \
                "${recovery_containers[@]}" > "$recovery_evidence/containers.jsonl" || inspect_status=$?
        fi
        if ((inspect_status > 1)); then return "$inspect_status"; fi
        if "$retain_operation"; then return 2; fi
        operation_read 'verify wrapper input borrower inventory' "${engine[@]}" ps --all --quiet --no-trunc \
            > "$recovery_evidence/container-ids-after"

        # Other checkouts can retire a worker between ps and inspect. Discard
        # that observation as a whole. Only a fresh complete pass can authorize recovery.
        if [[ $(< "$recovery_evidence/container-ids") == "$(< "$recovery_evidence/container-ids-after")" ]]; then break; fi
        if [[ $pass == retry ]]; then break; fi
        mkdir -m 700 -- "$recovery_evidence/unstable"
        mv -- "$recovery_evidence"/{container-ids,containers.jsonl,container-ids-after} "$recovery_evidence/unstable/"
        printf 'Container inventory changed while checking %q (inspect status %s). Rechecking once.\n' \
            "$recovery_target" "$inspect_status" >&2
    done
    if ((inspect_status != 0)); then
        printf 'Cannot reconcile %q. Docker could not inspect all containers that might use its inputs.\n' "$recovery_target" >&2
        return "$inspect_status"
    fi
    operation_call 'reconcile abandoned wrapper' 30 stdio python3 -I -S -B \
        "$recovery_tools/../hub/run_recovery.py" "$recovery_run" "$recovery_root" "$recovery_endpoint" "$recovery_target" "$recovery_evidence"
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    set -euo pipefail
    umask 077
    [[ $# == 3 ]] || { printf '%s\n' 'Supply ROOT ENDPOINT RUN to reconcile one wrapper.' >&2; exit 2; }
    recovery_root=$1 recovery_endpoint=$2 recovery_target=$3
    export NMR_SELECTED_DOCKER_ENDPOINT=$recovery_endpoint
    source "$recovery_tools/container_operation.sh"
    # The inherited checkout lease excludes native owners before any probe.
    operation_begin --exclusive "$recovery_root" reconcile "$recovery_target" reconciliation.json
    recovery_abandon_wrapper "$recovery_root" "$recovery_endpoint" "$recovery_target" "$operation_record_run/inputs"
    operation_success='Abandoned wrapper reconciled; its original exit status and effect outcome remain unknown.'
fi
