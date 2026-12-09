#!/usr/bin/env bash
# This launcher grants the checker public source reads and disposable /tmp only.
set -euo pipefail

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
cd -- "$root"
source "$root/operations/testing/privacy.sh"
printing=0
if [[ $# -gt 0 && $1 == --print ]]; then
    printing=1
    shift
fi
if [[ $# != 1 ]]; then
    printf '%s\n' 'Cannot select repository checks: supply one maintained tests/repository target.' >&2
    exit 2
fi
pattern='test*.py'
diagnostics_selection=0
case "$1" in
    tests/repository/diagnostics) suite=tests/repository/quality; diagnostics_selection=1 ;;
    tests/unit/diagnostics) suite=packages/nmr-diagnostics/tests ;;
    tests/repository) suite=tests/repository ;;
    tests/repository/quality) suite=tests/repository/quality ;;
    tests/repository/quality/report) suite=tests/repository/quality ;;
    tests/repository/bytecode) suite=bytecode ;;
    tests/repository/provisioning) suite=tests/repository; pattern='test_checker*.py' ;;
    tests/repository/release) suite=release ;;
    tests/repository/installer) suite=installer ;;
    tests/repository/network) suite=network ;;
    tests/repository/network/identity) suite=network-identity ;;
    tests/acquisition/owner) suite=acquisition-owner ;;
    tests/acquisition/compose) suite=acquisition-compose ;;
    tests/repository/runtime) suite=tests/repository/test_container_port_runtime.py ;;
    *) printf 'Cannot select repository checks: unknown target %q. Use make help.\n' "$1" >&2; exit 2 ;;
esac
if [[ -v TEST_PATTERN_INPUT_ORIGIN && $TEST_PATTERN_INPUT_ORIGIN == 'command line' ]]; then
    if [[ $1 != tests/repository && $suite != tests/repository/quality && $1 != tests/unit/diagnostics ]]; then
        printf '%s\n' 'Cannot select repository test: TEST_PATTERN requires tests/repository or tests/repository/quality.' >&2
        exit 2
    fi
    if [[ ! -v TEST_PATTERN_INPUT || ! $TEST_PATTERN_INPUT =~ ^test_[A-Za-z0-9_]+\.py$ ]]; then
        printf '%s\n' 'Cannot select repository test: TEST_PATTERN must be one test_<name>.py filename.' >&2
        exit 2
    fi
    pattern=$TEST_PATTERN_INPUT
    if [[ -z $(find "$suite" -type f -name "$pattern" -print -quit) ]]; then
        printf 'Cannot select repository test %q: no matching test file exists in %s.\n' "$pattern" "$suite" >&2
        exit 2
    fi
fi
source "$root/operations/checker/source_selection.sh"
if [[ $root =~ [[:cntrl:],] ]]; then
    printf '%s\n' 'Cannot mount repository source: its physical path contains a control character or comma.' >&2
    exit 2
fi
uid=$(id -u)
gid=$(id -g)
if [[ $uid == 0 || $gid == 0 ]]; then
    printf '%s\n' 'Cannot start repository checks as UID or GID zero; use a non-root caller.' >&2
    exit 2
