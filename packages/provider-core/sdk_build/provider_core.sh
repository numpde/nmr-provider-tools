#!/usr/bin/env bash
# Explicit wheel acquisition, installed tests and committed-source package builds.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../../.." && pwd -P)
source "$root/operations/testing/privacy.sh"
printing=false
if [[ $# -gt 0 && $1 == --print ]]; then printing=true; shift; fi
if [[ $# != 1 ]]; then printf '%s\n' 'Supply one provider-core target from make help.' >&2; exit 2; fi
action=$1
release_package=provider-core
if [[ ${PACKAGE_INPUT_ORIGIN-undefined} != undefined ]]; then
    [[ $PACKAGE_INPUT_ORIGIN == 'command line' && -v PACKAGE_INPUT ]] || { printf '%s\n' 'Supply PACKAGE on the Make command line.' >&2; exit 2; }
    release_package=$PACKAGE_INPUT
fi
case $release_package in provider-core) ;; nmr-diagnostics)
    [[ $action == build || $action == package ]] || { printf '%s\n' 'PACKAGE=nmr-diagnostics selects release build or qualification.' >&2; exit 2; } ;;
    *) printf '%s\n' 'PACKAGE must be provider-core or nmr-diagnostics.' >&2; exit 2 ;;
esac
test_workers=${TEST_WORKERS_INPUT-1}
case "$test_workers" in 1|2|3|4) ;; *) printf '%s\n' 'TEST_WORKERS must be 1 through 4.' >&2; exit 2 ;; esac
case "$action" in download|check|unit|native|contract|integration|integration/delivery|fuzz|build|package) ;;
    *) printf 'Cannot select provider-core operation %q. Use make help.\n' "$action" >&2; exit 2 ;;
esac
worker_cpus=2
if [[ $action == unit || $action == package ]] && (( test_workers > worker_cpus )); then
    worker_cpus=$test_workers
fi
# Only an explicit single test filename may narrow the installed suites.
selected_pattern='test*.py'
if [[ -v TEST_PATTERN_INPUT_ORIGIN && $TEST_PATTERN_INPUT_ORIGIN == 'command line' ]]; then
    case $action in unit|native|contract|integration) ;;
        *) printf '%s\n' 'TEST_PATTERN is accepted only by unit, native, contract or integration provider-core tests.' >&2; exit 2 ;;
    esac
    if [[ ! -v TEST_PATTERN_INPUT || ! $TEST_PATTERN_INPUT =~ ^test_[A-Za-z0-9_]+\.py$ ]]; then
        printf '%s\n' 'Cannot select provider-core test: TEST_PATTERN must be one test_<name>.py filename.' >&2
        exit 2
    fi
    selected_pattern=$TEST_PATTERN_INPUT
fi
# Keep campaign selection explicit and confined to the fuzz target.
fuzz_environment=()
if [[ -v FUZZ_PROFILE_INPUT_ORIGIN && $FUZZ_PROFILE_INPUT_ORIGIN == 'command line' ]]; then
    if [[ $action != fuzz ]]; then
        printf '%s\n' 'FUZZ_PROFILE is accepted only by tests/fuzz/provider-core.' >&2
        exit 2
    fi
    case $FUZZ_PROFILE_INPUT in default|extended) ;;
        *) printf 'Cannot select provider-core fuzz profile %q: use default or extended.\n' "$FUZZ_PROFILE_INPUT" >&2; exit 2 ;;
    esac
    fuzz_environment=(--env "PROVIDER_CORE_FUZZ_PROFILE=$FUZZ_PROFILE_INPUT")
fi
source "$root/operations/docker/base_image.sh"
arguments=()
source "$root/operations/checker/image_identity.sh"
tool_image=$(checker_image_tag checker "$(checker_fingerprint checker)")
source "$root/host/tools/wheelhouse_path.sh"
select_wheelhouse
uid=$(id -u)
gid=$(id -g)
if [[ $uid == 0 || $gid == 0 || $root =~ [[:cntrl:],] ]]; then
    printf '%s\n' 'Cannot mount provider-core inputs: use a nonzero UID/GID and repository path without control characters or commas.' >&2
    exit 2
