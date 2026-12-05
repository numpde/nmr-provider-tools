#!/usr/bin/env bash
# Fixed package operations share the existing operation owner. Python projects
# captured values; Wheelhouse alone resolves and verifies complete environments.
package_tools=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)

package_project() {
    operation_call 'package/build projection' untimed stdio \
        python3 -I -S -B "$package_tools/image_build.py" "$@"
}

package_begin() {
    local package_action=$1 checkout_root=$2 engine_endpoint=$3 wheel_pool=$4 selection_argument
    shift 4
    checkout_root=$(cd -- "$checkout_root" && pwd -P)
    wheel_pool=$(realpath -e -- "$wheel_pool")
    [[ -d $wheel_pool && $wheel_pool != "$checkout_root" && $wheel_pool != "$checkout_root/"* && $checkout_root != "$wheel_pool/"* && ! $wheel_pool =~ [[:cntrl:],] && ! $checkout_root =~ [[:cntrl:],] ]] || {
        printf '%s\n' 'Select a wheel pool outside the checkout and its ancestors, with no control characters or commas in either mount path.' >&2
        return 2
    }
    export NMR_SELECTED_DOCKER_ENDPOINT=$engine_endpoint
    source "$package_tools/container_operation.sh"
    local record_operation=$package_action record_output=result.json
    if [[ $package_action == stage ]]; then record_operation=lock; fi
    if [[ $package_action == apply ]]; then record_operation=lock-apply; fi
    if [[ $package_action == build ]]; then record_output=images.json; fi
    operation_begin --exclusive "$checkout_root" "$record_operation" package "$record_output"
    package_root=$checkout_root package_pool=$wheel_pool
    package_run=$operation_record_run
    package_stage=$package_run/inputs
    cd -- "$checkout_root"
    operation_call 'package source verification' 30 stdio python3 -I -S -B \
        "$package_tools/../acquisition_tool/source_update.py" verify --source-dir "$package_tools/.." \
        > "$package_run/logs/source-verification.log" 2>&1
    for selection_argument in "$@"; do
        if [[ $selection_argument == --profile || $selection_argument == --profile=* ]]; then
            package_project declaration "$checkout_root" "$package_run" "$package_action"
            operation_call 'package target declaration' 30 stdio "${engine[@]}" compose \
                --project-directory "$checkout_root" --env-file /dev/null \
                -f "$package_stage/declaration/compose/images.yaml" config --no-path-resolution --format json \
                > "$package_stage/compose.json" 2> "$package_run/logs/declaration.log"
            break
        fi
    done
    package_project select "$checkout_root" "$package_run" "$@"
    package_project capture "$checkout_root" "$package_run" "$wheel_pool" "$package_action"
    if [[ $package_action == apply ]]; then return; fi
    read -r package_base < "$package_stage/base.txt"
    operation_metadata "$package_stage/base-observed" image inspect --format \
        '{"id":{{json .Id}},"os":{{json .Os}},"architecture":{{json .Architecture}}}' "$package_base"
    # Use the existing identity owner rather than guessing rootless UID 0.
    operation_host_identity "$(dirname -- "$package_tools")" "$package_base" python "$(id -u)" "$(id -g)"
    package_user=$operation_host_uid:$operation_host_gid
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
        operation_call --controller --acquisition-receipt "$package_run/logs/$label.retired" 'package acquisition' untimed stdio \
            bash "$package_tools/acquire.sh" "$NMR_SELECTED_DOCKER_ENDPOINT" "$image" "$package_route" \
            --retired-receipt "$package_run/logs/$label.retired" "${grants[@]}" --entrypoint python -- "$@" \
            > "$package_run/logs/$label.json" 2> "$package_run/logs/$label.log"
    else
        operation_run untimed --pull never --network none --user "$package_user" "${grants[@]}" \
            --entrypoint python "$image" "$@" \
            > "$package_run/logs/$label.json" 2> "$package_run/logs/$label.log"
    fi
}

package_check() {
    # Resolution, this check, and installation all use the captured Python base.
    package_worker offline "$package_base" false check -B /stage/wheelhouse.pyz check \
        --lock /stage/wheelhouse.lock --pool /pool
    cp -- "$package_run/logs/check.json" "$package_stage/checked.json"
}

