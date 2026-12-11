#!/usr/bin/env bash
# SDK artifact recipe, using the same prepared environments and execution owner
# as provider callers. This file is also sourced by release publication so its
# build and qualification phases remain inside that one caller's lifetime.
#
# Read explicit product/test selections before starting an operation.
# Capture committed source and the exact prepared environment records once.
# Build only the candidate package inside the backend environment.
# Run installed suites in their independently prepared native/API/test roles.
# Seal release hashes only after every required owned worker has settled.
# Leave worker cleanup, logging and outcome publication to the shared owner.
sdk_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd -P)
sdk_tools=$HUB_RELEASE_ROOT/tools

sdk_environment() {
    local role=$1 image_identifier
    operation_call 'capture prepared environment' 30 stdio python3 -I -S -B \
        "$HUB_RELEASE_ROOT/hub/image_build.py" snapshot "$sdk_root" "$operation_record_run" \
        build "$role" "$NMR_SELECTED_DOCKER_ENDPOINT" inputs "environments/$role" \
        checked.json package.json wheelhouse.lock image.id
    read -r image_identifier < "$sdk_environments/$role/image.id"
    sdk_images[$role]=$image_identifier
    operation_metadata "$operation_record_run/inputs/$role.image" image inspect --format '{{.Id}}' "${sdk_images[$role]}"
    cmp -s "$operation_record_run/inputs/$role.image" "$sdk_environments/$role/image.id"
}

sdk_begin() {
    local purpose=$1 product=$2 profile=$3
    shift 3
    source "$sdk_tools/operator.sh" "$sdk_root"
    wheelhouse_directory=
    local role
    for role in "$@"; do
        if [[ $role == acquisition-bootstrap ]]; then
            select_wheelhouse
            require_wheelhouse_pool
        fi
    done
    source "$sdk_tools/docker_context.sh"
    select_docker_context
    source "$sdk_tools/container_operation.sh"
    operation_begin --exclusive "$sdk_root" "$purpose" "$profile" result.json
    sdk_product=$product
    sdk_revision=$operation_source_revision
    sdk_source=$operation_record_run/inputs/repository
    sdk_environments=$operation_record_run/inputs/environments
    sdk_proof=$operation_record_run/outputs/proof
    mkdir -p -- "$sdk_environments" "$sdk_proof"
    local -a source_selection=(.)
    # Development tests capture the editable checkout; release artifacts capture
    # committed source. Both use the common source owner and retain its identity.
    if "${sdk_capture_editable-false}"; then source_selection=(); fi
    operation_call 'capture SDK source' 30 stdio python3 -I -S -B \
        "$HUB_RELEASE_ROOT/hub/image_build.py" source "$sdk_root" "$operation_record_run" "${source_selection[@]}"
    operation_call 'admit dependency intent views' 30 stdio python3 -I -S -B \
        "$sdk_source/packages/provider-core/sdk_build/refresh_locks.py" \
        --source "$sdk_source" --output "$sdk_source/requirements" --check
    declare -gA sdk_images=()
    for role in "$@"; do sdk_environment "$role"; done
    operation_call 'bind prepared environments to SDK source' 30 stdio python3 -I -S -B \
        "$sdk_source/packages/provider-core/sdk_build/refresh_locks.py" \
        --source "$sdk_source" --selections "$sdk_environments" --output "$sdk_environments/evidence.json"
    if [[ $product == nmr-diagnostics ]]; then
        operation_call 'render diagnostics runtime declaration' 30 stdio "${engine[@]}" compose \
            --project-directory "$sdk_source" --env-file /dev/null -f "$sdk_source/compose/images.yaml" \
            config --format json > "$operation_record_run/inputs/images.json"
        local runtime_reference
        runtime_reference=$(python3 -I -S -B -c 'import json,sys; print(json.load(open(sys.argv[1]))["services"]["diagnostics-runtime"]["image"])' "$operation_record_run/inputs/images.json")
        sdk_images[diagnostics-runtime]=$(python3 -I -S -B "$HUB_RELEASE_ROOT/hub/image_build.py" acquired-image \
            "$sdk_root" "$NMR_SELECTED_DOCKER_ENDPOINT" "$runtime_reference")
    fi
    sdk_test_workers=${TEST_WORKERS_INPUT-4}
    case $sdk_test_workers in 1|2|3|4) ;; *) printf '%s\n' 'TEST_WORKERS must be 1 through 4.' >&2; return 2;; esac
    source "$sdk_root/operations/testing/privacy.sh"
}