fi
worker_identity=()
if [[ $action != download ]]; then worker_identity=(--user "$uid:$gid"); fi
worker=(--pull never --read-only "${worker_identity[@]}" --cap-drop ALL --security-opt no-new-privileges:true
    --cpus "$worker_cpus" --memory 1g --memory-swap 1g --pids-limit 128
    --tmpfs /tmp:rw,nosuid,nodev,noexec,size=256m --workdir /workspace
    --env NMR_PROVIDER_TOOLS_IN_CONTAINER=1 --env PROVIDER_CORE_IN_CONTAINER=1
    --env "PRIVACY_TESTS=$privacy_tests"
    --env "PROVIDER_CORE_TEST_WORKERS=$test_workers"
    --env PYTHONDONTWRITEBYTECODE=1 --env PYTHONPATH=/workspace:/workspace/packages/acquisition/build:/workspace/packages/type-requirements/src
    --mount "type=bind,src=$root/tools,dst=/workspace/tools,readonly"
    --mount "type=bind,src=$root/host/tools/test_suite.py,dst=/shared-test-suite.py,readonly"
    --mount "type=bind,src=$root/packages/provider-core/sdk_build,dst=/workspace/sdk_build,readonly"
    --mount "type=bind,src=$root/packages/acquisition,dst=/workspace/packages/acquisition,readonly"
    --mount "type=bind,src=$root/packages/type-requirements,dst=/workspace/packages/type-requirements,readonly"
)
worker+=(
    --mount "type=bind,src=$root/requirements/provider-core.lock,dst=/core-runtime.lock,readonly"
    --mount "type=bind,src=$root/requirements/provider-core-build.lock,dst=/core-build.lock,readonly"
    --mount "type=bind,src=$root/packages/provider-core/tests/requirements.lock,dst=/core-test.lock,readonly"
    --mount "type=bind,src=$root/requirements/acquisition-bootstrap.pylock.toml,dst=/acquisition-bootstrap.pylock.toml,readonly")
if [[ $action == download || $action == check ]]; then
    worker+=(--mount "type=bind,src=$root/packages/provider-core/pyproject.toml,dst=/sdk-project.toml,readonly")
fi
if [[ $action == download ]]; then
    if ! "$printing"; then mkdir -p -- "$wheelhouse_directory"; fi
    network=(bash "$root/operations/docker/docker.sh")
    if "$printing"; then network+=(--print); fi
    if ! "$printing"; then
        source "$root/operations/docker/sdk_operation.sh"
        sdk_operation_begin
        checker_admit_tools
        tool_image=$checker_image
        operation_host_identity "$root/bootstrap/acquisition" "$tool_image" /usr/local/bin/python3 "$uid" "$gid" || exit "$?"
        mkdir -- "$operation_directory/locks"
        cp -- "$root/requirements/provider-core.lock" "$operation_directory/locks/core-runtime.lock"
        cp -- "$root/requirements/provider-core-build.lock" "$operation_directory/locks/core-build.lock"
        cp -- "$root/packages/provider-core/tests/requirements.lock" "$operation_directory/locks/core-test.lock"
        cp -- "$root/requirements/acquisition-bootstrap.pylock.toml" "$operation_directory/locks/acquisition-bootstrap.pylock.toml"
        cp -- "$root/packages/provider-core/pyproject.toml" "$operation_directory/locks/sdk-project.toml"
        for index in "${!worker[@]}"; do
            case ${worker[index]} in
                "type=bind,src=$root/packages/provider-core/pyproject.toml,dst=/sdk-project.toml,readonly")
                    worker[index]="type=bind,src=$operation_directory/locks/sdk-project.toml,dst=/sdk-project.toml,readonly" ;;
                "type=bind,src=$root/requirements/provider-core.lock,dst=/core-runtime.lock,readonly")
                    worker[index]="type=bind,src=$operation_directory/locks/core-runtime.lock,dst=/core-runtime.lock,readonly" ;;
                "type=bind,src=$root/requirements/provider-core-build.lock,dst=/core-build.lock,readonly")
                    worker[index]="type=bind,src=$operation_directory/locks/core-build.lock,dst=/core-build.lock,readonly" ;;
                "type=bind,src=$root/packages/provider-core/tests/requirements.lock,dst=/core-test.lock,readonly")
                    worker[index]="type=bind,src=$operation_directory/locks/core-test.lock,dst=/core-test.lock,readonly" ;;
                "type=bind,src=$root/requirements/acquisition-bootstrap.pylock.toml,dst=/acquisition-bootstrap.pylock.toml,readonly")
                    worker[index]="type=bind,src=$operation_directory/locks/acquisition-bootstrap.pylock.toml,dst=/acquisition-bootstrap.pylock.toml,readonly" ;;
            esac
        done
    fi
    acquisition_receipt_options=()
    if ! "$printing"; then
        operation_reserve_acquisition_receipt
        acquisition_receipt_options=(--retired-receipt "$operation_acquisition_receipt")
    fi
    "${network[@]}" run --image "$tool_image" "${acquisition_receipt_options[@]}" -- "${worker[@]}" --mount "type=bind,src=$wheelhouse_directory,dst=/wheelhouse" \
        --entrypoint python3 -- -B -m sdk_build.provider_core_acquire
    if ! "$printing"; then
        operation_run 120 "${worker[@]}" --network none --user "$operation_host_uid:$operation_host_gid" \
            --mount "type=bind,src=$wheelhouse_directory,dst=/wheelhouse,readonly" \
            --entrypoint python3 "$tool_image" -B -m sdk_build.provider_core_acquire verify > /dev/null
        docker_inspect_container_state "$operation_directory/final-check-exit" "$operation_container"
        docker_container_state_matches "$operation_directory/final-check-exit" false 0 || {
            operation_diagnostic+=$'Cannot confirm dependency acquisition: the final pool check did not retire successfully.\n'; exit 2;
        }
    fi
    exit
