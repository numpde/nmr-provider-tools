#!/usr/bin/env bash
# Admit the Docker image and process fields consumed by delivery

source "$root/operations/docker/validation/upstream/image_ids.sh"

delivery_image_fields_match() {
    local observed=$1 expected_image=$2 expected_role=$3
    [[ $observed =~ ^"$expected_image $expected_role "([0-9a-f]{64})$ ]]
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