sdk_worker() {
    local role=$1
    shift
    operation_host_identity "$operation_record_run/inputs/hub" "${sdk_images[$role]}" /usr/local/bin/python "$(id -u)" "$(id -g)" || return "$?"
    local artifact_mount="type=bind,src=$sdk_artifacts,dst=/artifacts"
    if "${sdk_artifacts_readonly-false}"; then artifact_mount+=,readonly; fi
    local -a bootstrap_grant=()
    if [[ -n $wheelhouse_directory ]]; then
        bootstrap_grant=(--mount "type=bind,src=$wheelhouse_directory,dst=/bootstrap-wheels,readonly")
    fi
    # SDK tests exercise the runner captured with their source.
    # Socket-group proofs require a nonzero primary GID even on rootless engines.
    # The mapped host GID remains supplementary so retained output stays writable.
    operation_run untimed --pull never --network none --read-only --init \
        --user "$operation_host_uid:1" --group-add "$operation_host_gid" \
        --cap-drop ALL --security-opt no-new-privileges:true \
        --cpus "$sdk_test_workers" --memory 1g --memory-swap 1g --pids-limit 128 \
        --tmpfs /tmp:rw,nosuid,nodev,noexec,size=256m \
        --tmpfs /runtime:rw,nosuid,nodev,exec,size=256m,mode=1777 \
        --workdir /workspace --env NMR_PROVIDER_TOOLS_IN_CONTAINER=1 --env PROVIDER_CORE_IN_CONTAINER=1 \
        --env PYTHONDONTWRITEBYTECODE=1 --env "PRIVACY_TESTS=$privacy_tests" \
        --env "PROVIDER_CORE_TEST_WORKERS=$sdk_test_workers" \
        --env "PROVIDER_CORE_FUZZ_PROFILE=${sdk_fuzz_profile-default}" \
        --env PYTHONPATH=/workspace:/workspace/packages/provider-core:/workspace/packages/acquisition/build:/workspace/packages/type-requirements/src \
        --mount "type=bind,src=$sdk_source,dst=/workspace,readonly" \
        --mount "type=bind,src=$sdk_source/packages/$sdk_product,dst=/package,readonly" \
        --mount "type=bind,src=$sdk_source/examples,dst=/examples,readonly" \
        --mount "type=bind,src=$sdk_source/mocks,dst=/mocks,readonly" \
        --mount "type=bind,src=$sdk_source/host/hub/test_suite.py,dst=/shared-test-suite.py,readonly" \
        --mount "type=bind,src=$sdk_environments,dst=/environments,readonly" \
        "${bootstrap_grant[@]}" \
        --mount "$artifact_mount" \
        --mount "type=bind,src=$sdk_proof,dst=/proof" \
        --entrypoint python "${sdk_images[$role]}" -B "$@"
}

sdk_build_artifacts() {
    local artifact_phase=${1-release}
    local -a bootstrap_arguments=()
    if [[ $artifact_phase == release ]]; then
        bootstrap_arguments=(--bootstrap-selection /environments/acquisition-bootstrap/checked.json --bootstrap-wheels /bootstrap-wheels)
    fi
    sdk_artifacts_readonly=false
    if [[ $sdk_product == nmr-diagnostics ]]; then
        sdk_worker diagnostics-backend -m sdk_build.diagnostics_release build \
            --source /package --output /artifacts --revision "$sdk_revision" \
            --builder-python /usr/local/bin/python --environment-evidence /environments/evidence.json
    else
        sdk_worker backend -m sdk_build.core_environment "$artifact_phase" \
            --source /package --output /artifacts --revision "$sdk_revision" \
            --builder-python /usr/local/bin/python --environment-evidence /environments/evidence.json \
            "${bootstrap_arguments[@]}"
    fi
}