fi
require_wheelhouse_pool
case "$action" in
    check)
        arguments=("${worker[@]}" --network none --mount "type=bind,src=$wheelhouse_directory,dst=/wheelhouse,readonly"
            --entrypoint python3 "$tool_image" -B -m sdk_build.provider_core_acquire verify)
        budget=60
        ;;
    unit|native|contract|integration|integration/delivery|fuzz)
        # The installed cryptography extension requires executable mappings.
        # Only /runtime has that grant; build scratch remains noexec under /tmp.
        pattern=$selected_pattern
        worker+=("${fuzz_environment[@]}")
        if [[ $action == fuzz ]]; then
            pattern='test_fuzz*.py'
        fi
        example_mount=()
        if [[ $action == integration ]]; then
            example_mount=(
                --mount "type=bind,src=$root/examples,dst=/examples,readonly"
                --mount "type=bind,src=$root/mocks,dst=/mocks,readonly"
            )
        fi
        arguments=("${worker[@]}" --network none --init --tmpfs /runtime:rw,nosuid,nodev,exec,size=256m,mode=1777
            --mount "type=bind,src=$root/packages/provider-core,dst=/package,readonly"
            "${example_mount[@]}"
            --mount "type=bind,src=$wheelhouse_directory,dst=/wheelhouse,readonly"
            --entrypoint python3 "$tool_image" -B -m sdk_build.provider_core_tests "$action" --pattern "$pattern")
        budget=untimed
        ;;
    package)
        if [[ ! -v ARTIFACTS_INPUT_ORIGIN || $ARTIFACTS_INPUT_ORIGIN != 'command line' || ! -v ARTIFACTS_INPUT || -z $ARTIFACTS_INPUT || -L $ARTIFACTS_INPUT ]]; then
            printf '%s\n' 'Cannot qualify release artifacts: select ARTIFACTS as an existing owned directory on the Make command line.' >&2
            exit 2
        fi
        if ! IFS= read -r -d '' artifacts < <(realpath -ze -- "$ARTIFACTS_INPUT"); then
            printf '%s\n' 'Cannot resolve release ARTIFACTS: the selected directory must already exist.' >&2
            exit 2
        fi
        if [[ $artifacts == / || $artifacts =~ [[:cntrl:],] || ! -d $artifacts || $(stat -c %u -- "$artifacts") != "$uid" ]]; then
            printf '%s\n' 'Cannot grant release ARTIFACTS: select a caller-owned directory below the filesystem root without mount delimiters.' >&2
            exit 2
        fi
        revision=$(git -C "$root" rev-parse HEAD)
        arguments=("${worker[@]}" --network none --init --tmpfs /runtime:rw,nosuid,nodev,exec,size=256m,mode=1777
            --mount "type=bind,src=$artifacts,dst=/artifacts,readonly"
            --mount "type=bind,src=$wheelhouse_directory,dst=/wheelhouse,readonly"
            --mount "type=bind,src=$root/containers,dst=/workspace/containers,readonly"
            --mount "type=bind,src=$root/host,dst=/workspace/host,readonly"
            --mount "type=bind,src=$root/operations,dst=/workspace/operations,readonly"
            --mount "type=bind,src=$root/tests/acquisition_network,dst=/workspace/tests/acquisition_network,readonly"
            --mount "type=bind,src=$root/requirements/installer-release.json,dst=/workspace/requirements/installer-release.json,readonly"
            --mount "type=bind,src=$root/requirements/provider-core-build.lock,dst=/workspace/requirements/provider-core-build.lock,readonly"
            --entrypoint python3 "$tool_image" -B -m operations.release.qualify --artifacts /artifacts --revision "$revision")
        budget=untimed
        if [[ $release_package == nmr-diagnostics ]]; then
            arguments=("${worker[@]}" --network none --init --tmpfs /runtime:rw,nosuid,nodev,exec,size=256m,mode=1777
                --mount "type=bind,src=$artifacts,dst=/artifacts,readonly"
                --mount "type=bind,src=$wheelhouse_directory,dst=/wheelhouse,readonly"
                --mount "type=bind,src=$root/packages/nmr-diagnostics,dst=/package,readonly"
                --mount "type=bind,src=$root/operations,dst=/workspace/operations,readonly"
                --entrypoint python3 "$tool_image" -B -m sdk_build.diagnostics_release qualify
                --pool /wheelhouse --source /package --build-lock /core-build.lock --output /artifacts --revision "$revision")
        fi
        ;;
    build)
        if "$printing"; then printf '%s\n' 'Package build captures clean committed HEAD before dispatch; use make package/build WHEELHOUSE=... .'; exit; fi
        if checkout_status=$(git -C "$root" status --porcelain); then :; else
            printf '%s\n' 'Cannot build a release: Git checkout status could not be inspected; no clean-source claim was established.' >&2
            exit 2
        fi
        if [[ -n $checkout_status ]]; then
            printf '%s\n' 'Cannot build a release: commit or remove pending checkout changes before capturing HEAD.' >&2
            exit 2
        fi
        revision=$(git -C "$root" rev-parse HEAD)
        if [[ ! -v OUTPUT_INPUT_ORIGIN || $OUTPUT_INPUT_ORIGIN != 'command line' || ! -v OUTPUT_INPUT || -z $OUTPUT_INPUT || -L $OUTPUT_INPUT ]]; then
            printf '%s\n' 'Cannot build release artifacts: select OUTPUT as an existing empty owned directory on the Make command line.' >&2
            exit 2
        fi
        if ! IFS= read -r -d '' release_output < <(realpath -ze -- "$OUTPUT_INPUT"); then
            printf '%s\n' 'Cannot resolve release OUTPUT: the selected directory must already exist.' >&2
            exit 2
        fi
        if [[ $release_output == / || $release_output =~ [[:cntrl:],] || ! -d $release_output \
            || $(stat -c %u -- "$release_output") != "$uid" || $(stat -c %a -- "$release_output") != 700 \
            || -n $(find "$release_output" -mindepth 1 -maxdepth 1 -print -quit) ]]; then
            printf '%s\n' 'Cannot grant release OUTPUT: select a private empty caller-owned mode 0700 directory below the filesystem root without mount delimiters.' >&2
            exit 2
        fi
        ;;
