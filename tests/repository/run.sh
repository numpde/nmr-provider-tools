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
case "$1" in
    tests/unit/diagnostics) suite=packages/nmr-diagnostics/tests ;;
    tests/repository) suite=tests/repository ;;
    tests/repository/quality) suite=tests/repository/quality ;;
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
source_tree=/captured-source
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
    operation_call --controller 'capture repository source' untimed stdio \
        bash -c 'trap "" HUP INT TERM; umask 022; exec "$@"' bash \
        python3 -I -S -B "$HUB_RELEASE_ROOT/hub/image_build.py" test-source "$root" "$operation_record_run"
    source_tree=$operation_record_run/inputs/repository
    # A rootless checker's numeric UID can map to a different host UID.
    # Grant reads only on the private run's public copy, never the checkout.
    operation_call 'prepare read-only checker source' 30 stdio \
        find -P "$source_tree" -type d -name .git -prune -exec rm -rf -- '{}' + \
            -o -type f ! -perm -044 -exec chmod go+r -- '{}' +
    operation_call 'inspect checkout caches' 30 stdio \
        bash "$root/host/tools/python_cache_clean.sh" --check
fi
arguments=(--init --pull=never --network=none --read-only
    --cap-drop=ALL --security-opt=no-new-privileges
    --pids-limit=64 --memory=512m --memory-swap=512m --cpus=2
    --annotation 'org.systemd.property.MemorySwapMax=uint64 0'
    --user "$uid:$gid" --tmpfs /tmp:rw,noexec,nosuid,nodev,size=67108864
    --workdir /workspace --env HOME=/tmp --env PYTHONDONTWRITEBYTECODE=1
    --env "PRIVACY_TESTS=$privacy_tests"
    --env PYTHONPATH=/workspace:/workspace/host:/workspace/packages/provider-core:/workspace/packages/provider-core/src:/workspace/packages/acquisition:/workspace/packages/acquisition/build:/workspace/packages/type-requirements/src:/workspace/packages/nmr-diagnostics/src --env NMR_PROVIDER_TOOLS_IN_CONTAINER=1
    --env "NMR_PROVIDER_TOOLS_EXPECTED_UID=$uid" --env "NMR_PROVIDER_TOOLS_EXPECTED_GID=$gid"
    --mount "type=bind,src=$source_tree,dst=/workspace,readonly"
    --mount "type=bind,src=$test_hub/hub/test_suite.py,dst=/shared-test-suite.py,readonly"
    --entrypoint python3 "$image" -B -m)
arguments+=(unittest)
if [[ $suite == release ]]; then
    arguments+=(tests.repository.test_publish tests.repository.test_package_artifacts tests.repository.test_acquisition_bundle tests.repository.test_acquisition_source_update tests.repository.test_host_workflows
                tests.repository.test_hub_installation tests.repository.test_delivery_release
                tests.repository.test_provider_core_acquire tests.repository.test_provider_core_refresh -v)
elif [[ $suite == installer ]]; then
    arguments+=(tests.repository.test_installer_image tests.repository.test_os_package_selection tests.repository.test_checker_provisioning -v)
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
