#!/usr/bin/env bash
# SDK product policy sits outside the shipped process/container owner.
source "$root/host/tools/container_operation.sh"

sdk_operation_begin() {
    image_retire_after_success=false
    operation_begin "$root" "$@" || return "$?"
    trap '_sdk_operation_exit "$?"' EXIT
}

_sdk_operation_exit() {
    local status=$1
    if operation_finish "$status"; then status=0; else status=$?; fi
    # Shared cleanup has joined and released its borrow before the SDK's own
    # image-selection policy can request its independent exclusive operation.
    # A print-only reporter can remain unconfirmed after work is settled.
    if [[ $status == 0 && $image_retire_after_success == true && $inference_retirement_confirmed == true ]]; then
        if bash -eu -o pipefail -c 'root=$1; source "$root/operations/docker/image_fingerprint.sh"; sdk_image_retirement --automatic' bash "$root" >&2; then :; else
            printf '%s\n' 'Build completed; automatic image retirement failed. Retry make packages/images/retire with the same Docker context.' >&2
        fi
    fi
    exit "$status"
}
