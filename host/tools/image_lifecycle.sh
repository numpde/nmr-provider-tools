#!/usr/bin/env bash
# Maintained main-checkout borrowers hold a shared directory lock until cleanup.
image_lifecycle_lock() {
    local mode=$1 project_root=$2 lock_status=0
    # A deployment build and its automatic retirement share one open directory.
    # Check the inode and take the lock even when borrowing a descriptor.
    if [[ -n ${deployment_build_fd-} ]]; then
        if [[ $mode != exclusive || ! $deployment_build_fd =~ ^[0-9]+$ || ! /dev/fd/$deployment_build_fd -ef $project_root ]]; then
            printf 'Cannot continue the deployment build. Check that %q still names the locked checkout and retry.\n' "$project_root" >&2
            return 2
        fi
        exec {image_lifecycle_fd}<&"$deployment_build_fd" || return "$?"
    else
        exec {image_lifecycle_fd}< "$project_root" || return "$?"
    fi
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
