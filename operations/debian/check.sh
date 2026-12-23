#!/usr/bin/env bash
# Run from a provider checkout. Use the same signed resolution as a reviewed refresh.
set -euo pipefail
snapshot=$(date -u +%Y%m%dT000000Z)
profiles=$(docker --context "$DOCKER_CONTEXT" compose --project-directory "$PWD" --env-file /dev/null \
    -f compose/images.yaml config --no-path-resolution --format json |
    jq -er '."x-build-targets" | to_entries | map(select(.value."x-package"."os-packages"))
            | unique_by(.value."x-package"."os-packages".lock) | .[].key')

while IFS= read -r profile; do
    printf 'Checking %s/%s at %s\n' "${PWD##*/}" "$profile" "$snapshot"
    stage_log=$(make packages/stage PROFILE="$profile" DOCKER_CONTEXT="$DOCKER_CONTEXT" \
        WHEELHOUSE="$WHEELHOUSE" NETWORK_INTERFACE="$NETWORK_INTERFACE" DEBIAN_SNAPSHOT="$snapshot" 2>&1) || {
        printf '%s\n' "$stage_log" >&2
        exit 1
    }
    printf '%s\n' "$stage_log"
    run=$(sed -n 's/^Operation record: \(.*_lock\)\.in-progress$/\1/p' <<< "$stage_log")
    [[ $run == "$PWD"/tmp/*_lock ]] || { echo 'Cannot locate the completed package stage.' >&2; exit 1; }

    # Both inputs were captured by this operation. A cutoff change alone needs no action.
    changes=$(jq -rs '
        .[0].archives as $old | .[1].archives as $new |
        (($old + $new) | keys[]) as $name |
        select($old[$name] != $new[$name]) |
        $old[$name].version as $before | $new[$name].version as $after |
        if $before == $after then "\($name) \($after) archive metadata changed"
        else "\($name)  \($before // "absent") -> \($after // "absent")  \($new[$name].archive // "removed")"
        end
    ' "$run/inputs/previous.lock" "$run/inputs/os-packages.lock")
    if [[ -n $changes ]]; then
        printf 'Review %s\n%s\n' "$run" "$changes"
        notify-send "Debian changes for ${PWD##*/}/$profile" "$changes"
    fi
done <<< "$profiles"
