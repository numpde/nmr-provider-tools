#!/usr/bin/env bash
# SDK image retirement:
#   Ask the existing checker and delivery owners for their current input IDs.
#   Project SDK image labels into owned tags and current images.
#   Pass those facts to the common retirement loop; keep all Docker effects there.
image_fingerprint() {
    local path mode target=$1
    shift
    for path in "$@"; do
        if [[ ! -f $root/$path || -L $root/$path ]]; then
            printf 'Cannot identify image inputs: expected a regular file at %q.\n' "$root/$path" >&2
            return 2
        fi
    done
    (
        cd -- "$root" || exit "$?"
        printf '%s\0' linux/amd64 "$target" || exit "$?"
        for path in "$@"; do
            mode=$(stat -c %a -- "$path") || exit "$?"
            printf '%s\0%s\0' "$path" "$mode" || exit "$?"
            sha256sum -- "$path" || exit "$?"
        done
    ) | sha256sum | cut -d ' ' -f 1
}

sdk_image_retirement() {
    local automatic=false staged_image=
    if [[ ${1-} == --automatic ]]; then automatic=true; shift; fi
    [[ $# == 0 ]] || return 2
    if [[ $automatic == false && ${DOCKER_CONTEXT_INPUT_ORIGIN-} != 'command line' ]]; then
        printf '%s\n' 'Use make packages/images/retire DOCKER_CONTEXT=<local-context>.' >&2
        return 2
    fi
    source "$root/host/tools/docker_context.sh"
    select_docker_context
    [[ -d $root/.git ]] || { printf '%s\n' 'Image retirement requires the main checkout.' >&2; return 2; }
    if [[ ${SHARED_RUNTIME_IMAGE_INPUT_ORIGIN-} == 'command line' ]]; then
        staged_image=${SHARED_RUNTIME_IMAGE_INPUT-}
        [[ $staged_image =~ ^sha256:[0-9a-f]{64}$ ]] || {
            printf '%s\n' 'SHARED_RUNTIME_IMAGE must be an immutable image ID.' >&2; return 2;
        }
    fi
    source "$root/host/tools/image_retirement.sh"
    retirement_facts() {
        operation_call 'read current SDK image inputs' 30 stdio bash -eu -o pipefail -c '
            root=$1
            source "$root/operations/checker/image_identity.sh"
            checker_fingerprint checker
            source "$root/operations/delivery/image_identity.sh"
            delivery_recipe_identity
            checker_fingerprint bootstrap
        ' bash "$root" > "$retirement_run/inputs/current-inputs"
        if [[ -e $retirement_run/inputs/initial-inputs ]]; then
            cmp -s "$retirement_run/inputs/initial-inputs" "$retirement_run/inputs/current-inputs" || {
                printf '%s\n' 'Cannot retire SDK images: construction inputs changed during retirement.' >&2; return 2;
            }
        else
            cp -- "$retirement_run/inputs/current-inputs" "$retirement_run/inputs/initial-inputs"
        fi
        operation_call 'project SDK image ownership' 30 stdio python3 -I -S -B \
            "$root/operations/docker/adapters/docker_inspection.py" "$retirement_run/inputs/images.jsonl" \
            "$retirement_run/inputs/current-inputs" "$staged_image"
    }
    image_retirement_run "$root" "$NMR_SELECTED_DOCKER_ENDPOINT" "$automatic"
}
