#!/usr/bin/env bash
# GitHub CLI commands for the release publisher's native process owner

github_release_url() {
    printf 'https://github.com/%s/releases/tag/%s\n' "$1" "$2"
}

github_publication_command() {
    local action=$1
    shift
    case "$action" in
        acquire-validation)
            # Source is immutable; the controller admits its captured digest before execution.
            exec gh api --hostname github.com -H 'Accept: application/vnd.github.raw+json' \
                "repos/numpde/container-tools/contents/tools/github_release.py?ref=$1"
            ;;
        inspect-repository)
            exec gh repo view "$1" --json nameWithOwner --jq .nameWithOwner
            ;;
        inspect-release)
            # REST's tag endpoint only finds published releases; drafts must
            # participate in the same preflight absence decision.
            exec gh api --hostname github.com graphql \
                -f owner="${1%/*}" -f name="${1#*/}" -f tag="$2" \
                -f query='query($owner: String!, $name: String!, $tag: String!) {
                    repository(owner: $owner, name: $name) {
                        release(tagName: $tag) { databaseId tagName isDraft tagCommit { oid } }
                    }
                }'
            ;;
        push-tag)
            # Use the CLI identity for this push without changing host credential configuration
            exec git -c credential.helper= -c 'credential.helper=!gh auth git-credential' push "$1" "$2"
            ;;
        create-draft)
            local repository=$1 tag=$2 title=$3 notes=$4
            shift 4
            exec gh release create "$tag" --repo "$repository" --verify-tag --draft --title "$title" --notes-file "$notes" "$@"
            ;;
        upload-asset)
            # Names come from the caller's closed roster; existing assets
            # are never replaced and the admitted release ID stays fixed.
            exec gh api --hostname github.com --method POST -H 'Content-Type: application/octet-stream' \
                "https://uploads.github.com/repos/$1/releases/$2/assets?name=${3##*/}" --input "$3"
            ;;
        download-draft|inspect-draft-assets|download-published)
            local validation_script=$1
            shift
            local repository=$1 release_id=$2 tag=$3 title=$4 notes=$5 directory=$6 name asset_id validation=assets
            shift 6
            if [[ $action == inspect-draft-assets ]]; then validation=resumable-assets; fi
            if [[ $action == download-published ]]; then validation=published-assets; fi
            mkdir -- "$directory"
            gh api --hostname github.com "repos/$repository/releases/$release_id" > "$directory.json"
            python3 -I -S -B "$validation_script" \
                "$validation" "$release_id" "$tag" "$title" "$notes" "$directory.json" "$@" > "$directory.assets"
            # Download only the caller's closed roster; remote names never
            # select a destination path or an arbitrary acquisition URL.
            while IFS=$'\t' read -r asset_id name; do
                gh api --hostname github.com -H 'Accept: application/octet-stream' \
                    "repos/$repository/releases/assets/$asset_id" > "$directory/$name"
            done < "$directory.assets"
            ;;
        publish-draft)
            exec gh api --hostname github.com --method PATCH "repos/$1/releases/$2" -F draft=false
            ;;
        *) return 2 ;;
    esac
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    set -euo pipefail
    github_publication_command "$@"
fi
