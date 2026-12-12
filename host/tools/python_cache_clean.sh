#!/usr/bin/env bash
# Opt-in removal of generated first-party Python bytecode; repository checks
# use the same owner for a read-only preflight before starting the worker.
set -euo pipefail

clean_first_party_bytecode() {
    if [[ $# != 1 && $# != 2 || $# == 2 && ${2-} != --check ]]; then
        printf 'Cannot inspect Python caches: argument_count=%s. Supply ROOT and optional --check.\n' "$#" >&2
        return 2
    fi
    local root=$1 name directory
    local -a sources=()
    if [[ ! -d $root || -L $root ]]; then
        printf 'Cannot inspect Python caches: root=%q must be a real directory.\n' "$root" >&2
        return 2
    fi
    # Check all source roots before removing anything. find defaults to -P;
    # symbolic links within these trees are never traversed.
    for name in host tools tests containers src packages operations examples mocks; do
        directory=$root/$name
        if [[ -L $directory || -e $directory && ! -d $directory ]]; then
            printf 'Cannot inspect Python caches: directory=%q is a symlink or not a directory.\n' "$directory" >&2
            return 2
        fi
        if [[ -d $directory ]]; then
            sources+=("$directory")
        fi
    done
    if [[ ${2-} == --check ]]; then
        local cache_paths= detected= cache_name
        for cache_name in .pytest_cache .mypy_cache .ruff_cache; do
            if [[ -e $root/$cache_name || -L $root/$cache_name ]]; then
                cache_paths+="$root/$cache_name"$'\n'
            fi
        done
        if [[ ${#sources[@]} != 0 ]]; then
            detected=$(find -P "${sources[@]}" \( -name __pycache__ -o -name '*.pyc' -o -name '*.pyo' \
                -o -name .pytest_cache -o -name .mypy_cache -o -name .ruff_cache \) -print -quit) || return "$?"
        fi
        cache_paths+=$detected
        if [[ -n $cache_paths ]]; then
            printf 'Cannot check repository source: cache_paths=%s\nUse make checks/python-cache/clean for bytecode. Inspect other cache directories before removing them.\n' "$cache_paths" >&2
            return 1
        fi
        return 0
    fi
    for directory in "${sources[@]}"; do
        find -P "$directory" -type f \( -name '*.pyc' -o -name '*.pyo' \) -print -delete
    done
    # Retain any cache directory containing non-bytecode material, so neither
    # unusual source files nor links are discarded under the guise of cleanup.
    for directory in "${sources[@]}"; do
        find -P "$directory" -depth -type d -name '__pycache__' -empty -print -delete
    done
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    if [[ $# -gt 1 || $# == 1 && ${1-} != --check || $(id -u) == 0 ]]; then
        printf '%s\n' 'Run as the checkout owner with optional --check for read-only inspection.' >&2
        exit 2
    fi
    script_directory=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
    checkout=$(git -C "$script_directory" rev-parse --show-toplevel)
    if [[ $script_directory != "$checkout/host/tools" ]]; then
        printf '%s\n' 'Cannot clean Python bytecode: script is not under the selected Git checkout host tools directory.' >&2
        exit 2
    fi
    if [[ $# == 1 ]]; then clean_first_party_bytecode "$checkout" --check; else clean_first_party_bytecode "$checkout"; fi
fi
