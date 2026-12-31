#!/usr/bin/env bash
# Fixed package operations share the existing operation owner. Python projects
# captured values; Wheelhouse alone resolves and verifies complete environments.
package_tools=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)

package_project() {
    operation_call 'package/build projection' untimed stdio \
        python3 -I -S -B "$package_tools/../hub/image_build.py" "$@"
}

package_begin() {
    local package_action=$1 checkout_root=$2 engine_endpoint=$3 wheel_pool=$4
    shift 4
    export NMR_SELECTED_DOCKER_ENDPOINT=$engine_endpoint
    source "$package_tools/container_operation.sh"
    local record_operation=$package_action record_output=result.json
    if [[ $package_action == stage ]]; then record_operation=lock; fi
    if [[ $package_action == apply ]]; then record_operation=lock-apply; fi
    if [[ $package_action == build ]]; then record_output=images.json; fi
    # An offline cache check only reads the pool and borrows the base image.
    # It can run under another reader, including the context qualification.
    local -a lease=(--exclusive)
    if [[ $package_action == check ]]; then lease=(); fi
    operation_begin "${lease[@]}" "$checkout_root" "$record_operation" package "$record_output"
    package_capture "$package_action" "$checkout_root" "$wheel_pool" "$@"
}

package_resolve_pool() {
    local package_root=$1 wheel_pool=$2
    if ! IFS= read -r -d '' package_pool < <(realpath -ze -- "$wheel_pool") || [[ ! -d $package_pool ]]; then
        printf 'Cannot open %q as a directory. Set WHEELHOUSE to an existing wheel pool and retry.\n' "$wheel_pool" >&2
        return 2
    elif [[ $package_pool == / || $package_pool/ == "$package_root/"* || $package_root/ == "$package_pool/"* ||
            $package_root =~ [[:cntrl:],] || $package_pool =~ [[:cntrl:],] ]]; then
        printf '%s\n' 'Select WHEELHOUSE outside the checkout and its ancestors. Avoid commas and control characters in both paths.' >&2
        return 2
    fi
}

package_capture() {
    # A domain artifact recipe already owns its operation and lease. Capture its
    # environment here without changing that recipe's identity or final output.
    local package_action=$1 wheel_pool=$3 selection_argument
    package_root=$(cd -- "$2" && pwd -P)
    shift 3
    package_run=$operation_record_run
    package_stage=$package_run/inputs
    package_pool=-
    if [[ $package_action != apply && $wheel_pool != - ]]; then
        package_resolve_pool "$package_root" "$wheel_pool" || return "$?"
    fi
    for selection_argument in "$@"; do
        [[ $selection_argument == --profile || $selection_argument == --profile=* ]] || continue
        package_project declaration "$package_root" "$package_run" "$package_action"
        operation_call 'package target declaration' 30 stdio "${engine[@]}" compose \
            --project-directory "$package_root" --env-file /dev/null \
            -f "$package_stage/declaration/compose/images.yaml" config --no-path-resolution --format json \
            > "$package_stage/compose.json" 2> "$package_run/logs/declaration.log"
        break
    done
    local -a capture=(capture "$package_root" "$package_run" "$package_pool" "$package_action" "$@")
    if [[ $package_action == tool ]]; then
        package_project "${capture[@]}" 2> "$package_run/logs/tool.log" || {
            local status=$?
            operation_diagnostic+=$'Cannot prepare Wheelhouse. See logs/tool.log. If cached bytes differ from inputs/tool.json, keep the suspect file aside and retry make packages/tool.\n'
            return "$status"
        }
    else
        package_project "${capture[@]}"
    fi
    if [[ $package_action == apply || -e $package_stage/no-python-environment ]]; then return; fi
    read -r package_base < "$package_stage/base.txt"
    operation_inspect_build_input "$package_stage/base-observed" "$package_base" \
        '{"id":{{json .Id}},"os":{{json .Os}},"architecture":{{json .Architecture}}}'
    # Online workers map their own user. Admit the offline user before
    # acquisition can write to the pool when both phases share the run.
    if [[ $package_action == check || $package_action == build || $package_action == acquire ]]; then
        operation_host_identity "$package_stage/hub" "$package_base" /usr/local/bin/python "$(id -u)" "$(id -g)" || return "$?"
        package_user=$operation_host_uid:$operation_host_gid
    fi
}