esac
source "$root/operations/docker/sdk_operation.sh"
if "$printing"; then
    if ! docker_client_prepare print; then printf '%s' "$docker_client_diagnostic" >&2; exit 2; fi
    printf '%q ' "${engine[@]}" create --label org.nmr-provider-tools.operation=PRINT --cidfile /tmp/nmr-provider-tools.PRINT/container.cid "${arguments[@]}"
    printf '\n'
    exit
fi
case "$action" in
    build|package) sdk_operation_begin "release-$action" "$release_package" ;;
    unit|native|contract|integration|integration/delivery|fuzz) sdk_operation_begin "provider-core-$action" ;;
    *) sdk_operation_begin ;;
esac
checker_admit_tools
for index in "${!arguments[@]}"; do
    if [[ ${arguments[index]} == "$tool_image" ]]; then arguments[index]=$checker_image; fi
done
tool_image=$checker_image
if [[ $action == build || $action == package ]]; then
    operation_host_identity "$root/bootstrap/acquisition" "$tool_image" /usr/local/bin/python3 "$uid" "$gid" || exit "$?"
    # The release qualification exercises actual socket groups, which must be
    # nonzero even when a rootless engine maps the caller's host GID to zero.
    if [[ $action == package ]]; then
        arguments[4]="$operation_host_uid:1"
        arguments=("${arguments[@]:0:5}" --group-add "$operation_host_gid" "${arguments[@]:5}")
    fi
