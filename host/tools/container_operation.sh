#!/usr/bin/env bash
# One private engine operation owns its mounts, client, and labeled containers.
# Cleanup ordering follows dapp32 tools/compose_cleanup.sh at 911d45d:
# retire owned resources, verify absence, then release mounted host inputs.

# This file's directory owns code; the explicit project root owns the lease,
# revision and retained runs. State is process-local because its EXIT/signal
# handlers must join the same operation; invoke it directly, never a subshell.
operation_tools=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
source "$operation_tools/docker_client.sh"
source "$operation_tools/inference_native.sh"

# Metadata projections use this operation's held client and native command owner.
docker_inspect_container_state() {
    local state_receipt=$1 container_ref=$2
    operation_metadata "$state_receipt" inspect --format '{{.State.Running}} {{.State.ExitCode}}' "$container_ref"
}

docker_inspect_container_network() {
    operation_metadata "$1" inspect --format '{{.HostConfig.NetworkMode}}' "$2"
}

docker_inspect_container_network_running() {
    operation_metadata "$1" inspect --format '{{.HostConfig.NetworkMode}} {{.State.Running}}' "$2"
}

docker_inspect_image_id_and_label() {
    local image_receipt=$1 image_ref=$2 label=$3
    operation_metadata "$image_receipt" image inspect --format "{{.Id}} {{index .Config.Labels \"$label\"}}" "$image_ref"
}

docker_inspect_image_id_and_platform() {
    local image_receipt=$1 image_ref=$2
    operation_metadata "$image_receipt" image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}}' "$image_ref"
}

_operation_initialize() {
    ordered_container_retirement=false
    operation_retire_order=()
    operation_acquisition_receipts=()
    operation_directory=$(umask 077; mktemp -d -- "${4:-/tmp}/nmr-provider-tools.XXXXXXXX") || return "$?"
    operation_label="org.nmr-provider-tools.operation=${operation_directory##*/}"
    docker_client_directory=
    operation_engine_enabled=$1
    inference_retirement_confirmed=true
    inference_cancellation_status=0
    create_pending=false
    retain_operation=false
    container_sequence=0
    operation_container=
    operation_diagnostic=
    operation_success=
    # These belong to the operation, rather than a worker invocation: EXIT must
    # retain logs and publish only after the same container cleanup has joined.
    operation_resources_retired=false
    # A phase sets this before an external mutation and clears it only from
    # its own completion evidence. Local client retirement alone cannot prove
    # an engine operation or atomic replacement reached its intended result.
    operation_effect_pending=false
    operation_scope=$2
    operation_retired_receipt=$3
    operation_active=true
    operation_owner_pid=$BASHPID
    operation_saved_exit=$(trap -p EXIT)
    operation_saved_hup=$(trap -p HUP)
    operation_saved_int=$(trap -p INT)
    operation_saved_term=$(trap -p TERM)
    operation_preserve_private=false
    operation_pending_receipt=
    operation_pending_cid=
    operation_compose_state=idle
    operation_compose_project=
    operation_compose_command=()
    declare -gA operation_removal_state=()
    operation_record_run=
    operation_auto_retire_images=false
    operation_auto_retire_endpoint=
    operation_log_root=
    operation_source_revision=
    operation_worker_container=
    operation_log_status=0
    operation_worker_status=0
    operation_log_directory=
    operation_engine_log_rotation_bytes=8388608
    operation_log_file_limit_bytes=16777216
    operation_log_limit_bytes=33554432
    operation_worker_limit=64
    operation_log_bytes_remaining=$operation_log_limit_bytes
    operation_worker_results=()
    operation_created_containers=()
    operation_image_aliases=()
    declare -gA operation_captured_containers=()
    trap 'operation_exit "$?"' EXIT
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM
    if "$operation_engine_enabled"; then
        if docker_client_prepare run; then :; else
            operation_diagnostic+=$docker_client_diagnostic
            return 2
        fi
    fi
}