package_resolver() {
    package_project resolver "$package_run"
    local resolver_source resolver_candidate
    read -r resolver_source < "$package_stage/resolver.txt"
    operation_metadata "$package_stage/resolver-observed" image inspect --format '{{.Id}}' "$resolver_source"
    operation_call --effect 'offline package resolver build' untimed stdio "${engine[@]}" buildx bake --builder default \
        -f "$package_stage/resolver-bake.json" resolver --allow "fs.read=$package_stage" \
        --load --metadata-file "$package_stage/scratch/resolver-result.json" \
        > "$package_run/logs/resolver-build.log" 2>&1
    package_project identity "$package_run" resolver resolver-result.json
    read -r resolver_candidate < "$package_stage/candidate.id"
    operation_metadata "$package_stage/resolver.image-id" image inspect --format '{{.Id}}' "$resolver_candidate"
    read -r package_resolver_image < "$package_stage/resolver.image-id"
    operation_effect_pending=false
}

package_apply() {
    local apply_status=0 observation_status=0
    operation_call --effect 'apply reviewed package lock' untimed stdio \
        python3 -I -S -B "$package_tools/image_build.py" apply "$package_root" "$package_run" "$@" || apply_status=$?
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
    local checkout_root=$1 engine_endpoint=$2 package_action=$3 wheel_pool=$4 selected_stage= package_index
    package_route=$5
    shift 5
    local -a selection_arguments=() upgrade_packages=() worker_arguments=() exact_packages=()
    while [[ $# -gt 0 ]]; do
        case $1 in
            --stage) selected_stage=$2; shift 2 ;;
            --upgrade-package) upgrade_packages+=("$2"); shift 2 ;;
            *) selection_arguments+=("$1"); shift ;;
        esac
    done
    case $package_action in prepare|stage|lock|apply|acquire|check|tool) ;; *) printf 'Unknown package operation: %s\n' "$package_action" >&2; exit 2 ;; esac
    if [[ $package_action != apply && -n $selected_stage ]]; then
        printf '%s\n' '--stage belongs only to apply.' >&2; exit 2
    fi
    if [[ ${#upgrade_packages[@]} != 0 && $package_action != lock && $package_action != stage ]]; then
        printf '%s\n' '--upgrade-package belongs only to lock or stage.' >&2; exit 2
    fi
    if [[ $package_action == apply && -z $selected_stage ]]; then
        printf '%s\n' 'Package apply requires --stage with the exact successful lock run basename.' >&2; exit 2
    fi
    package_begin "$package_action" "$checkout_root" "$engine_endpoint" "$wheel_pool" "${selection_arguments[@]}"
    case $package_action in
        tool)
            cp -- "$package_tools/../acquisition_tool/adapters/public_release.py" "$package_stage/public_release.py"
            package_worker online "$package_base" true tool -B /stage/public_release.py --declaration /stage/tool.json --pool /pool
            ;;
        apply) package_apply "$selected_stage" ;;
        stage|lock)
            package_resolver
            package_project arguments "$package_run" "$package_action" "${upgrade_packages[@]}"
            mapfile -d '' -t worker_arguments < "$package_stage/command.argv"
            package_worker online "$package_resolver_image" false lock -B /stage/wheelhouse.pyz "${worker_arguments[@]}"
            package_project resolved "$package_run"
            if [[ $package_action == lock ]]; then package_apply; fi
            ;;
        prepare)
            package_project arguments "$package_run" prepare
            mapfile -d '' -t exact_packages < "$package_stage/packages.argv"
            for package_index in "${!exact_packages[@]}"; do
                mapfile -d '' -t worker_arguments < "$package_stage/command-$package_index.argv"
                package_worker online "$package_base" true "prepare-$package_index" -B /stage/wheelhouse.pyz "${worker_arguments[@]}"
            done
            ;;
        acquire)
            package_worker online "$package_base" true acquire -B /stage/wheelhouse.pyz acquire --lock /stage/wheelhouse.lock --pool /pool
            package_check
            ;;
        check) package_check ;;
    esac
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then package_main "$@"; fi
