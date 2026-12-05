#!/usr/bin/env bash
# Delivery owns its queue/socket grants and lifecycle decisions. Shared operation
# functions execute commands and retire their resources. The field projections
# below are also used by the delivery socket-retirement recipe.

delivery_inspect_image() {
    operation_metadata "$1" image inspect --format '{{.Id}} {{index .Config.Labels "org.nmr-provider-tools.role"}}' "$2"
}

delivery_list_project_containers() {
    operation_metadata "$1" ps --all --quiet --no-trunc --filter "label=com.docker.compose.project=$2"
}

delivery_list_project_service_containers() {
    operation_metadata "$1" ps --all --quiet --no-trunc \
        --filter "label=com.docker.compose.project=$2" --filter "label=com.docker.compose.service=$3"
}

delivery_list_running_service_containers() {
    operation_metadata "$1" ps --quiet --no-trunc --filter "label=com.docker.compose.project=$2" \
        --filter "label=com.docker.compose.service=$3" --filter 'status=running'
}

delivery_list_healthy_service_containers() {
    operation_metadata "$1" ps --quiet --no-trunc --filter "label=com.docker.compose.project=$2" \
        --filter "label=com.docker.compose.service=$3" --filter 'health=healthy'
}

delivery_inspect_container_owner() {
    operation_metadata "$1" inspect --type container --format '{{.Id}}|{{index .Config.Labels "org.nmr-provider-tools.delivery"}}|{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.service"}}' "$2"
}

delivery_inspect_container_process() {
    operation_metadata "$1" inspect --type container --format '{{.State.Status}}|{{.State.ExitCode}}|{{.State.OOMKilled}}' "$2"
}

delivery_inspect_container_image() {
    operation_metadata "$1" inspect --type container --format '{{.Image}}' "$2"
}

delivery_inspect_running_proxy_socket() {
    operation_metadata "$1" inspect --type container --format \
        '{{.Id}}|{{.State.Running}}|{{index .Config.Labels "org.nmr-provider-tools.delivery"}}|{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.service"}}|{{range .Mounts}}{{if eq .Destination "/route"}}{{.Name}}{{end}}{{end}}' "$2"
}

delivery_inspect_proxy_liveness() {
    operation_call 'check the shared proxy process status' 30 stdio "${engine[@]}" exec --user "$3" "$2" \
        /usr/local/bin/python -I -B -m provider_core.process_status /run/status.json proxy > "$1" 2>&1
}

delivery_inspect_proxy_image_socket() {
    operation_metadata "$1" inspect --type container --format \
        '{{.Image}}|{{range .Mounts}}{{if eq .Destination "/route"}}{{.Name}}{{end}}{{end}}' "$2"
}

delivery_inspect_proxy_grants() {
    operation_metadata "$1" inspect --type container --format \
        '{"user":{{json .Config.User}},"entrypoint":{{json .Config.Entrypoint}},"command":{{json .Config.Cmd}},"network_mode":{{json .HostConfig.NetworkMode}},"dns":{{json .HostConfig.Dns}},"groups":{{json .HostConfig.GroupAdd}},"mounts":{{json .Mounts}},"healthcheck":{{json .Config.Healthcheck}}}' "$2"
}

delivery_inspect_volume_name() {
    operation_metadata "$1" volume inspect --format '{{.Name}}' "$2"
}

delivery_list_volumes_with_prefix() {
    operation_metadata "$1" volume ls --filter "name=^$2" --format '{{.Name}}'
}

delivery_inspect_volume_owner() {
    operation_metadata "$1" volume inspect --format \
        '{{.Name}}|{{index .Labels "com.docker.compose.project"}}|{{index .Labels "com.docker.compose.volume"}}|{{.Driver}}|{{json .Options}}|{{.CreatedAt}}' "$2"
}

delivery_list_volume_borrowers() {
    operation_metadata "$1" ps --all --quiet --no-trunc --filter "volume=$2"
}



delivery_image_fields_match() {
    local observed=$1 expected_image=$2 expected_role=$3
    [[ $observed == "$expected_image $expected_role" ]]
}

delivery_container_process_fields_match() {
    local observed=$1 expected_state=$2
    [[ $observed =~ ^"$expected_state"\|[0-9]+\|(true|false)$ ]]
}