package_worker() {
    local mode=$1 image=$2 writable_pool=$3 label=$4
    shift 4
    local -a grants=(--read-only --cap-drop ALL --security-opt no-new-privileges
        --pids-limit 64 --cpus 2 --memory 4g --tmpfs /tmp:rw,nosuid,nodev,size=3g
        --env HOME=/tmp --env PROVIDER_CORE_IN_CONTAINER=1
        --mount "type=bind,src=$package_stage,dst=/stage,readonly")
    local pool_grant="type=bind,src=$package_pool,dst=/pool"
    if [[ $writable_pool == false ]]; then pool_grant+=,readonly; fi
    grants+=(--mount "$pool_grant")
    if [[ -d $package_stage/scratch ]]; then
        grants+=(--mount "type=bind,src=$package_stage/scratch,dst=/scratch" --env UV_CACHE_DIR=/scratch)
    fi
    if [[ $mode == online ]]; then
        if [[ $package_route == none ]]; then
            operation_diagnostic+=$'No network route selected. See inputs/missing.json for missing artifacts and retry with NETWORK_INTERFACE=<device>.\n'
            return 2
        fi
        operation_call --controller --acquisition-receipt "$package_run/logs/$label.retired" 'package acquisition' untimed stdio \
            bash "$package_tools/acquire.sh" "$NMR_SELECTED_DOCKER_ENDPOINT" "$image" "$package_route" \
            --retired-receipt "$package_run/logs/$label.retired" "${grants[@]}" --entrypoint python -- "$@" \
            > "$package_run/logs/$label.json" 2> "$package_run/logs/$label.log" || {
            local status=$?
            printf -v operation_diagnostic '%sPackage acquisition failed at %q with status %s. Inspect logs/%s.log for the cause.\n' \
                "$operation_diagnostic" "$label" "$status" "$label"
            return "$status"
        }
    else
        operation_run untimed --pull never --network none --user "$package_user" "${grants[@]}" \
            --entrypoint python "$image" "$@" \
            > "$package_run/logs/$label.json" 2> "$package_run/logs/$label.log"
    fi
}

package_check() {
    # Resolution, this check, and installation all use the captured Python base.
    local check_status operation_worker_container_status=unknown
    package_worker offline "$package_base" false check -B /stage/wheelhouse.pyz check \
        --lock /stage/wheelhouse.lock --pool /pool || {
        check_status=$?
        # A successful worker leaves only the client or log failure already reported.
        if [[ $operation_worker_container_status == 0 ]]; then return "$check_status"; fi
        # Wheelhouse owns the diagnosis. Its traceback can include private paths.
        operation_diagnostic+=$'Offline wheel verification failed. See logs/check.log in the operation record.\n'
        if [[ -f $package_stage/compose.json ]]; then
            operation_diagnostic+='If locked wheels are missing, run make packages/acquire. '
            if [[ -f $package_stage/test-environment.profile ]]; then
                operation_diagnostic+=$'Set PROFILE from inputs/test-environment.profile.\n'
            else
                operation_diagnostic+=$'Set PROFILE from the profile field in inputs/request.json.\n'
            fi
        else
            operation_diagnostic+=$'If locked wheels are missing, run make help to find the acquisition target for this standalone recipe.\n'
        fi
        operation_diagnostic+=$'For acquisition, use the wheelhouse field in inputs/request.json for WHEELHOUSE. Select NETWORK_INTERFACE at the prompt or on the make command line, then retry.\n'
        return "$check_status"
    }
    cp -- "$package_run/logs/check.json" "$package_stage/checked.json"
}

