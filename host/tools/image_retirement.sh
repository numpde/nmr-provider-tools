#!/usr/bin/env bash
# Remove obsolete images using the shared command and cleanup owner.
# Python compares build records with Docker metadata and selects owned targets.
# This shell rechecks each ID/reference and removes it without force.
# Commands stay here so cancellation and cleanup use the existing shell owner.
# A repository may supply its image-ownership facts through retirement_facts.
retirement_tools=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)

retirement_facts() {
    # The exclusive checkout lease fixes declarations and published ownership.
    # Live engine aliases and container borrowers still refresh per candidate.
    operation_call 'render image declarations' 30 stdio "${engine[@]}" compose \
        --project-directory "$retirement_root" --env-file /dev/null \
        -f "$retirement_root/compose/images.yaml" config --no-path-resolution --format json \
        > "$retirement_run/inputs/declaration.json" || return "$?"
    operation_call 'select owned image outputs' 30 stdio python3 -I -S -B \
        "$retirement_tools/../hub/image_retirement.py" facts "$retirement_run" "$retirement_root" "$NMR_SELECTED_DOCKER_ENDPOINT"
}

retirement_inspect() {
    operation_read 'inspect exact image' "${engine[@]}" image inspect --format \
        '{"Id":{{json .Id}},"RepoTags":{{json .RepoTags}},"RepoDigests":{{json .RepoDigests}}}' "$@"
}

retirement_confirm_removal() {
    local identifier=$1 reference=$2
    operation_read 'observe image reference removal' "${engine[@]}" image ls --all --quiet --no-trunc \
        > "$retirement_run/inputs/absence-image-ids" || return "$?"
    if [[ $reference != "$identifier" ]]; then
        # An image may remain under another producer's reference. Inspect by
        # immutable ID so a rebound mutable name cannot stand in for this fact.
        retirement_inspect_or_absent "$identifier" "$retirement_run/inputs/after-removal.jsonl" || return "$?"
    fi
    operation_call 'confirm reference removal' 30 stdio python3 -I -S -B \
        "$retirement_tools/../hub/image_retirement.py" absent "$retirement_run" "$identifier" "$reference"
}

retirement_inspect_or_absent() {
    local identifier=$1 inspection_path=$2 inspection_status=0
    retirement_image_present=true
    retirement_inspect "$identifier" > "$inspection_path" 2>> "$retirement_run/logs/image-commands.log" || inspection_status=$?
    if [[ $inspection_status == 0 ]]; then return; fi
    printf 'Image inspection for %s exited with status %s.\n' "$identifier" "$inspection_status" >> "$retirement_run/logs/image-commands.log"
    if [[ $inference_cancellation_status != 0 ]]; then return "$inspection_status"; fi
    # Other owners share this engine. A stale inventory is harmless only when
    # a fresh successful observation proves this exact image already absent.
    if "$inference_retirement_confirmed" && ! "$retain_operation" \
        && operation_read 'observe failed image inspection' "${engine[@]}" image ls --all --quiet --no-trunc \
            > "$retirement_run/inputs/absence-image-ids" \
        && operation_call 'confirm inspected image absence' 30 stdio python3 -I -S -B \
            "$retirement_tools/../hub/image_retirement.py" absent "$retirement_run" "$identifier"; then
        retirement_image_present=false
        printf 'Confirmed %s already absent; no removal will be attempted.\n' "$identifier" >> "$retirement_run/logs/image-commands.log"
        return
    fi
    return "$inspection_status"
}