fi
source "$root/operations/checker/image_identity.sh"
# Preview is symbolic; only a real run selects and inspects a completed image.
image=PRINT
mounts=()
shopt -s dotglob nullglob
for entry in ./*; do
    name=${entry#./}
    case "$name" in .git|.agents|.codex|.aws|secrets|release-artifacts|tmp) continue ;; esac
    if [[ -L $entry || ! -f $entry && ! -d $entry || $name =~ [[:cntrl:],] ]]; then
        printf 'Cannot grant repository source %q: public entries must be regular files or directories with mountable names.\n' "$name" >&2
        exit 2
    fi
    mounts+=(--mount "type=bind,src=$root/$name,dst=/workspace/$name,readonly")
done

# The preview does not create files or contact an engine. The real invocation
# substitutes a private host snapshot of root names/types, without their contents.
metadata=/tmp/nmr-provider-tools-root-entries
shared=$HUB_RELEASE_ROOT/tools
test_hub=/captured-hub
source "$shared/container_operation.sh"
if [[ $printing == 1 ]]; then
    if ! docker_client_prepare print; then printf '%s' "$docker_client_diagnostic" >&2; exit 2; fi
else
    operation_begin "$root" test "$1" tests.json
    test_hub=$operation_record_run/inputs/hub
    checker_admit_tools
    image=$checker_image
    metadata=$operation_directory/root-entries
    find . -mindepth 1 -maxdepth 1 -printf '%y\t%f\0' > "$metadata"
    chmod 444 "$metadata"
fi
arguments=(--init --pull=never --network=none --read-only
    --cap-drop=ALL --security-opt=no-new-privileges
    --pids-limit=64 --memory=512m --memory-swap=512m --cpus=2
    --user "$uid:$gid" --tmpfs /tmp:rw,noexec,nosuid,nodev,size=67108864
    --workdir /workspace --env HOME=/tmp --env PYTHONDONTWRITEBYTECODE=1
    --env "PRIVACY_TESTS=$privacy_tests"
    --env PYTHONPATH=/workspace:/workspace/host:/workspace/packages/provider-core:/workspace/packages/acquisition:/workspace/packages/acquisition/build:/workspace/packages/type-requirements/src:/workspace/packages/nmr-diagnostics/src --env NMR_PROVIDER_TOOLS_IN_CONTAINER=1
    --env "NMR_PROVIDER_TOOLS_EXPECTED_UID=$uid" --env "NMR_PROVIDER_TOOLS_EXPECTED_GID=$gid"
    "${mounts[@]}"
    "${selection_mounts[@]}" "${selection_environment[@]}"
    --mount "type=bind,src=$metadata,dst=/repository-source-inventory/root-entries,readonly"
    --mount "type=bind,src=$test_hub/hub/test_suite.py,dst=/shared-test-suite.py,readonly"
    --entrypoint python3 "$image" -B -m)
if [[ $1 == tests/repository/quality/report ]]; then
    # HTML travels over stdout; the checker receives no writable host mount
    report_revision=PRINT
    report_context=PRINT
    if [[ $printing == 0 ]]; then
        report_revision=$(git describe --always --dirty)
        report_context=$DOCKER_CONTEXT_INPUT
    fi
    arguments=(--env "CHECK_REPORT_REVISION=$report_revision"
        --env "CHECK_REPORT_CONTEXT=$report_context" --env "CHECK_REPORT_PATTERN=$pattern"
        "${arguments[@]}" operations.checker.report)
else
    arguments+=(unittest)
fi
if [[ $diagnostics_selection == 1 && $pattern == 'test*.py' ]]; then
    arguments+=(tests.repository.quality.test_diagnostic_message_posture tests.repository.quality.test_debug_fstring_posture tests.repository.quality.test_diagnostic_flow_posture -v)
elif [[ $suite == release ]]; then
    arguments+=(tests.repository.test_publish tests.repository.test_package_artifacts tests.repository.test_acquisition_bundle tests.repository.test_acquisition_source_update tests.repository.test_host_workflows
                tests.repository.test_delivery_release
                tests.repository.test_provider_core_acquire tests.repository.test_provider_core_refresh -v)
elif [[ $suite == installer ]]; then
    arguments+=(tests.repository.test_installer_image tests.repository.test_checker_dependencies tests.repository.test_checker_provisioning -v)
elif [[ $suite == bytecode ]]; then
    arguments+=(tests.repository.quality.test_python_bytecode_posture -v)
elif [[ $suite == acquisition-compose ]]; then
    arguments+=(tests.repository.test_acquisition_scope.AcquisitionScopeTests.test_compose_workers_preserve_stdout_status_and_repeated_scope_calls
                tests.repository.test_acquisition_scope.AcquisitionScopeTests.test_compose_cleanup_failure_blocks_result_and_retirement
                tests.repository.test_acquisition_scope.AcquisitionScopeTests.test_compose_cancellation_runs_scope_teardown
                tests.repository.test_acquisition_bundle -v)
elif [[ $suite == acquisition-owner ]]; then
    arguments+=(tests.repository.test_acquisition_scope tests.repository.test_acquisition_dns -v)
elif [[ $suite == network ]]; then
    arguments+=(tests.repository.test_acquisition_bootstrap tests.repository.test_acquisition_scope -v)
elif [[ $suite == network-identity ]]; then
    arguments+=(tests.repository.test_acquisition_scope.AcquisitionScopeTests.test_worker_result_names_do_not_collide
                tests.repository.test_acquisition_scope.AcquisitionScopeTests.test_failed_worker_or_relay_removal_retains_dependencies_and_receipt -v)
elif [[ $suite == *.py ]]; then
    module=${suite%.py}
    arguments+=("${module//\//.}")
elif [[ $1 == tests/repository/quality/report ]]; then
    # The existing HTML reporter owns its specialized unittest result.
    arguments+=(discover -s "$suite" -t . -p "$pattern" -v)
else
    # Ordinary discovery uses the shipped runner, including empty-selection and
    # unowned asyncio failure reporting. Explicit scenario lists above stay exact.
    discovery_top=/workspace
    # This existing flat suite has no package marker; preserve its local
    # discovery root rather than inventing package imports or new __init__ files.
    if [[ $suite == packages/nmr-diagnostics/tests ]]; then discovery_top=/workspace/$suite; fi
    arguments=("${arguments[@]:0:${#arguments[@]}-3}" -B /shared-test-suite.py
        "/workspace/$suite" --top-level "$discovery_top" --pattern "$pattern" --workers 1)
fi
if [[ $printing == 1 ]]; then
    printf '%q ' "${engine[@]}" create --label org.nmr-provider-tools.operation=PRINT --cidfile /tmp/nmr-provider-tools.PRINT/container.cid "${arguments[@]}"
    printf '\n'
    exit 0
fi
operation_run untimed "${arguments[@]}"