package_verify_archives() {
    local status
    package_project "$1" "$package_run" 2>> "$package_run/logs/os-packages.log" || {
        status=$?
        operation_diagnostic+=$'Debian archive verification failed. See logs/os-packages.log for the lock or archive error. For missing or damaged archives, retry make packages/acquire-debian with the same PROFILE and WHEELHOUSE and select NETWORK_INTERFACE.\n'
        return "$status"
    }
}

package_install() {
    # Wheelhouse checks the captured complete lock and emits the exact offline
    # installation map. BuildKit consumes only those retained wheel bytes.
    package_check
    package_project export "$package_root" "$package_run" "$package_pool"
    package_worker offline "$package_base" false installation -B /stage/wheelhouse.pyz check \
        --lock /stage/wheelhouse.lock --pool /pool --requirements /scratch/install.txt \
        --destination-map /stage/destinations.json
    package_project installation-layers "$package_run"
    package_verify_archives os-capture
}

package_acquire_missing() {
    local action=$1 kind=tool label=tool status
    if [[ $action != tool ]]; then
        kind=os label=os-packages
        [[ -e $package_stage/os-pool.txt ]] || return 0
        package_verify_archives os-missing || return "$?"
    fi
    [[ -e $package_stage/missing.json ]] || return 0
    package_worker online "$package_base" false "$label" -B /stage/hub/hub/image_build.py "$kind-download" || return "$?"
    # Only the host can publish, after the routed worker retires.
    operation_call --controller 'package cache publication' untimed stdio \
        bash -c 'trap "" HUP INT TERM; exec "$@"' bash \
        python3 -I -S -B "$package_tools/../hub/image_build.py" "$kind-publish" "$package_run" \
        2>> "$package_run/logs/$label.log" || {
        status=$?
        operation_diagnostic+="Cannot publish $label to WHEELHOUSE. See logs/$label.log for the cause."$'\n'
        return "$status"
    }
    # Recheck the complete Debian selection only after a repair.
    if [[ $action == acquire-debian ]]; then package_verify_archives os-check; fi
}

package_resolver() {
    # Resolver construction is an ordinary offline image build too.
    source "$package_tools/image_build.sh"
    package_project resolver "$package_run"
    image_build_run resolver resolver-bake.json
    read -r package_resolver_image < "$package_stage/image.id"
}

package_apply() {
    local apply_status=0 observation_status=0
    operation_call --effect 'apply reviewed package lock' untimed stdio \
        python3 -I -S -B "$package_tools/../hub/image_build.py" apply "$package_root" "$package_run" "$@" || apply_status=$?
    # Local process retirement permits an observation, never an automatic retry.
    # A missing/failed observation leaves the actual replacement unresolved.
    if "$inference_retirement_confirmed"; then
        if package_project application-result "$package_root" "$package_run"; then
            operation_effect_pending=false
        else
            observation_status=$?
        fi
    fi
    if [[ $apply_status != 0 ]]; then return "$apply_status"; fi
    return "$observation_status"
}

