#!/usr/bin/env bash
# Each primary attempt borrows only public trust and the existing route socket.
set -euo pipefail
umask 077
plan=$1
program=$2
receipt=$3
source "${HUB_RELEASE_ROOT:?Run through make}/tools/container_operation.sh"
mapfile -d '' -t values < <(python3 -I -B -c '
import json,sys
p=json.load(open(sys.argv[1]))
values=[p[k] for k in ("endpoint","provider_image","provider_user","socket_volume","socket_parent","socket_path","host","port")]
values += p["proxy_groups"]
sys.stdout.buffer.write(b"".join(str(v).encode()+b"\0" for v in values))
' "$plan")
[[ ${#values[@]} -ge 8 ]] || exit 2
operation_begin_scope "${values[0]}" "$receipt"
arguments=(--pull never --network none --read-only --user "${values[2]}"
    --cap-drop ALL --security-opt no-new-privileges:true --cpus 1
    --env PROVIDER_CORE_IN_CONTAINER=1
    --memory 256m --memory-swap 256m --pids-limit 64
    --tmpfs /tmp:rw,nosuid,nodev,noexec,size=16m
    --mount "type=bind,src=$program,dst=/diagnostic.py,readonly"
    --mount "type=volume,src=${values[3]},dst=${values[4]},readonly,volume-nocopy")
for group in "${values[@]:8}"; do arguments+=(--group-add "$group"); done
probe_options=(--host "${values[6]}" --port "${values[7]}" --socket "${values[5]}" --timeout 10)
if [[ -f ${plan%/*}/public-ca.pem ]]; then
    arguments+=(--mount "type=bind,src=${plan%/*}/public-ca.pem,dst=/public-ca.pem,readonly")
    probe_options+=(--ca-file /public-ca.pem)
fi
operation_run 15 "${arguments[@]}" --entrypoint /usr/local/bin/python "${values[1]}" \
    -I -B /diagnostic.py probe "${probe_options[@]}"