# An explicit replacement admits a new command and network policy after proving
# the incumbent is the same SDK executable with its existing settings grant.
delivery_proxy_replacement_fields_match() {
    cmp -s "$1" <(printf '%s|true|%s|%s|proxy|%s\n' "$4" "$5" "$5" "$6") || return 2
    jq -e --slurpfile actual "$2" '
        .services.proxy as $expected | $actual[0] as $observed |
        $observed.user == $expected.user and
        $observed.entrypoint == $expected.entrypoint and
        (($observed.groups // []) | type == "array" and all(.[]; type == "string" and test("^[0-9]+$"))) and
        ([$observed.mounts[] | select(.Destination == "/settings")] |
            length == 1 and .[0].Type == "bind" and .[0].RW == false and
            (.[0].Source | type == "string" and startswith("/")))
    ' "$3" > /dev/null
}

# Ordinary outbox up borrows the existing proxy only when all fixed proxy
# grants, including every exact public CA file, still match the selected plan.
delivery_proxy_reuse_fields_match() {
    cmp -s "$1" <(printf '%s|true|%s|%s|proxy|%s\n' "$4" "$5" "$5" "$6") || return 2
    jq -e --slurpfile actual "$2" '
        .services.proxy as $expected | $actual[0] as $observed |
        $observed.user == $expected.user and
        $observed.entrypoint == $expected.entrypoint and
        $observed.command == $expected.command and
        $observed.network_mode == $expected.network_mode and
        $observed.dns == $expected.dns and
        ($observed.groups // []) == ($expected.group_add // []) and
        $observed.healthcheck.Test == $expected.healthcheck.test and
        $observed.healthcheck.Interval == ($expected.healthcheck.interval | rtrimstr("s") | tonumber * 1000000000) and
        $observed.healthcheck.Timeout == ($expected.healthcheck.timeout | rtrimstr("s") | tonumber * 1000000000) and
        $observed.healthcheck.Retries == $expected.healthcheck.retries and
        ([$observed.mounts[] | select(.Type == "bind") | [.Source, .Destination, (.RW | not)]] | sort) ==
        ([$expected.volumes[] | select(.type == "bind") | [.source, .target, .read_only]] | sort)
    ' "$3" > /dev/null
}

# The direct entrypoint runs in this process, so PID-directed cancellation stays
# with the common owner. Sourcing only exposes delivery's field projections.
delivery_main() {
set -euo pipefail
umask 077
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
[[ $# == 1 && $1 =~ ^(up|proxy-restart|down|status|logs|held|discard)$ ]] || exit 2
action=$1
uid=$(id -u) gid=$(id -g)
[[ $uid != 0 && $gid != 0 ]] || { printf '%s\n' 'Run shared delivery as its nonzero installing UID/GID.' >&2; exit 2; }
command -v jq >/dev/null || { printf '%s\n' 'Shared delivery requires the jq host prerequisite.' >&2; exit 2; }
refuse() { printf 'Cannot %s shared delivery: %s\n' "$action" "$1" >&2; return 2; }
mountable_path() {
    [[ $1 == /* && $1 != / && $(realpath -m -- "$1") == "$1" && ! -L $1 && ! $1 =~ [[:cntrl:],] ]] \
        || { refuse 'input paths must be canonical absolute files without links or mount delimiters.'; return 2; }
}
source "$root/bootstrap/acquisition/tools/docker_context.sh"
select_docker_context
source "$root/bootstrap/acquisition/tools/container_operation.sh"
operation_begin "$root" deploy delivery

admit_image() {
    docker_full_image_id "$image" || { refuse 'select an immutable SHARED_RUNTIME_IMAGE from delivery/image/build.'; return 2; }
    delivery_inspect_image "$operation_directory/image" "$image"
    local observed
    IFS= read -r observed < "$operation_directory/image"
    delivery_image_fields_match "$observed" "$image" delivery \
        && cmp -s "$operation_directory/image" <(printf '%s\n' "$observed") \
        || { refuse 'the selected image is not an admitted shared delivery build.'; return 2; }
}
helper() {
    operation_run 120 --pull never --network none --read-only --user "$uid:$gid" --init --cap-drop ALL \
        --security-opt no-new-privileges:true --cpus 1 --memory 512m --memory-swap 512m --pids-limit 64 \
        --tmpfs /tmp:rw,nosuid,nodev,noexec,size=32m \
        --tmpfs "/run:rw,nosuid,nodev,noexec,size=64k,mode=0700,uid=$uid,gid=$gid" \
        --env PROVIDER_CORE_IN_CONTAINER=1 "${grants[@]}" \
        --entrypoint /usr/local/bin/python "$image" -I -B "$@"
}
grant_helper_input() {
    local mapped host_settings_gid
    local -a values=()
    host_settings_gid=$(stat -c %g -- "$definition") || return "$?"
    operation_project_ids "$root/bootstrap/acquisition" values 2 "$image" \
        --interpreter /usr/local/bin/python --user-uid "$uid" --user-gid "$gid" \
        --memory-bytes 67108864 --pids-limit 16 --nano-cpus 1000000000 \
        --map uid forward "$uid" --map gid inverse "$host_settings_gid" || return "$?"
    mapped=${values[0]}
    settings_reader_gid=${values[1]}
    if [[ $mapped != "$uid" ]]; then
        setfacl -m "u:$mapped:r--" -- "$1"
    fi
}

project_containers() {
    delivery_list_project_containers "$operation_directory/project-containers" "$project"
    identifiers=()
    daemon_identifiers=()
    other_identifiers=()
    mapfile -t identifiers < "$operation_directory/project-containers"
    if [[ ${#identifiers[@]} != 0 ]]; then
        cmp -s "$operation_directory/project-containers" <(printf '%s\n' "${identifiers[@]}") || return 2
    fi
    local identifier kind observed
    for identifier in "${identifiers[@]}"; do
        docker_full_container_id "$identifier" || return 2
        delivery_inspect_container_owner "$operation_directory/owner" "$identifier"
        IFS= read -r observed < "$operation_directory/owner"
        kind=${observed##*|}
        cmp -s "$operation_directory/owner" <(printf '%s|%s|%s|%s\n' "$identifier" "$project" "$project" "$kind") \
            || { refuse 'a project container belongs to another owner; retire it with that owner first.'; return 2; }
        if [[ $kind == delivery ]]; then
            daemon_identifiers+=("$identifier")
        elif [[ $kind == init || $kind =~ ^api-(init-)?[0-9a-f]{16}$ ]]; then
            other_identifiers+=("$identifier")
        else
            refuse 'a project container has an unsupported service identity; inspect it before mutation.'; return 2
        fi
    done
}
report_stopped_daemons() {
    local identifier receipt observed process_state process_exit process_oom
    for identifier in "${daemon_identifiers[@]}"; do
        receipt="$operation_directory/stopped-$identifier"
        if delivery_inspect_container_process "$receipt" "$identifier" \
            && IFS= read -r observed < "$receipt" \
            && delivery_container_process_fields_match "$observed" exited; then
            IFS='|' read -r process_state process_exit process_oom <<< "$observed"
            printf 'Delivery process exited with code %s (OOM killed: %s). Its exit does not establish the outcome of an in-flight API request.\n' "$process_exit" "$process_oom"
            if [[ $observed != 'exited|0|false' ]]; then
                printf '%s\n' 'Graceful delivery retirement was not confirmed; the queue remains retained.' >&2
            fi
        else
            printf '%s\n' 'Delivery process exit state could not be confirmed; the queue remains retained.' >&2
        fi
    done
}
reserve_project() {
    # Docker atomically reserves this name. It is never started and has no
    # mounts or Compose-project label. Existing CID/operation cleanup owns it;
    # an old stopped reservation is not evidence that its caller has retired.
    if operation_create --name "nmr-provider-tools-operation-$project" --pull never --network none --read-only \
        --user "$uid:$gid" --cap-drop ALL --security-opt no-new-privileges:true --cpus 1 \
        --memory 64m --memory-swap 64m --pids-limit 16 --entrypoint /bin/true "$image"; then :; else
        refuse 'another command or an unresolved previous operation reserves this project; inspect its named operation container before retrying.'
        return 2
    fi
}
select_project() {
    [[ -v PROJECT_INPUT_ORIGIN && $PROJECT_INPUT_ORIGIN == 'command line' && -v PROJECT_INPUT \
        && $PROJECT_INPUT =~ ^[a-z0-9][a-z0-9_-]{0,62}$ ]] \
        || { refuse 'select PROJECT explicitly on the Make command line.'; return 2; }
    project=$PROJECT_INPUT
}
select_shared_definition() {
    [[ $SHARED_RUNTIME_IMAGE_INPUT_ORIGIN != 'command line' && $SHARED_SETTINGS_INPUT_ORIGIN != 'command line' ]] \
        || { refuse 'use DEPLOYMENT and the prepared release; SHARED_SETTINGS and SHARED_RUNTIME_IMAGE are not used for this command.'; exit 2; }
    [[ -v DEPLOYMENT_INPUT_ORIGIN && $DEPLOYMENT_INPUT_ORIGIN == 'command line' && -v DEPLOYMENT_INPUT
        && $DEPLOYMENT_INPUT =~ ^[a-z0-9][a-z0-9_-]{0,48}$ ]] \
        || { refuse 'select DEPLOYMENT on the Make command line.'; exit 2; }
    definition="$root/config/deployments/$DEPLOYMENT_INPUT/settings.toml"
    source "$root/operations/delivery/image_identity.sh"
    delivery_select_image > "$operation_directory/selected-image"
    IFS= read -r image < "$operation_directory/selected-image"
    admit_image
    delivery_admit_release "$image"
    mountable_path "$definition"
    [[ -f $definition && $(stat -c %s -- "$definition") -le 65536 ]] \
        || { refuse 'the shared settings must be a regular file of at most 65536 bytes.'; exit 2; }
    operation_call 'capture shared settings for rendering' 30 stdio head -c 65537 -- "$definition" > "$operation_directory/shared.toml"
    grant_helper_input "$operation_directory/shared.toml"
    grants=(--mount "type=bind,src=$operation_directory/shared.toml,dst=/input/shared.toml,readonly")
    # Queue inspection and explicit discard must remain usable when DNS is down.
    if [[ $action == held || $action == discard ]]; then
        helper /opt/provider-tools/delivery_deployment.py shared-project --definition /input/shared.toml > "$operation_directory/project"
        IFS= read -r project < "$operation_directory/project"
        if [[ -v PROJECT_INPUT_ORIGIN && $PROJECT_INPUT_ORIGIN == 'command line' ]]; then
            [[ -v PROJECT_INPUT && $PROJECT_INPUT == "$project" ]] || { refuse 'PROJECT differs from the shared settings.'; exit 2; }
        fi
        return
    fi
    operation_call 'select shared proxy interface' 10 stdio python3 -I -S -B -c \
        'import pathlib, sys, tomllib; print(tomllib.loads(pathlib.Path(sys.argv[1]).read_text())["proxy"]["interface"])' \
        "$operation_directory/shared.toml" > "$operation_directory/interface"
    IFS= read -r proxy_interface < "$operation_directory/interface"
    operation_call 'capture shared proxy resolvers' 10 stdio python3 -I -S -B \
        "$root/bootstrap/acquisition/acquisition_tool/dns.py" --interface "$proxy_interface" --output "$operation_directory/resolv.conf"
    grant_helper_input "$operation_directory/resolv.conf"
    grants=(--mount "type=bind,src=$operation_directory/shared.toml,dst=/input/shared.toml,readonly"
        --mount "type=bind,src=$operation_directory/resolv.conf,dst=/input/resolv.conf,readonly")
    helper /opt/provider-tools/delivery_deployment.py render-shared --definition /input/shared.toml --source "$definition" --image "$image" \
        --resolver-file /input/resolv.conf > "$operation_directory/shared.json"
    settings_group_args=()
    settings_service_gid=$(jq -er '.outbox.services.delivery.user | split(":")[1]' "$operation_directory/shared.json")
    if [[ $settings_reader_gid != "$settings_service_gid" ]]; then
        settings_group_args=(--group-add "$settings_reader_gid")
        jq --arg group "$settings_reader_gid" '.proxy | .services.proxy.group_add = [$group]' "$operation_directory/shared.json" > "$operation_directory/proxy.json"
        jq --arg group "$settings_reader_gid" '.outbox | .services.delivery.group_add = [$group]' "$operation_directory/shared.json" > "$operation_directory/outbox.json"
    else
        jq '.proxy' "$operation_directory/shared.json" > "$operation_directory/proxy.json"
        jq '.outbox' "$operation_directory/shared.json" > "$operation_directory/outbox.json"
    fi
    project=$(jq -er '.name' "$operation_directory/outbox.json")
    proxy_project=$(jq -er '.name' "$operation_directory/proxy.json")
    if [[ -v PROJECT_INPUT_ORIGIN && $PROJECT_INPUT_ORIGIN == 'command line' ]]; then
        [[ -v PROJECT_INPUT && $PROJECT_INPUT == "$project" ]] || { refuse 'PROJECT differs from the shared settings.'; exit 2; }
    fi
}

if [[ $action == proxy-restart ]]; then
    select_shared_definition
    proxy_identity=$(jq -er '.services.proxy.user' "$operation_directory/proxy.json")
    settings_directory=$(dirname -- "$definition")
    settings_name=$(basename -- "$definition")
    operation_run 30 --pull never --network none --read-only --user "$proxy_identity" "${settings_group_args[@]}" --cap-drop ALL \
        --security-opt no-new-privileges:true --cpus 1 --memory 64m --memory-swap 64m --pids-limit 16 \
        --mount "type=bind,src=$settings_directory,dst=/settings,readonly" \
        --entrypoint /usr/local/bin/python "$image" -I -B -c \
        'import sys; f = open(sys.argv[1], "rb"); f.read(1); f.close()' "/settings/$settings_name" \
        || { refuse 'the proxy UID cannot read the shared settings; restore its read access before replacement.'; exit 2; }
    reserve_project
    delivery_list_project_service_containers "$operation_directory/proxy-containers" "$proxy_project" proxy
    mapfile -t proxy_identifiers < "$operation_directory/proxy-containers"
    [[ ${#proxy_identifiers[@]} == 1 ]] && docker_full_container_id "${proxy_identifiers[0]}" \
        || { refuse 'the existing proxy must have one exact container identity.'; exit 2; }
    proxy_id=${proxy_identifiers[0]}
    delivery_inspect_running_proxy_socket "$operation_directory/proxy-owner" "$proxy_id"
    delivery_inspect_proxy_grants "$operation_directory/proxy-grants" "$proxy_id"
    delivery_proxy_replacement_fields_match "$operation_directory/proxy-owner" "$operation_directory/proxy-grants" \
        "$operation_directory/proxy.json" "$proxy_id" "$proxy_project" "$project-proxy-socket" \
        || { refuse 'the incumbent proxy executable, numeric identity or read-only settings grant differs; inspect it before replacement.'; exit 2; }
    delivery_inspect_volume_name "$operation_directory/socket-volume" "$project-proxy-socket"
    cmp -s "$operation_directory/socket-volume" <(printf '%s\n' "$project-proxy-socket") \
        || { refuse 'the existing proxy socket volume could not be confirmed.'; exit 2; }
    operation_call 'replace the independent shared API proxy' 180 stdio "${engine[@]}" compose --env-file /dev/null \
        --project-name "$proxy_project" --project-directory / --file "$operation_directory/proxy.json" \
        up --detach --no-deps --force-recreate --no-build --pull never --wait --wait-timeout 120 proxy
    delivery_list_healthy_service_containers "$operation_directory/new-proxy" "$proxy_project" proxy
    mapfile -t new_proxy < "$operation_directory/new-proxy"
    [[ ${#new_proxy[@]} == 1 ]] && docker_full_container_id "${new_proxy[0]}" && [[ ${new_proxy[0]} != "$proxy_id" ]] \
        || { refuse 'the replacement proxy was not uniquely observed healthy.'; exit 2; }
    delivery_inspect_proxy_image_socket "$operation_directory/new-proxy-image" "${new_proxy[0]}"
    cmp -s "$operation_directory/new-proxy-image" <(printf '%s|%s\n' "$image" "$project-proxy-socket") \
        || { refuse 'the replacement image or socket volume does not match the requested deployment.'; exit 2; }
    printf -v operation_success 'Replaced the independent proxy for %s; its socket volume remains in place.\n' "$project"
    exit
fi

if [[ $action == up ]]; then
    select_shared_definition
    proxy_identity=$(jq -er '.services.proxy.user' "$operation_directory/proxy.json")
    settings_directory=$(dirname -- "$definition")
    settings_name=$(basename -- "$definition")
    operation_run 30 --pull never --network none --read-only --user "$proxy_identity" "${settings_group_args[@]}" --cap-drop ALL \
        --security-opt no-new-privileges:true --cpus 1 --memory 64m --memory-swap 64m --pids-limit 16 \
        --mount "type=bind,src=$settings_directory,dst=/settings,readonly" \
        --entrypoint /usr/local/bin/python "$image" -I -B -c \
        'import sys; f = open(sys.argv[1], "rb"); f.read(1); f.close()' "/settings/$settings_name" \
        || { refuse 'the distinct proxy UID cannot read the shared settings directory and file; grant the shared group read access.'; exit 2; }
    reserve_project
    delivery_list_project_containers "$operation_directory/proxy-containers" "$proxy_project"
    mapfile -t proxy_identifiers < "$operation_directory/proxy-containers"
    if [[ ${#proxy_identifiers[@]} == 0 ]]; then
        operation_call 'start the independent shared API proxy' 180 stdio "${engine[@]}" compose --env-file /dev/null \
            --project-name "$proxy_project" --project-directory / --file "$operation_directory/proxy.json" \
            up --detach --no-build --pull never --wait --wait-timeout 120
    else
        delivery_list_running_service_containers "$operation_directory/proxy-running" "$proxy_project" proxy
        mapfile -t proxy_running < "$operation_directory/proxy-running"
        [[ ${#proxy_running[@]} == 1 ]] || { refuse 'the existing independent proxy is not uniquely running; leave it unchanged and inspect it.'; exit 2; }
        delivery_inspect_running_proxy_socket "$operation_directory/proxy-owner" "${proxy_running[0]}"
        delivery_inspect_proxy_grants "$operation_directory/proxy-grants" "${proxy_running[0]}"
        delivery_proxy_reuse_fields_match "$operation_directory/proxy-owner" "$operation_directory/proxy-grants" \
            "$operation_directory/proxy.json" "${proxy_running[0]}" "$proxy_project" "$project-proxy-socket" \
            || { refuse "the running proxy's fixed grants or healthcheck differ; review delivery/deployment/proxy/restart with the selected settings before retrying outbox up."; exit 2; }
        delivery_inspect_proxy_liveness "$operation_directory/proxy-liveness" "${proxy_running[0]}" "$proxy_identity" \
            || { refuse 'the existing proxy process is not live; leave the outbox unchanged and inspect the proxy.'; exit 2; }
    fi
    project_containers
    if [[ ${#daemon_identifiers[@]} != 0 ]]; then
        operation_call 'stop the existing delivery owner' 120 stdio "${engine[@]}" stop --timeout 60 "${daemon_identifiers[@]}"
        report_stopped_daemons
    fi
    if [[ ${#other_identifiers[@]} != 0 ]]; then
        operation_call 'stop old delivery-owned proxy roles' 60 stdio "${engine[@]}" stop --timeout 15 "${other_identifiers[@]}"
    fi
    if [[ ${#identifiers[@]} != 0 ]]; then
        operation_call 'retire old delivery containers and retain their volumes' 60 stdio "${engine[@]}" rm "${identifiers[@]}"
    fi
    operation_call 'start shared delivery without replacing its API proxy' 180 stdio "${engine[@]}" compose --env-file /dev/null \
        --project-name "$project" --project-directory / --file "$operation_directory/outbox.json" \
        up --detach --no-build --pull never --wait --wait-timeout 120
    printf -v operation_success 'Shared delivery and its independent API proxy are running for %s.\n' "$project"
    exit
fi

if [[ $action == held || $action == discard ]]; then
    select_shared_definition
    reserve_project
    project_containers
    [[ ${#identifiers[@]} == 0 ]] || { refuse 'run the owning down command before starting or opening its single-writer queue; volumes must remain.'; exit 2; }
        for variable in API_ORIGIN PROVIDER_REF; do
            origin_variable=${variable}_INPUT_ORIGIN value_variable=${variable}_INPUT
            [[ -v $origin_variable && ${!origin_variable} == 'command line' && -v $value_variable && -n ${!value_variable} ]] \
                || { refuse 'select API_ORIGIN and PROVIDER_REF explicitly.'; exit 2; }
        done
        arguments=(--list-held)
        if [[ $action == discard ]]; then
            for variable in EXECUTION_ATTEMPT_REF BODY_SHA256; do
                origin_variable=${variable}_INPUT_ORIGIN value_variable=${variable}_INPUT
                [[ -v $origin_variable && ${!origin_variable} == 'command line' && -v $value_variable && -n ${!value_variable} ]] \
                    || { refuse 'discard requires exact EXECUTION_ATTEMPT_REF and BODY_SHA256.'; exit 2; }
            done
            arguments=(--execution-attempt-ref "$EXECUTION_ATTEMPT_REF_INPUT" --body-sha256 "$BODY_SHA256_INPUT")
        fi
        grants=(--mount "type=bind,src=$operation_directory/shared.toml,dst=/input/shared.toml,readonly"
            --mount "type=volume,src=$project-queue,dst=/state,volume-nocopy")
        delivery_inspect_volume_name "$operation_directory/queue" "$project-queue"
        cmp -s "$operation_directory/queue" <(printf '%s\n' "$project-queue") \
            || { refuse 'the selected queue is absent or its name differs; no inspection helper was started.'; exit 2; }
        helper -m provider_core.delivery_discard --shared-config /input/shared.toml --state-directory /state \
            --api-origin "$API_ORIGIN_INPUT" --provider-ref "$PROVIDER_REF_INPUT" "${arguments[@]}"
    exit
fi

select_project
project_containers
if [[ $action == down && ${#identifiers[@]} != 0 ]]; then
    delivery_inspect_container_image "$operation_directory/runtime-image" "${identifiers[0]}"
    IFS= read -r image < "$operation_directory/runtime-image"
    admit_image
    delivery_admit_release "$image"
    reserve_project
    # Reobserve under the project reservation; mutation follows these exact IDs.
    project_containers
    if [[ ${#daemon_identifiers[@]} != 0 ]]; then
        operation_call 'stop the exact delivery daemon before its proxies' 120 stdio "${engine[@]}" stop --timeout 60 "${daemon_identifiers[@]}"
        report_stopped_daemons
    fi
    if [[ ${#other_identifiers[@]} != 0 ]]; then
        operation_call 'stop exact shared API proxies and initializer' 60 stdio "${engine[@]}" stop --timeout 15 "${other_identifiers[@]}"
    fi
    if [[ ${#identifiers[@]} != 0 ]]; then
        operation_call 'remove exact stopped delivery containers and retain volumes' 60 stdio "${engine[@]}" rm "${identifiers[@]}"
    fi
    project_containers
    [[ ${#identifiers[@]} == 0 ]] || { refuse 'project containers remain; retain state and inspect status.'; exit 2; }
elif [[ $action == status ]]; then
    operation_call 'shared delivery status' 30 stdio "${engine[@]}" ps --all --no-trunc --filter "label=com.docker.compose.project=$project"
    operation_call 'independent shared API proxy status' 30 stdio "${engine[@]}" ps --all --no-trunc --filter "label=com.docker.compose.project=$project-proxy"
    if [[ ${#daemon_identifiers[@]} == 1 ]]; then
        printf '%s\n' 'Outbox observation (not proof of API acceptance):'
        if ! operation_call 'read outbox operator observation' 30 stdio "${engine[@]}" exec "${daemon_identifiers[0]}" \
            /usr/local/bin/python -I -B -m provider_core.process_status /run/status.json delivery --details; then
            printf '%s\n' 'Outbox observation unavailable; check the running service and its logs.' >&2
        fi
    else
        printf '%s\n' 'Outbox observation unavailable: no unique delivery process was found.' >&2
    fi
elif [[ $action == logs ]]; then
    for identifier in "${identifiers[@]}"; do
        operation_call 'bounded shared delivery logs' 30 stdio "${engine[@]}" logs --tail 80 "$identifier"
    done
fi

}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then delivery_main "$@"; fi
