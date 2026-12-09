#!/usr/bin/env bash
# Exercise the actual replacement/reuse admission without an Engine grant.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
[[ $# == 0 ]] || exit 2
directory=$(mktemp -d)
trap 'rm -rf -- "$directory"' EXIT
source "$root/operations/delivery/deploy.sh"
identifier=$(printf 'a%.0s' {1..64})
project=joint-proxy
volume=joint-proxy-socket
printf '%s|true|%s|%s|proxy|%s\n' "$identifier" "$project" "$project" "$volume" > "$directory/owner"
cat > "$directory/expected.json" <<'JSON'
{"services":{"proxy":{"user":"65531:1000","entrypoint":["/usr/local/bin/python","-I","-B","-m","provider_core.provider_proxy"],"command":["--live-config","/settings/settings.toml"],"network_mode":"host","dns":["192.168.8.1"],"healthcheck":{"test":["CMD","python","-m","provider_core.provider_proxy","health"],"interval":"30s","timeout":"15s","retries":3},"volumes":[{"type":"bind","source":"/operator","target":"/settings","read_only":true},{"type":"bind","source":"/public/ca.pem","target":"/public/ca.pem","read_only":true}]}}}
JSON
cat > "$directory/old.json" <<'JSON'
{"user":"65531:1000","entrypoint":["/opt/provider-core/environment/bin/python","-I","-B","-m","provider_core.provider_proxy"],"command":["--mode","mapped","--interface","lo","--live-config","/settings/settings.toml"],"network_mode":"host","dns":["192.168.0.1","1.1.1.1"],"groups":null,"mounts":[{"Type":"bind","Source":"/operator","Destination":"/settings","RW":false}]}
JSON
replace() {
    delivery_proxy_replacement_fields_match "$directory/owner" "$1" "$directory/expected.json" "$identifier" "$project" "$volume"
}
# Explicit replacement accepts an owned predecessor's executable and DNS changes.
replace "$directory/old.json"
jq '.entrypoint[0]="/another/environment/python"' "$directory/old.json" > "$directory/other-layout.json"
replace "$directory/other-layout.json"
for field in project service socket extra-row; do
    case "$field" in
        project) printf '%s|true|foreign|foreign|proxy|%s\n' "$identifier" "$volume" ;;
        service) printf '%s|true|%s|%s|foreign|%s\n' "$identifier" "$project" "$project" "$volume" ;;
        socket) printf '%s|true|%s|%s|proxy|foreign\n' "$identifier" "$project" "$project" ;;
        extra-row) cat "$directory/owner"; printf 'ambiguous\n' ;;
    esac > "$directory/wrong-owner"
    if delivery_proxy_replacement_fields_match "$directory/wrong-owner" "$directory/old.json" "$directory/expected.json" "$identifier" "$project" "$volume"; then exit 1; fi
    printf 'EXPECTED REJECTION: incumbent %s identity\n' "$field"
done
for mutation in '.user="65530:1000"' '.groups=["not-numeric"]' '.mounts[0].RW=true' '.mounts += [.mounts[0]]'; do
    jq "$mutation" "$directory/old.json" > "$directory/mutated.json"
    if replace "$directory/mutated.json"; then exit 1; fi
    printf 'EXPECTED REJECTION: incumbent identity or settings grant\n'
done
jq '.services.proxy | {user,entrypoint,command,network_mode,dns,groups:[],healthcheck:{Test:.healthcheck.test,Interval:(.healthcheck.interval | rtrimstr("s") | tonumber * 1000000000),Timeout:(.healthcheck.timeout | rtrimstr("s") | tonumber * 1000000000),Retries:.healthcheck.retries},mounts:[.volumes[] | {Type:.type,Source:.source,Destination:.target,RW:(.read_only|not)}]}' \
    "$directory/expected.json" > "$directory/current.json"
