#!/usr/bin/env bash
# Qualify the actual SDK relay on one selected local engine, without downloads.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
source "$root/tests/acquisition_network/origin.sh" acquisition-network

# Stage the checkout with the same private helper as the SDK wheel.
sdk=$operation_directory/sdk
relay_ready=$operation_directory/relay-ready
mkdir -p -m 700 "$sdk/provider_core" "$relay_ready"
cp -R -- "$root/packages/provider-core/src/provider_core/." "$sdk/provider_core"
cp --remove-destination -T -- "$root/packages/type-requirements/src/type_requirements.py" "$sdk/provider_core/_type_requirements.py"
start_origin

create_test_container --network host \
    --env PYTHONPATH=/sdk --mount "type=bind,src=$sdk,dst=/sdk,readonly" \
    --mount "type=bind,src=$route,dst=/route" --entrypoint python3 "$base_image" -P -B \
    -m provider_core.bound_http_proxy --interface system --unix-socket /route/gateway.sock --ready-file /route/gateway.ready
operation_metadata "$operation_directory/gateway-start" start "$operation_container"
wait_ready "$route/gateway.ready"
cmp -s "$route/gateway.ready" <(printf '/route/gateway.sock\n')
[[ -S "$route/gateway.sock" && ! -L "$route/gateway.sock" && $(stat -c %a "$route/gateway.sock") == 600 ]]

create_test_container --network none \
    --env PYTHONPATH=/sdk --mount "type=bind,src=$sdk,dst=/sdk,readonly" \
    --mount "type=bind,src=$route,dst=/route,readonly" \
    --mount "type=bind,src=$relay_ready,dst=/ready" --entrypoint python3 "$base_image" -P -B \
    -m provider_core.bound_http_proxy --relay-socket /route/gateway.sock --port 0 --ready-file /ready/relay
relay_id=$operation_container
operation_metadata "$operation_directory/relay-start" start "$relay_id"
docker_inspect_container_network_running "$operation_directory/relay-mode" "$relay_id"
cmp -s "$operation_directory/relay-mode" <(printf 'none true\n')
wait_ready "$relay_ready/relay" relay_port
operation_metadata "$operation_directory/relay-netns" exec "$relay_id" python3 -I -B -c 'import os; print(os.stat("/proc/self/ns/net").st_ino)'

create_test_container --network "container:$relay_id" \
    --mount "type=bind,src=$fixture,dst=/fixture/probe.py,readonly" \
    --entrypoint python3 "$base_image" -I -B /fixture/probe.py worker "$relay_port" "$origin_port"
worker=$operation_container
docker_inspect_container_network "$operation_directory/worker-mode" "$worker"
cmp -s "$operation_directory/worker-mode" <(printf 'container:%s\n' "$relay_id")
operation_call 'isolated acquisition network test' 30 stdio "${engine[@]}" start --attach "$worker" >"$operation_directory/worker-result"
python3 -I -S -B - "$operation_directory/relay-netns" "$operation_directory/worker-result" <<'PY'
import json, pathlib, sys
relay = int(pathlib.Path(sys.argv[1]).read_text())
result = json.loads(pathlib.Path(sys.argv[2]).read_text())
if (set(result) != {"netns", "http", "connect"} or type(result["netns"]) is not int
        or result["netns"] != relay or result["http"] is not True or result["connect"] is not True):
    raise SystemExit("Worker did not prove the relay namespace and both proxy paths.")
PY
printf -v operation_success 'Isolated acquisition network test passed on the selected engine.\n'
