#!/usr/bin/env bash
# One captured declaration and complete environment feed the selected Bake target.
set -euo pipefail
umask 077
build_tools=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
[[ $# == 4 ]] || { printf '%s\n' 'Usage: image_build.sh ROOT ENDPOINT PROFILE WHEELHOUSE' >&2; exit 2; }
checkout_root=$1 engine_endpoint=$2 image_profile=$3 wheel_pool=$4
source "$build_tools/package.sh"
package_begin build "$checkout_root" "$engine_endpoint" "$wheel_pool" --profile "$image_profile"
package_check
package_project export "$package_root" "$package_run" "$package_pool"
package_project installation "$package_run"
mapfile -d '' -t install_arguments < "$package_stage/command.argv"
package_worker offline "$package_base" false installation -B /stage/wheelhouse.pyz "${install_arguments[@]}"
operation_call 'Bake plan' 30 stdio "${engine[@]}" buildx bake \
    -f "$package_stage/declaration/compose/images.yaml" --print "$image_profile" > "$package_stage/target.json"
package_project contexts "$package_root" "$package_run" "$image_profile"
mapfile -d '' -t external_images < "$package_stage/external-images.argv"
for external_image in "${external_images[@]}"; do
    operation_metadata "$package_stage/context-image-observed" image inspect --format '{{.Id}}' "$external_image"
done
operation_call --effect 'offline image build' untimed stdio "${engine[@]}" buildx bake --builder default \
    -f "$package_stage/bake.json" "$image_profile" --allow "fs.read=$package_stage" \
    --load --metadata-file "$package_stage/scratch/build-result.json" > "$package_run/logs/build.log" 2>&1
package_project identity "$package_run" "$image_profile" build-result.json
read -r built_image_id < "$package_stage/candidate.id"
operation_metadata "$package_stage/image-observed" image inspect --format '{{.Id}}' "$built_image_id"
package_project admit "$package_run" "$image_profile"
operation_effect_pending=false
