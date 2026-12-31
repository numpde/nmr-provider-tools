#!/usr/bin/env bash
# Prepare an operation-owned Docker CLI using the explicitly selected local context.
# Configured proxies can inject container env and build arguments. Use an
# empty config and disregard ambient auth, proxy, endpoint and TLS options.
# https://docs.docker.com/reference/cli/docker/#environment-variables
# https://docs.docker.com/reference/cli/docker/#change-the-docker-directory
# https://docs.docker.com/engine/cli/proxy/
# Compose also reads ambient lifecycle and path-conversion settings. None is
# an operator grant here; callers supply their recipe/project/env-file literally.
# https://docs.docker.com/compose/how-tos/environment-variables/envvars/#compose_remove_orphans
# https://docs.docker.com/compose/how-tos/environment-variables/envvars/#compose_convert_windows_paths
# Sourcing defines functions only. Callers choose PRINT/run and own traps,
# native-child lifetime and primary status; cleanup does not claim engine-side
# container retirement. Explicit worker --env proxy argv remains authoritative.
# Callers initialize docker_client_directory before installing cleanup traps;
# an ambient shell variable must never grant cleanup authority over a path.
# This repository uses its fixed BuildKit policy, including for future build
# callers with explicit --builder default; ambient DOCKER_BUILDKIT is replaced.
# Preparation returns controlled docker_client_diagnostic text instead of
# writing to public pipes before caller cleanup. Failed config setup retains
# its allocated parent as operator evidence, not as a usable client directory.
# Callers queue the returned text and preserve its status/own retirement fact.

