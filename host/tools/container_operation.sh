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
    local receipt=$1 container_ref=$2
    operation_metadata "$receipt" inspect --format '{{.State.Running}} {{.State.ExitCode}}' "$container_ref"
}

docker_inspect_image_id_and_label() {
    local receipt=$1 image_ref=$2 label=$3
    operation_metadata "$receipt" image inspect --format "{{.Id}} {{index .Config.Labels \"$label\"}}" "$image_ref"
}

docker_inspect_image_label() {
    local receipt=$1 image_ref=$2 label=$3
    operation_metadata "$receipt" image inspect --format "{{index .Config.Labels \"$label\"}}" "$image_ref"
}

docker_inspect_image_id_and_platform() {
    local receipt=$1 image_ref=$2
    operation_metadata "$receipt" image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}}' "$image_ref"
}

docker_inspect_image_references() {
    local receipt=$1 image_ref=$2
    operation_metadata "$receipt" image inspect --format '{{range .RepoTags}}{{println .}}{{end}}{{range .RepoDigests}}{{println .}}{{end}}' "$image_ref"
}

docker_inspect_image_id() {
    local receipt=$1 image_ref=$2
    operation_metadata "$receipt" image inspect --format '{{.Id}}' "$image_ref"
}

operation_begin() {
    local lease_mode=shared host_only=false
    while [[ ${1-} == --exclusive || ${1-} == --host ]]; do
        if [[ $1 == --exclusive ]]; then lease_mode=exclusive; else host_only=true; fi
        shift
    done
    [[ $# -ge 1 && $# -le 4 ]] || { printf '%s\n' 'Begin an operation with its project root, operation, profile and optional output filename.' >&2; return 2; }
    local record_operation= record_profile= record_output=${4-result.json} revision variable
    if [[ $# == 2 ]]; then
        record_operation=test
        record_profile=$2
    elif [[ $# -ge 3 ]]; then
        record_operation=$2
        record_profile=$3
        [[ -n $record_operation && -n $record_profile ]] || return 2
    fi
    operation_record_label='Operation record'
    if [[ $record_operation == test ]]; then operation_record_label='Test record'; fi
    operation_project_root=$(cd -- "$1" && pwd -P) || return "$?"
    source "$operation_tools/image_lifecycle.sh"
    image_lifecycle_lock "$lease_mode" "$operation_project_root" || return "$?"
    ordered_container_retirement=false
    operation_retire_order=()
    operation_acquisition_receipts=()
    operation_directory=$(umask 077; mktemp -d /tmp/nmr-provider-tools.XXXXXXXX) || return "$?"
    operation_label="org.nmr-provider-tools.operation=${operation_directory##*/}"
    docker_client_directory=
    operation_engine_enabled=true
    if "$host_only"; then operation_engine_enabled=false; fi
    inference_retirement_confirmed=true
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
    operation_record_run=
    operation_source_revision=
    operation_worker_container=
    operation_log_status=0
    operation_worker_status=0
    operation_log_directory=
    operation_log_bytes_remaining=33554432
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
    if [[ -n $record_profile ]]; then
        # Domain projections inherit the same checkout selection as capture.
        for variable in ${!GIT_@}; do unset "$variable"; done
        revision=$(git -C "$operation_project_root" rev-parse --verify HEAD) || return "$?"
        operation_source_revision=$revision
        # An explicit host scope cannot borrow a Docker image. Unlike an unknown
        # endpoint, it must not block image retirement after a host-only failure.
        local record_engine=host
        if "$operation_engine_enabled"; then record_engine=$NMR_SELECTED_DOCKER_ENDPOINT; fi
        operation_record_run=$(python3 -I -S -B "$operation_tools/work.py" --root "$operation_project_root" begin \
            --operation "$record_operation" --profile "$record_profile" --engine "$record_engine" \
            --revision "$revision" --output "$record_output") || return "$?"
        printf '%s: %s\n' "$operation_record_label" "$operation_record_run" >&2
    fi
}

operation_reserve_acquisition_receipt() {
    operation_acquisition_receipt=${1:-$operation_directory/acquisition-${#operation_acquisition_receipts[@]}.retired}
    operation_acquisition_receipts+=("$operation_acquisition_receipt")
}

operation_acquisition_retired() {
    [[ -f $1 && ! -L $1 ]] && cmp -s -- "$1" <(printf 'retired\n')
}

operation_can_dispatch() {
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
    if [[ $inference_cancellation_status != 0 ]]; then return "$inference_cancellation_status"; fi
    return "$status"
}

operation_metadata() {
    "$operation_engine_enabled" || { printf '%s\n' 'Cannot inspect Docker from a host-only operation.' >&2; return 2; }
    local receipt=$1
    shift
    operation_call 'container metadata' 30 stdio bash -eu -c '
        receipt=$1; shift
        umask 077
        ulimit -f 4
        exec "$@" > "$receipt"
    ' bash "$receipt" "${engine[@]}" "$@" || return "$?"
    [[ -f $receipt && ! -L $receipt && $(stat -c %s -- "$receipt") -lt 4096 ]]
}

operation_bind_image() {
    # BuildKit needs a repository reference for a local image ID. This operation
    # owns that temporary name; cleanup may remove it only while it still names
    # the same image and no build effect remains unresolved.
    local image_identifier=$1 image_alias=$2
    operation_metadata "$operation_directory/alias-before" image ls --quiet --no-trunc "$image_alias" || return "$?"
    [[ ! -s $operation_directory/alias-before ]] || {
        printf 'Cannot build: temporary image reference %s already exists.\n' "$image_alias" >&2
        return 2
    }
    operation_call --effect 'bind build input image' 30 discard "${engine[@]}" image tag "$image_identifier" "$image_alias" || return "$?"
    operation_metadata "$operation_directory/alias-observed" image inspect --format '{{.Id}}' "$image_alias" || return "$?"
    cmp -s "$operation_directory/alias-observed" <(printf '%s\n' "$image_identifier") || return 2
    operation_image_aliases+=("$image_identifier" "$image_alias")
    operation_effect_pending=false
}

operation_create() {
    "$operation_engine_enabled" || { printf '%s\n' 'Cannot create a container from a host-only operation.' >&2; return 2; }
    local identifier receipt cid create_status
    local previous_create_pending=$create_pending
    operation_container=
    container_sequence=$((container_sequence + 1))
    receipt=$operation_directory/create-$container_sequence
    cid=$operation_directory/container-$container_sequence.cid
    create_pending=true
    if operation_metadata "$receipt" create --label "$operation_label" --cidfile "$cid" \
        --log-driver json-file --log-opt max-size=8388608 --log-opt max-file=1 "$@"; then :; else
        create_status=$?
        if "$inference_retirement_confirmed" && ! "$inference_dispatch_attempted"; then
            # The native owner never released create. Restore the prior census
            # count as well, so a first-call setup failure needs no engine probe.
            create_pending=$previous_create_pending
            container_sequence=$((container_sequence - 1))
        fi
        return "$create_status"
    fi
    if ! IFS= read -r identifier < "$receipt"; then return 2; fi
    if ! docker_full_container_id "$identifier" || [[ ! -f $cid || -L $cid ]] \
        || ! cmp -s "$receipt" <(printf '%s\n' "$identifier") \
        || ! { cmp -s "$cid" <(printf '%s' "$identifier") || cmp -s "$cid" <(printf '%s\n' "$identifier"); }; then
        printf -v operation_diagnostic '%sCannot start container: create output and private CID receipt disagree; retained inputs at %q.\n' "$operation_diagnostic" "$operation_directory"
        return 2
    fi
    create_pending=false
    operation_container=$identifier
    operation_created_containers+=("$identifier")
}

operation_run() {
    local monitor_array= input_descriptor=
    while [[ ${1-} == --monitor || ${1-} == --stdin ]]; do
        if [[ $1 == --monitor ]]; then monitor_array=$2; else input_descriptor=$2; fi
        shift 2
    done
    if [[ -n $input_descriptor && -n $monitor_array ]]; then
        printf '%s\n' 'Streamed input and a scientific monitor are separate operation worker modes.' >&2
        return 2
    fi
    local budget=$1 status=0 capture_status=0
    shift
    if [[ -n $input_descriptor ]]; then
        [[ $input_descriptor =~ ^[0-9]+$ ]] || return 2
        set -- --interactive "$@"
    fi
    if [[ -n $operation_record_run ]]; then
        [[ $operation_worker_status == 0 ]] || return "$operation_worker_status"
        # At most 64 worker results and 32 MiB of private logs bound the lane,
        # independently of the number of declared sequential suites.
        [[ ${#operation_worker_results[@]} -lt 64 && $operation_log_bytes_remaining -ge 2048 ]] || {
            operation_diagnostic+=$'Operation worker or retained-log budget is exhausted; no further worker was dispatched.\n'
            operation_worker_status=2
            return 2
        }
        operation_log_directory=$operation_record_run/logs/worker-$(( ${#operation_worker_results[@]} + 1 ))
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
    elif [[ -n $input_descriptor ]]; then
        # The caller explicitly lends its already-open input descriptor. The
        # native owner still owns attachment cancellation and the complete group.
        operation_call 'streamed container attachment' "$budget" stdio bash -c '
            descriptor=$1; shift
            exec "$@" <&"$descriptor"
        ' bash "$input_descriptor" "${engine[@]}" start --attach --interactive "$operation_container" || status=$?
    else
        operation_call 'container attachment' "$budget" stdio "${engine[@]}" start --attach "$operation_container" || status=$?
    fi
    if [[ -n $operation_record_run ]] && "$inference_retirement_confirmed" && ! "$retain_operation"; then
        if operation_capture_worker "$status"; then :; else capture_status=$?; fi
        if [[ $status == 0 ]]; then status=$capture_status; fi
        operation_worker_status=$status
    fi
    return "$status"
}

operation_remove() {
    # A scientific fixture may retire one role mid-scenario. The common owner
    # admits only its own exact container and confirms removal before reuse.
    local identifier=$1 observed_owner
    docker_full_container_id "$identifier" || return 2
    operation_metadata "$operation_directory/remove-owner" inspect --format \
        '{{index .Config.Labels "org.nmr-provider-tools.operation"}}' "$identifier" || return "$?"
    read -r observed_owner < "$operation_directory/remove-owner" || return 2
    [[ $observed_owner == "${operation_label#*=}" ]] || {
        printf 'Cannot remove container %s: it does not belong to this operation.\n' "$identifier" >&2
        return 2
    }
    operation_retain_container "$identifier" || return "$?"
    operation_call --effect 'retire fixture role' 30 discard "${engine[@]}" rm --force --volumes "$identifier" || return "$?"
    operation_metadata "$operation_directory/remove-residue" ps --all --quiet --no-trunc --filter "id=$identifier" || return "$?"
    [[ ! -s $operation_directory/remove-residue ]] || return 2
    operation_effect_pending=false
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
    [[ $running == false && $exit_code =~ ^[0-9]+$ && -z $extra ]] || return 2
    cmp -s "$state" <(printf 'false %s\n' "$exit_code") || return 2
    operation_worker_container_status=$exit_code
    limit_blocks=$((operation_log_bytes_remaining / 2048))
    if [[ $limit_blocks -gt 16384 ]]; then limit_blocks=16384; fi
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
        operation_diagnostic+=$'Operation log collection did not complete; retained output may be partial.\n'
    fi
    return "$capture_status"
}

operation_retain_container() {
    # Background fixture roles share the ordinary log budget and receipt owner.
    # They have no foreground client exit status; do not invent one from removal.
    local identifier=$1
    [[ -n $operation_record_run && -z ${operation_captured_containers[$identifier]-} ]] || return 0
    if [[ ${#operation_worker_results[@]} -ge 64 || $operation_log_bytes_remaining -lt 2048 ]]; then
        operation_log_status=2
        return 2
    fi
    operation_log_directory=$operation_record_run/logs/worker-$(( ${#operation_worker_results[@]} + 1 ))
    mkdir -m 700 -- "$operation_log_directory" || return "$?"
    operation_worker_container=$identifier
    operation_capture_worker unknown
}

operation_publish_record() {
    python3 -I -S -B - "$operation_tools" "$operation_project_root" "$operation_record_run" "$1" "$operation_log_status" "${operation_worker_results[@]}" <<'PY'
import pathlib
import sys

tools, root, run = map(pathlib.Path, sys.argv[1:4])
sys.path.insert(0, str(tools))
from work import complete_run, publish_images, read_record

status, capture_status = map(int, sys.argv[4:6])
workers = []
for worker_result in sys.argv[6:]:
    identifier, client_status, container_status, log_status, collected = worker_result.split()
    workers.append({'container_id': identifier, 'client_exit_status': None if client_status == 'unknown' else int(client_status),
                    'container_exit_status': None if container_status == 'unknown' else int(container_status),
                    'log_capture_status': int(log_status), 'logs_collected': collected == 'true',
                    'logs': f'logs/worker-{len(workers) + 1}'})
facts = {'exit_status': status, 'log_capture_status': capture_status,
         'logs_collected': capture_status == 0 and bool(workers) and all(worker['logs_collected'] for worker in workers),
         'workers': workers, 'engine_log_rotation_bytes': 8388608,
         'log_file_limit_bytes': 16777216, 'operation_log_limit_bytes': 33554432, 'worker_limit': 64}
request = read_record(run / 'inputs/request.json')
phase_output = run / request['output']
if phase_output.exists():
    facts = read_record(phase_output) | facts
if request['operation'] == 'build' and status == 0:
    # Build admission writes these from exact builder/inspect evidence, never
    # from a mutable tag lookup. Keep work.py's build publication authority.
    publish_images(root, run, run / 'inputs/image.id', read_record(run / 'inputs/image-tags.json'))
else:
    complete_run(root, run, facts, 'failure' if status else 'success')
print(str(run).removesuffix('.in-progress') + ('.failed' if status else ''))
PY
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
    # Repeated caller signals cannot interrupt this bounded retirement attempt.
    # A failed/expired client is not proof of daemon retirement.
    timeout --signal=TERM --kill-after=2s 30s "${engine[@]}" "$@"
}

operation_report() {
    if ! "$inference_retirement_confirmed"; then
        local diagnostic_directory=$operation_directory
        if [[ -n $operation_record_run ]]; then diagnostic_directory=$operation_record_run/logs; fi
        # Do not start another native client after unknown retirement. Keep
        # up to 64 KiB of queued diagnostics with the existing private evidence.
        # A failed evidence write cannot establish settlement or authorize retry.
        { umask 077; LC_ALL=C printf '%.65536s' "$1" > "$diagnostic_directory/finalization.log"; } 2>/dev/null || :
        return 2
    fi
    # This print-only child borrows no operation inputs.
    inference_native 'operation reporting' 2 stdio bash -c '
        printf "%s" "$1" >&2
        printf "%s" "$2"
    ' bash "$1" "$2"
}

operation_exit() {
    local status=$1
    if operation_finish "$status"; then status=0; else status=$?; fi
    exit "$status"
}

# Terminal exit adapters call this once and exit with its effective status.
# Signals stay ignored after return so final reporting cannot interrupt cleanup.
operation_finish() {
    [[ $# == 1 || ( $# == 2 && $2 == keep-lease ) ]] || return 2
    local status=$1 failed=false identifier receipt public_error public_success= cleanup_status=0
    local -a identifiers=()
    if [[ $status == 0 && ${operation_worker_status-0} != 0 ]]; then status=$operation_worker_status; fi
    trap - EXIT
    trap '' HUP INT TERM
    if "$operation_effect_pending"; then retain_operation=true; fi
    for receipt in "${operation_acquisition_receipts[@]}"; do
        if ! operation_acquisition_retired "$receipt"; then retain_operation=true; fi
    done
    if [[ -n ${operation_worker_container-} ]] && "$inference_retirement_confirmed" && ! "$retain_operation"; then
        if operation_capture_worker "$status"; then :; else
            if [[ $status == 0 ]]; then status=$operation_log_status; fi
        fi
    fi
    if "$inference_retirement_confirmed" && ! "$retain_operation"; then
        for identifier in "${operation_created_containers[@]}"; do
            if operation_retain_container "$identifier"; then :; else
                if [[ $operation_log_status == 0 ]]; then operation_log_status=2; fi
                if [[ $status == 0 ]]; then status=2; fi
            fi
        done
    fi
    if ! "$operation_engine_enabled" && [[ $container_sequence == 0 && ${#operation_acquisition_receipts[@]} == 0 ]] \
        && "$inference_retirement_confirmed" && ! "$retain_operation"; then
        # Host-only commands use the same joined process and publication owner,
        # without preparing a Docker client or inspecting unrelated resources.
        :
    elif [[ $container_sequence == 0 && ${#operation_acquisition_receipts[@]} == 0 && -n $docker_client_directory ]] \
        && "$inference_retirement_confirmed" && ! "$retain_operation"; then
        # No create or acquisition scope could have labeled an engine borrower.
        :
    elif "$inference_retirement_confirmed" && [[ -n $docker_client_directory ]]; then
        if operation_teardown ps --all --quiet --no-trunc --filter "label=$operation_label" > "$operation_directory/containers"; then
            mapfile -t identifiers < "$operation_directory/containers"
            if [[ ${#identifiers[@]} != 0 ]] && ! cmp -s "$operation_directory/containers" <(printf '%s\n' "${identifiers[@]}"); then
                failed=true
                identifiers=()
            fi
            if [[ $ordered_container_retirement == true ]]; then
                # Refuse all removal if an unverified create may add a borrower,
                # or if the census contains any container outside the order.
                local expected seen
                local -A ordered=() actual=()
                if "$create_pending" || "$retain_operation"; then failed=true; fi
                for identifier in "${operation_retire_order[@]}"; do
                    [[ -z $identifier ]] && continue
                    if ! docker_full_container_id "$identifier" || [[ -n ${ordered[$identifier]:-} ]]; then
                        failed=true
                    else
                        ordered[$identifier]=1
                    fi
                done
                for identifier in "${identifiers[@]}"; do
                    if ! docker_full_container_id "$identifier" || [[ -z ${ordered[$identifier]:-} || -n ${actual[$identifier]:-} ]]; then
                        failed=true
                    else
                        actual[$identifier]=1
                    fi
                done
                if ! "$failed"; then
                    for identifier in "${operation_retire_order[@]}"; do
                        [[ -n $identifier && -n ${actual[$identifier]:-} ]] || continue
                        if ! operation_teardown rm --force --volumes "$identifier" > /dev/null; then
                            failed=true
                            break
                        fi
                        if ! operation_teardown ps --all --quiet --no-trunc --filter "id=$identifier" > "$operation_directory/ordered-residue" || [[ -s $operation_directory/ordered-residue ]]; then
                            failed=true
                            break
                        fi
                    done
                fi
            else
                for identifier in "${identifiers[@]}"; do
                    if docker_full_container_id "$identifier"; then
                        if operation_teardown rm --force --volumes "$identifier" > /dev/null; then :; else failed=true; fi
                    else
                        failed=true
                    fi
                done
            fi
            if operation_teardown ps --all --quiet --no-trunc --filter "label=$operation_label" > "$operation_directory/residue"; then
                if [[ -s $operation_directory/residue ]]; then failed=true; fi
            else
                failed=true
            fi
        else
            failed=true
        fi
    elif [[ -z $docker_client_directory && $container_sequence == 0 ]] \
        && "$inference_retirement_confirmed" && ! "$retain_operation"; then
        # Preparation failed before any owned dispatch could be admitted.
        # Its separate private cause is retained by docker_client_prepare;
        # our unused operation scratch has never been borrowed by an engine.
        if [[ $status == 0 ]]; then status=2; fi
    else
        failed=true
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
        # File cleanup has no public stream dependency either; its capped
        # native evidence retains filesystem causes without pinning the lease
        # behind an unread caller pipe.
        cleanup_status=0
        inference_native 'operation private input cleanup' 30 discard bash -eu -c '
            source "$1"
            docker_client_directory=$2
            rm -rf -- "$3"
            docker_client_cleanup
        ' bash "$operation_tools/docker_client.sh" "$docker_client_directory" "$operation_directory" || cleanup_status=$?
        operation_diagnostic+=$inference_diagnostic
        if ! "$inference_retirement_confirmed"; then
            retain_operation=true
            if [[ $status == 0 ]]; then status=2; fi
        elif [[ $cleanup_status == 0 ]]; then
            docker_client_directory=
        fi
        if [[ $status == 0 && $cleanup_status != 0 ]]; then status=$cleanup_status; fi
    fi
    if ! "$create_pending" && ! "$retain_operation" && ! "$failed" \
        && "$inference_retirement_confirmed"; then
        # A settled filesystem cleanup error changes the result to failure;
        # it cannot make already retired engine borrowers become unsettled.
        operation_resources_retired=true
    fi
    if [[ -n ${operation_record_run-} ]]; then
        if "$operation_resources_retired"; then
            local published
            if published=$(operation_publish_record "$status" 2>&1); then
                operation_record_run=$published
            else
                printf -v operation_diagnostic '%sCannot publish the operation record: %s\n' "$operation_diagnostic" "$published"
                if [[ $status == 0 ]]; then status=2; fi
            fi
        fi
        printf -v public_error '%s: %s (retained evidence under logs/).\n' "$operation_record_label" "$operation_record_run"
        if [[ ${#operation_worker_results[@]} != 0 ]]; then
            public_error+=$'Worker logs: logs/worker-N; 32 MiB total worker-log limit; engine logs rotate at 8 MiB and older output may be omitted.\n'
        fi
    else
        public_error=
    fi
    # Publication belongs to the same lease as capture and execution. A new
    # build/deployment must not race the final image record or retained inputs.
    if [[ ${2-release-lease} == release-lease ]]; then
        image_lifecycle_unlock || { if [[ $status == 0 ]]; then status=2; fi; }
    fi
    public_error+=$operation_diagnostic
    if [[ $status == 0 ]]; then public_success=$operation_success; fi
    # Best-effort delivery cannot rewrite a settled result or retry effects.
    # Preserve its retirement fact so adapters cannot start a later effect.
    if [[ -n $public_error || -n $public_success ]]; then
        operation_report "$public_error" "$public_success" || :
    fi
    return "$status"
}
