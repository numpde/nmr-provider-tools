#!/usr/bin/env bash
# A checker is the exact completed build selected in this engine. Source tests
# are separately captured by their owner; no tag or local fingerprint selects it.
checker_admit_tools() {
    checker_image=$(python3 -I -S -B "$root/bootstrap/acquisition/tools/image_build.py" \
        selected-image "$root" checker "$NMR_SELECTED_DOCKER_ENDPOINT") || return "$?"
    operation_metadata "$operation_directory/checker-image" image inspect --format '{{.Id}}' "$checker_image" || return "$?"
    cmp -s "$operation_directory/checker-image" <(printf '%s\n' "$checker_image")
}