operation_begin() {
    [[ ${operation_active-false} == false ]] || return 2
    local lease_mode=shared host_only=false scratch_parent=/tmp
    while (($#)); do
        case "$1" in
            --exclusive) lease_mode=exclusive ;;
            --host) host_only=true ;;
            --scratch-parent) scratch_parent=${2:?Missing operation scratch parent}; shift ;;
            *) break ;;
        esac
        shift
    done
    [[ $# == 1 || $# == 3 || $# == 4 ]] || { printf '%s\n' 'Cannot begin operation: use ROOT for an anonymous scope or ROOT OPERATION PROFILE [OUTPUT] for a recorded operation.' >&2; return 2; }
    local record_operation= record_profile= record_output=${4-result.json} record_engine= revision variable
    if [[ $# -ge 3 ]]; then
        record_operation=$2
        record_profile=$3
        [[ -n $record_operation && -n $record_profile ]] || return 2
    fi
    operation_record_label='Operation record'
    if [[ $record_operation == test ]]; then operation_record_label='Test record'; fi
    operation_project_root=$(cd -- "$1" && pwd -P) || return "$?"
    source "$operation_tools/image_lifecycle.sh"
    image_lifecycle_lock "$lease_mode" "$operation_project_root" || return "$?"
    local engine_enabled=true
    if "$host_only"; then engine_enabled=false; fi
    _operation_initialize "$engine_enabled" false "" "$scratch_parent" || return "$?"
    if [[ -n $record_profile ]]; then
        # Domain projections inherit the same checkout selection as capture.
        for variable in ${!GIT_@}; do unset "$variable"; done
        revision=$(git -C "$operation_project_root" rev-parse --verify HEAD) || return "$?"
        operation_source_revision=$revision
        # An explicit host scope cannot borrow a Docker image. Unlike an unknown
        # endpoint, it must not block image retirement after a host-only failure.
        record_engine=host
        if "$operation_engine_enabled"; then
            record_engine=$NMR_SELECTED_DOCKER_ENDPOINT
            operation_auto_retire_endpoint=$record_engine
        fi
        case "$record_operation:$record_profile" in
            build:*|test:*|deployment:*/up|deployment:*/down)
                if "$operation_engine_enabled"; then
                    operation_auto_retire_images=true
                fi
                ;;
        esac
        operation_record_run=$(python3 -I -S -B "$operation_tools/../hub/work.py" --root "$operation_project_root" begin \
            --operation "$record_operation" --profile "$record_profile" --engine "$record_engine" \
            --revision "$revision" --output "$record_output") || return "$?"
        # Reconciliation must find probes that only mount external grants.
        # Keep the random scope for teardown and add the retained run name.
        operation_label+=.${operation_record_run##*/}
        operation_log_root=$operation_record_run/logs
        printf '%s: %s\n' "$operation_record_label" "$operation_record_run" >&2
        operation_call --controller 'capture shared tools' untimed stdio \
            bash -c 'trap "" HUP INT TERM; exec "$@"' bash \
            python3 -I -S -B "${HUB_RELEASE_ROOT:?Run through make}/hub/image_build.py" hub-source \
            "$operation_project_root" "$operation_record_run" \
            > "$operation_record_run/logs/hub-capture.log" 2>&1 || return "$?"
    fi
}

operation_begin_scope() {
    [[ $# == 2 && ${operation_active-false} == false && -n $1 ]] || return 2
    [[ -z $2 || ( ! -e $2 && ! -L $2 && ! -e $2.logs && ! -L $2.logs ) ]] || return 2
    local NMR_SELECTED_DOCKER_ENDPOINT=$1
    _operation_initialize true true "$2" || return "$?"
    if [[ -n $2 ]]; then
        mkdir -m 700 -- "$2.logs" || return "$?"
        operation_log_root=$2.logs
    fi
}

operation_restore_traps() {
    trap - EXIT HUP INT TERM
    [[ -z $operation_saved_exit ]] || eval "$operation_saved_exit"
    [[ -z $operation_saved_hup ]] || eval "$operation_saved_hup"
    [[ -z $operation_saved_int ]] || eval "$operation_saved_int"
    [[ -z $operation_saved_term ]] || eval "$operation_saved_term"
}

operation_reserve_acquisition_receipt() {
    operation_acquisition_receipt=${1:-${operation_log_root:-$operation_directory}/acquisition-${#operation_acquisition_receipts[@]}.retired}
    operation_acquisition_receipts+=("$operation_acquisition_receipt")
}

operation_acquisition_retired() {
    [[ -f $1 && ! -L $1 ]] && cmp -s -- "$1" - <<< retired
}

operation_can_dispatch() {
    if [[ ${operation_active-false} != true ]]; then
        printf '%s\n' 'Cannot dispatch a command without an active operation owner.' >&2
        return 2
    fi
    if [[ $BASHPID != "$operation_owner_pid" ]]; then
        printf '%s\n' 'Cannot dispatch an operation command from a subshell: cancellation and retirement facts must remain in the owning shell. Redirect output to a receipt and read it there.' >&2
        return 2
    fi
    if "$retain_operation"; then
        operation_diagnostic+=$'Cannot dispatch after an unresolved operation effect.\n'
        return 2
    fi
    local receipt
    if "$operation_engine_enabled" && [[ -z $docker_client_directory ]]; then
        operation_diagnostic+=$'Cannot dispatch a Docker client: private client preparation did not complete.\n'
        return 2
    fi
    if ! "$inference_retirement_confirmed"; then
        retain_operation=true
        operation_diagnostic+=$'Cannot dispatch another Docker client: previous local process retirement is unconfirmed.\n'
        return 2
    fi
    for receipt in "${operation_acquisition_receipts[@]}"; do
        if ! operation_acquisition_retired "$receipt"; then
            retain_operation=true
            operation_diagnostic+=$'Cannot dispatch another Docker client: acquisition retirement is unconfirmed.\n'
            return 2
        fi
    done
}

operation_call() {
    local status=0 native_owner=inference_native acquisition_receipt= external_effect=false
    local previous_effect_pending=$operation_effect_pending
    if [[ ${1-} == --controller ]]; then native_owner=controller_native; shift; fi
    if [[ ${1-} == --effect ]]; then external_effect=true; shift; fi
    if [[ ${1-} == --acquisition-receipt ]]; then acquisition_receipt=$2; shift 2; fi
    operation_can_dispatch || return "$?"
    if "$external_effect" && "$operation_effect_pending"; then
        operation_diagnostic+=$'Cannot dispatch another effect before the previous mutation is admitted.\n'
        return 2
    fi
    # Register the new borrower after admitting previous retirements, and before
    # launch. A missing receipt thereafter keeps this operation unfinished.
    if [[ -n $acquisition_receipt ]]; then operation_reserve_acquisition_receipt "$acquisition_receipt"; fi
    if "$external_effect"; then operation_effect_pending=true; fi
    "$native_owner" "$@" || status=$?
    operation_diagnostic+=$inference_diagnostic
    if ! "$inference_retirement_confirmed"; then retain_operation=true; fi
    if "$inference_retirement_confirmed" && ! "$inference_dispatch_attempted"; then
        # No command received release: discard only this unlaunched borrow.
        # This does not manufacture a scope receipt or clear an earlier effect.
        if [[ -n $acquisition_receipt ]]; then unset 'operation_acquisition_receipts[-1]'; fi
        if "$external_effect"; then operation_effect_pending=$previous_effect_pending; fi
    elif [[ -n $acquisition_receipt ]] && ! operation_acquisition_retired "$acquisition_receipt"; then
        retain_operation=true
        printf -v operation_diagnostic '%sCannot confirm acquisition retirement from %q; retained inputs require inspection.\n' "$operation_diagnostic" "$acquisition_receipt"
        if [[ $status == 0 ]]; then status=2; fi
    fi
    if [[ $inference_cancellation_status != 0 ]]; then
        if "$operation_scope"; then exit "$inference_cancellation_status"; fi
        return "$inference_cancellation_status"
    fi
    return "$status"
}

operation_read() {
    # Inventories are larger than fixed metadata receipts. Bound their output
    # while retaining the common call owner and its cancellation evidence.
    local description=$1
    shift
    operation_call "$description" 30 stdio bash -eu -c 'ulimit -f 2048; exec "$@"' bash "$@"
}

operation_metadata() {
    "$operation_engine_enabled" || { printf '%s\n' 'Cannot inspect Docker from a host-only operation.' >&2; return 2; }
    # A cancellation can invoke the caller's EXIT trap before these locals
    # unwind. Keep its public receipt variable outside this helper's scope.
    local metadata_receipt=$1
    shift
    operation_call 'container metadata' 30 stdio bash -eu -c '
        receipt=$1; shift
        umask 077
        ulimit -f 4
        exec "$@" > "$receipt" 2> "$receipt.stderr"
    ' bash "$metadata_receipt" "${engine[@]}" "$@" || return "$?"
    operation_private_receipt "$metadata_receipt" && operation_private_receipt "$metadata_receipt.stderr"
}

operation_private_receipt() {
    local size
    [[ -f $1 && ! -L $1 ]] || return 1
    size=$(stat -c '%s' -- "$1") || return 1
    [[ $size =~ ^(0|[1-9][0-9]{0,3})$ && $size -lt 4096 ]]
}

operation_container_receipt() {
    docker_full_container_id "$1" && [[ -f $2 && ! -L $2 ]] && {
        cmp -s "$2" <(printf '%s' "$1") || cmp -s "$2" <(printf '%s\n' "$1")
    }
}

operation_admit_pending_container() {
    local identifier cancelled=${1-false}
    operation_private_receipt "$operation_pending_cid" || return 2
    IFS= read -r -N 64 identifier < "$operation_pending_cid" || return 2
    operation_container_receipt "$identifier" "$operation_pending_cid" || return 2
    # A cancelled create may own its CID before stdout. Contradictory nonempty
    # output never authorizes removal, even when the private CID is canonical.
    if ! "$cancelled"; then
        operation_private_receipt "$operation_pending_receipt" &&
            operation_container_receipt "$identifier" "$operation_pending_receipt" || return 2
    elif [[ -e $operation_pending_receipt || -L $operation_pending_receipt ]]; then
        [[ -f $operation_pending_receipt && ! -L $operation_pending_receipt ]] || return 2
        cmp -s "$operation_pending_receipt" /dev/null ||
            operation_container_receipt "$identifier" "$operation_pending_receipt" || return 2
    fi
    operation_container=$identifier
    operation_created_containers+=("$identifier")
    operation_removal_state[$identifier]=pending
    create_pending=false
}

operation_inspect_build_input() {
    local receipt=$1 image_identifier=$2 format=$3
    operation_metadata "$receipt" image inspect --format "$format" "$image_identifier" || {
        local status=$?
        printf -v operation_diagnostic '%sCannot inspect build input %s (status %s). Check Docker access on the selected engine. If the declared image is absent, run make images/acquire before retrying.\n' \
            "$operation_diagnostic" "$image_identifier" "$status"
        if "$inference_retirement_confirmed" && [[ -n $operation_log_root ]] && operation_private_receipt "$receipt.stderr" \
            && mv -- "$receipt.stderr" "$operation_log_root/build-input.stderr"; then
            operation_diagnostic+=$'Docker inspection details are in logs/build-input.stderr.\n'
        fi
        return "$status"
    }
}

operation_bind_image() {
    # An acquisition record can outlive the engine's copy. Fail before the
    # tag mutation so a missing input cannot strand the run or earlier aliases.
    local image_identifier=$1 image_alias=$2
    operation_inspect_build_input "$operation_directory/build-input" "$image_identifier" '{{.Id}}' || return "$?"
    cmp -s "$operation_directory/build-input" <(printf '%s\n' "$image_identifier") || {
        operation_diagnostic+=$'Docker did not confirm the requested build input identity. Check the selected engine before retrying.\n'
        return 2
    }
    # BuildKit needs a repository reference for a local image ID. This operation
    # owns that temporary name only while it still names the same image.
    operation_metadata "$operation_directory/alias-before" image ls --quiet --no-trunc "$image_alias" || {
        local listing_status=$?
        operation_diagnostic+=$'Cannot check for an existing temporary image tag. Check access to the selected Docker engine before retrying.\n'
        return "$listing_status"
    }
    [[ ! -s $operation_directory/alias-before ]] || {
        printf 'Cannot build: temporary image reference %s already exists.\n' "$image_alias" >&2
        return 2
    }
    local bind_status=0
    operation_call --effect 'bind build input image' 30 discard "${engine[@]}" image tag "$image_identifier" "$image_alias" \
        && operation_metadata "$operation_directory/alias-observed" image inspect --format '{{.Id}}' "$image_alias" \
        && cmp -s "$operation_directory/alias-observed" <(printf '%s\n' "$image_identifier") || bind_status=$?
    if [[ $bind_status != 0 ]]; then
        printf -v operation_diagnostic '%sCannot confirm temporary tag %s for %s. Inspect that tag on the selected engine before recovery.\n' \
            "$operation_diagnostic" "$image_alias" "$image_identifier"
        return "$bind_status"
    fi
    operation_image_aliases+=("$image_identifier" "$image_alias")
    operation_effect_pending=false
}

operation_create() {
    "$operation_engine_enabled" || { printf '%s\n' 'Cannot create a container from a host-only operation.' >&2; return 2; }
    operation_can_dispatch || return "$?"
    if "$create_pending"; then
        operation_diagnostic+=$'Cannot create another container before the previous creation is admitted.\n'
        return 2
    fi
    if "$operation_effect_pending"; then return 2; fi
    local creation_receipt cid create_status=0
    local previous_create_pending=$create_pending
    operation_container=
    container_sequence=$((container_sequence + 1))
    creation_receipt=$operation_directory/create-$container_sequence
    cid=$operation_directory/container-$container_sequence.cid
    operation_pending_receipt=$creation_receipt
    operation_pending_cid=$cid
    create_pending=true
    operation_metadata "$creation_receipt" create --label "$operation_label" --cidfile "$cid" \
        --log-driver json-file --log-opt "max-size=$operation_engine_log_rotation_bytes" --log-opt max-file=1 "$@" || create_status=$?
    if "$inference_retirement_confirmed" && ! "$inference_dispatch_attempted"; then
        create_pending=$previous_create_pending
        container_sequence=$((container_sequence - 1))
        return "$create_status"
    fi
    if [[ $create_status != 0 ]]; then
        printf -v operation_diagnostic '%sContainer creation returned status %s.\n' \
            "$operation_diagnostic" "$create_status"
    fi
    # A failed client with matching canonical stdout/CID still owns this exact
    # container. Only cancellation permits absent or empty stdout recovery.
    if "$inference_retirement_confirmed" && operation_admit_pending_container false; then :; else
        retain_operation=true
        operation_diagnostic+=$'Cannot confirm container creation. Expected the same container ID in Docker stdout and its private CID file. Inspect the retained operation before retrying.\n'
        printf -v operation_diagnostic '%sPrivate engine stderr path: %q.\n' \
            "$operation_diagnostic" "$creation_receipt.stderr"
        if [[ $create_status == 0 ]]; then create_status=2; fi
    fi
    return "$create_status"
}

operation_attach() {
    local identifier=$1 budget=$2 status=0
    operation_call 'container attachment' "$budget" stdio "${engine[@]}" start --attach "$identifier" || status=$?
    "$inference_retirement_confirmed" || return 2
    docker_inspect_container_state "$operation_directory/attached-state" "$identifier" || return "$?"
    if ! cmp -s "$operation_directory/attached-state" - <<< "false $status"; then
        printf -v operation_diagnostic '%sCannot admit container %s terminal result: client status %s disagrees with its exact private state receipt at %q.\n' \
            "$operation_diagnostic" "$identifier" "$status" "$operation_directory/attached-state"
        return 2
    fi
    operation_attached_status=$status
}

operation_run() {
    local monitor_array= input_descriptor= output_blocks=
    while true; do
        case ${1-} in
            --monitor) monitor_array=$2 ;;
            --stdin) input_descriptor=$2 ;;
            --output-blocks) output_blocks=$2 ;;
            *) break ;;
        esac
        shift 2
    done
    if [[ -n $monitor_array && ( -n $input_descriptor || -n $output_blocks ) ]]; then
        printf '%s\n' 'Streamed input or file capture cannot share a scientific monitor.' >&2
        return 2
    fi
    local budget=$1 status=0 capture_status=0
    shift
    if [[ -n $input_descriptor ]]; then
        [[ $input_descriptor =~ ^[0-9]+$ ]] || return 2
        set -- --interactive "$@"
    fi
    if [[ -n $operation_log_root ]]; then
        [[ $operation_worker_status == 0 ]] || return "$operation_worker_status"
        # Bound worker count and retained logs independently of the number of
        # declared sequential suites.
        [[ ${#operation_worker_results[@]} -lt $operation_worker_limit && $operation_log_bytes_remaining -ge 2048 ]] || {
            operation_diagnostic+=$'Operation worker or retained-log budget is exhausted; no further worker was dispatched.\n'
            operation_worker_status=2
            return 2
        }
        operation_log_directory=$operation_log_root/worker-$(( ${#operation_worker_results[@]} + 1 ))
        if mkdir -m 700 -- "$operation_log_directory"; then :; else
            operation_worker_status=$?
            return "$operation_worker_status"
        fi
        if operation_create "$@"; then :; else
            operation_worker_status=$?
            return "$operation_worker_status"
        fi
        operation_worker_container=$operation_container
    else
        operation_create "$@" || return "$?"
    fi
    if [[ -n $monitor_array ]]; then
        local -n monitor_command=$monitor_array
        # Both host readers belong to one native process group. An observer
        # cannot outlive its worker attachment or turn an early exit into success.
        operation_call 'monitored container attachment' "$budget" stdio bash -c '
            set -u
            identifier=$1; monitor_count=$2; shift 2
            monitor=("${@:1:monitor_count}"); shift "$monitor_count"
            "$@" & attachment=$!
            "${monitor[@]}" "$identifier" & observation=$!
            status=0; completed=
            wait -n -p completed "$attachment" "$observation" || status=$?
            if [[ $completed == "$observation" ]]; then
                [[ $status != 0 ]] || status=2
                kill -TERM "$attachment" 2>/dev/null || :
                wait "$attachment" 2>/dev/null || :
            else
                kill -TERM "$observation" 2>/dev/null || :
                observation_status=0
                wait "$observation" 2>/dev/null || observation_status=$?
                # Only our TERM is an expected end of the observational loop.
                # A simultaneous contamination/error must still fail the run.
                if [[ $observation_status != 143 && $status == 0 ]]; then
                    status=$observation_status
                    [[ $status != 0 ]] || status=2
                fi
            fi
            exit "$status"
        ' bash "$operation_container" "${#monitor_command[@]}" "${monitor_command[@]}" \
            "${engine[@]}" start --attach "$operation_container" || status=$?
    elif [[ -n $input_descriptor || -n $output_blocks ]]; then
        # Apply the file limit only to the client attached to this worker.
        # The operation owner and Docker log collection retain their own limits.
        operation_call 'container attachment' "$budget" stdio bash -eu -c '
            descriptor=$1; blocks=$2; shift 2
            if [[ -n $blocks ]]; then ulimit -f "$blocks"; fi
            if [[ -n $descriptor ]]; then exec 0<&"$descriptor"; fi
            exec "$@"
        ' bash "$input_descriptor" "$output_blocks" "${engine[@]}" start --attach \
            ${input_descriptor:+--interactive} "$operation_container" || status=$?
    else
        operation_call 'container attachment' "$budget" stdio "${engine[@]}" start --attach "$operation_container" || status=$?
    fi
    if [[ -n $operation_log_root ]] && "$inference_retirement_confirmed" && ! "$retain_operation"; then
        operation_capture_worker "$status" || capture_status=$?
        if [[ $operation_worker_container_status != unknown && $operation_worker_container_status != "$status" ]]; then
            printf -v operation_diagnostic '%sContainer %s reported status %s despite client status %s. Inspect %s under the operation logs before retrying.\n' \
                "$operation_diagnostic" "$operation_container" "$operation_worker_container_status" "$status" "${operation_log_directory##*/}"
            if [[ $status == 0 ]]; then status=2; fi
        fi
        if [[ $status == 0 ]]; then status=$capture_status; fi
        operation_worker_status=$status
    fi
    return "$status"
}

operation_confirm_absence() {
    local identifier=$1 reason
    if operation_metadata "$operation_directory/remove-residue" ps --all --quiet --no-trunc --filter "id=$identifier"; then
        [[ -s $operation_directory/remove-residue ]] || return 0
        reason='ID lookup returned nonempty output'
    else
        reason="ID lookup failed with status $?"
    fi
    printf -v operation_diagnostic '%sCannot confirm absence of container %s %s. %s. Inspect %q and its stderr before retrying.\n' \
        "$operation_diagnostic" "$identifier" "$2" "$reason" "$operation_directory/remove-residue"
    retain_operation=true
    return 2
}

operation_remove() {
    local identifier=$1 status=0 capture_status=0 created_index cid_receipt=
    docker_full_container_id "$identifier" || return 2
    case ${operation_removal_state[$identifier]-} in
        removed) return 0 ;;
        pending) ;;
        *) return 2 ;;
    esac
    # Admitted creations are appended once, in their CID sequence order. Keep
    # removal bound to the original private receipt, even after worker success.
    for created_index in "${!operation_created_containers[@]}"; do
        if [[ ${operation_created_containers[$created_index]} == "$identifier" ]]; then
            cid_receipt=$operation_directory/container-$((created_index + 1)).cid
            break
        fi
    done
    if [[ -z $cid_receipt ]] || ! operation_container_receipt "$identifier" "$cid_receipt"; then
        printf -v operation_diagnostic '%sCannot remove container %s: its identity no longer matches the original private CID receipt at %q.\n' \
            "$operation_diagnostic" "$identifier" "$cid_receipt"
        retain_operation=true
        return 2
    fi
    operation_metadata "$operation_directory/remove-owner" inspect --format \
        '{{index .Config.Labels "org.nmr-provider-tools.operation"}}' "$identifier" || return "$?"
    cmp -s "$operation_directory/remove-owner" - <<< "${operation_label#*=}" || {
        printf -v operation_diagnostic '%sCannot remove container %s: Docker did not confirm the exact owner label. Inspect %q.\n' \
            "$operation_diagnostic" "$identifier" "$operation_directory/remove-owner"
        retain_operation=true
        return 2
    }
    operation_retain_container "$identifier" || capture_status=$?
    if [[ $capture_status != 0 && $operation_log_status == 0 ]]; then
        operation_log_status=$capture_status
        operation_diagnostic+=$'Operation log collection did not complete; retained output may be partial.\n'
    fi
    "$inference_retirement_confirmed" && ! "$retain_operation" || { retain_operation=true; return 2; }
    operation_removal_state[$identifier]=uncertain
    operation_call 'container removal' 30 discard "${engine[@]}" rm --force --volumes "$identifier" || status=$?
    "$inference_retirement_confirmed" || { retain_operation=true; return 2; }
    operation_confirm_absence "$identifier" "after removal returned status $status" || return "$?"
    operation_removal_state[$identifier]=removed
    if [[ $status != 0 ]]; then
        printf -v operation_diagnostic '%sRemoval of container %s returned status %s; absence confirmed.\n' "$operation_diagnostic" "$identifier" "$status"
    fi
    if [[ $status == 0 ]]; then status=$capture_status; fi
    return "$status"
}

operation_compose_begin() {
    [[ $operation_compose_state == idle && $# -ge 2 ]] || return 2
    operation_compose_project=$1
    shift
    operation_compose_command=("$@")
    operation_compose_state=pending
}

operation_compose_finish() {
    [[ $operation_compose_state != idle ]] || return 0
    [[ $operation_compose_state == pending ]] || return 2
    local status=0
    operation_compose_state=uncertain
    # Project-local volumes are disposable session state. Compose preserves
    # explicitly external assets while retiring this operation's own volumes.
    operation_call 'isolated Compose teardown' 30 discard "${operation_compose_command[@]}" down --remove-orphans --volumes --timeout 10 || status=$?
    "$inference_retirement_confirmed" || { retain_operation=true; return 2; }
    operation_metadata "$operation_directory/compose-remaining" ps --all --quiet --no-trunc \
        --filter "label=com.docker.compose.project=$operation_compose_project" || { retain_operation=true; return 2; }
    [[ ! -s $operation_directory/compose-remaining && $status == 0 ]] || {
        retain_operation=true
        printf -v operation_diagnostic '%sCannot confirm retirement of isolated Compose project %s (teardown status %s).\n' "$operation_diagnostic" "$operation_compose_project" "$status"
        return 2
    }
    operation_compose_state=idle
}

operation_collect_logs() {
    local state=$operation_directory/log-state running exit_code extra kill_status=0 limit_blocks
    docker_inspect_container_state "$state" "$operation_worker_container" || return "$?"
    read -r running exit_code extra < "$state" || return 2
    if [[ $running == true ]]; then
        # Preserve rm --force's SIGKILL policy, while retaining engine output
        # before removal. This does not promise to flush worker-side buffers.
        operation_call 'operation worker termination' 30 discard "${engine[@]}" kill "$operation_worker_container" || kill_status=$?
        "$inference_retirement_confirmed" || return 2
        operation_metadata "$operation_directory/log-wait" wait "$operation_worker_container" || return "$?"
        docker_inspect_container_state "$state" "$operation_worker_container" || return "$?"
        read -r running exit_code extra < "$state" || return 2
    fi
    [[ $running == false && $exit_code =~ ^(0|[1-9][0-9]*)$ && -z $extra ]] || return 2
    cmp -s "$state" - <<< "false $exit_code" || return 2
    operation_worker_container_status=$exit_code
    # Bash counts -f in 1024-byte blocks. Reserve half the remaining budget
    # for each of stdout and stderr, then apply the per-file cap.
    limit_blocks=$((operation_log_bytes_remaining / 2048))
    if [[ $limit_blocks -gt $((operation_log_file_limit_bytes / 1024)) ]]; then
        limit_blocks=$((operation_log_file_limit_bytes / 1024))
    fi
    operation_call 'operation worker logs' 30 stdio bash -eu -c '
        directory=$1; limit=$2; shift 2; umask 077; set -o noclobber; ulimit -f "$limit"
        exec "$@" > "$directory/stdout.log" 2> "$directory/stderr.log"
    ' bash "$operation_log_directory" "$limit_blocks" "${engine[@]}" logs "$operation_worker_container" || return "$?"
    operation_worker_logs_collected=true
    return "$kill_status"
}

operation_capture_worker() {
    local client_status=$1 capture_status=0 size channel worker_result
    operation_worker_container_status=unknown
    operation_worker_logs_collected=false
    operation_collect_logs || capture_status=$?
    for channel in stdout stderr; do
        if [[ -f $operation_log_directory/$channel.log && ! -L $operation_log_directory/$channel.log ]] \
            && size=$(stat -c '%s' -- "$operation_log_directory/$channel.log") \
            && [[ $size =~ ^[0-9]+$ && $size -le $operation_log_bytes_remaining ]]; then
            operation_log_bytes_remaining=$((operation_log_bytes_remaining - size))
        else
            operation_log_bytes_remaining=0
            if [[ $capture_status == 0 ]]; then capture_status=2; fi
        fi
    done
    printf -v worker_result '%s %s %s %s %s' "$operation_worker_container" "$client_status" \
        "$operation_worker_container_status" "$capture_status" "$operation_worker_logs_collected"
    operation_worker_results+=("$worker_result")
    operation_captured_containers[$operation_worker_container]=true
    operation_worker_container=
    if [[ $capture_status != 0 ]]; then
        if [[ $operation_log_status == 0 ]]; then operation_log_status=$capture_status; fi
        printf -v operation_diagnostic '%sOperation log collection did not complete for %s (status %s). Retained output may be partial.\n' \
            "$operation_diagnostic" "${operation_log_directory##*/}" "$capture_status"
    fi
    return "$capture_status"
}

operation_retain_container() {
    # Background fixture roles share the ordinary log budget and receipt owner.
    # They have no foreground client exit status; do not invent one from removal.
    local identifier=$1
    [[ -n $operation_log_root && -z ${operation_captured_containers[$identifier]-} ]] || return 0
    if [[ ${#operation_worker_results[@]} -ge $operation_worker_limit || $operation_log_bytes_remaining -lt 2048 ]]; then
        return 2
    fi
    operation_log_directory=$operation_log_root/worker-$(( ${#operation_worker_results[@]} + 1 ))
    mkdir -m 700 -- "$operation_log_directory" || return "$?"
    operation_worker_container=$identifier
    operation_capture_worker unknown
}

operation_publish_record() {
    python3 -I -S -B "$operation_tools/../hub/work.py" --root "$operation_project_root" \
        finish-operation "$operation_record_run" "$1" "$operation_log_status" \
        "$operation_engine_log_rotation_bytes" "$operation_log_file_limit_bytes" \
        "$operation_log_limit_bytes" "$operation_worker_limit" "${operation_worker_results[@]}"
}

# The published owner retires its probe and original native client before
# admitting values. Its receipt remains distinct from our own native-client fact.
operation_project_ids() {
    local acquisition_root=$1 identity_output=$2 identity_count=$3 identity_image=$4 identity_status=0
    shift 4
    operation_can_dispatch || return "$?"
    python3 -I -S -B "$acquisition_root/acquisition_tool/source_update.py" \
        verify --source-dir "$acquisition_root" || return "$?"
    source "$acquisition_root/acquisition_tool/owner.sh"
    operation_reserve_acquisition_receipt
    if acquisition_project_ids "$identity_output" "$identity_count" \
        "$NMR_SELECTED_DOCKER_ENDPOINT" "$identity_image" "$operation_acquisition_receipt" "$@"; then :; else
        identity_status=$?
    fi
    if ! operation_acquisition_retired "$operation_acquisition_receipt"; then
        retain_operation=true
        [[ $identity_status != 0 ]] || identity_status=2
    fi
    return "$identity_status"
}

# Inverse projections identify the container user that writes as the host caller.
operation_host_identity() {
    local acquisition_root=$1 image=$2 python=$3 host_uid=$4 host_gid=$5
    local -a values=()
    operation_project_ids "$acquisition_root" values 2 "$image" \
        --interpreter "$python" --user-uid 0 --user-gid 0 \
        --memory-bytes 67108864 --pids-limit 16 --nano-cpus 1000000000 \
        --map uid inverse "$host_uid" --map gid inverse "$host_gid" || return "$?"
    operation_host_uid=${values[0]}
    operation_host_gid=${values[1]}
}

operation_teardown() {
    # A new metadata client must not overwrite an earlier unknown retirement.
    "$inference_retirement_confirmed" || return 2
    local status=0
    inference_native 'operation resource retirement' 30 stdio "${engine[@]}" "$@" || status=$?
    operation_diagnostic+=$inference_diagnostic
    return "$status"
}

operation_cleanup_client() {
    local cleanup_status=0
    inference_native 'operation private client cleanup' 30 discard bash -eu -c '
        source "$1"
        docker_client_directory=$2
        cleanup_log=$3
        client_status=0 capture_status=0
        # Preserve one lookahead byte, drain excess, and join before returning.
        if docker_client_cleanup 2> >(
            {
                umask 077
                retained_status=0
                head -c 4097 > "$cleanup_log" || retained_status=$?
                if cat >/dev/null; then :; else
                    discard_status=$?
                    if [[ $retained_status == 0 ]]; then retained_status=$discard_status; fi
                fi
                exit "$retained_status"
            } 2>/dev/null
        ); then :; else client_status=$?; fi
        drain_pid=$!
        wait "$drain_pid" || capture_status=$?
        if [[ $client_status != 0 ]]; then exit "$client_status"; fi
        exit "$capture_status"
    ' bash "$operation_tools/docker_client.sh" "$docker_client_directory" \
        "$operation_directory/client-cleanup.stderr" || cleanup_status=$?
    operation_diagnostic+=$inference_diagnostic
    if ! "$inference_retirement_confirmed"; then retain_operation=true; fi
    if [[ $cleanup_status != 0 ]]; then
        operation_preserve_private=true
        printf -v operation_diagnostic '%sCannot confirm private Docker client cleanup (status %s); retained stderr prefix at %q.\n' \
            "$operation_diagnostic" "$cleanup_status" "$operation_directory/client-cleanup.stderr"
        if [[ -d $operation_directory/client-cleanup.stderr ]]; then
            operation_diagnostic+=$'The cleanup stderr destination is a directory.\n'
        fi
    else
        docker_client_directory=
    fi
    return "$cleanup_status"
}

operation_report() {
    local diagnostic_directory=$operation_directory cause_path= report_path= report_status=0
    if [[ -n $operation_log_root ]]; then diagnostic_directory=$operation_log_root; fi
    if ! "$inference_retirement_confirmed"; then
        { umask 077; LC_ALL=C printf '%.65536s' "$1" > "$diagnostic_directory/finalization.log"; } 2>/dev/null || :
        return 2
    fi
    if "$operation_preserve_private"; then
        cause_path=$operation_directory/client-cleanup.stderr
        report_path=$operation_directory/finalization.log
    fi
    inference_native 'operation reporting' 2 stdio \
        python3 -I -S -B "$operation_tools/../hub/operation_report.py" \
        "$1" "$cause_path" "$report_path" "$2" || report_status=$?
    if [[ $report_status != 0 ]]; then
        printf -v operation_diagnostic '%sOperation stderr delivery failed (status %s; reporter retired: %s).\n%s' \
            "$operation_diagnostic" "$report_status" "$inference_retirement_confirmed" "$inference_diagnostic"
    fi
    if "$operation_scope" && [[ $inference_cancellation_status != 0 ]]; then
        kill -s "$(kill -l "$inference_cancellation_status")" "$BASHPID"
    fi
    return "$report_status"
}

operation_exit() {
    local status=$1 caller_exit=$operation_saved_exit
    [[ $BASHPID == "$operation_owner_pid" ]] || return "$status"
    if operation_finish "$status"; then status=0; else status=$?; fi
    if "$operation_scope" && [[ -n $caller_exit ]]; then
        local caller_code
        eval "set -- ${caller_exit#trap -- }"
        caller_code=$1
        if (exit "$status"); then eval "$caller_code"; else eval "$caller_code"; fi
    fi
    exit "$status"
}

operation_container_inventory() {
    local inventory=$operation_directory/$1 status
    operation_read 'container inventory' "${engine[@]}" ps --all --quiet --no-trunc --filter "label=$operation_label" \
        > "$inventory" 2> "$inventory.stderr" || {
        status=$?
        printf -v operation_diagnostic '%sCannot list owned containers (status %s). Inspect %q before retrying.\n' \
            "$operation_diagnostic" "$status" "$inventory.stderr"
        return "$status"
    }
}

operation_pending_containers() {
    local -n pending_containers=$1
    local identifier inventory=$operation_directory/containers
    local -A present=()
    local -a listed=()
    mapfile -t listed < "$inventory" || return "$?"
    if [[ -s $inventory ]]; then
        cmp -s "$inventory" <(printf '%s\n' "${listed[@]}") || return 2
    fi
    for identifier in "${listed[@]}"; do
        docker_full_container_id "$identifier" || return 2
        [[ ${operation_removal_state[$identifier]-} == pending && -z ${present[$identifier]-} ]] || return 2
        present[$identifier]=true
    done
    for identifier in "${!operation_removal_state[@]}"; do
        [[ ${operation_removal_state[$identifier]} == removed || -n ${present[$identifier]-} ]] && continue
        # A missing borrower blocks ordered teardown. Delivery can release
        # attachments earlier, but a label listing alone cannot prove absence.
        if "$ordered_container_retirement"; then return 2; fi
        operation_confirm_absence "$identifier" "after omission from the label inventory" || return "$?"
    done
    if ! "$ordered_container_retirement"; then
        pending_containers=("${listed[@]}")
        return 0
    fi
    for identifier in "${operation_retire_order[@]}"; do
        [[ -n $identifier ]] || continue
        docker_full_container_id "$identifier" || return 2
        [[ ${operation_removal_state[$identifier]-} != removed ]] || continue
        [[ -n ${present[$identifier]-} ]] || return 2
        unset 'present[$identifier]'
        pending_containers+=("$identifier")
    done
    [[ ${#present[@]} == 0 ]]
}

# Terminal exits ignore signals through final reporting. Between operations
# remember cancellation until the current result and its cleanup have settled.
operation_finish() {
    [[ $# == 1 || ( $# == 2 && $2 == handoff ) ]] || return 2
    local status=$1 failed=false identifier acquisition_receipt public_error public_success= cleanup_status=0 log_limits
    local -a identifiers=()
    local removal_status=0 handoff_status=0
    if [[ $status == 0 && ${operation_worker_status-0} != 0 ]]; then status=$operation_worker_status; fi
    trap - EXIT
    if [[ ${2-} == handoff ]]; then
        trap 'handoff_status=129' HUP
        trap 'handoff_status=130' INT
        trap 'handoff_status=143' TERM
    else
        trap '' HUP INT TERM
    fi
    if "$create_pending" && "$inference_retirement_confirmed" && [[ $inference_cancellation_status != 0 ]]; then
        operation_admit_pending_container true || retain_operation=true
    fi
    if "$inference_retirement_confirmed" && ! "$retain_operation"; then
        operation_compose_finish || failed=true
    fi
    if "$operation_scope"; then
        ordered_container_retirement=true
        operation_retire_order=()
        local reverse_index
        for ((reverse_index=${#operation_created_containers[@]}-1; reverse_index>=0; reverse_index--)); do
            operation_retire_order+=("${operation_created_containers[$reverse_index]}")
        done
    fi
    if "$operation_effect_pending"; then retain_operation=true; fi
    for identifier in "${!operation_removal_state[@]}"; do
        if [[ ${operation_removal_state[$identifier]} == uncertain ]]; then retain_operation=true; fi
    done
    for acquisition_receipt in "${operation_acquisition_receipts[@]}"; do
        if ! operation_acquisition_retired "$acquisition_receipt"; then retain_operation=true; fi
    done
    if [[ -n ${operation_worker_container-} ]] && "$inference_retirement_confirmed" && ! "$retain_operation"; then
        if operation_capture_worker "$status"; then :; else
            if [[ $status == 0 ]]; then status=$operation_log_status; fi
        fi
    fi
    if ! "$inference_retirement_confirmed"; then
        failed=true
    elif [[ $container_sequence == 0 ]]; then
        # Only operation_create grants this label. Nested acquisitions own
        # their containers and must prove retirement through the receipts above.
        if "$operation_engine_enabled" && [[ -z $docker_client_directory && $status == 0 ]]; then status=2; fi
    elif [[ -z $docker_client_directory ]] || "$create_pending" || "$retain_operation" || "$failed"; then
        failed=true
    elif ! operation_container_inventory containers; then
        failed=true
    elif ! operation_pending_containers identifiers; then
        printf -v operation_diagnostic '%sCannot reconcile the Docker inventory with pending creations and their retirement order. Inspect %q and the private CID receipts before retrying.\n' \
            "$operation_diagnostic" "$operation_directory/containers"
        failed=true
    else
        for identifier in "${identifiers[@]}"; do
            removal_status=0
            operation_remove "$identifier" > /dev/null || removal_status=$?
            if [[ $removal_status != 0 ]]; then
                if [[ ${operation_removal_state[$identifier]-} != removed ]]; then failed=true; break; fi
                if [[ $status == 0 ]]; then status=$removal_status; fi
            fi
        done
        if "$failed" || ! operation_container_inventory residue; then
            failed=true
        elif [[ -s $operation_directory/residue ]]; then
            printf -v operation_diagnostic '%sDocker still lists owned containers. Inspect %q before retrying.\n' \
                "$operation_diagnostic" "$operation_directory/residue"
            failed=true
        fi
    fi
    if ! "$create_pending" && ! "$retain_operation" && ! "$failed"; then
        local alias_index image_identifier image_alias
        for ((alias_index=0; alias_index<${#operation_image_aliases[@]}; alias_index+=2)); do
            image_identifier=${operation_image_aliases[alias_index]} image_alias=${operation_image_aliases[alias_index+1]}
            if operation_teardown image inspect --format '{{.Id}}' "$image_alias" > "$operation_directory/alias-after" \
                && cmp -s "$operation_directory/alias-after" <(printf '%s\n' "$image_identifier") \
                && operation_teardown image rm --no-prune "$image_alias" > /dev/null \
                && operation_teardown image ls --quiet --no-trunc "$image_alias" > "$operation_directory/alias-residue" \
                && [[ ! -s $operation_directory/alias-residue ]]; then :; else failed=true; break; fi
        done
    fi
    if "$create_pending" || "$retain_operation" || "$failed"; then
        printf -v operation_diagnostic '%sOperation effects or resource retirement could not be confirmed. Kept operation %q and client %q; inspect the phase logs and owned containers with label %q.\n' \
            "$operation_diagnostic" "$operation_directory" "$docker_client_directory" "$operation_label"
        if [[ $status == 0 ]]; then status=2; fi
    else
        operation_resources_retired=true
        # Retired engine borrowers cannot be revived by a local cleanup error.
        # Keep a bounded stderr prefix and join its drainer before reporting.
        cleanup_status=0
        operation_cleanup_client || cleanup_status=$?
        if [[ $status != 0 && $cleanup_status != 0 ]]; then
            printf -v operation_diagnostic 'Operation already failed with status %s.\n%s' "$status" "$operation_diagnostic"
        fi
        if [[ $status == 0 && $cleanup_status != 0 ]]; then status=$cleanup_status; fi
        if "$inference_retirement_confirmed" && ! "$operation_preserve_private"; then
            inference_native 'operation private input cleanup' 30 discard rm -rf -- "$operation_directory" || cleanup_status=$?
            operation_diagnostic+=$inference_diagnostic
            if ! "$inference_retirement_confirmed"; then retain_operation=true; fi
            if [[ $status == 0 && $cleanup_status != 0 ]]; then status=$cleanup_status; fi
        fi
    fi
    # A caller's receipt covers every borrower, including the native process
    # that cleans private files. A joined filesystem error still permits the
    # receipt; an unconfirmed cleanup process cannot release the caller's inputs.
    if "$operation_resources_retired" && "$inference_retirement_confirmed" && ! "$retain_operation" \
        && [[ -n $operation_retired_receipt ]]; then
        if (umask 077; set -o noclobber; printf 'retired\n' > "$operation_retired_receipt"); then :; else
            if [[ $status == 0 ]]; then status=2; fi
        fi
    fi
    printf -v log_limits '%s MiB total worker-log limit; engine logs rotate at %s MiB and older output may be omitted' \
        "$((operation_log_limit_bytes / 1048576))" "$((operation_engine_log_rotation_bytes / 1048576))"
    if [[ -n ${operation_record_run-} ]]; then
        if "$operation_resources_retired" && "$inference_retirement_confirmed" && ! "$retain_operation"; then
            local published
            if published=$(operation_publish_record "$status" 2>&1); then
                operation_record_run=$published
                operation_log_root=$published/logs
            else
                printf -v operation_diagnostic '%sCannot publish the operation record: %s\n' "$operation_diagnostic" "$published"
                if [[ $status == 0 && $operation_record_run == *_build.in-progress && -d $operation_record_run ]]; then
                    operation_diagnostic+=$'Retry the same build on this engine. The SDK checks for live borrowers before closing the interrupted run.\n'
                fi
                if [[ $status == 0 ]]; then status=2; fi
            fi
        fi
        printf -v public_error '%s: %s (retained evidence under logs/).\n' "$operation_record_label" "$operation_record_run"
        if [[ ${#operation_worker_results[@]} != 0 ]]; then
            printf -v public_error '%sWorker logs: logs/worker-N; %s.\n' "$public_error" "$log_limits"
        fi
    else
        public_error=
        if [[ -n $operation_log_root ]]; then
            # The parent can rename its run after this scope reports.
            local log_location=$operation_log_root
            if [[ $log_location == *.in-progress/logs/* ]]; then log_location=${log_location##*.in-progress/}; fi
            printf -v public_error 'Operation logs: %s (%s).\n' "$log_location" "$log_limits"
        fi
    fi
    # Only a checkout operation owns a lease. A handoff keeps it open for
    # automatic retirement and the next operation, including final inspection.
    if ! "$operation_scope" && "$inference_retirement_confirmed" && [[ ${2-} != handoff ]]; then
        if ! image_lifecycle_unlock && [[ $status == 0 ]]; then status=2; fi
    fi
    # Retirement cannot rewrite the published result. Outside a handoff,
    # a competing checkout operation can defer automatic retirement.
    if [[ $status == 0 ]] && "$operation_auto_retire_images" && "$operation_resources_retired" \
        && "$inference_retirement_confirmed" && ! "$retain_operation" \
        && [[ -n $operation_record_run && $operation_record_run != *.in-progress ]]; then
        local retirement_status=0 retirement_log=$operation_log_root/automatic-image-retirement.log
        operation_auto_retire_images=false
        controller_native 'automatic image retirement' untimed stdio \
            bash "$operation_tools/image_retirement.sh" "$operation_project_root" \
            "$operation_auto_retire_endpoint" true ${image_lifecycle_fd:+"$image_lifecycle_fd"} > "$retirement_log" 2>&1 || retirement_status=$?
        if [[ $inference_cancellation_status != 0 ]]; then handoff_status=$inference_cancellation_status; fi
        if [[ $retirement_status != 0 ]]; then
            printf -v operation_diagnostic '%s%sAutomatic image retirement did not complete (status %s); the primary operation result is unchanged. See %q.\n' \
                "$operation_diagnostic" "$inference_diagnostic" "$retirement_status" "$retirement_log"
        fi
    fi
    public_error+=$operation_diagnostic
    if [[ $status == 0 ]]; then public_success=$operation_success; fi
    # Scope reporters run under the caller's restored dispositions, after
    # cleanup has joined; only an observed native cancellation is forwarded.
    if "$operation_scope"; then operation_restore_traps; fi
    # Best-effort delivery cannot rewrite a settled result or retry effects.
    # Preserve its retirement fact so adapters cannot start a later effect.
    if [[ -n $public_error || -n $public_success ]]; then
        local reporting_status=0
        operation_report "$public_error" "$public_success" || reporting_status=$?
        if "$operation_scope" && [[ $status == 0 && $reporting_status != 0 ]]; then status=$reporting_status; fi
    fi
    if "$operation_resources_retired" && "$inference_retirement_confirmed" && ! "$retain_operation"; then operation_active=false; fi
    if [[ ${2-} == handoff ]]; then
        operation_restore_traps
        if [[ $inference_cancellation_status != 0 ]]; then return "$inference_cancellation_status"; fi
        if [[ $handoff_status != 0 ]]; then return "$handoff_status"; fi
        if "$operation_active"; then return 2; fi
    fi
    return "$status"
}
