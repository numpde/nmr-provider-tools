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

image_current_inputs() {
    # The caller's captured Compose declaration owns profile membership. Bake
    # separately supplies each built profile's authored recipe.
    local image_profile=$1 declaration_root=${2-$operation_project_root} selection_directory has_build
    image_capture_declaration "$declaration_root" || return "$?"
    selection_directory=$operation_record_run/inputs/image-selection/$image_profile
    mkdir -p -- "$selection_directory"
    has_build=$(python3 -I -S -B -c \
        'import json,sys; print("yes" if "build" in json.load(open(sys.argv[1]))["x-build-targets"][sys.argv[2]] else "no")' \
        "$operation_record_run/inputs/images.json" "$image_profile") || return "$?"
    if [[ $has_build == yes ]]; then
        operation_call 'render current image target' 30 stdio "${engine[@]}" buildx bake \
            -f "$declaration_root/compose/images.yaml" --print "$image_profile" \
            > "$selection_directory/target.json"
    fi
}

image_select_deployment() {
    # One admitted image set serves the operation's probes and final Compose
    # override. Membership comes from its retained rendered deployment graph.
    local image_profile run=$operation_record_run root=$operation_project_root
    local -a image_profiles=()
    image_capture_declaration "$root"
    package_project deployment-profiles "$run"
    mapfile -d '' -t image_profiles < "$run/inputs/image-selection/profiles.argv"
    for image_profile in "${image_profiles[@]}"; do
        image_current_inputs "$image_profile"
        package_project current-image "$root" "$run" "$image_profile" "$NMR_SELECTED_DOCKER_ENDPOINT" \
            > "$run/inputs/image-selection/$image_profile/image.id"
    done
    package_project deployment-image-override "$run"
}

image_build_run() {
    local image_profile=$1 plan_filename=${2-bake.json} borrowed_context build_stage=$operation_record_run/inputs built_image_id
    local image_identifier image_alias alias_index
    local build_status=0 native_group_path native_group_ref native_ref history_observations engine_index
    local -a image_aliases=() borrowed_contexts=() context_grants=() prior_native_groups=() native_group_arguments=()
    mkdir -p -- "$build_stage/scratch"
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
    # A cache hit may reuse a pulled image. Only newly created digest aliases
    # can become this build's ownership facts, never every alias seen afterward.
    operation_read 'observe pre-build image digests' "${engine[@]}" image ls --all --digests --no-trunc --format \
        '{"Repository":{{json .Repository}},"Digest":{{json .Digest}}}' > "$build_stage/image-digests.before.jsonl"
    # Local image identity describes runnable bytes. Per-build attestations vary
    # even on cache hits; retain provenance in this operation's metadata instead.
    local -x BUILDX_METADATA_PROVENANCE=min
    operation_call --effect 'offline image build' untimed stdio "${engine[@]}" buildx bake --builder default \
        -f "$build_stage/build-execution.json" "$image_profile" --allow "fs.read=$build_stage" \
        "${context_grants[@]}" \
        --set '*.network=none' --set '*.pull=false' --provenance=false \
        --load --metadata-file "$build_stage/scratch/build-result.json" > "$operation_record_run/logs/build.log" 2>&1 || build_status=$?
    if [[ $build_status != 0 ]]; then
        if "$operation_effect_pending" && "$inference_retirement_confirmed" \
            && package_project failed-build-refs "$operation_record_run" "$image_profile" "${prior_native_groups[@]}" \
                > "$build_stage/scratch/failed-build.refs" 2> "$operation_record_run/logs/build-reconciliation.log"; then
            mapfile -d '' -t native_group_arguments < "$build_stage/scratch/failed-build.refs"
            native_group_ref=${native_group_arguments[0]}
            history_observations=$operation_record_run/logs/buildx-observed/$native_group_ref
            mkdir -p -- "$history_observations"
            if operation_metadata "$history_observations/driver.txt" buildx inspect default; then
                for native_ref in "${native_group_arguments[@]:1}"; do
                    operation_metadata "$history_observations/$native_ref.json" buildx history inspect \
                        --builder default "$native_ref" --format \
                        '{"Ref":{{printf "%q" .Ref}},"CompletedAt":{{if .CompletedAt}}{{.CompletedAt.UnixNano}}{{else}}null{{end}},"Status":{{printf "%q" .Status}}}' || return "$build_status"
                done
                if package_project settle-failed-build "$operation_record_run" "$image_profile" "${prior_native_groups[@]}" \
                    >> "$operation_record_run/logs/build-reconciliation.log" 2>&1; then
                    operation_effect_pending=false
                fi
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
