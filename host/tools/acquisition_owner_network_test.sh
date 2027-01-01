#!/usr/bin/env bash
# Qualify ordered shared-owner workers from exact release source, without downloads.
set -euo pipefail
# The callback uses the bundled owner and its qualified identity probe for every
# ordered worker. The checker owns only the known origin and borrowed inputs.
shared_owner_sequence() {
    local status
    local -a grants=(--read-only --cap-drop ALL --security-opt no-new-privileges:true
        --cpus 1 --memory 128m --memory-swap 128m --pids-limit 32
        --tmpfs /tmp:rw,nosuid,nodev,noexec,size=16m
        --env PYTHONDONTWRITEBYTECODE=1
        --mount "type=bind,src=$fixture,dst=/fixture/probe.py,readonly" --entrypoint python3)
    local -a cold=(-I -B /fixture/probe.py session-offline 3)
    acquisition_worker --timeout 30 offline status "$base_image" grants cold || return "$?"
    [[ $status == 3 ]] || return 2
    acquisition_set_route system || return "$?"
    local -a online=(-I -B /fixture/probe.py session-worker "$origin_port")
    acquisition_worker --timeout 30 online status "$base_image" grants online || return "$?"
    [[ $status == 0 ]] || return 2
    local -a final=(-I -B /fixture/probe.py session-offline 0)
    acquisition_worker --timeout 30 offline status "$base_image" grants final || return "$?"
    [[ $status == 0 ]]
}
# The parent holds the checkout lease. Run the acquisition transaction in its
# own controller process so both operations keep their original cleanup state.
if [[ ${1-} == --acquisition-workers ]]; then
    [[ $# == 7 ]] || exit 2
    bundle=$2 endpoint=$3 base_image=$4 fixture=$5 origin_port=$6 owner_receipt=$7
    source "$bundle/acquisition_tool/owner.sh"
    acquisition_scope --endpoint "$endpoint" --bootstrap-image "$base_image" \
        --retired-receipt "$owner_receipt" -- shared_owner_sequence
    exit 0
fi

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
source "$root/tests/acquisition_network/origin.sh" acquisition-owner-network

if [[ ! -v ARTIFACTS_INPUT_ORIGIN || $ARTIFACTS_INPUT_ORIGIN != 'command line' || ! -v ARTIFACTS_INPUT || -z $ARTIFACTS_INPUT || -L $ARTIFACTS_INPUT ]]; then
    printf '%s\n' 'Select ARTIFACTS as an existing owned release directory on the Make command line.' >&2
    exit 2
fi
IFS= read -r -d '' artifacts < <(realpath -ze -- "$ARTIFACTS_INPUT") || exit 2
[[ $artifacts != / && ! $artifacts =~ [[:cntrl:],] && -d $artifacts && $(stat -c %u -- "$artifacts") == "$(id -u)" ]] || exit 2
bundle=$operation_directory/acquisition-source
hub=$operation_record_run/inputs/hub
# Use the installer retained for this test. Never import code from the candidate to admit itself.
manifest_hash=$(python3 -I -S -B - "$artifacts" "$bundle" "$hub" <<'VERIFY'
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[3])
from acquisition_tool import source_update
from provider_core.policy_defaults import policy_default

artifacts, destination = map(Path, sys.argv[1:3])
records = list(artifacts.glob("provider_core-*-release.json"))
if len(records) != 1:
    raise SystemExit(f"Expected one issuer record in {artifacts}, found {len(records)}.")
limit = policy_default("acquisition", "maximum_release_asset_bytes")
issuer = records[0]
record_bytes, _ = source_update._regular_bytes(issuer, maximum_bytes=limit)
record = json.loads(record_bytes)
version = issuer.name.removeprefix("provider_core-").removesuffix("-release.json")
archive_name = f"acquisition-owner-{version}.tar.gz"
names = [name for name in record["files"] if name.startswith("acquisition-owner-") and name.endswith(".tar.gz")]
if names != [archive_name]:
    raise SystemExit(f"Expected only {archive_name} in {issuer}, found {names}.")
archive, _ = source_update._regular_bytes(artifacts / archive_name, maximum_bytes=limit)
inventory = record["acquisition_source_files"]
metadata = inventory.pop("acquisition-manifest.json")
manifest_hash = metadata.pop("sha256")
if not source_update.is_checksum(manifest_hash):
    raise SystemExit(f"Invalid manifest SHA-256 in {issuer}.")
payload, manifest = source_update._admit_archive(
    archive_bytes=archive, expected_archive_sha256=record["files"][archive_name], expected_manifest_sha256=manifest_hash,
)
if manifest["release_version"] != version:
    raise SystemExit(f"{issuer.name} selects {version}, but the authenticated archive declares {manifest['release_version']}.")
manifest_bytes = payload.pop("acquisition-manifest.json")
if inventory != manifest["payload_files"] or metadata != {"size": len(manifest_bytes), "mode": 0o644}:
    raise SystemExit(f"The source inventory in {issuer} differs from {archive_name}.")
destination.mkdir()
members = ((name, data, inventory[name]["mode"]) for name, data in payload.items())
source_update._write_payload(destination, manifest_bytes, members)
destination.chmod(0o700)
print(manifest_hash)
VERIFY
)

start_origin
for iteration in 1 2; do
    owner_receipt=$operation_directory/acquisition-retired-$iteration
    operation_call --controller --acquisition-receipt "$owner_receipt" \
        'ordered acquisition workers' untimed stdio \
        bash "$root/host/tools/acquisition_owner_network_test.sh" --acquisition-workers \
        "$bundle" "$NMR_SELECTED_DOCKER_ENDPOINT" "$base_image" "$fixture" "$origin_port" "$owner_receipt" \
        > "$operation_directory/worker-result"
    cmp -s "$owner_receipt" <(printf 'retired\n')
    python3 -I -S -B - "$operation_directory/worker-result" "$manifest_hash" "$bundle" "$hub" <<'RESULT'
import json, pathlib, stat, sys
sys.path.insert(0, sys.argv[4])
from acquisition_tool.source_update import verify
result = json.loads(pathlib.Path(sys.argv[1]).read_text())
if (set(result) != {"netns", "http", "connect"} or type(result["netns"]) is not int
        or result["http"] is not True or result["connect"] is not True):
    raise SystemExit("Shared owner worker did not prove both proxy paths with JSON-only stdout.")
bundle = pathlib.Path(sys.argv[3])
manifest = verify(bundle, expected_manifest_sha256=sys.argv[2])
for name, entry in (manifest["payload_files"] | {"acquisition-manifest.json": {"mode": 0o644}}).items():
    if stat.S_IMODE((bundle / name).stat().st_mode) != entry["mode"]:
        raise SystemExit(f"Acquisition changed permissions on {name}.")
RESULT
done
printf -v operation_success 'Repeated shared acquisition owner network test passed with unchanged bootstrap.\n'