delivery_proxy_reuse_fields_match "$directory/owner" "$directory/current.json" "$directory/expected.json" "$identifier" "$project" "$volume"
for mutation in '.mounts|=.[0:1]' '.mounts[1].RW=true' '.mounts += [{Type:"bind",Source:"/foreign",Destination:"/foreign",RW:false}]' '.entrypoint[0]="/another/environment/python"' '.command=["foreign"]' '.dns=["192.168.0.1"]'; do
    jq "$mutation" "$directory/current.json" > "$directory/mutated.json"
    if delivery_proxy_reuse_fields_match "$directory/owner" "$directory/mutated.json" "$directory/expected.json" "$identifier" "$project" "$volume"; then exit 1; fi
    printf 'EXPECTED REJECTION: ordinary reuse requires exact fixed grants\n'
done
for mutation in '.services.proxy.healthcheck.timeout="35s"' '.services.proxy.healthcheck.interval="60s"' '.services.proxy.healthcheck.test += ["foreign"]' '.services.proxy.healthcheck.retries=5' '.services.proxy.dns=["192.168.0.1"]'; do
    jq "$mutation" "$directory/expected.json" > "$directory/changed-plan.json"
    if delivery_proxy_reuse_fields_match "$directory/owner" "$directory/current.json" "$directory/changed-plan.json" "$identifier" "$project" "$volume"; then exit 1; fi
    printf 'EXPECTED REJECTION: changed healthcheck requires managed proxy replacement\n'
done
# A remote outage may make aggregate Docker health unhealthy while the local
# forwarding owner is live. Borrowing uses running identity and process_status.
jq '.health="unhealthy"' "$directory/current.json" > "$directory/remote-unhealthy.json"
delivery_proxy_reuse_fields_match "$directory/owner" "$directory/remote-unhealthy.json" "$directory/expected.json" "$identifier" "$project" "$volume"
operation_metadata() {
    local receipt=$1; shift
    printf '%s\n' "$@" > "$receipt"
}
delivery_list_running_service_containers "$directory/running.argv" "$project" proxy
expected=(ps --quiet --no-trunc --filter "label=com.docker.compose.project=$project" --filter label=com.docker.compose.service=proxy --filter status=running)
cmp -s "$directory/running.argv" <(printf '%s\n' "${expected[@]}")
engine=(docker)
liveness_status=0
operation_call() {
    printf '%s\n' "$@" > "$directory/liveness.argv"
    return "$liveness_status"
}
delivery_inspect_proxy_liveness "$directory/liveness.log" "$identifier" 65531:1000
expected=("check the shared proxy process status" 30 stdio docker exec --user 65531:1000 "$identifier" /usr/local/bin/python -I -B -m provider_core.process_status /run/status.json proxy)
cmp -s "$directory/liveness.argv" <(printf '%s\n' "${expected[@]}")
liveness_status=1
if delivery_inspect_proxy_liveness "$directory/liveness.log" "$identifier" 65531:1000; then exit 1; fi
printf 'EXPECTED REJECTION: local proxy process liveness failed\n'
if delivery_proxy_reuse_fields_match "$directory/wrong-owner" "$directory/remote-unhealthy.json" "$directory/expected.json" "$identifier" "$project" "$volume"; then exit 1; fi
printf 'EXPECTED REJECTION: remote outage does not relax proxy ownership\n'
printf '%s|true|foreign|foreign|proxy|%s\n' "$identifier" "$volume" > "$directory/foreign-owner"
if delivery_proxy_reuse_fields_match "$directory/foreign-owner" "$directory/remote-unhealthy.json" "$directory/expected.json" "$identifier" "$project" "$volume"; then exit 1; fi
printf 'EXPECTED REJECTION: foreign borrower identity\n'
delivery_inspect_proxy_grants "$directory/grants.argv" "$identifier"
grep -Fq '"dns":{{json .HostConfig.Dns}}' "$directory/grants.argv"
printf 'Proxy replacement/reuse admission passed.\n'