retirement_release_candidates() {
    local identifier reference target_index eligible_index removal_status removal_cancellation eligible retirement_image_present
    local -a candidates=() eligible_targets=()
    : > "$retirement_run/inputs/images.jsonl"
    for identifier in "$@"; do
        retirement_inspect_or_absent "$identifier" "$retirement_run/inputs/current-image.jsonl"
        if "$retirement_image_present"; then
            cat -- "$retirement_run/inputs/current-image.jsonl" >> "$retirement_run/inputs/images.jsonl"
        fi
    done
    operation_call 'select obsolete image IDs' 30 stdio python3 -I -S -B \
        "$retirement_tools/../hub/image_retirement.py" select "$retirement_run" "$retirement_run/inputs/images.jsonl" \
        > "$retirement_run/inputs/candidates"
    mapfile -d '' -t candidates < "$retirement_run/inputs/candidates"
    for ((target_index=0; target_index<${#candidates[@]}; target_index+=2)); do
        identifier=${candidates[target_index]} reference=${candidates[target_index+1]}
        operation_read 'inspect image borrowers' "${engine[@]}" ps --all --quiet --no-trunc \
            --filter "ancestor=$identifier" > "$retirement_run/inputs/borrowers"
        [[ ! -s $retirement_run/inputs/borrowers ]] || continue
        retirement_inspect_or_absent "$identifier" "$retirement_run/inputs/current-image.jsonl"
        "$retirement_image_present" || continue
        operation_call 'recheck image eligibility' 30 stdio python3 -I -S -B \
            "$retirement_tools/../hub/image_retirement.py" eligible "$retirement_run" "$retirement_run/inputs/current-image.jsonl" \
            > "$retirement_run/inputs/eligible"
        mapfile -d '' -t eligible_targets < "$retirement_run/inputs/eligible"
        eligible=false
        for ((eligible_index=0; eligible_index<${#eligible_targets[@]}; eligible_index+=2)); do
            if [[ ${eligible_targets[eligible_index]} == "$identifier" && ${eligible_targets[eligible_index+1]} == "$reference" ]]; then eligible=true; break; fi
        done
        "$eligible" || continue
        removal_status=0
        operation_call --effect 'release owned image reference' 30 stdio "${engine[@]}" image rm --no-prune "$reference" \
            >> "$retirement_run/logs/image-commands.log" 2>&1 || removal_status=$?
        removal_cancellation=$inference_cancellation_status
        if [[ $removal_status != 0 ]]; then
            # Cleanup owns absence, while the log retains the failed command.
            if "$inference_retirement_confirmed" && ! "$retain_operation" \
                && retirement_confirm_removal "$identifier" "$reference" \
                && operation_call 'record removed image' 30 stdio python3 -I -S -B \
                    "$retirement_tools/../hub/image_retirement.py" removed "$retirement_run" "$reference"; then
                operation_effect_pending=false
                printf 'Confirmed reference %s no longer bound to %s after image removal exited with status %s; the command did not report success.\n' \
                    "$reference" "$identifier" "$removal_status" >> "$retirement_run/logs/image-commands.log"
                if [[ $removal_cancellation != 0 ]]; then exit "$removal_cancellation"; fi
                continue
            fi
            exit "$removal_status"
        fi
        retirement_confirm_removal "$identifier" "$reference"
        operation_effect_pending=false
        operation_call 'record removed image' 30 stdio python3 -I -S -B \
            "$retirement_tools/../hub/image_retirement.py" removed "$retirement_run" "$reference"
    done
}

image_retirement_run() {
    set -euo pipefail
    umask 077
    local retirement_root=$1 endpoint=$2 automatic=${3-false} begin_status final_inventory
    local retirement_run
    local -a identifiers=()
    # Keep the lease available to EXIT after a failed command unwinds this function.
    image_lifecycle_fd=${4-}
    export NMR_SELECTED_DOCKER_ENDPOINT=$endpoint
    source "$retirement_tools/container_operation.sh"
    # Do not wrap the complete function in if/||: that disables failure exit.
    if operation_begin --exclusive "$retirement_root" retire images retirement.json; then :; else
        begin_status=$?
        if [[ $automatic == true && $begin_status == 75 ]]; then return 0; fi
        return "$begin_status"
    fi
    retirement_root=$operation_project_root retirement_run=$operation_record_run
    operation_call 'admit settled image owners' 30 stdio python3 -I -S -B \
        "$retirement_tools/../hub/image_retirement.py" guard "$retirement_run" "$retirement_root" "$endpoint"
    retirement_facts > "$retirement_run/inputs/ownership.json"
    operation_read 'inventory engine images' "${engine[@]}" image ls --all --quiet --no-trunc \
        > "$retirement_run/inputs/image-ids"
    operation_call 'select owned engine images' 30 stdio python3 -I -S -B \
        "$retirement_tools/../hub/image_retirement.py" inventory "$retirement_run" \
        > "$retirement_run/inputs/owned-image-ids"
    mapfile -t identifiers < "$retirement_run/inputs/owned-image-ids"
    # When no owned image needs inspection the first complete listing is
    # already final. Still mark missing outputs from that observation.
    final_inventory=$retirement_run/inputs/image-ids
    if ((${#identifiers[@]})); then
        retirement_release_candidates "${identifiers[@]}"
        final_inventory=$retirement_run/inputs/final-image-ids
        operation_read 'verify final image inventory' "${engine[@]}" image ls --all --quiet --no-trunc > "$final_inventory"
    fi
    operation_call 'mark fully absent build outputs retired' 30 stdio python3 -I -S -B \
        "$retirement_tools/../hub/image_retirement.py" mark-retired "$retirement_run" \
        "$retirement_root" "$endpoint" "$final_inventory" \
        > "$retirement_run/inputs/retired-build-runs"
    operation_success='Image retirement completed; current selections, aliases and container borrowers remain protected.'
    exit 0
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then image_retirement_run "$@"; fi
