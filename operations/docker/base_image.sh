#!/usr/bin/env bash
# One declared Linux/amd64 base serves acquisition and the offline checker build.
readonly base_image='docker.io/library/python:3.14.10-slim-bookworm@sha256:e60ad028afdcdd14772a3d46decf0eaf616720f9102aeb4397a2045ff6718c3d'
# Linux/amd64 image configuration selected by the registry manifest above.
readonly base_image_config='sha256:2bd6d0438d9002c088929e01ab28d462e0b8420299a4d027a543ba0f2fd5c35e'

# Dockerfile remains the authority for the resolver binary's immutable origin.
checker_resolver_image() {
    local recipe=$1 image
    image=$(sed -n 's|^COPY --from=\([^[:space:]]*\) /uv /usr/local/bin/uv$|\1|p' "$recipe") || return "$?"
    if [[ ! $image =~ ^ghcr\.io/astral-sh/uv:[0-9.]+@sha256:[0-9a-f]{64}$ ]]; then
        printf '%s\n' 'Cannot preload the checker resolver: its Dockerfile must declare one pinned uv image copy.' >&2
        return 2
    fi
    printf '%s\n' "$image"
}
