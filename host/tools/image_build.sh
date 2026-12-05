#!/usr/bin/env bash
# One exclusive caller owns captured selection, both verifications and Bake.
set -euo pipefail
umask 077
tools=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
root=$1 endpoint=$2 profile=$3 pool=$4 projection=$5
pool=$(realpath -e -- "$pool")
[[ ! $root =~ [[:cntrl:],] && ! $pool =~ [[:cntrl:],] ]] || {
    printf '%s\n' 'Cannot mount build inputs: paths contain control characters or commas.' >&2
    exit 2
}
cd -- "$root"
export PYTHONPATH=$root NMR_SELECTED_DOCKER_ENDPOINT=$endpoint
source "$tools/container_operation.sh"
operation_begin --exclusive "$root"
run= build_pending=false
finish_build() {
    local status=$? finish_status
    trap - EXIT
    if operation_finish "$status" keep-lease; then finish_status=0; else finish_status=$?; fi
    if [[ -n $run && -d $run ]]; then
        if [[ $finish_status == 0 ]]; then
            if python3 -I -S -B "$tools/image_build.py" publish "$root" "$run" "$profile"; then
                run=${run%.in-progress}
            else finish_status=$?; fi
        fi
        if [[ $finish_status != 0 && -d $run ]] && "$operation_resources_retired" && ! "$build_pending"; then
            if python3 -I -S -B "$tools/work.py" --root "$root" fail "$run" --exit-status "$finish_status"; then
                run=${run%.in-progress}.failed
            fi
        fi
    fi
    if [[ -n $run && ! -d $run ]]; then
        if [[ -d ${run%.in-progress} ]]; then
            run=${run%.in-progress}
        elif [[ -d ${run%.in-progress}.failed ]]; then
            run=${run%.in-progress}.failed
        fi
    fi
    if [[ -n $run ]]; then printf 'Build evidence: %s\n' "$run" >&2; fi
    image_lifecycle_unlock || { if [[ $finish_status == 0 ]]; then finish_status=2; fi; }
    exit "$finish_status"
}
trap finish_build EXIT
revision=$(
    for variable in ${!GIT_@}; do unset "$variable"; done
    git -C "$root" rev-parse --verify HEAD
)
run=$(python3 -I -S -B "$tools/work.py" --root "$root" begin --operation build \
    --profile "$profile" --engine "$endpoint" --revision "$revision" --output images.json --wheelhouse "$pool")
stage=$run/inputs
printf 'Build record: %s\n' "$run" >&2
project() { operation_call 'build input projection' untimed stdio python3 -B -m "$projection" "$@" "$stage" "$profile" "$pool"; }
project capture
operation_call 'build declaration capture' untimed stdio python3 -I -S -B "$tools/image_build.py" declaration "$root" "$run"
operation_call 'Bake plan' 30 stdio "${engine[@]}" buildx bake -f "$stage/declaration/compose/images.yaml" --print "$profile" > "$stage/target.json"
project target
operation_call 'build source capture' untimed stdio python3 -I -S -B "$tools/image_build.py" contexts "$root" "$run" "$profile"
read -r base < "$stage/base.txt"
operation_metadata "$stage/base-observed" image inspect --format '{{.Id}}' "$base"
grants=(--pull never --network none --read-only --cap-drop ALL --security-opt no-new-privileges
    --pids-limit 64 --cpus 2 --memory 4g --tmpfs /tmp:rw,nosuid,nodev,size=3g
    --env HOME=/tmp --env PROVIDER_CORE_IN_CONTAINER=1
    --mount "type=bind,src=$pool,dst=/pool,readonly" --mount "type=bind,src=$stage,dst=/stage,readonly")
operation_run untimed --user 65532:65532 "${grants[@]}" --entrypoint python "$base" \
    -B /stage/wheelhouse.pyz check --lock /stage/pylock.toml --pool /pool \
    > "$stage/checked.json"
python3 -I -S -B "$tools/image_build.py" export "$root" "$run" "$pool"
operation_metadata "$stage/security-options.json" info --format '{{json .SecurityOptions}}'
python3 -I -S -B "$tools/image_build.py" rootless "$stage/security-options.json"
operation_run untimed --user 0:0 "${grants[@]}" \
    --mount "type=bind,src=$stage/scratch,dst=/scratch" --env UV_CACHE_DIR=/scratch \
    --entrypoint python "$base" -B /stage/wheelhouse.pyz check --lock /stage/pylock.toml --pool /pool \
    --requirements /scratch/install.txt --destination-map /stage/destinations.json \
    > "$stage/installation.json"
build_pending=true
retain_operation=true
operation_call 'offline Bake build' untimed stdio "${engine[@]}" buildx bake --builder default \
    -f "$stage/bake.json" "$profile" --allow "fs.read=$stage/source-capture/source" --allow "fs.read=$stage/wheels" --allow "fs.read=$stage/scratch" \
    --set "$profile.contexts.wheels=$stage/wheels" --set "$profile.contexts.installation=$stage/scratch" \
    --load --metadata-file "$stage/scratch/build-result.json" > "$run/logs/build.log" 2>&1
python3 -I -S -B "$tools/image_build.py" identity "$run" "$profile"
read -r candidate < "$stage/candidate.id"
operation_metadata "$stage/image-observed" image inspect --format '{{.Id}}' "$candidate"
python3 -I -S -B "$tools/image_build.py" admit "$run" "$profile"
retain_operation=false
build_pending=false
