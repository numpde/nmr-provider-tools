#!/usr/bin/env bash
# Run a declared offline suite within the common operation. Artifact recipes use
# the same phase while retaining their own domain admission under that lease.
test_tools=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)

test_capture() {
    # Domain fixtures reuse this capture/image admission before their own topology.
    local image_profile=$1 repository_root=$operation_project_root endpoint=$NMR_SELECTED_DOCKER_ENDPOINT
    local test_run=$operation_record_run test_image
    # Capture may run Git children. Let that existing synchronous tree finish on
    # cancellation; the controller then returns the signal before any test starts.
    operation_call --controller 'capture test source' untimed stdio \
        bash -c 'trap "" HUP INT TERM; umask 022; exec "$@"' bash \
        python3 -I -S -B "$test_tools/../hub/image_build.py" test-source \
        "$repository_root" "$test_run" \
        > "$test_run/logs/source-capture.log" 2>&1
    source "$test_tools/image_build.sh"
    image_current_inputs "$image_profile" "$test_run/inputs/repository"
    operation_call 'select test environment' 30 stdio python3 -I -S -B \
        "$test_tools/../hub/image_build.py" test-selection "$repository_root" "$test_run" "$image_profile" "$endpoint"
    if [[ -f $test_run/inputs/test-environment.profile ]]; then
        package_capture check "$test_run/inputs/repository" "$REPRO_WHEELHOUSE" --profile "$image_profile"
        image_environment "$image_profile"
        cp -- "$test_run/inputs/image.id" "$test_run/inputs/test-image.id"
    fi
    read -r test_image < "$test_run/inputs/test-image.id"
    operation_metadata "$test_run/inputs/test-image.json" image inspect --format \
        '{"id":{{json .Id}},"user":{{json (index .Config "User")}}}' "$test_image"
    operation_call 'admit observed test image' 30 stdio python3 -I -S -B \
        "$test_tools/../hub/image_build.py" test-image "$test_run"
}

test_render() {
    local suite=$1 declaration=$2 log=$3 run=$operation_record_run output=$operation_record_run/inputs/$4 status
    shift 4
    operation_call 'render test declaration' 30 stdio "${engine[@]}" compose --env-file /dev/null \
        --project-directory "$TEST_CHECKOUT" -f "$declaration" config --format json "$@" \
        > "$output.partial" 2> "$run/logs/$log" || {
            status=$?
            printf -v operation_diagnostic '%sCannot render TEST_SUITE=%q. Check the required inputs in compose/test.yml and see logs/%s (status %s).\n' \
                "$operation_diagnostic" "$suite" "$log" "$status"
            # Only translate this known public Make input. Raw Compose errors
            # may include expanded host values and stay in the private log.
            if [[ -z ${REPRO_WHEELHOUSE-} ]] && grep -Fq 'required variable REPRO_WHEELHOUSE' "$run/logs/$log"; then
                operation_diagnostic+=$'Supply WHEELHOUSE=/absolute/cache/path on the make command line for this suite.\n'
            fi
            return "$status"
        }
    mv -- "$output.partial" "$output"
}

