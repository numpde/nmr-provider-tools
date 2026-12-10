#!/usr/bin/env bash
# GitHub CLI commands for the release publisher's native process owner

github_release_url() {
    printf 'https://github.com/%s/releases/tag/%s\n' "$1" "$2"
}

github_publication_command() {
    local action=$1
    shift
    case "$action" in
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
                        release(tagName: $tag) { databaseId tagName isDraft }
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
        download-draft)
            local repository=$1 release_id=$2 tag=$3 directory=$4 name asset_id
            shift 4
            mkdir -- "$directory"
            gh api --hostname github.com "repos/$repository/releases/$release_id" > "$directory.json"
            python3 -I -S -B "$(dirname -- "${BASH_SOURCE[0]}")/../validation/upstream/github_release.py" \
                assets "$release_id" "$tag" "$directory.json" "$@" > "$directory.assets"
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
