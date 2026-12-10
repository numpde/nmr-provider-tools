#!/usr/bin/env bash
# Explicit live diagnostic; ordinary tests never enter this lane.
set -euo pipefail
umask 077
[[ $# == 0 || ( $# == 1 && $1 == --plan-only ) ]] || exit 2
mode=delivery-dns
if [[ $# == 1 ]]; then mode=delivery-dns-plan; fi
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)
[[ ${DEPLOYMENT_INPUT_ORIGIN:-} == 'command line' && ${DEPLOYMENT_INPUT:-} =~ ^[a-z0-9][a-z0-9_-]{0,48}$ ]] \
    || { printf '%s\n' 'Supply DEPLOYMENT for the existing shared proxy.' >&2; exit 2; }
[[ ${PROVIDER_CONTAINER_INPUT_ORIGIN:-} == 'command line' && ${PROVIDER_CONTAINER_INPUT:-} =~ ^[0-9a-f]{64}$ ]] \
    || { printf '%s\n' 'Supply PROVIDER_CONTAINER as the full running provider container ID.' >&2; exit 2; }
[[ ${API_ORIGIN_INPUT_ORIGIN:-} == 'command line' && -n ${API_ORIGIN_INPUT:-} ]] \
    || { printf '%s\n' 'Supply the provider API_ORIGIN explicitly.' >&2; exit 2; }
source "$HUB_RELEASE_ROOT/tools/docker_context.sh"
select_docker_context
source "$HUB_RELEASE_ROOT/tools/container_operation.sh"
operation_begin --exclusive "$root" test "$mode" diagnostic.json
run=$operation_record_run
mkdir -p "$run/inputs/source/operations/delivery"
for name in diagnose_dns.py dns_evidence.py dns_probe.py dns_primary.sh; do
    cp -- "$root/operations/delivery/$name" "$run/inputs/source/operations/delivery/$name"
done
chmod -R a+rX "$run/inputs/source"
printf '%s\0' "${engine[@]}" > "$run/inputs/engine.argv"
operation_call --controller --acquisition-receipt "$run/logs/diagnostic.retired" 'observe shared proxy DNS' untimed stdio \
    python3 -I -B -c 'import os,sys;sys.path[:0]=[sys.argv.pop(1),os.environ["HUB_RELEASE_ROOT"]];from operations.delivery.diagnose_dns import main;main()' \
    "$run/inputs/source" --run "$run" --engine-argv "$run/inputs/engine.argv" \
    --settings "$root/config/deployments/$DEPLOYMENT_INPUT/settings.toml" \
    --provider "$PROVIDER_CONTAINER_INPUT" --origin "$API_ORIGIN_INPUT" \
    --endpoint "$NMR_SELECTED_DOCKER_ENDPOINT" "$@"
