#!/usr/bin/env bash
# Qualify the installed finite freezer with no source, network or Engine grant.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
source "$root/operations/testing/privacy.sh"
[[ $# == 0 ]] || exit 2
uid=$(id -u) gid=$(id -g)
if [[ $uid == 0 || $gid == 0 || $root =~ [[:cntrl:],] ]]; then exit 2; fi
source "$root/bootstrap/acquisition/tools/docker_client.sh"
[[ -v SHARED_RUNTIME_IMAGE_INPUT_ORIGIN && $SHARED_RUNTIME_IMAGE_INPUT_ORIGIN == 'command line' \
    && -v SHARED_RUNTIME_IMAGE_INPUT ]] && docker_full_image_id "$SHARED_RUNTIME_IMAGE_INPUT" \
    || { printf '%s\n' 'Use tests/deployment with explicit SHARED_RUNTIME_IMAGE from delivery/image/build.' >&2; exit 2; }
image=$SHARED_RUNTIME_IMAGE_INPUT
source "$root/bootstrap/acquisition/tools/docker_context.sh"
select_docker_context
source "$root/bootstrap/acquisition/tools/container_operation.sh"
operation_begin "$root" test delivery-deployment
source "$root/operations/delivery/image_identity.sh"
delivery_admit_release "$image"
docker_inspect_image_id_and_label "$operation_directory/image" "$image" org.nmr-provider-tools.role
cmp -s "$operation_directory/image" <(printf '%s delivery\n' "$image") || exit 2
operation_run untimed --pull never --network none --init --read-only --user "$uid:$gid" --cap-drop ALL \
    --security-opt no-new-privileges:true --cpus 2 --memory 512m --memory-swap 512m --pids-limit 64 \
    --tmpfs /tmp:rw,nosuid,nodev,noexec,size=64m --env PROVIDER_CORE_IN_CONTAINER=1 \
    --env "PRIVACY_TESTS=$privacy_tests" \
    --mount "type=bind,src=$root/packages/provider-core/tests,dst=/test-support/tests,readonly" \
    --mount "type=bind,src=$root/tests/deployment,dst=/qualification,readonly" \
    --entrypoint /usr/local/bin/python "$image" -I -B -c '
import runpy
import sys
sys.path.insert(0, "/test-support")
sys.argv = ["unittest", "discover", "-s", "/qualification", "-p", "test*.py", "-v"]
runpy.run_module("unittest", run_name="__main__")
'
