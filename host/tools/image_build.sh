#!/usr/bin/env bash
# Build a captured plan inside the existing operation. Domain artifact recipes
# may supply derived contexts; the same owner admits the exact resulting image.
build_tools=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
# Package resolution uses this same build phase for its resolver image. Avoid
# re-entering package.sh's direct CLI when that already-loaded owner calls us.
if ! declare -F package_capture >/dev/null; then source "$build_tools/package.sh"; fi

image_capture_declaration() {
    local declaration_root=$1 declaration=$operation_record_run/inputs/images.json
    [[ ! -e $declaration ]] || return 0
    operation_call 'render image declarations' 30 stdio "${engine[@]}" compose \
        --project-directory "$declaration_root" --env-file /dev/null \
        -f "$declaration_root/compose/images.yaml" config --no-path-resolution --format json \
        > "$declaration.partial" || return "$?"
    mv -- "$declaration.partial" "$declaration"
}

image_render_targets() {
    local declaration_root=$1 selection=$2
    local -a image_profiles=()
    mapfile -d '' -t image_profiles < "$selection/profiles.argv" || return "$?"
    # With no explicit targets Bake would render its default group.
    if ((${#image_profiles[@]})); then
        operation_call 'render current image targets' 30 stdio "${engine[@]}" buildx bake \
            -f "$declaration_root/compose/images.yaml" --print -- "${image_profiles[@]}" > "$selection/target.json"
    fi
}

image_current_inputs() {
    local image_profile=$1 declaration_root=${2-$operation_project_root} run=$operation_record_run
    image_capture_declaration "$declaration_root" || return "$?"
    package_project image-profile "$run" "$image_profile" || return "$?"
    image_render_targets "$declaration_root" "$run/inputs/image-selection/$image_profile"
}

image_select_deployment() {
    local run=$operation_record_run root=$operation_project_root
    image_capture_declaration "$root" || return "$?"
    package_project deployment-profiles "$run" || return "$?"
    image_render_targets "$root" "$run/inputs/image-selection" || return "$?"
    if [[ ${1-} == --build ]]; then
        operation_read 'inventory deployment images' "${engine[@]}" image ls --all --quiet --no-trunc \
            > "$run/inputs/image-selection/engine.ids" || return "$?"
    fi
    package_project deployment-image-override "$run" "$@"
}

image_observe_buildx() {
    local receipt=$1 status
    shift
    operation_metadata "$operation_record_run/$receipt" buildx "$@" || {
        status=$?
        printf 'Buildx %s failed (status %s). Check %s and %s.stderr.\n' "$1" "$status" "$receipt" "$receipt" >&2
        return "$status"
    }
}

image_reconcile_failed_build() {
    # Admit a failed solve only after every native dependency has finished.
    local refs=$operation_record_run/inputs/scratch/failed-build.refs observations ref
    local -a group=()
    package_project failed-build-refs "$operation_record_run" "$@" > "$refs" || return "$?"
    mapfile -d '' -t group < "$refs" || return "$?"
    observations=logs/buildx-observed/${group[0]}
    mkdir -p -- "$operation_record_run/$observations" || return "$?"
    image_observe_buildx "$observations/driver.txt" inspect default || return "$?"
    for ref in "${group[@]:1}"; do
        image_observe_buildx "$observations/$ref.json" history inspect \
            --builder default "$ref" --format \
            '{"Ref":{{printf "%q" .Ref}},"CompletedAt":{{if .CompletedAt}}{{.CompletedAt.UnixNano}}{{else}}null{{end}},"Status":{{printf "%q" .Status}}}' || return "$?"
    done
    package_project settle-failed-build "$operation_record_run" "$@"
}

image_build_run() {
    [[ ${image_lifecycle_mode-} == exclusive ]] || {
        printf '%s\n' 'Building an image requires an exclusive checkout lease. Retry through make with the current image declaration.' >&2
        return 2
    }
    local image_profile=$1 plan_filename=${2-bake.json} borrowed_context build_stage=$operation_record_run/inputs built_image_id
    local image_identifier image_alias alias_index
    local build_status=0 native_group_path engine_index
    local -a image_aliases=() borrowed_contexts=() context_grants=() prior_native_groups=()
    if [[ $operation_record_run == *_build.in-progress ]]; then
        source "$build_tools/run_recovery.sh"
        recovery_retry_wrappers
    fi
    mkdir -p -- "$build_stage/scratch"
    # A cache hit may reuse a pulled image. Only newly created digest aliases
    # can become this build's ownership facts, never every alias seen afterward.
    operation_read 'observe pre-build image references' "${engine[@]}" image ls --all --digests --no-trunc --format \
        '{"Repository":{{json .Repository}},"Digest":{{json .Digest}},"Tag":{{json .Tag}},"ID":{{json .ID}}}' > "$build_stage/image-digests.before.jsonl"
    package_project build-aliases "$operation_record_run" "$plan_filename" "$image_profile"
    mapfile -d '' -t image_aliases < "$build_stage/build-aliases.argv"
    for ((alias_index=0; alias_index<${#image_aliases[@]}; alias_index+=2)); do
        image_identifier=${image_aliases[alias_index]} image_alias=${image_aliases[alias_index+1]}
        operation_bind_image "$image_identifier" "$image_alias"
    done
    if [[ -f $build_stage/borrowed-contexts.argv ]]; then
        mapfile -d '' -t borrowed_contexts < "$build_stage/borrowed-contexts.argv"
        for borrowed_context in "${borrowed_contexts[@]}"; do context_grants+=(--allow "fs.read=$borrowed_context"); done
    fi
    # Retain Buildx's own state outside the installation context. Only this
    # caller supplies BUILDX_CONFIG; the held Docker client stays isolated.
    local -x BUILDX_CONFIG=$operation_record_run/logs/native-buildx
    local -a held_engine=("${engine[@]}")
    local -a engine=()
    for ((engine_index=0; engine_index<${#held_engine[@]}; engine_index++)); do
        if [[ ${held_engine[engine_index]} == -u && ${held_engine[engine_index+1]-} == BUILDX_CONFIG ]]; then
            engine_index=$((engine_index+1))
        else
            engine+=("${held_engine[engine_index]}")
        fi
    done
    mkdir -p -- "$BUILDX_CONFIG"
    for native_group_path in "$BUILDX_CONFIG/refs/__group__/"*; do
        [[ -f $native_group_path ]] || continue
        prior_native_groups+=("${native_group_path##*/}")
    done
    # Local image identity describes runnable bytes. Per-build attestations vary
    # even on cache hits; retain provenance in this operation's metadata instead.
    local -x BUILDX_METADATA_PROVENANCE=min
    operation_call --effect 'offline image build' untimed stdio "${engine[@]}" buildx bake --builder default \
        -f "$build_stage/build-execution.json" "$image_profile" --allow "fs.read=$build_stage" \
        "${context_grants[@]}" \
        --set '*.network=none' --set '*.pull=false' --provenance=false \
        --load --metadata-file "$build_stage/scratch/build-result.json" > "$operation_record_run/logs/build.log" 2>&1 || build_status=$?
    if [[ $build_status != 0 ]]; then
        printf -v operation_diagnostic '%sOffline build of %q failed (status %s). See logs/build.log in the operation record.\n' \
            "$operation_diagnostic" "$image_profile" "$build_status"
        if "$operation_effect_pending" && "$inference_retirement_confirmed"; then
            if image_reconcile_failed_build "$image_profile" "${prior_native_groups[@]}" \
                2> "$operation_record_run/logs/build-reconciliation.log"; then
                operation_effect_pending=false
            else
                operation_diagnostic+=$'Cannot confirm build completion. See logs/build-reconciliation.log before recovery.\n'
            fi
        fi
        return "$build_status"
    fi
    package_project identity "$operation_record_run" "$image_profile" build-result.json
    read -r built_image_id < "$build_stage/candidate.id"
    operation_metadata "$build_stage/image-observed" image inspect --format '{{.Id}}' "$built_image_id"
    operation_metadata "$build_stage/image-digests.observed.json" image inspect --format '{{json .RepoDigests}}' "$built_image_id"
    package_project admit "$operation_record_run" "$image_profile"
    operation_effect_pending=false
    operation_auto_retire_images=true
    # The operation removes admitted input aliases after all builds/borrowers
    # settle, including later phases that fail before another build starts.
}

image_environment() {
    # Install one complete environment without inventing an application image.
    # Its caller retains the lease through the subsequent test/artifact phase.
    local image_profile=$1
    package_install
    package_project environment "$package_run" "$image_profile"
    image_build_run "$image_profile"
}

image_build_main() {
    set -euo pipefail
    umask 077
    [[ $# == 4 ]] || { printf '%s\n' 'Usage: image_build.sh ROOT ENDPOINT PROFILE WHEELHOUSE' >&2; return 2; }
    local checkout_root=$1 engine_endpoint=$2 image_profile=$3 wheel_pool=$4
    package_begin build "$checkout_root" "$engine_endpoint" "$wheel_pool" --profile "$image_profile"
    image_build_profile "$image_profile"
}

image_build_profile() {
    local image_profile=$1
    if [[ -e $package_stage/environment-only ]]; then
        image_environment "$image_profile"
        return
    fi
    if [[ -e $package_stage/base.txt ]]; then package_install; fi
    operation_call 'Bake plan' 30 stdio "${engine[@]}" buildx bake \
        -f "$package_stage/declaration/compose/images.yaml" --print "$image_profile" > "$package_stage/target.json"
    package_project contexts "$package_root" "$package_run" "$image_profile"
    image_build_run "$image_profile"
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then image_build_main "$@"; fi
