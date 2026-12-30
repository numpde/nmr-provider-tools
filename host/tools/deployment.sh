#!/usr/bin/env bash
# The adapter supplies Compose arguments and admission, never stop/up/down.
# It defines deployment_compose_argv(root, deployment, output) and
# deployment_admit(root, rendered, run, endpoint, revision). Admission uses the
# plan, image inspection and probe helpers; the fixed lifecycle remains here.
# Call deployment_run directly: an if/&& context disables Bash's failure exit.

deployment_plan() {
    operation_call --controller 'plan deployment' untimed stdio "$@"
}

deployment_images() {
    local output=$1
    shift
    local -a admitted_images=()
    deployment_plan python3 -I -S -B "$run/inputs/hub/hub/image_build.py" \
        deployment-inspection-images "$run" "$output.argv" "$@"
    mapfile -d '' -t admitted_images < "$output.argv"
    _deployment_client image inspect --format \
        '{"id":{{json .Id}},"user":{{json (index .Config "User")}},"labels":{{json (index .Config "Labels")}},"os":{{json .Os}},"architecture":{{json .Architecture}}}' \
        "${admitted_images[@]}" > "$output.raw.jsonl"
    deployment_plan python3 -I -S -B "$run/inputs/hub/hub/image_build.py" \
        deployment-inspection-facts "$run" "$output" "$@"
}

deployment_volumes() {
    local output=$1
    shift
    _deployment_client volume inspect --format '{{json .Name}}' "$@" > "$output"
}

