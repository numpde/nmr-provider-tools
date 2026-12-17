#!/usr/bin/env bash
# Maintained main-checkout borrowers hold a shared directory lock until cleanup.
image_lifecycle_lock() {
    local mode=$1 project_root=$2 lock_status=0
    exec {image_lifecycle_fd}< "$project_root"
    if [[ $mode == shared ]]; then
        flock --shared --wait 60 "$image_lifecycle_fd" || lock_status=$?
    elif [[ $mode == exclusive ]]; then
        flock --exclusive --nonblock "$image_lifecycle_fd" || lock_status=$?
    else
        return 2
    fi
    if [[ $lock_status != 0 ]]; then
        printf 'Cannot acquire %s checkout lease for %q (flock status %s); ownership is unproven. Let active checkout operations retire before retrying.\n' \
            "$mode" "$project_root" "$lock_status" >&2
        return 75
    fi
    image_lifecycle_mode=$mode
}

image_lifecycle_unlock() {
    exec {image_lifecycle_fd}<&-
    unset image_lifecycle_fd image_lifecycle_mode
}