fi
if [[ $action == package ]]; then
    mkdir -- "$operation_directory/source"
    operation_call 'committed qualification source capture' 30 stdio git -C "$root" -c tar.umask=0022 archive --format=tar \
        --output="$operation_directory/source.tar" "$revision" tools packages/provider-core/sdk_build packages/nmr-diagnostics packages/acquisition packages/type-requirements host operations containers requirements tests/acquisition_network
    tar --same-permissions -xf "$operation_directory/source.tar" -C "$operation_directory/source"
    for index in "${!arguments[@]}"; do
        case "${arguments[index]}" in
            "type=bind,src=$root/host/tools/test_suite.py,dst=/shared-test-suite.py,readonly")
                arguments[index]="type=bind,src=$operation_directory/source/host/tools/test_suite.py,dst=/shared-test-suite.py,readonly" ;;
            "type=bind,src=$root/packages/nmr-diagnostics,dst=/package,readonly")
                arguments[index]="type=bind,src=$operation_directory/source/packages/nmr-diagnostics,dst=/package,readonly" ;;
            "type=bind,src=$root/requirements/provider-core-build.lock,dst=/workspace/requirements/provider-core-build.lock,readonly")
                arguments[index]="type=bind,src=$operation_directory/source/requirements/provider-core-build.lock,dst=/workspace/requirements/provider-core-build.lock,readonly" ;;
            "type=bind,src=$root/requirements/installer-release.json,dst=/workspace/requirements/installer-release.json,readonly")
                arguments[index]="type=bind,src=$operation_directory/source/requirements/installer-release.json,dst=/workspace/requirements/installer-release.json,readonly" ;;
            "type=bind,src=$root/packages/provider-core/sdk_build,dst=/workspace/sdk_build,readonly")
                arguments[index]="type=bind,src=$operation_directory/source/packages/provider-core/sdk_build,dst=/workspace/sdk_build,readonly" ;;
            "type=bind,src=$root/tools,dst=/workspace/tools,readonly")
                arguments[index]="type=bind,src=$operation_directory/source/tools,dst=/workspace/tools,readonly" ;;
            "type=bind,src=$root/packages/acquisition,dst=/workspace/packages/acquisition,readonly")
                arguments[index]="type=bind,src=$operation_directory/source/packages/acquisition,dst=/workspace/packages/acquisition,readonly" ;;
            "type=bind,src=$root/packages/type-requirements,dst=/workspace/packages/type-requirements,readonly")
                arguments[index]="type=bind,src=$operation_directory/source/packages/type-requirements,dst=/workspace/packages/type-requirements,readonly" ;;
            "type=bind,src=$root/host,dst=/workspace/host,readonly")
                arguments[index]="type=bind,src=$operation_directory/source/host,dst=/workspace/host,readonly" ;;
            "type=bind,src=$root/operations,dst=/workspace/operations,readonly")
                arguments[index]="type=bind,src=$operation_directory/source/operations,dst=/workspace/operations,readonly" ;;
            "type=bind,src=$root/tests/acquisition_network,dst=/workspace/tests/acquisition_network,readonly")
                arguments[index]="type=bind,src=$operation_directory/source/tests/acquisition_network,dst=/workspace/tests/acquisition_network,readonly" ;;
            "type=bind,src=$root/containers,dst=/workspace/containers,readonly")
                arguments[index]="type=bind,src=$operation_directory/source/containers,dst=/workspace/containers,readonly" ;;
            "type=bind,src=$root/requirements/acquisition-bootstrap.pylock.toml,dst=/acquisition-bootstrap.pylock.toml,readonly")
                arguments[index]="type=bind,src=$operation_directory/source/requirements/acquisition-bootstrap.pylock.toml,dst=/acquisition-bootstrap.pylock.toml,readonly" ;;
            "type=bind,src=$root/requirements/provider-core.lock,dst=/core-runtime.lock,readonly")
                arguments[index]="type=bind,src=$operation_directory/source/requirements/provider-core.lock,dst=/core-runtime.lock,readonly" ;;
            "type=bind,src=$root/requirements/provider-core-build.lock,dst=/core-build.lock,readonly")
                arguments[index]="type=bind,src=$operation_directory/source/requirements/provider-core-build.lock,dst=/core-build.lock,readonly" ;;
        esac
    done
