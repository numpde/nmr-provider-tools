# Both acquisition checks use the same local origin and selected engine.
if [[ $root =~ [[:cntrl:],] ]]; then
    printf '%s\n' 'Cannot mount test inputs: checkout path contains a comma or control character.' >&2
    exit 2
fi
shared=${HUB_RELEASE_ROOT:?Run through make}/tools
source "$shared/docker_context.sh"
select_docker_context
source "$shared/container_operation.sh"
operation_begin "$root" test "$1" tests.json
operation_call 'render test base declaration' 30 stdio "${engine[@]}" compose \
    --project-directory "$root" --env-file /dev/null -f "$root/compose/images.yaml" \
    config --format json > "$operation_record_run/inputs/images.json"
base_reference=$(python3 -I -S -B -c \
    'import json,sys; print(json.load(open(sys.argv[1]))["services"]["acquisition-bootstrap"]["image"])' \
    "$operation_record_run/inputs/images.json")
base_image=$(python3 -I -S -B "$HUB_RELEASE_ROOT/hub/image_build.py" acquired-image \
    "$root" "$NMR_SELECTED_DOCKER_ENDPOINT" "$base_reference")
ordered_container_retirement=true

create_test_container() {
    operation_create "${common[@]}" "$@"
    operation_retire_order=("$operation_container" "${operation_retire_order[@]}")
}

wait_ready() {
    local file=$1 count
    for count in {1..100}; do
        if [[ -f $file && ! -L $file && -s $file ]]; then
            if [[ $# == 1 ]]; then return 0; fi
            local -n port=$2
            IFS= read -r port < "$file" && [[ $port =~ ^[1-9][0-9]{0,4}$ && $port -le 65535 ]] \
                && cmp -s "$file" - <<< "$port" && return 0
            printf 'Expected one decimal port from 1 to 65535 in %s.\n' "${file##*/}" >&2
            return 2
        fi
        sleep 0.05
    done
    printf 'Timed out waiting for %s. Check logs/worker-*/stderr.log in the test record for startup errors.\n' "${file##*/}" >&2
    return 2
}

start_origin() {
    docker_inspect_image_id_and_platform "$operation_directory/base" "$base_image"
    cmp -s "$operation_directory/base" - <<< "$base_image linux/amd64" || {
        printf 'Expected the selected engine to confirm %s on linux/amd64.\n' "$base_image" >&2
        return 2
    }
    operation_host_identity "$operation_record_run/inputs/hub" "$base_image" /usr/local/bin/python3 "$(id -u)" "$(id -g)"
    mkdir -m 700 "$operation_directory/route"
    route=$operation_directory/route
    fixture=$root/tests/acquisition_network/probe.py
    common=(--pull never --read-only --user "$operation_host_uid:$operation_host_gid" --cap-drop ALL --security-opt no-new-privileges:true
        --cpus 1 --memory 128m --memory-swap 128m --pids-limit 32
        --tmpfs /tmp:rw,nosuid,nodev,noexec,size=16m
        --env PROVIDER_CORE_IN_CONTAINER=1 --env PYTHONDONTWRITEBYTECODE=1)

    create_test_container --network host \
        --mount "type=bind,src=$route,dst=/route" \
        --mount "type=bind,src=$fixture,dst=/fixture/probe.py,readonly" \
        --entrypoint python3 "$base_image" -I -B /fixture/probe.py origin /route/origin.ready
    operation_metadata "$operation_directory/origin-start" start "$operation_container"
    wait_ready "$route/origin.ready" origin_port
}
