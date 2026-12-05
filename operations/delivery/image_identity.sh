#!/usr/bin/env bash
# Select an explicitly published installed artifact, not current-source equality.
delivery_select_image() {
    operation_call 'select published delivery image' 30 stdio python3 -I -S -B \
        "$root/bootstrap/acquisition/tools/image_build.py" selected-image \
        "$root" delivery "$NMR_SELECTED_DOCKER_ENDPOINT"
}

delivery_admit_release() {
    local selected_image=$1
    operation_run 30 --pull never --network none --read-only --cap-drop ALL \
        --security-opt no-new-privileges:true --memory 128m --pids-limit 16 \
        --tmpfs /tmp:rw,nosuid,nodev,noexec,size=16m \
        --entrypoint /usr/local/bin/python "$selected_image" -I -B -c '
import importlib.metadata, json, pathlib
release = json.loads(pathlib.Path("/opt/provider-tools/delivery-release.json").read_bytes())
if importlib.metadata.version("provider-core") != release["version"]:
    raise SystemExit("Installed provider-core differs from the issued delivery release")
print(json.dumps({key: release[key] for key in ("version", "wheel_sha256")}, sort_keys=True))
' > "$operation_directory/delivery-release.json"
    operation_call 'admit installed delivery release' 30 stdio python3 -I -S -B -c '
import json, pathlib, sys
expected, actual = (json.loads(pathlib.Path(name).read_bytes()) for name in sys.argv[1:])
if actual != {key: expected[key] for key in ("version", "wheel_sha256")}:
    raise SystemExit("Selected delivery image differs from the issued SDK release")
' "$root/requirements/delivery-release.json" "$operation_directory/delivery-release.json"
}