fi
if [[ $action == build ]]; then
    mkdir -- "$operation_directory/source"
    operation_call 'committed core source capture' 30 stdio git -C "$root" -c tar.umask=0022 archive --format=tar \
        --output="$operation_directory/source.tar" "$revision" packages/provider-core packages/nmr-diagnostics packages/acquisition packages/type-requirements requirements tools host operations containers
    tar --same-permissions -xf "$operation_directory/source.tar" -C "$operation_directory/source"
    # Keep build programs outside the package tree recorded in the release inventory
    mv -- "$operation_directory/source/packages/provider-core/sdk_build" "$operation_directory/sdk_build"
    arguments=(--pull never --network none --read-only --user "$operation_host_uid:$operation_host_gid" --cap-drop ALL --security-opt no-new-privileges:true
        --cpus 2 --memory 1g --memory-swap 1g --pids-limit 128 --tmpfs /tmp:rw,nosuid,nodev,noexec,size=256m
        --workdir /workspace --env NMR_PROVIDER_TOOLS_IN_CONTAINER=1 --env PROVIDER_CORE_IN_CONTAINER=1
        --env PYTHONDONTWRITEBYTECODE=1 --env PYTHONPATH=/workspace:/workspace/packages/acquisition/build:/workspace/packages/type-requirements/src
        --mount "type=bind,src=$operation_directory/source/tools,dst=/workspace/tools,readonly"
        --mount "type=bind,src=$operation_directory/sdk_build,dst=/workspace/sdk_build,readonly"
        --mount "type=bind,src=$operation_directory/source/packages/acquisition,dst=/workspace/packages/acquisition,readonly"
        --mount "type=bind,src=$operation_directory/source/packages/type-requirements,dst=/workspace/packages/type-requirements,readonly"
        --mount "type=bind,src=$operation_directory/source/host,dst=/workspace/host,readonly"
        --mount "type=bind,src=$operation_directory/source/operations,dst=/workspace/operations,readonly"
        --mount "type=bind,src=$operation_directory/source/containers,dst=/workspace/containers,readonly"
        --mount "type=bind,src=$operation_directory/source/packages/provider-core,dst=/package,readonly"
        --mount "type=bind,src=$operation_directory/source/requirements,dst=/requirements,readonly"
        --mount "type=bind,src=$operation_directory/source/requirements/installer-release.json,dst=/workspace/requirements/installer-release.json,readonly"
        --mount "type=bind,src=$release_output,dst=/output"
        --mount "type=bind,src=$wheelhouse_directory,dst=/wheelhouse,readonly"
        --entrypoint python3 "$tool_image" -B -m sdk_build.core_environment release --pool /wheelhouse
        --source /package --runtime-lock /requirements/provider-core.lock --build-lock /requirements/provider-core-build.lock
        --output /output --revision "$revision")
    budget=900
    if [[ $release_package == nmr-diagnostics ]]; then
        # Use the same captured source, offline backend and operation lifecycle;
        # the dependency-free contract has no API/native/acquisition closure.
        for index in "${!arguments[@]}"; do
            case ${arguments[index]} in
                "type=bind,src=$operation_directory/source/packages/provider-core,dst=/package,readonly")
                    arguments[index]="type=bind,src=$operation_directory/source/packages/nmr-diagnostics,dst=/package,readonly" ;;
                sdk_build.core_environment) arguments[index]=sdk_build.diagnostics_release ;;
                release) arguments[index]=build ;;
            esac
        done
        # The common builder deliberately has no runtime dependency lock.
        for index in "${!arguments[@]}"; do
            if [[ ${arguments[index]} == --runtime-lock ]]; then unset 'arguments[index]' 'arguments[index+1]'; break; fi
        done
        arguments=("${arguments[@]}")
    fi
fi
operation_run "$budget" "${arguments[@]}"