test_worker() {
    [[ $# == 4 ]] || { printf '%s\n' 'Supply PROFILE SUITE PATTERN WORKERS to the shared test phase.' >&2; return 2; }
    local image_profile=$1 suite=$2 pattern=$3 workers=$4
    local test_run=$operation_record_run test_image volume
    local -a identity=() options=() grants=() application=() volumes=()
    case $workers in 1|2|3|4) ;; *) printf '%s\n' 'TEST_WORKERS must be 1 through 4.' >&2; return 2 ;; esac
    test_capture "$image_profile"
    read -r test_image < "$test_run/inputs/test-image.id"
    export TEST_CHECKOUT=$test_run/inputs/repository TEST_HUB=$test_run/inputs/hub TEST_IMAGE=$test_image
    export TEST_UID=0 TEST_GID=0 TEST_PATTERN=$pattern TEST_WORKERS=$workers
    local -a unexpanded=(--no-interpolate --no-path-resolution --no-normalize --no-env-resolution)
    test_render "$suite" "$TEST_CHECKOUT/compose/test.yml" suites.log test-declarations.json "${unexpanded[@]}"
    operation_call 'select test suite' 30 stdio python3 -I -S -B \
        "$test_tools/../hub/image_build.py" test-suite "$test_run" "$suite"
    test_render "$suite" "$test_run/inputs/test-suite.json" selected.log test-selected.json "${unexpanded[@]}"
    test_render "$suite" "$test_run/inputs/test-suite.json" identity-compose.log test-compose.json
    operation_call 'select test identity bootstrap' 30 stdio python3 -I -S -B \
        "$test_tools/../hub/image_build.py" test-identity "$test_run" "$suite"
    mapfile -d '' -t identity < "$test_run/inputs/test.identity"
    [[ ${#identity[@]} == 2 ]] || return 2
    operation_host_identity "$test_run/inputs/hub" "${identity[0]}" "${identity[1]}" "$(id -u)" "$(id -g)"
    export TEST_UID=$operation_host_uid TEST_GID=$operation_host_gid
    test_render "$suite" "$test_run/inputs/test-suite.json" compose.log test-compose.json
    operation_call 'project test grants' 30 stdio python3 -I -S -B \
        "$test_tools/../hub/image_build.py" test-arguments "$test_run" "$suite"
    mapfile -d '' -t options < "$test_run/inputs/test.options"
    mapfile -d '' -t grants < "$test_run/inputs/test.grants"
    mapfile -d '' -t application < "$test_run/inputs/test.application"
    mapfile -d '' -t volumes < "$test_run/inputs/test.volumes"
    for volume in "${volumes[@]}"; do
        operation_metadata "$test_run/inputs/volume.json" volume inspect --format '{{json .Name}}' "$volume"
    done
    # The shared projector emits a numeric container user. The service owns all
    # other grants; the suite engine is the one additional read-only code input.
    [[ ${options[0]} == --container-user && ${#options[@]} == 2 ]] || exit 2
    operation_run untimed --pull never --network none --user "${options[1]}" "${grants[@]}" \
        --mount "type=bind,src=$test_run/inputs/test_suite.py,dst=/shared-test-suite.py,readonly" \
        "$test_image" "${application[@]}"
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    set -euo pipefail
    umask 077
    if [[ ${1-} == --host ]]; then
        shift
        [[ $# == 4 ]] || { printf '%s\n' 'Usage: test.sh --host ROOT TEST_DIRECTORY PATTERN WORKERS' >&2; exit 2; }
        repository_root=$1 test_directory=$2 pattern=$3 workers=$4
        case $workers in 1|2|3|4) ;; *) printf '%s\n' 'TEST_WORKERS must be 1 through 4.' >&2; exit 2 ;; esac
        source "$test_tools/container_operation.sh"
        operation_begin --host "$repository_root" test "$test_directory" tests.json
        operation_call --controller 'capture host tool tests' untimed stdio \
            bash -c 'trap "" HUP INT TERM; exec "$@"' bash \
            python3 -I -S -B "$test_tools/../hub/image_build.py" test-source "$repository_root" "$operation_record_run"
        source_directory=$operation_record_run/inputs/repository
        export TEST_HUB=$operation_record_run/inputs/hub
        operation_call 'host tool suite' untimed stdio bash -c '
            cd -- "$1"; shift
            exec "$@"
        ' bash "$source_directory" python3 -B "$operation_record_run/inputs/test_suite.py" \
            "$source_directory/$test_directory" --top-level "$source_directory" --pattern "$pattern" --workers "$workers" \
            > "$operation_record_run/logs/tests.log" 2>&1
        exit
    fi
    [[ $# == 6 ]] || { printf '%s\n' 'Usage: test.sh ROOT ENDPOINT PROFILE SUITE PATTERN WORKERS' >&2; exit 2; }
    export NMR_SELECTED_DOCKER_ENDPOINT=$2
    source "$test_tools/operator.sh" "$1"
    # Package-only tests publish an environment image. Direct consumers and
    # make test must acquire the same writer lease before capture.
    lease=()
    builds_environment=$(provider_declaration | python3 -I -S -B "$test_tools/../hub/image_build.py" test-pool-required "$3")
    if [[ $builds_environment == true ]]; then
        lease=(--exclusive)
        if [[ -z ${REPRO_WHEELHOUSE-} ]]; then REPRO_WHEELHOUSE=$(choose WHEELHOUSE); fi
    fi
    source "$test_tools/container_operation.sh"
    operation_begin "${lease[@]}" "$1" test "$3/$4" tests.json
    test_worker "$3" "$4" "$5" "$6"
fi
