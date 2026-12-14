#!/bin/bash
set -eu
if [[ ${0##*/} == python3 ]]; then
  if [[ $# -lt 9 || $9 != --host-uid ]]; then
    # The generalized probe is an external port: publish only the selected
    # scenario's wire output and independent retirement evidence.
    [[ $1 == -I && $2 == -S && $3 == -B ]] || exit 97
    [[ $4 == "$ACQUISITION_SOURCE_ROOT/acquisition_tool/identity_main.py" ]] || exit 97
    [[ $5 == --endpoint && $7 == --image && ${@: -2:1} == --retired-receipt ]] || exit 97
    printf '%s\n' "${@:5}" >> "$ENGINE_STATE/identity-projection-arguments"
    case "$IDENTITY_RECEIPT" in
      exact) (set -C; printf 'retired\n' > "${!#}") ;;
      malformed) (set -C; printf 'retired\nextra\n' > "${!#}") ;;
      absent) ;;
      *) exit 97 ;;
    esac
    printf '%s' "$IDENTITY_OUTPUT"
    printf '%s' "$IDENTITY_DIAGNOSTIC" >&2
    exit "$IDENTITY_STATUS"
  fi
  [[ $# == 14 && $1 == -I && $2 == -S && $3 == -B ]] || exit 97
  [[ $4 == "$ACQUISITION_SOURCE_ROOT/acquisition_tool/identity_main.py" ]] || exit 97
  [[ $5 == --endpoint && $7 == --image && $9 == --host-uid ]] || exit 97
  [[ ${11} == --host-gid && ${13} == --retired-receipt ]] || exit 97
  [[ -n $6 && -n $8 && -n ${10} && -n ${12} ]] || exit 97
  printf '%s\n' "$6" "$8" "${10}" "${12}" >> "$ENGINE_STATE/identity-arguments"
  (set -C; printf 'retired\n' > "${14}")
  printf '17 19\n'
  exit 0
fi
if [[ ${0##*/} == rm ]]; then
  if [[ $# == 3 && $1 == -rf && $2 == -- && $3 == /tmp/nmrnet-docker-client.* ]]; then
    printf '%s\n' "$3" > "$ENGINE_STATE/client-cleanup-path"
    case "${CLIENT_CLEANUP_FAILURE:?}" in
      retain|capture-directory) printf 'fixture cleanup could not remove the selected directory: Permission denied\n' >&2 ;;
      delete) /bin/rm "$@"; printf 'fixture cleanup failed after deleting the selected directory\n' >&2 ;;
      binary-cause) printf 'cleanup\0cause\r\n\n' >&2 ;;
      oversized-cause)
        printf 'cleanup-cause-canary\n' >&2
        printf '%8192s' '' >&2
        printf 'cleanup-output-tail\n' >&2
        ;;
      *) exit 97 ;;
    esac
    exit 41
  fi
  exec /bin/rm "$@"
fi
# The invoking operation owns stderr capture.
if [[ ${0##*/} == stat ]]; then
  if [[ $# == 4 && $1 == -c && $2 == '%s' && $3 == -- && $4 == */create-1 ]]; then
    printf '%s\n' "${ACQUISITION_STDOUT_STAT_FAULT:?}" > "$ENGINE_STATE/stat-fault-reached"
    case "$ACQUISITION_STDOUT_STAT_FAULT" in
      failure) exit 41 ;;
      nonnumeric) printf 'unavailable\n'; exit 0 ;;
      *) exit 97 ;;
    esac
  fi
  exec /usr/bin/stat "$@"
fi
[[ $# -ge 5 && "$1" == --config && "$3" == --host ]] || exit 97
if [[ ${ASSERT_PRIVATE_CLIENT:-0} == 1 ]]; then
  [[ $(/usr/bin/stat -c '%a' -- "$2") == 700 ]] || exit 97
  [[ -z $(ls -A -- "$2") ]] || exit 97
  for name in "${!DOCKER_@}" "${!BUILDX_@}" "${!COMPOSE_@}"; do
    [[ -z $name || ( $name == DOCKER_BUILDKIT && ${!name} == 1 ) ]] || exit 97
  done
  for name in HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY http_proxy https_proxy all_proxy no_proxy; do
    [[ ! -v $name ]] || exit 97
  done
  printf '%s\n' "$2" >> "$ENGINE_STATE/private-client-paths"
fi
# Metadata inherits a per-file cap; retain only the client cleanup handle.
printf '%s %s\n' "$1" "$2" > "$ENGINE_STATE/engine-client"
shift 4
operation=$1
shift
case "$operation" in
  compose)
    [[ $1 == --project-name ]] || exit 97
    project=$2
    shift 2
    while [[ $1 != run && $1 != down && $1 != up ]]; do shift; done
    action=$1
    shift
    printf '%s %s\n' "$project" "$action" >> "$ENGINE_STATE/compose-calls"
    case "$action" in
      run)
        while [[ $1 != --name ]]; do shift; done
        worker=$2
        printf '%s\n' "$project" > "$ENGINE_STATE/compose-project"
        touch "$ENGINE_STATE/$project.volume"
        printf '%s\n' "$worker" > "$ENGINE_STATE/compose-worker"
        printf 'package-output\n'
        if [[ ${HOLD_COMPOSE_WORKER} == 1 ]]; then
          touch "$ENGINE_STATE/compose-held"
          exec sleep 20
        fi
        exit "${ACQUISITION_COMPOSE_EXIT}"
        ;;
      down)
        if [[ ${FAIL_COMPOSE_DOWN} == 1 ]]; then exit 41; fi
        /bin/rm -f "$ENGINE_STATE/compose-project" "$ENGINE_STATE/compose-worker"
        if [[ " $* " == *' --volumes '* ]]; then /bin/rm -f "$ENGINE_STATE/$project.volume"; fi
        ;;
      *) exit 97 ;;
    esac
    ;;
  create)
    printf '%s\n' "$@" >> "$ENGINE_STATE/create-arguments"
    receipt= label= role=
    arguments=("$@")
    for ((index=0; index<${#arguments[@]}; index++)); do
      case ${arguments[index]} in
        --cidfile) receipt=${arguments[index+1]} ;;
        --label) label=${arguments[index+1]} ;;
        acquisition_tool.gateway) role=gateway ;;
        provider_core.bound_http_proxy) role=relay ;;
      esac
    done
    [[ -n $receipt && $label == org.nmr-provider-tools.operation=* ]] || exit 97
    if [[ -z $role ]]; then
      worker_count=0
      [[ ! -f $ENGINE_STATE/worker-counter ]] || worker_count=$(<"$ENGINE_STATE/worker-counter")
      worker_count=$((worker_count+1))
      printf '%s' "$worker_count" > "$ENGINE_STATE/worker-counter"
      role=worker-$worker_count
    fi
    scratch=${receipt%/*}
    count=0
    [[ ! -f "$ENGINE_STATE/counter" ]] || count=$(<"$ENGINE_STATE/counter")
    count=$((count+1))
    printf '%s' "$count" > "$ENGINE_STATE/counter"
    printf -v identifier '%064x' "$count"
    printf '%s\n' "$identifier" > "$receipt"
    : > "$ENGINE_STATE/live-$identifier"
    printf '%s\n' "$receipt" > "$ENGINE_STATE/cid-$identifier"
    printf '%s\n' "$label" > "$ENGINE_STATE/label-$identifier"
    printf '%s\n' "$role" > "$ENGINE_STATE/role-$identifier"
    printf '%s\n' "$scratch" > "$ENGINE_STATE/scratch"
    if [[ -v CAP_CREATE_STDOUT_ROLE && $CAP_CREATE_STDOUT_ROLE == "$role" ]]; then
      printf '%4096s' ''
      exit 0
    fi
    if [[ -v FAIL_CREATE_ROLE && $FAIL_CREATE_ROLE == "$role" ]]; then
      printf '%s\n' 'private create failure canary' >&2
      case "${FAILED_CREATE_OUTPUT:?}" in
        empty) [[ -v HOLD_FAILED_CREATE && $HOLD_FAILED_CREATE == 1 ]] || exit 97 ;;
        exact) printf '%s\n' "$identifier" ;;
        disagree) printf '%064d\n' 9 ;;
        nul) printf '%s\0' "$identifier" ;;
        *) exit 97 ;;
      esac
      if [[ -v HOLD_FAILED_CREATE ]]; then
        case "$HOLD_FAILED_CREATE" in
          1)
            printf '%s\n' "$$" > "$ENGINE_STATE/create-held"
            # Bound a broken cancellation probe without changing its live PID.
            exec sleep 20
            ;;
          *) exit 97 ;;
        esac
      fi
      exit 23
    fi
    printf '%s\n' "$identifier"
    ;;
  inspect)
    if [[ -f $ENGINE_STATE/compose-worker && ${!#} == "$(<"$ENGINE_STATE/compose-worker")" ]]; then
      printf 'false %s\n' "${ACQUISITION_COMPOSE_EXIT}"
      exit 0
    fi
    identifier=${!#}
    role=$(<"$ENGINE_STATE/role-$identifier")
    case "$2" in
      '{{index .Config.Labels "org.nmr-provider-tools.operation"}}')
        label=$(<"$ENGINE_STATE/label-$identifier")
        printf '%s\n' "${label#*=}" ;;
      '{{.State.Running}}')
        printf '%s\n' "$role" >> "$ENGINE_STATE/readiness-inspections"
        case "${READINESS_SCENARIO:?}" in
          stopped) printf 'false\n' ;;
          inspect-failed) printf 'private inspect cause\n' >&2; exit 37 ;;
          malformed) printf 'private malformed state\n' ;;
          exhausted) printf 'true\n' ;;
          *) exit 97 ;;
        esac ;;
      '{{.HostConfig.NetworkMode}}')
        if [[ $role == worker-* && -f "$ENGINE_STATE/relay-id" ]]; then
          printf 'container:%s\n' "$(<"$ENGINE_STATE/relay-id")"
        elif [[ $role == gateway ]]; then printf 'host\n'; else printf 'none\n'; fi ;;
      '{{.HostConfig.NetworkMode}} {{.State.Running}}')
        if [[ -v INVALID_RELAY_STATE && $role == relay ]]; then printf 'none false\n'; else printf 'none true\n'; fi ;;
      '{{.State.Running}} {{.State.ExitCode}}')
        if [[ -v WORKER_STATUS ]]; then
          printf 'false %s\n' "$WORKER_STATUS"
        else
          printf 'false 0\n'
        fi ;;
      *) exit 97 ;;
    esac
    ;;
  start)
    identifier=${!#}
    : > "$ENGINE_STATE/start-$identifier"
    role=$(<"$ENGINE_STATE/role-$identifier")
    scratch=$(<"$ENGINE_STATE/scratch")
    if [[ -v READINESS_ROLE && $role == "$READINESS_ROLE" ]]; then exit 0; fi
    if [[ $role == gateway ]]; then
      python3 -c 'import socket,sys; s=socket.socket(socket.AF_UNIX); s.bind(sys.argv[1]); s.close()' "$scratch/gateway-socket/proxy.sock"
      printf '/gateway/proxy.sock\n' > "$scratch/gateway-ready/socket"
      exit 0
    elif [[ $role == relay ]]; then
      printf '%s\n' "$identifier" > "$ENGINE_STATE/relay-id"
      printf '12345\n' > "$scratch/relay-ready/port"
      exit 0
    fi
    : > "$ENGINE_STATE/started-worker"
    if [[ -v CORRUPT_COMPLETED_WORKER_CID ]]; then
      printf '%s\n' "$CORRUPT_COMPLETED_WORKER_CID" > "$(<"$ENGINE_STATE/cid-$identifier")"
    fi
    if [[ -v STREAM_WITNESS && $STREAM_WITNESS == 1 ]]; then
      printf 'streamed\n'
      while [[ ! -f "$ENGINE_STATE/release-worker" ]]; do sleep 0.01; done
    fi
    if [[ -n ${WORKER_STATUS+x} ]]; then exit "$WORKER_STATUS"; fi
    while :; do sleep 1; done
    ;;
  logs)
    identifier=${!#}
    role=$(<"$ENGINE_STATE/role-$identifier")
    if [[ $* == *--tail* ]]; then
      printf '%s\n' "$role" >> "$ENGINE_STATE/readiness-logs"
    else
      printf '%s\n' "$role" >> "$ENGINE_STATE/captured-logs"
    fi
    [[ ! -f "$ENGINE_STATE/rm-$identifier" ]] || exit 98
    if [[ $* == *--tail* ]]; then
      printf 'private container stdout\n'
      printf 'private container stderr\n' >&2
      exit "${READINESS_LOG_STATUS:-0}"
    fi
    printf 'private %s stdout\n' "$role"
    printf 'private %s stderr\n' "$role" >&2
    exit "${CAPTURE_LOG_STATUS:-0}"
    ;;
  rm)
    identifier=${!#}
    : > "$ENGINE_STATE/rm-$identifier"
    role=$(<"$ENGINE_STATE/role-$identifier")
    printf '%s\n' "$role" >> "$ENGINE_STATE/removal-attempts"
    if [[ ${HOLD_REMOVE:-} == "$role" ]]; then
      touch "$ENGINE_STATE/removal-held"
      while [[ ! -f "$ENGINE_STATE/release-removal" ]]; do sleep 0.01; done
    fi
    if [[ -v FAIL_REMOVE_AFTER_EFFECT && $role == "$FAIL_REMOVE_AFTER_EFFECT" ]]; then
      rm -f "$ENGINE_STATE/live-$identifier"
      exit 23
    fi
    if [[ -v FAIL_REMOVE && $role == "$FAIL_REMOVE" ]]; then exit 1; fi
    rm -f "$ENGINE_STATE/live-$identifier"
    : > "$ENGINE_STATE/removed-worker"
    ;;
  ps)
    if [[ $* == *label=com.docker.compose.project=* ]]; then
      [[ ! -f $ENGINE_STATE/compose-worker ]] || printf '%064d\n' 1
      exit 0
    fi
    printf '%s\n' "$@" >> "$ENGINE_STATE/absence-probes"
    selected_id= selected_label=
    for arg in "$@"; do
      case "$arg" in
        id=*) selected_id=${arg#id=} ;;
        label=*) selected_label=${arg#label=} ;;
      esac
    done
    for live in "$ENGINE_STATE"/live-*; do
      [[ -f $live ]] || continue
      identifier=${live##*/live-}
      [[ -z $selected_id || $identifier == "$selected_id" ]] || continue
      [[ -z $selected_label || $(<"$ENGINE_STATE/label-$identifier") == "$selected_label" ]] || continue
      printf '%s\n' "$identifier"
    done
    ;;
  *) exit 97 ;;
esac