sdk_qualify_artifacts() {
    sdk_artifacts_readonly=true
    if [[ $sdk_product == nmr-diagnostics ]]; then
        sdk_worker diagnostics-backend -m sdk_build.diagnostics_release artifacts \
            --source /package --output /artifacts --revision "$sdk_revision" --proof /proof/artifacts \
            --builder-python /usr/local/bin/python --environment-evidence /environments/evidence.json || return "$?"
        sdk_worker diagnostics-runtime -m sdk_build.diagnostics_release installed \
            --source /package --output /artifacts --proof /proof/artifacts --prepared-python /usr/local/bin/python --runtime-root /runtime/proof || return "$?"
        sdk_worker diagnostics-backend -m sdk_build.diagnostics_release seal --output /artifacts --proof /proof/artifacts || return "$?"
        return
    fi
    sdk_worker backend -m operations.release.qualify artifacts \
        --artifacts /artifacts --revision "$sdk_revision" --output /proof/artifacts \
        --builder-python /usr/local/bin/python --environment-evidence /environments/evidence.json \
        --bootstrap-selection /environments/acquisition-bootstrap/checked.json --bootstrap-wheels /bootstrap-wheels || return "$?"
    local candidate role candidate_role
    for candidate_role in original:qualification original:api rebuilt:api original:native; do
        candidate=${candidate_role%:*} role=${candidate_role#*:}
        sdk_worker "$role" -m operations.release.qualify installed --artifacts /artifacts --proof /proof/artifacts \
            --candidate "$candidate" --role "$role" --prepared-python /usr/local/bin/python \
            --environment-evidence /environments/evidence.json --runtime-root /runtime/proof || return "$?"
    done
    sdk_worker backend -m operations.release.qualify seal --artifacts /artifacts --proof /proof/artifacts || return "$?"
}

sdk_private_directory() {
    local label=$1 directory=$2
    [[ -d $directory && ! -L $directory && $directory != / && ! $directory =~ [[:cntrl:],] \
        && $(realpath -e -- "$directory") == "$directory" && $(stat -c '%u:%a' -- "$directory") == "$(id -u):700" ]] || {
        printf '%s must be an existing canonical caller-owned mode-0700 directory without mount delimiters.\n' "$label" >&2
        return 2
    }
}

sdk_main() {
    set -euo pipefail
    local printing=false
    if [[ ${1-} == --print ]]; then printing=true; shift; fi
    [[ $# == 1 ]] || { printf '%s\n' 'Select one SDK artifact or test operation.' >&2; return 2; }
    local action=$1 product=provider-core git_variable pattern='test*.py' role
    if [[ ${PACKAGE_INPUT_ORIGIN-undefined} != undefined ]]; then
        [[ $PACKAGE_INPUT_ORIGIN == 'command line' && -v PACKAGE_INPUT ]] || {
            printf '%s\n' 'Supply PACKAGE on the Make command line.' >&2; return 2;
        }
        product=$PACKAGE_INPUT
    fi
    for git_variable in ${!GIT_@}; do unset "$git_variable"; done
    case $product in provider-core|nmr-diagnostics) ;; *) return 2;; esac
    case $action in build|package|unit|native|contract|integration|integration/delivery|fuzz) ;; *) return 2;; esac
    [[ $product == provider-core || $action == build || $action == package ]] || return 2
    if "$printing"; then
        printf 'SDK %s/%s: captured source, prepared complete environments, owned workers and retained results.\n' "$product" "$action"
        return
    fi
    if [[ ${TEST_PATTERN_INPUT_ORIGIN-} == 'command line' ]]; then
        [[ $action =~ ^(unit|native|contract|integration)$ && ${TEST_PATTERN_INPUT-} =~ ^test_[A-Za-z0-9_]+\.py$ ]] || return 2
        pattern=$TEST_PATTERN_INPUT
    fi
    sdk_fuzz_profile=default
    if [[ ${FUZZ_PROFILE_INPUT_ORIGIN-} == 'command line' ]]; then
        [[ $action == fuzz && ${FUZZ_PROFILE_INPUT-} =~ ^(default|extended)$ ]] || return 2
        sdk_fuzz_profile=$FUZZ_PROFILE_INPUT
    fi
    sdk_capture_editable=true
    if [[ $action == build || $action == package ]]; then
        sdk_capture_editable=false
        [[ -z $(git -C "$sdk_root" status --porcelain) ]] || {
            printf '%s\n' 'Commit SDK source before preparing or qualifying release artifacts.' >&2; return 2;
        }
    fi
    local -a roles=(backend native api)
    if [[ $action == build || $action == package ]]; then roles+=(acquisition-bootstrap); fi
    if [[ $action != build ]]; then roles+=(qualification); fi
    if [[ $product == nmr-diagnostics ]]; then roles=(diagnostics-backend); fi
    if [[ $action == build || $action == package ]]; then
        sdk_begin "sdk-$action" "$product" "$product" "${roles[@]}"
    else
        sdk_begin test "$product" "$product/$action" "${roles[@]}"
    fi
    sdk_artifacts=$operation_record_run/outputs/artifacts
    if [[ $action == build || $action == package ]]; then
        local selected_path
        if [[ $action == build ]]; then
            [[ ${OUTPUT_INPUT_ORIGIN-} == 'command line' ]] || return 2
            selected_path=${OUTPUT_INPUT-}
        else
            [[ ${ARTIFACTS_INPUT_ORIGIN-} == 'command line' ]] || return 2
            selected_path=${ARTIFACTS_INPUT-}
        fi
        sdk_private_directory "$action" "$selected_path"
        sdk_artifacts=$selected_path
    else
        mkdir -m 700 -- "$sdk_artifacts"
    fi
    if [[ $action == package ]]; then sdk_qualify_artifacts; return; fi
    [[ -z $(find "$sdk_artifacts" -mindepth 1 -maxdepth 1 -print -quit) ]] || {
        printf '%s\n' 'Candidate artifact output must be empty; preserve previous evidence.' >&2; return 2;
    }
    if [[ $action == build ]]; then sdk_build_artifacts; else sdk_build_artifacts build; fi
    sdk_artifacts_readonly=true
    [[ $action != build ]] || return
    local -a wheels=("$sdk_artifacts"/provider_core-*-py3-none-any.whl)
    [[ ${#wheels[@]} == 1 && -f ${wheels[0]} ]] || return 2
    case $action in native) role=native;; contract) role=api;; *) role=qualification;; esac
    sdk_worker "$role" -m sdk_build.provider_core_tests "$action" --pattern "$pattern" \
        --source /package --wheel "/artifacts/${wheels[0]##*/}" --role "$role" \
        --prepared-python /usr/local/bin/python --builder-python /usr/local/bin/python \
        --environment-evidence /environments/evidence.json --runtime-root /runtime/test
    # Full unit acceptance also checks the intentionally smaller native graph.
    if [[ $action == unit && $pattern == 'test*.py' ]]; then
        sdk_worker native -m sdk_build.provider_core_tests native --pattern 'test*.py' \
            --source /package --wheel "/artifacts/${wheels[0]##*/}" --role native \
            --prepared-python /usr/local/bin/python --builder-python /usr/local/bin/python \
            --environment-evidence /environments/evidence.json --runtime-root /runtime/test
    fi
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    sdk_main "$@"
fi