deployment_probe() {
    local name=$1 user probe_status=0
    local prefix="$run/inputs/$name"
    local -a images=() options=() grants=() application=() volumes=()
    mapfile -d '' -t images < "$prefix.image"
    mapfile -d '' -t options < "$prefix.options"
    mapfile -d '' -t grants < "$prefix.grants"
    mapfile -d '' -t application < "$prefix.application"
    mapfile -d '' -t volumes < "$prefix.volumes"
    # Resolve either a declared reference or a projected ID from the one
    # verified inspection. Never resolve a mutable tag again between probes.
    local index probe_image=
    if (("${#images[@]}" == 1)); then
        for index in "${!references[@]}"; do
            if [[ ${images[0]} == "${references[index]}" || ${images[0]} == "${inspected_ids[index]}" ]]; then
                probe_image=${inspected_ids[index]}
                break
            fi
        done
    fi
    if [[ -z $probe_image ]]; then
        printf 'Cannot run deployment probe %q: expected one image from this deployment inspection.\n' "$name" >&2
        return 2
    fi
    if [[ ${#options[@]} == 1 && ${options[0]} == --stdin ]]; then
        user=${inspected_users[index]-}
        if [[ ! $user =~ ^[1-9][0-9]*:[1-9][0-9]*$ ]]; then
            printf 'Cannot run capacity probe %q. Declare a non-root numeric UID:GID in image %q.\n' "$name" "${images[0]}" >&2
            return 2
        fi
    elif [[ ${#options[@]} == 2 && ${options[0]} == --container-user && ${options[1]} =~ ^[0-9]+:[0-9]+$ ]]; then
        user=${options[1]}
    else
        printf '%s\n' 'Cannot run deployment preflight: expected a streamed request or one numeric container user.' >&2
        return 2
    fi
    if [[ ${#volumes[@]} != 0 ]]; then
        deployment_volumes "$run/logs/$name.volumes" "${volumes[@]}"
    fi
    # One operation owns worker creation, attachment, logs and retirement.
    # This preserves the projected offline grants without another worker scope.
    # Divide a separate capture allowance equally between workers and streams.
    local output_blocks=$((operation_log_limit_bytes / operation_worker_limit / 2 / 1024))
    local output_prefix=$run/logs/$name
    set -- --output-blocks "$output_blocks" untimed --pull never --network none \
        --user "$user" "${grants[@]}" "$probe_image" "${application[@]}"
    if [[ ${options[0]} == --stdin ]]; then
        operation_run --stdin 3 "$@" 3< "$prefix.json"
    else
        operation_run "$@"
    fi > "$output_prefix.stdout" 2> "$output_prefix.stderr" || probe_status=$?

    # Some clients ignore failed writes. Never admit a potentially partial reply.
    local channel size
    for channel in stdout stderr; do
        if ! size=$(stat -c %s -- "$output_prefix.$channel") || ((size >= output_blocks * 1024)); then
            printf -v operation_diagnostic '%sCannot confirm complete logs/%q.%s below the %s KiB probe limit.\n' \
                "$operation_diagnostic" "$name" "$channel" "$output_blocks"
            if [[ $probe_status == 0 ]]; then probe_status=2; fi
        fi
    done
    if [[ $probe_status != 0 ]]; then
        printf -v operation_diagnostic '%sDeployment probe %q failed with status %s. See logs/%q.stderr.\n' \
            "$operation_diagnostic" "$name" "$probe_status" "$name"
        return "$probe_status"
    fi
}

_deployment_client() {
    local -a effect_options=()
    if [[ ${1-} == --effect ]]; then effect_options=(--effect); shift; fi
    operation_call --controller "${effect_options[@]}" 'deployment client' untimed stdio "${engine[@]}" "$@"
}
_deployment_intent() { deployment_plan python3 -B -m hub.deployment_intent "$1" "$run" "${@:2}"; }

_deployment_capture() {
    local diagnostic_log=$1 client_status=0
    shift
    if [[ $1 == --combined ]]; then
        shift
        _deployment_client "$@" > "$run/logs/$diagnostic_log" 2>&1 || client_status=$?
    else
        _deployment_client "$@" 2>> "$run/logs/$diagnostic_log" || client_status=$?
    fi
    if [[ $client_status != 0 ]]; then
        printf -v operation_diagnostic '%sDocker command returned status %s. See logs/%s.\n' \
            "$operation_diagnostic" "$client_status" "$diagnostic_log"
        return "$client_status"
    fi
}

_deployment_snapshot() {
    local phase=$1
    local prefix="$run/logs/containers.$phase"
    local -a selected
    _deployment_capture "containers.$phase.ps.log" "${compose[@]}" ps --all --quiet --no-trunc > "$prefix.ids"
    mapfile -t selected < "$prefix.ids"
    if [[ ${#selected[@]} != 0 ]]; then
        _deployment_capture "containers.$phase.inspect.log" container inspect --format \
            '{"id":{{json .Id}},"working_dir":{{json (index .Config.Labels "com.docker.compose.project.working_dir")}},"project":{{json (index .Config.Labels "com.docker.compose.project")}},"service":{{json (index .Config.Labels "com.docker.compose.service")}},"name":{{json .Name}},"image":{{json .Image}},"status":{{json .State.Status}},"running":{{json .State.Running}},"oom_killed":{{json .State.OOMKilled}},"exit_code":{{json .State.ExitCode}},"restart_policy":{{json .HostConfig.RestartPolicy}},"restarts":{{json .RestartCount}},"started_at":{{json .State.StartedAt}},"health":{{with (index .State "Health")}}{{json .Status}}{{else}}null{{end}},"intent":{{json (index .Config.Labels "io.nmr-provider-tools.deployment-intent")}},"status_descriptor":{{json (index .Config.Labels "io.nmr-provider-tools.status")}}}' \
            "${selected[@]}" > "$prefix.jsonl.partial"
    else
        : > "$prefix.jsonl.partial"
    fi
    # Admit inspection coverage before publication. The pre-mutation planner
    # uses the same rows, and must succeed before any service changes.
    if [[ $phase == before && $operation == up ]]; then
        _deployment_intent up --root "$root" --probe-directory "$operation_directory"
        compose+=(-f "$run/inputs/images.override.json" -f "$run/inputs/configuration.override.json" -f "$run/inputs/intent.override.json")
    elif [[ $phase == before ]]; then
        _deployment_intent down --root "$root"
    else
        _deployment_intent "$phase" --root "$root" "${@:2}"
    fi
}

_deployment_status() {
    local directory="$run/logs/status" probe probe_status report_status=0
    local -a services=() arguments=()
    mkdir -m 700 -- "$directory"
    _deployment_client "${compose[@]}" config --format json > "$run/inputs/rendered.json"
    deployment_plan python3 -B -m hub.deployment_status prepare "$run/inputs/rendered.json" "$directory" \
        --snapshot "$run/logs/containers.status.jsonl" --checkout "$root"
    mapfile -d '' -t services < "$directory/probes.argv"
    for probe in "${services[@]}"; do
        mapfile -d '' -t arguments < "$directory/$probe.argv"
        probe_status=0
        _deployment_capture "status/$probe.stderr" exec "${arguments[0]}" python -I -B -m provider_core.operational_status "${arguments[1]}" \
            > "$directory/$probe.json" || probe_status=$?
        printf '%s\n' "$probe_status" > "$directory/$probe.exit-status"
    done
    deployment_plan python3 -B -m hub.deployment_status report "$run/inputs/rendered.json" "$directory" \
        > "$run/logs/status.json" || report_status=$?
    operation_call 'show structured deployment status' untimed stdio cat -- "$run/logs/status.json"
    return "$report_status"
}

_deployment_open() {
    case "$operation" in
        up)
            # Keep probe mounts on the publication filesystem. Operation cleanup
            # owns the scratch directory until all probe removals are confirmed.
            local store
            store=$(PYTHONPATH="$HUB_RELEASE_ROOT" python3 -P -S -B -m hub.deployment_intent settings-store "$root")
            operation_begin --scratch-parent "$store" --exclusive "$root" deployment "$deployment/$operation" deployment.json ;;
        down) operation_begin --exclusive "$root" deployment "$deployment/$operation" deployment.json ;;
        build|qualify) operation_begin --exclusive "$root" inspection "$deployment/$operation" deployment.json ;;
        *) operation_begin "$root" inspection "$deployment/$operation" deployment.json ;;
    esac
    _deployment_compose
}

_deployment_compose() {
    run=$operation_record_run revision=$operation_source_revision
    export PYTHONPATH=$root:$run/inputs/hub
    deployment_compose_argv "$root" "$deployment" "$run/inputs/compose.argv"
    mapfile -d '' -t compose < "$run/inputs/compose.argv"
}

_deployment_build_inputs() {
    local current_config
    _deployment_client "${compose[@]}" config --format json > "$run/inputs/rendered.json"
    current_config=$(sha256sum < "$run/inputs/rendered.json")
    if [[ -n $selected_revision && ( $revision != "$selected_revision" || $current_config != "$selected_config" ) ]]; then
        printf 'Deployment %q or its checkout changed during the build. Retry from stable inputs.\n' "$deployment" >&2
        return 2
    fi
    selected_revision=$revision selected_config=$current_config
}

_deployment_build() {
    local profile pool=- selected_revision= selected_config=
    local -a missing=()
    source "$HUB_RELEASE_ROOT/tools/image_build.sh"
    _deployment_build_inputs
    image_select_deployment --build
    mapfile -d '' -t missing < "$run/inputs/image-selection/missing.argv"
    if [[ -e $run/inputs/image-selection/pool-required ]]; then
        source "$HUB_RELEASE_ROOT/tools/operator.sh" "$root"
        pool=$(choose WHEELHOUSE)
        package_resolve_pool "$root" "$pool"
        pool=$package_pool
    fi

    if ((${#missing[@]})); then
        for profile in "${missing[@]}"; do
            operation_finish 0 handoff
            printf 'Building %q for deployment %q.\n' "$profile" "$deployment" >&2
            package_begin build "$root" "$endpoint" "$pool" --profile "$profile"
            _deployment_compose
            _deployment_build_inputs
            image_build_profile "$profile"
        done
        operation_finish 0 handoff
        _deployment_open
        _deployment_build_inputs
        image_select_deployment --build
        mapfile -d '' -t missing < "$run/inputs/image-selection/missing.argv"
        if ((${#missing[@]})); then
            printf 'Deployment %q still lacks current images for %s. Inspect %s/deployment.json before retrying.\n' "$deployment" "${missing[*]}" "${run%.in-progress}.failed" >&2
            return 2
        fi
    fi
    printf -v operation_success 'All build targets for %q are current on the selected engine.\n' "$deployment"
}

# Read-only commands:
#   Select the deployment through its existing Compose callback.
#   Record config, status or recent logs using the shared command owner.
#   Finish without admitting images, stopping containers or starting services.
#
# One lease covers every admission, cooperative retirement and Compose mutation.
# Adapter callbacks run in this shell, so all their probes join before retirement.
deployment_run() {
    set -euo pipefail
    umask 077
    local root operation endpoint deployment run revision
    local -a compose=() retirement=() references=() inspected_ids=() inspected_users=() startup_probes=()
    local probe wait_seconds=150 deadline
    root=$(cd -- "$1" && pwd)
    operation=$2 endpoint=$3 deployment=$4
    # The operation's EXIT trap can outlive this function on error.
    unset image_lifecycle_fd
    case "$operation" in build|up|down|qualify|config|status|logs) ;; *) printf 'Unknown deployment operation: %s\n' "$operation" >&2; exit 2 ;; esac
    cd -- "$root"
    export NMR_SELECTED_DOCKER_ENDPOINT=$endpoint
    source "${HUB_RELEASE_ROOT:?Run through make}/tools/container_operation.sh"
    _deployment_open
    case "$operation" in
        build) _deployment_build; exit 0 ;;
        config)
            _deployment_client "${compose[@]}" config --format json > "$run/logs/config.json"
            operation_call 'show deployment config' untimed stdio cat -- "$run/logs/config.json"
            exit 0 ;;
        status)
            _deployment_snapshot status
            _deployment_status
            exit 0 ;;
        logs)
            _deployment_capture recent.log --combined "${compose[@]}" logs --no-color --tail 100
            operation_call 'show recent deployment logs' untimed stdio cat -- "$run/logs/recent.log"
            exit 0 ;;
    esac
    _deployment_capture config.log "${compose[@]}" config --format json \
        > "$run/inputs/rendered.json"

    if [[ $operation == up || $operation == qualify ]]; then
        # Resolve one current image set before domain probes. Probes inspect
        # these IDs, and the derived override gives Compose the same images.
        source "$run/inputs/hub/tools/image_build.sh"
        image_select_deployment
        mapfile -d '' -t references < "$run/inputs/deployment-images.argv"
        deployment_images "$run/inputs/image-facts.json" "${references[@]}"
        mapfile -d '' -t inspected_ids < "$run/inputs/image-facts.json.argv"
        mapfile -d '' -t inspected_users < "$run/inputs/image-users.argv"
        _deployment_intent startup-probes --root "$root" --probe-directory "$operation_directory"
        deployment_admit "$root" "$run/inputs/rendered.json" "$run" "$endpoint" "$revision"
        mapfile -d '' -t startup_probes < "$run/inputs/startup-probes.argv"
        for probe in "${startup_probes[@]}"; do deployment_probe "$probe"; done
        if [[ $operation == qualify ]]; then
            printf '%s\n' '{"operation":"qualify","admitted":true,"mutation_attempted":false}' > "$run/deployment.json"
            operation_success=$'Offline deployment admission passed. No deployed services changed.\n'
            exit 0
        fi
        # A lost stop or up acknowledgement can block further dispatch.
        # Release completed probes while their removal is still provable.
        local probe_container
        for probe_container in "${operation_created_containers[@]}"; do
            operation_remove "$probe_container" > /dev/null
        done
    fi

    _deployment_snapshot before
    mapfile -d '' -t retirement < "$run/inputs/retirement.argv"
    if [[ $operation == up ]]; then
        source "$run/inputs/hub/tools/run_recovery.sh"
        recovery_retry_wrappers
    fi
    case ${retirement[0]} in
        converged)
            printf '%s\n' '{"operation":"up","converged":true,"mutation_attempted":false}' > "$run/deployment.json"
            operation_success=$'Deployment already matches its declared images and startup inputs. No services changed.\n'
            exit 0 ;;
        resume)
            _deployment_capture start.log --combined --effect start "${retirement[1]}"
            operation_effect_pending=false
            operation_diagnostic+=$'Docker acknowledged provider start.\n'
            if [[ ${retirement[2]-} == health ]]; then
                deadline=$((SECONDS + wait_seconds))
                while (( SECONDS < deadline )); do
                    _deployment_capture resume-health.stderr container inspect --format '{{if .State.Running}}{{with .State.Health}}{{.Status}}{{end}}{{end}}' \
                        "${retirement[1]}" > "$run/logs/resume-health"
                    [[ $(< "$run/logs/resume-health") == starting ]] || break
                    sleep 1
                done
            fi
            _deployment_snapshot after --resumed-provider "${retirement[1]}"
            printf '%s\n' '{"operation":"up","provider_resumed":true,"mutation_attempted":true}' > "$run/deployment.json"
            operation_success=$'Restarted the exited provider without replacing any service. Check make status for readiness.\n'
            exit 0 ;;
        empty) ;;
        stop|verify)
            if [[ ${retirement[0]} == stop ]]; then
                _deployment_capture stop.log --combined --effect stop --signal SIGTERM --timeout -1 "${retirement[1]}"
                # Docker acknowledged the stop. An unclean exit is a separate failure.
                operation_effect_pending=false
            fi
            _deployment_capture state.log container inspect --format '{"Running":{{json .State.Running}},"OOMKilled":{{json .State.OOMKilled}},"ExitCode":{{json .State.ExitCode}}}' \
                "${retirement[1]}" > "$run/inputs/provider-state.json"
            _deployment_intent require-stopped ;;
        *) printf 'Unexpected retirement action: %s\n' "${retirement[0]}" >&2; exit 2 ;;
    esac
    if [[ $operation == up ]]; then
        _deployment_capture up.log --combined --effect "${compose[@]}" up -d --no-build --pull never --wait --wait-timeout "$wait_seconds"
    else
        _deployment_capture down.log --combined --effect "${compose[@]}" down
    fi
    operation_effect_pending=false
    printf '0\n' > "$run/logs/$operation.exit-status"
    printf '{"operation":"%s","compose_completed":true}\n' "$operation" > "$run/deployment.json"
    # This phase already succeeded even if observation or private cleanup fails.
    # Report that fact once; the shared owner retains the later failure cause.
    printf -v operation_diagnostic '%sCompose %s completed.\n' "$operation_diagnostic" "$operation"
    _deployment_snapshot after --completed "$operation"
    exit 0
}
