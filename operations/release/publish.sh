#!/usr/bin/env bash
# GitHub-only releases follow pay-to-play-wire 4c92a3b tools/ops/publish.sh.
# Prepare freezes clean source and qualifies exact bytes. Publish consumes that
# reviewable directory, uploads a draft, then verifies downloaded bytes first.
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
cd -- "$root"
[[ $# == 1 && $1 =~ ^(prepare|release)$ ]] || exit 2
action=$1
package=provider-core
if [[ ${PACKAGE_INPUT_ORIGIN-undefined} != undefined ]]; then
    [[ $PACKAGE_INPUT_ORIGIN == 'command line' && -v PACKAGE_INPUT ]] || { printf '%s\n' 'Supply PACKAGE on the Make command line.' >&2; exit 2; }
    package=$PACKAGE_INPUT
fi
case $package in
    provider-core) tag_prefix=v; distribution=provider_core ;;
    nmr-diagnostics) tag_prefix=nmr-diagnostics-v; distribution=nmr_diagnostics ;;
    *) printf '%s\n' 'PACKAGE must be provider-core or nmr-diagnostics.' >&2; exit 2 ;;
esac
[[ -v TAG_INPUT_ORIGIN && $TAG_INPUT_ORIGIN == 'command line' && -v TAG_INPUT && $TAG_INPUT =~ ^${tag_prefix}(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] \
    || { printf 'Supply TAG=%sX.Y.Z on the Make command line.\n' "$tag_prefix" >&2; exit 2; }
tag=$TAG_INPUT
version=${tag#"$tag_prefix"}
release_arguments="TAG=$tag"
if [[ $package != provider-core ]]; then release_arguments="PACKAGE=$package $release_arguments"; fi
# One shared owner encloses the complete fixed release transaction.
# Prepare captures source once, builds and qualifies through its prepared roles.
# Publish captures the reviewed bytes, admits immutable remote state, then writes.
# Every uncertain remote write remains an unfinished operation with its evidence.
source "$root/packages/provider-core/sdk_build/provider_core.sh"
fail() { printf '%s\n' "$1" >&2; exit 2; }
report_preparation_failure() {
    local stage=$1 status=$2 log=$3 summary="$scratch/release-failures.txt"
    printf '%s %s failed (exit %s). Full log: %s\n' "$title" "$stage" "$status" "$log" >&2
    if grep -q '^=== PROVIDER-CORE FAILURE SUMMARY' "$log"; then
        sed -n '/^=== PROVIDER-CORE FAILURE SUMMARY/,/^=== END PROVIDER-CORE FAILURE SUMMARY ===/p' "$log" > "$summary"
    else
        tail -n 35 -- "$log" > "$summary"
    fi
    printf 'Failure index: %s\n' "$summary" >&2
    cat -- "$summary" >&2
}
private_directory() {
    local label=$1 directory=$2
    # Keep one diagnostic for missing paths instead of leaking realpath -e errors.
    if [[ $directory != /* || $directory == / || $directory =~ [[:cntrl:],] \
          || ! -d $directory || -L $directory ]]; then
        if [[ $label == OUTPUT ]]; then
            fail "OUTPUT must be an existing canonical absolute directory below /, without symlinks or mount delimiters. Create a fresh one with: mkdir -m 700 -p -- release-artifacts/$tag"
        fi
        fail 'ARTIFACTS must be the existing reviewed publish/prepare OUTPUT root (with artifacts/ and qualification logs); do not create a new empty directory.'
    fi
    if [[ $(realpath -e -- "$directory") != "$directory" \
          || $(stat -c '%u:%a' -- "$directory") != "$(id -u):700" ]]; then
        if [[ $label == OUTPUT ]]; then
            fail 'OUTPUT must be canonical, owned by the invoking user, and mode 0700. Preserve prior release evidence and choose another empty destination.'
        fi
        fail 'ARTIFACTS must be the canonical mode-0700 reviewed publish/prepare OUTPUT root, owned by this user; correct the selected prepared directory rather than creating an empty one.'
    fi
}
require_clean_source() {
    local checkout_status
    checkout_status=$(git status --porcelain) || fail 'Cannot inspect Git checkout status; no clean-source claim was established.'
    [[ -z $checkout_status ]] || fail 'Commit or remove pending checkout changes before preparing or publishing a release.'
}
require_unchanged_source() {
    local observed
    observed=$(git rev-parse HEAD) || fail 'Cannot inspect the source revision; retain these release inputs.'
    [[ $observed == "$commit" ]] || fail 'The source revision changed during release preparation; retain these inputs.'
    require_clean_source
}
for git_variable in ${!GIT_@}; do unset "$git_variable"; done
require_clean_source
commit=$(git rev-parse HEAD) || fail 'Cannot inspect the committed source revision.'
shopt -s nullglob
notes=("$root"/notes/*_release_"$tag".md)
[[ ${#notes[@]} == 1 && -f ${notes[0]} && ! -L ${notes[0]} && -s ${notes[0]} ]] \
    || fail "Write exactly one nonempty authored notes/NNN_release_$tag.md before committing the release source."
wheel=$distribution-$version-py3-none-any.whl
sdist=$distribution-$version.tar.gz
lock=provider_core-$version-install.lock
native_lock=provider_core-$version-native-install.lock
record=$distribution-$version-release.json
manifest=$distribution-$version-sha256.json
acquisition=acquisition-owner-$version.tar.gz
metadata=$wheel.metadata
listing=$distribution-$version-simple.html
names=("$wheel" "$metadata" "$listing" "$sdist" "$record" "$manifest")
title="$package $version"
host_only=false
if [[ $package == provider-core ]]; then
    sdk_version=$(python3 -I -S -B -c 'import tomllib; print(tomllib.load(open("packages/provider-core/pyproject.toml", "rb"))["project"]["version"])')
    if [[ $sdk_version == "$version" ]]; then
        names+=("$lock" "$native_lock" "$acquisition")
    else
        host_only=true
        title="NMR provider host tools $version"
        names=("$acquisition" "$record" "$manifest")
    fi
fi

host_artifacts() {
    local sdk_artifacts_readonly=false
    if [[ $1 == qualify ]]; then sdk_artifacts_readonly=true; fi
    sdk_worker backend -m operations.release.host "$1" --version "$version" --revision "$sdk_revision"
}

if [[ $action == prepare ]]; then
    if [[ ! -v OUTPUT_INPUT_ORIGIN || $OUTPUT_INPUT_ORIGIN != 'command line' || ! -v OUTPUT_INPUT || -z $OUTPUT_INPUT ]]; then
        printf '%s\n' 'publish/prepare requires OUTPUT=<absolute path to an existing empty caller-owned mode-0700 directory>.' >&2
        printf 'For TAG=%s, from the repository root:\n' "$tag" >&2
        printf '  mkdir -m 700 -p -- release-artifacts/%s\n' "$tag" >&2
        printf '  make publish/prepare %s DOCKER_CONTEXT=<context> WHEELHOUSE=<cache-dir> OUTPUT="$PWD/release-artifacts/%s"\n' "$release_arguments" "$tag" >&2
        printf '%s\n' 'WHEELHOUSE is a separate dependency cache. OUTPUT receives artifacts/, release-build.log, release-test.log, and release-notes.md.' >&2
        exit 2
    fi
    private_directory OUTPUT "$OUTPUT_INPUT"
    [[ -z $(find "$OUTPUT_INPUT" -mindepth 1 -maxdepth 1 -print -quit) ]] || fail 'OUTPUT must be empty; no files were written. Preserve previous evidence and use another empty directory with mode 0700.'
    scratch=$OUTPUT_INPUT
    roles=(backend native api qualification acquisition-bootstrap)
    build=(sdk_build_artifacts)
    qualify=(sdk_qualify_artifacts)
    if "$host_only"; then
        roles=(backend acquisition-bootstrap)
        build=(host_artifacts build)
        qualify=(host_artifacts qualify)
    elif [[ $package == nmr-diagnostics ]]; then
        roles=(diagnostics-backend)
    fi
    sdk_begin release-prepare "$package" "$package" "${roles[@]}"
    [[ $sdk_revision == "$commit" ]] || fail 'Source changed before release capture; prepare the intended committed revision.'
    mkdir -m 700 -- "$scratch/artifacts"
    cp -- "${notes[0]}" "$scratch/release-notes.md"
    sdk_artifacts=$scratch/artifacts
    if "${build[@]}" > "$scratch/release-build.log" 2>&1; then
        :
    else
        status=$?
        report_preparation_failure build "$status" "$scratch/release-build.log"
        exit "$status"
    fi
    "$host_only" || [[ -f $scratch/artifacts/$wheel && -f $scratch/artifacts/$sdist ]] || fail 'TAG must match the built package version.'
    if "${qualify[@]}" > "$scratch/release-test.log" 2>&1; then
        :
    else
        status=$?
        report_preparation_failure qualification "$status" "$scratch/release-test.log"
        exit "$status"
    fi
    require_unchanged_source
    printf 'Prepared %s in %s. Review artifacts/, release-build.log, release-test.log and release-notes.md, then run:\n  make publish/release %s ARTIFACTS=%q\n' "$tag" "$scratch" "$release_arguments" "$scratch"
    exit
fi

if [[ ! -v ARTIFACTS_INPUT_ORIGIN || $ARTIFACTS_INPUT_ORIGIN != 'command line' || ! -v ARTIFACTS_INPUT || -z $ARTIFACTS_INPUT ]]; then
    fail "publish/release requires ARTIFACTS=<absolute path to the reviewed publish/prepare OUTPUT directory>. Example: make publish/release $release_arguments ARTIFACTS=\"\$PWD/release-artifacts/$tag\". Supply the whole directory, not its artifacts/ child."
fi
private_directory ARTIFACTS "$ARTIFACTS_INPUT"
[[ -d $ARTIFACTS_INPUT/artifacts && -f $ARTIFACTS_INPUT/release-build.log \
    && -f $ARTIFACTS_INPUT/release-test.log && -f $ARTIFACTS_INPUT/release-notes.md ]] \
    || fail 'ARTIFACTS must point to the whole reviewed publish/prepare OUTPUT root containing artifacts/, release-build.log, release-test.log and release-notes.md; do not select the artifacts/ child.'
publication_inputs=$ARTIFACTS_INPUT
umask 077
source "$sdk_tools/container_operation.sh"
operation_begin --exclusive --host "$root" release-publish "$package" release.json
scratch=$operation_record_run/inputs/publication
mkdir -m 700 -- "$scratch"
# Retain the exact reviewed bytes and remote receipts under the ordinary lane.
mkdir -m 700 -- "$scratch/assets"
for name in "${names[@]}"; do
    operation_call 'capture qualified artifact' 30 stdio cp --no-dereference -- "$publication_inputs/artifacts/$name" "$scratch/assets/$name"
    [[ -f $scratch/assets/$name && ! -L $scratch/assets/$name ]] || fail 'Every release artifact must be a regular file without a link.'
done
for name in release-build.log release-test.log release-notes.md; do
    operation_call 'capture release evidence' 30 stdio cp --no-dereference -- "$publication_inputs/$name" "$scratch/$name"
    [[ -f $scratch/$name && ! -L $scratch/$name ]] || fail 'Release logs and authored notes must be regular files without links.'
done
cmp -s -- "${notes[0]}" "$scratch/release-notes.md" || fail 'Prepared release prose differs from the committed authored note; prepare the intended source again.'
[[ $(python3 -I -S -B -c 'import json, pathlib, sys; print(json.loads(pathlib.Path(sys.argv[1]).read_text())["source_revision"])' "$scratch/assets/$record") == "$commit" ]] \
    || fail 'Prepared artifacts must identify the current committed source.'

verify_qualified_artifacts() {
    local marker checksum name extra
    local -A qualified=()
    while read -r marker checksum name extra; do
        [[ $marker == QUALIFIED_SHA256 ]] || continue
        allowed=false
        for expected in "${names[@]}"; do if [[ $name == "$expected" ]]; then allowed=true; break; fi; done
        "$allowed" || fail 'Qualification returned an unexpected artifact name.'
        [[ -z $extra && $checksum =~ ^[0-9a-f]{64}$ && ! -v qualified["$name"] ]] \
            || fail 'Qualification returned a malformed or duplicate artifact receipt.'
        qualified["$name"]=$checksum
    done < "$scratch/release-test.log"
    [[ ${#qualified[@]} == ${#names[@]} ]] || fail 'Exact installed-artifact qualification did not return every artifact hash.'
    for name in "${names[@]}"; do
        [[ $(sha256sum "$scratch/assets/$name" | cut -d ' ' -f1) == "${qualified[$name]}" ]] \
            || fail 'Release artifact bytes differ from the successful qualification receipt.'
    done
}
verify_qualified_artifacts
mapfile -t push_urls < <(git remote get-url --push --all origin)
[[ ${#push_urls[@]} == 1 ]] || fail 'Origin must have exactly one GitHub push URL.'
push_url=${push_urls[0]}
case "$push_url" in
    git@github.com:*|https://github.com/*|ssh://git@github.com/*) ;;
    *) fail 'Origin must use a canonical github.com push URL without embedded credentials.' ;;
esac
routing_status=0
operation_call 'Git URL routing inspection' 30 stdio git config --null --get-regexp '^url\..*\.(insteadof|pushinsteadof)$' > "$scratch/url-rewrites" || routing_status=$?
[[ $routing_status == 0 || $routing_status == 1 ]] || fail 'Cannot inspect Git URL routing; retain the response before retrying.'
while IFS= read -r -d '' rule; do
    [[ $rule == *$'\n'* ]] || fail 'Git returned malformed URL routing configuration.'
    prefix=${rule#*$'\n'}
    [[ $push_url != "$prefix"* ]] || fail 'A Git URL rewrite matches the captured destination; choose canonical routing before publication.'
done < "$scratch/url-rewrites"
github_publication=$root/host/adapters/github_publication.sh
source "$github_publication"
operation_call 'capture committed publication policy pin' 30 stdio git show "$commit:operations/release/github_release.source" \
    > "$scratch/github_release.source"
read -r validation_revision validation_checksum < "$scratch/github_release.source"
github_validation=$scratch/github_release.py
operation_call 'acquire pinned publication policy' 30 stdio bash "$github_publication" acquire-validation "$validation_revision" \
    > "$github_validation"
[[ $(sha256sum "$github_validation" | cut -d ' ' -f1) == "$validation_checksum" ]] \
    || fail 'Cannot admit the publication policy: captured source bytes differ from the committed SHA-256 pin; no release writes were attempted.'
operation_call 'GitHub repository inspection' 30 stdio bash "$github_publication" inspect-repository "$push_url" > "$scratch/repository"
repository=$(cat "$scratch/repository")
[[ $repository == numpde/nmr-provider-tools ]] || fail 'Origin must identify numpde/nmr-provider-tools.'
resource_status=0
operation_call 'existing GitHub release inspection' 30 stdio bash "$github_publication" inspect-release "$repository" "$tag" \
    > "$scratch/existing-release" 2> "$scratch/existing-release.stderr" || resource_status=$?
draft_id=
release_state=absent
case "$(python3 -I -S -B "$github_validation" lookup "$resource_status" "$scratch/existing-release")" in
    exists)
        observed_identity=$(python3 -I -S -B "$github_validation" identity "$tag" "$commit" "$scratch/existing-release") \
            || fail 'Cannot identify the release and its qualified source; no remote writes were attempted.'
        read -r draft_id release_state <<< "$observed_identity"
        existing_asset_action=inspect-draft-assets
        if [[ $release_state == published ]]; then existing_asset_action=download-published; fi
        operation_call 'inspect existing GitHub release assets' 120 stdio bash "$github_publication" "$existing_asset_action" "$github_validation" \
            "$repository" "$draft_id" "$tag" "$title" "$scratch/release-notes.md" \
            "$scratch/existing-assets" "${names[@]}" release-build.log release-test.log
        for name in "${names[@]}" release-build.log release-test.log; do
            qualified_file=$scratch/assets/$name
            if [[ $name == release-build.log || $name == release-test.log ]]; then qualified_file=$scratch/$name; fi
            if [[ -f $scratch/existing-assets/$name ]]; then
                cmp -- "$qualified_file" "$scratch/existing-assets/$name" \
                    || fail 'Existing release bytes differ from the qualified release; no remote writes were attempted.'
            fi
        done
        ;;
    absent) ;;
    *) fail 'Cannot establish release absence; inspect the retained response before retrying.' ;;
esac
if [[ $release_state == published ]]; then
    require_unchanged_source
    printf 'Confirmed already published %s\n' "$(github_release_url "$repository" "$tag")"
else
    if git show-ref --verify --quiet "refs/tags/$tag"; then
        [[ $(git rev-parse "$tag^{}") == "$commit" ]] || fail 'The existing local tag identifies another source commit.'
    else
        git tag -a "$tag" "$commit" -m "Release $title"
    fi
    require_unchanged_source
    operation_call --effect 'release tag push' 120 stdio bash "$github_publication" push-tag "$push_url" "refs/tags/$tag:refs/tags/$tag"
    operation_effect_pending=false
    if [[ -z $draft_id ]]; then
        operation_call --effect 'draft release creation' 120 stdio bash "$github_publication" create-draft "$repository" "$tag" "$title" \
            "$scratch/release-notes.md" "$scratch/assets/"* "$scratch/release-build.log" "$scratch/release-test.log"
        operation_effect_pending=false
        operation_call 'created draft inspection' 30 stdio bash "$github_publication" inspect-release "$repository" "$tag" > "$scratch/draft-release"
        observed_identity=$(python3 -I -S -B "$github_validation" identity "$tag" "$commit" "$scratch/draft-release") \
            || fail 'Cannot identify the created draft; retain it and inspect the captured response before continuing.'
        read -r draft_id release_state <<< "$observed_identity"
        [[ $release_state == draft ]] || fail 'The created release is already public; retry to verify it without publication writes.'
    else
        for name in "${names[@]}" release-build.log release-test.log; do
            [[ ! -f $scratch/existing-assets/$name ]] || continue
            qualified_file=$scratch/assets/$name
            if [[ $name == release-build.log || $name == release-test.log ]]; then qualified_file=$scratch/$name; fi
            operation_call --effect 'upload missing qualified draft asset' 120 stdio \
                bash "$github_publication" upload-asset "$repository" "$draft_id" "$qualified_file"
            operation_effect_pending=false
        done
    fi
    operation_call 'uploaded draft acquisition' 120 stdio bash "$github_publication" download-draft "$github_validation" "$repository" "$draft_id" "$tag" "$title" "$scratch/release-notes.md" \
        "$scratch/downloaded" "${names[@]}" release-build.log release-test.log
    downloaded=("$scratch/downloaded/"*)
    [[ ${#downloaded[@]} == $((${#names[@]} + 2)) ]] || fail 'Downloaded draft asset set differs from the qualified public files.'
    for name in "${names[@]}"; do
        cmp -- "$scratch/assets/$name" "$scratch/downloaded/$name" \
            || fail 'Downloaded artifact differs from the qualified bytes; retain the draft for inspection.'
    done
    for name in release-build.log release-test.log; do
        cmp -- "$scratch/$name" "$scratch/downloaded/$name" \
            || fail 'Downloaded qualification log differs; retain the draft for inspection.'
    done
    if ! operation_call --effect 'verified release publication' 30 stdio bash "$github_publication" publish-draft "$repository" "$draft_id" > "$scratch/published-release"; then
        fail 'Cannot confirm release publication; inspect the GitHub release before retrying. The checkout listing was not changed.'
    fi
    python3 -I -S -B "$github_validation" published "$draft_id" "$tag" "$scratch/published-release" \
        || fail 'Cannot confirm the verified draft became public; inspect the captured response. The checkout listing was not changed.'
    operation_effect_pending=false
    printf 'Published %s\n' "$(github_release_url "$repository" "$tag")"
fi
if "$host_only"; then
    printf 'Host tools %s retain the published provider-core %s. The SDK listing is unchanged.\n' "$version" "$sdk_version"
    printf 'To adopt this host release, run make hub/update VERSION=%s NETWORK_INTERFACE=<host-network-device>\n' "$version"
    exit 0
fi
# Source qualification is finished. The subsequent index commit pins these published bytes.
update_listing() (
    mkdir -p -- "$root/simple" || exit
    temporary=$(mktemp "$root/simple/.$package.XXXXXXXX") || exit
    trap 'rm -f -- "$temporary"' EXIT
    cp -- "$scratch/assets/$listing" "$temporary" &&
        chmod 644 "$temporary" &&
        mv -T -- "$temporary" "$root/simple/$package.html"
)
if ! update_listing; then
    printf 'The release is public, but updating simple/%s.html failed. Copy %s/artifacts/%s there, then commit and push the listing. Retry the same command to verify the public release and repair the listing.\n' "$package" "$publication_inputs" "$listing" >&2
    exit 2
fi
printf 'Generated simple/%s.html from the published wheel. Commit and push this file, then pin that commit in the raw package-page URL.\n' "$package"
if [[ $package == provider-core ]]; then
    printf '%s\n' 'Keep existing host pins unless a checkout needs this release. Prioritize security and recovery fixes.'
    printf 'To adopt host tools independently of the runtime SDK, run make hub/update VERSION=%s NETWORK_INTERFACE=<host-network-device>\n' "$version"
fi
