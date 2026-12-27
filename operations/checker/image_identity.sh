#!/usr/bin/env bash
# A checker is the exact completed build selected in this engine. Source tests
# are separately captured by their owner; no tag or local fingerprint selects it.
checker_admit_tools() {
    checker_image=$(python3 -I -S -B "$HUB_RELEASE_ROOT/hub/image_build.py" \
        selected-image "$root" checker "$NMR_SELECTED_DOCKER_ENDPOINT") || return "$?"
    if operation_metadata "$operation_directory/checker-image" image inspect --format '{{.Id}}' "$checker_image"; then
        :
    else
        local inspect_status=$? evidence_message='Inspection stderr could not be retained.'
        if operation_private_receipt "$operation_directory/checker-image.stderr" \
            && cp -- "$operation_directory/checker-image.stderr" "$operation_log_root/checker-image.stderr"; then
            evidence_message='Private inspection stderr is retained in logs/checker-image.stderr.'
        fi
        printf -v operation_diagnostic \
            '%sCannot inspect the selected checker: checker_image=%q; engine_endpoint=%q; inspect_status=%s. %s Verify the selected engine and run make build PROFILE=checker before retrying.\n' \
            "$operation_diagnostic" "$checker_image" "$NMR_SELECTED_DOCKER_ENDPOINT" "$inspect_status" "$evidence_message"
        return "$inspect_status"
    fi
    cmp -s "$operation_directory/checker-image" <(printf '%s\n' "$checker_image")
}