package_main() {
    set -euo pipefail
    umask 077
    [[ $# -ge 7 ]] || { printf '%s\n' 'Usage: package.sh ROOT ENDPOINT ACTION POOL ROUTE {--profile NAME|--project PATH ...} [--stage RUN] [--upgrade-package NAME]' >&2; exit 2; }
    local checkout_root=$1 engine_endpoint=$2 package_action=$3 wheel_pool=$4 selected_stage= package_index stage_supplied=false
    package_route=$5
    shift 5
    local debian_lock=false
    local -a selection_arguments=() upgrade_packages=() worker_arguments=() exact_packages=()
    while [[ $# -gt 0 ]]; do
        case $1 in
            --stage)
                [[ $# -ge 2 ]] || { printf '%s\n' 'Cannot apply a package lock: --stage requires a retained run name.' >&2; exit 2; }
                selected_stage=$2; stage_supplied=true; shift 2 ;;
            --debian-snapshot) debian_lock=true; selection_arguments+=("$1" "$2"); shift 2 ;;
            --upgrade-package) upgrade_packages+=("$2"); shift 2 ;;
            *) selection_arguments+=("$1"); shift ;;
        esac
    done
    case $package_action in prepare|stage|lock|apply|acquire|acquire-debian|check|tool) ;; *) printf 'Unknown package operation: %s\n' "$package_action" >&2; exit 2 ;; esac
    if [[ $package_action != apply && $stage_supplied == true ]]; then
        printf '%s\n' '--stage belongs only to apply.' >&2; exit 2
    fi
    if [[ ${#upgrade_packages[@]} != 0 && $package_action != lock && $package_action != stage ]]; then
        printf '%s\n' '--upgrade-package belongs only to lock or stage.' >&2; exit 2
    fi
    if [[ $stage_supplied == true && -z $selected_stage ]]; then
        printf '%s\n' 'Cannot apply a package lock: the explicit stage name is empty.' >&2; exit 2
    fi
    if "$debian_lock" && [[ ! $package_action =~ ^(lock|stage|apply)$ || ${#upgrade_packages[@]} != 0 ]]; then
        printf '%s\n' 'Select DEBIAN_SNAPSHOT only for lock, stage or apply without UPGRADE_PACKAGE.' >&2
        exit 2
    fi
    package_begin "$package_action" "$checkout_root" "$engine_endpoint" "$wheel_pool" "${selection_arguments[@]}"
    case $package_action in
        tool|acquire-debian) package_acquire_missing "$package_action" ;;
        apply)
            if [[ $stage_supplied == false ]]; then
                local -a compatible_stages=()
                package_project stage-choices "$package_root" "$package_run" > "$package_stage/compatible-stages"
                mapfile -t compatible_stages < "$package_stage/compatible-stages"
                case ${#compatible_stages[@]} in
                    0) printf '%s\n' 'Cannot apply a package lock: no retained successful stage matches the captured environment and current lock. Run packages/stage for this environment.' >&2; exit 2 ;;
                    1) selected_stage=${compatible_stages[0]} ;;
                    *)
                        source "$package_tools/operator.sh" "$package_root"
                        local REPRO_EXPLICIT_INPUTS= REPRO_STAGE=
                        selected_stage=$(choose STAGE "${compatible_stages[*]}")
                        ;;
                esac
            fi
            printf 'Selected package stage: %s\n' "$selected_stage"
            package_apply "$selected_stage"
            ;;
        stage|lock)
            if "$debian_lock"; then
                package_worker online "$package_base" false os-lock -B /stage/hub/hub/image_build.py os-lock
            else
                package_resolver
                package_project arguments "$package_run" "$package_action" "${upgrade_packages[@]}"
                mapfile -d '' -t worker_arguments < "$package_stage/command.argv"
                package_worker online "$package_resolver_image" false lock -B /stage/wheelhouse.pyz "${worker_arguments[@]}"
            fi
            package_project resolved "$package_run"
            if [[ $package_action == lock ]]; then
                package_apply
            else
                # Consumers use stdout only after successful operation retirement.
                printf '%s\n' "${package_run%.in-progress}"
            fi
            ;;
        prepare)
            package_project arguments "$package_run" prepare
            mapfile -d '' -t exact_packages < "$package_stage/packages.argv"
            for package_index in "${!exact_packages[@]}"; do
                mapfile -d '' -t worker_arguments < "$package_stage/command-$package_index.argv"
                package_worker online "$package_base" true "prepare-$package_index" -B /stage/wheelhouse.pyz "${worker_arguments[@]}"
            done
            ;;
        acquire|check)
            if [[ $package_action == acquire && $package_route != none ]]; then
                package_acquire_missing "$package_action"
                package_worker online "$package_base" true acquire -B /stage/wheelhouse.pyz acquire --lock /stage/wheelhouse.lock --pool /pool
            elif [[ -e $package_stage/os-pool.txt ]]; then
                package_verify_archives os-check
            fi
            package_check
            ;;
    esac
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then package_main "$@"; fi