docker_select_endpoint() {
    local -n selected_endpoint=$1
    local name endpoint listing tty_fd answer index origin
    local -a context_client=(env -u DOCKER_HOST -u DOCKER_CONTEXT -u DOCKER_TLS -u DOCKER_TLS_VERIFY -u DOCKER_CERT_PATH docker)
    local -a choices=() endpoints=()
    if [[ -v DOCKER_CONTEXT_INPUT_ORIGIN ]]; then origin=$DOCKER_CONTEXT_INPUT_ORIGIN; else origin=undefined; fi
    if [[ -v selected_endpoint ]]; then
        endpoint=$selected_endpoint
        [[ $endpoint == unix:///* && ! $endpoint =~ [[:cntrl:]] ]] || { printf '%s\n' 'Selected Docker endpoint is not a local Unix socket.' >&2; return 2; }
        return 0
    fi
    if [[ $origin == 'command line' ]]; then
        name=
        if [[ -v DOCKER_CONTEXT_INPUT ]]; then name=$DOCKER_CONTEXT_INPUT; fi
        [[ -n $name ]] || { printf '%s\n' 'DOCKER_CONTEXT cannot be empty; select a local Docker context.' >&2; return 2; }
    else
        if ! { exec {tty_fd}<>/dev/tty; } 2>/dev/null; then
            printf '%s\n' 'Select a local Docker context with DOCKER_CONTEXT=<name> on the make command line; no interactive terminal is available.' >&2
            return 2
        fi
        if ! listing=$("${context_client[@]}" context ls --format '{{.Name}}'); then
            exec {tty_fd}>&-
            printf '%s\n' 'Cannot list Docker contexts; inspect Docker client configuration.' >&2
            return 2
        fi
        while IFS= read -r name; do
            [[ -n $name ]] || continue
            if endpoint=$("${context_client[@]}" context inspect --format '{{.Endpoints.docker.Host}}' "$name" 2>/dev/null) \
                && [[ $endpoint == unix:///* && ! $endpoint =~ [[:cntrl:]] ]]; then
                choices+=("$name")
                endpoints+=("$endpoint")
            fi
        done <<< "$listing"
        if [[ ${#choices[@]} == 0 ]]; then
            exec {tty_fd}>&-
            printf '%s\n' 'No local Unix-socket Docker contexts are available.' >&2
            return 2
        fi
        printf 'Select a local Docker context (no default):\n' >&"$tty_fd"
        for index in "${!choices[@]}"; do printf '  %d) %s\n' "$((index + 1))" "${choices[index]}" >&"$tty_fd"; done
        printf 'Choice [1-%d]: ' "${#choices[@]}" >&"$tty_fd"
        if ! IFS= read -r answer <&"$tty_fd"; then exec {tty_fd}>&-; printf '%s\n' 'Docker context selection ended before a choice was read.' >&2; return 2; fi
        exec {tty_fd}>&-
        name=
        for index in "${!choices[@]}"; do
            if [[ $answer == "$((index + 1))" ]]; then name=${choices[index]}; endpoint=${endpoints[index]}; break; fi
        done
        [[ -n $name ]] || { printf '%s\n' 'Select one of the listed Docker contexts.' >&2; return 2; }
    fi
    if [[ $origin == 'command line' ]]; then
        if ! endpoint=$("${context_client[@]}" context inspect --format '{{.Endpoints.docker.Host}}' "$name" 2>/dev/null); then
            printf 'Cannot inspect Docker context %q.\n' "$name" >&2; return 2
        fi
    fi
    if [[ $endpoint != unix:///* || $endpoint =~ [[:cntrl:]] ]]; then
        printf 'Docker context %q must use a local Unix socket.\n' "$name" >&2; return 2
    fi
    selected_endpoint=$endpoint
}

docker_prepare_local_client() {
    docker_client_diagnostic=
    if [[ $# != 3 || ( $3 != print && $3 != run ) ]]; then
        printf -v docker_client_diagnostic '%s\n' 'Docker client preparation requires the explicit print or run mode.'
        return 2
    fi
    local -n selected_endpoint=$1
    local client_prefix=$2 mode=$3 preparation_status config receipt
    if [[ ! -v selected_endpoint ]]; then
        docker_select_endpoint "$1" || { docker_client_diagnostic=$'Cannot select a local Docker context.\n'; return 2; }
    fi
    if [[ $selected_endpoint != unix:///* || $selected_endpoint =~ [[:cntrl:]] ]]; then
        docker_client_diagnostic=$'Cannot use a nonlocal Docker endpoint.\n'
        return 2
    fi
    case "$mode" in
        print)
            docker_client_directory=
            config=$client_prefix.PRINT/config
            ;;
        run)
            if { docker_client_directory=$(umask 077; mktemp -d "$client_prefix.XXXXXXXX"); } 2>/dev/null; then :; else
                preparation_status=$?
                # Failed output never admits a path for caller cleanup.
                docker_client_directory=
                printf -v docker_client_diagnostic 'Cannot prepare Docker client configuration: private directory creation under /tmp failed (status %s); no private cause receipt was established.\n' "$preparation_status"
                return "$preparation_status"
            fi
            config=$docker_client_directory/config
            receipt=$docker_client_directory/preparation.log
            # The conditional caller disables errexit: each cap/open failure
            # must stop before mkdir. Quiet outer shell errors cannot block
            # cleanup, and a receipt may be absent or truncated at the cap.
            if { (
                umask 077 || exit "$?"
                ulimit -f 4 || exit "$?"
                exec 3> "$receipt" || exit "$?"
                mkdir -m 700 -- "$config" >&3 2>&1
            ); } 2>/dev/null; then :; else
                preparation_status=$?
                printf -v docker_client_diagnostic 'Cannot prepare Docker client configuration: private config creation failed (status %s); private state was allocated at %q, with capped diagnostic receipt attempted at %q (up to 4096 bytes; it may be absent or incomplete).\n' \
                    "$preparation_status" "$docker_client_directory" "$receipt"
                # No engine was dispatched. As in tools/inference_native.sh,
                # retain the failed operation's private cause; caller runtime
                # cleanup must not erase this evidence directory.
                docker_client_directory=
                return "$preparation_status"
            fi
            ;;
    esac
    engine=(env)
    local compose_variable
    for compose_variable in "${!COMPOSE_@}"; do
        engine+=(-u "$compose_variable")
    done
    engine+=(-u DOCKER_HOST -u DOCKER_CONTEXT -u DOCKER_TLS -u DOCKER_TLS_VERIFY -u DOCKER_CERT_PATH
        -u DOCKER_CONFIG -u DOCKER_AUTH_CONFIG -u DOCKER_CUSTOM_HEADERS -u DOCKER_API_VERSION -u DOCKER_DEFAULT_PLATFORM
        -u BUILDX_BUILDER -u BUILDX_CONFIG -u DOCKER_BUILDKIT
        -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u NO_PROXY
        -u http_proxy -u https_proxy -u all_proxy -u no_proxy
        DOCKER_BUILDKIT=1 docker --config "$config" --host "$selected_endpoint")
}

# Remove the prepared directory; failure does not establish what remains there.
docker_client_cleanup() {
    local removal_status
    if [[ ! -v docker_client_directory || -z "$docker_client_directory" ]]; then return 0; fi
    if rm -rf -- "$docker_client_directory"; then
        docker_client_directory=
    else
        removal_status=$?
        printf 'Cannot confirm Docker client configuration removal; attempted path %q (status %s).\n' "$docker_client_directory" "$removal_status" >&2
        return "$removal_status"
    fi
}

docker_full_container_id() {
    [[ $1 =~ ^[0-9a-f]{64}$ ]]
}

docker_full_image_id() {
    [[ $1 =~ ^sha256:[0-9a-f]{64}$ ]]
}

# Shell substitution discards NULs and trailing newlines. A CID file may
# end at the last digit or have exactly one LF.
operation_container_receipt() {
    docker_full_container_id "$1" && [[ -f $2 && ! -L $2 ]] && {
        cmp -s "$2" <(printf '%s' "$1") || cmp -s "$2" <(printf '%s\n' "$1")
    }
}

operation_private_receipt() {
    # The fixed metadata wrapper caps EACH file at 4096 bytes. Reaching the cap
    # cannot prove complete output, even if the native client exits zero.
    local size
    if [[ ! -f "$1" || -L "$1" ]]; then return 1; fi
    if size=$(stat -c '%s' -- "$1" 2>/dev/null); then :; else return 1; fi
    # Bound arithmetic to the admitted decimal width; missing or malformed
    # metadata must not become numeric zero or overflow into an accepted size.
    [[ "$size" =~ ^(0|[1-9][0-9]{0,3})$ && "$size" -lt 4096 ]]
}
