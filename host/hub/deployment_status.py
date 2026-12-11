"""Project declared live probes and report their bounded public outcomes."""

import argparse
from datetime import UTC, datetime
import json
import math
from pathlib import Path
import re

from hub.deployment import service_labels, write_argv
from hub.work import read_record, write_record

STATUS_LABEL = 'io.nmr-provider-tools.status'


def status_request(value: str | None) -> dict:
    """Admit the small declarative probe contract before container execution."""
    request = json.loads(value) if value else {}

    if not isinstance(request, dict) or (request.keys() - {'worker', 'provider'}):
        raise ValueError('Cannot observe readiness: declare only worker or provider status inputs')

    for (kind, settings) in request.items():
        required = {'path', 'role'} if kind == 'worker' else {'config'}
        optional = set() if kind == 'worker' else {'clients_factory', 'proxy_socket'}

        if (
            not isinstance(settings, dict) or
            (not (required <= settings.keys())) or
            (settings.keys() - (required | optional))
        ):
            raise ValueError(f'Cannot observe {kind=}: its status inputs do not match the declared contract')

        if not all((isinstance(item, str) and item and ('\0' not in item)) for item in settings.values()):
            raise ValueError(f'Cannot observe {kind=}: status inputs must be nonempty literal strings')

        file_name = 'path' if kind == 'worker' else 'config'

        if not settings[file_name].startswith('/'):
            raise ValueError(f'Cannot observe {kind=}: its configuration/status path must be absolute')

        if (kind == 'provider') and (bool('clients_factory' in settings) != bool('proxy_socket' in settings)):
            raise ValueError('Cannot observe provider connectivity: a product clients factory needs its explicit proxy grant')

        if (
            ('clients_factory' in settings) and
            (
                re.fullmatch(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*:[A-Za-z_]\w*', settings['clients_factory']) is None
            )
        ):
            raise ValueError('Cannot observe provider connectivity: select a literal module:function clients factory')

    return request


def prepare(rendered: dict, observations: list[dict], directory: Path, *, checkout_root: Path) -> None:
    """Use selected Compose services; no checkout, hostname or process-argv roster."""
    requests = {}
    probes = []

    # Compose has already selected the active profiles in this rendered model.
    for (index, (service, declaration)) in enumerate(rendered['services'].items()):
        members = [container for container in observations if container['service'] == service]
        planned = {'containers': members, 'readiness': 'unsupported'}
        requests[service] = planned

        if any(
            ((member['project'] != rendered['name']) or (member['working_dir'] != str(checkout_root.resolve())))
            for member in members
        ):
            planned['readiness'] = 'foreign-deployment'

            continue

        try:
            declared = service_labels(declaration).get(STATUS_LABEL)
            request = status_request(declared)

            if (len(members) == 1) and ((members[0].get('status_descriptor') or None) != (declared or None)):
                planned['readiness'] = 'declaration-mismatch'

                continue
        except (TypeError, ValueError):
            planned['readiness'] = 'invalid-declaration'

            continue

        planned['request'] = request
        planned['readiness'] = 'declared' if request else 'unsupported'

        if request and (len(members) == 1) and members[0]['running']:
            probe = 'probe-' + str(index)
            planned['probe'] = probe

            probes.append(probe)
            write_argv(directory / (probe + '.argv'), [members[0]['id'], json.dumps(request, separators=(',', ':'))])

    unexpected = [member for member in observations if member['service'] not in rendered['services']]

    write_record(directory / 'plan.json', {'services': requests, 'unexpected': unexpected})
    write_argv(directory / 'probes.argv', probes)


def _public_sdk(sdk: object) -> dict:
    if not isinstance(sdk, dict) or (set(sdk) != {'version', 'content_sha256', 'files'}):
        raise ValueError('Operational probe returned an incomplete SDK identity')

    if not isinstance(sdk['version'], str) or (re.fullmatch(r'[A-Za-z0-9.!+_-]{1,128}', sdk['version']) is None):
        raise ValueError('Operational probe returned an invalid SDK version')

    if not isinstance(sdk['content_sha256'], str) or (re.fullmatch(r'[0-9a-f]{64}', sdk['content_sha256']) is None):
        raise ValueError('Operational probe returned an invalid SDK content identity')

    if (type(sdk['files']) is not int) or (sdk['files'] < 1):
        raise ValueError('Operational probe returned an invalid SDK file count')

    return sdk


def _public_worker(worker: object, expected_role: str) -> dict:
    if (
        not isinstance(worker, dict) or
        (
            set(worker) != {'status', 'role', 'phase', 'pid', 'start_ticks', 'observation_age_seconds'}
        )
    ):
        raise ValueError('Operational probe returned an incomplete worker observation')

    if (worker['status'] != 'ready') or (worker['role'] != expected_role):
        raise ValueError('Operational probe returned an uncorrelated worker observation')

    if not isinstance(worker['phase'], str) or (re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,31}', worker['phase']) is None):
        raise ValueError('Operational probe returned an invalid worker phase')

    if any(((type(worker[key]) is not int) or (worker[key] < 1)) for key in ('pid', 'start_ticks')):
        raise ValueError('Operational probe returned an invalid worker process identity')

    age = worker['observation_age_seconds']

    # The installed SDK owns phase/freshness policy. The host only admits the
    # public scalar shape, retaining compatibility with that SDK's limits.
    if (type(age) not in (int, float)) or not math.isfinite(age) or (age < 0):
        raise ValueError('Operational probe returned an invalid observation age')

    return worker


def _public_provider(provider: object) -> dict:
    if not isinstance(provider, dict) or (set(provider) != {'status', 'provider_ref'}):
        raise ValueError('Operational probe returned an incomplete provider observation')

    if (
        (provider['status'] != 'connected') or
        not isinstance(provider['provider_ref'], str) or
        (re.fullmatch(r'provider:[A-Za-z0-9_.:-]{1,128}', provider['provider_ref']) is None)
    ):
        raise ValueError('Operational probe returned an invalid provider identity')

    return provider


def _public_failure(failure: object) -> dict:
    if (
        not isinstance(failure, dict) or
        (set(failure) != {'exception_type'}) or
        not isinstance(failure['exception_type'], str) or
        (re.fullmatch(r'[A-Za-z_]\w{0,127}', failure['exception_type']) is None)
    ):
        raise ValueError('Operational probe returned an invalid failure identity')

    return failure


def public_probe(value: object, request: dict, exit_status: int) -> dict:
    """Project public fields while retaining truthful partial failure evidence."""

    if not isinstance(value, dict) or (value.keys() - {'sdk', 'failure', *request}):
        raise ValueError('Operational probe returned an unsupported result')

    result = {}

    if 'sdk' in value:
        result['sdk'] = _public_sdk(value['sdk'])

    if 'worker' in value:
        result['worker'] = _public_worker(value['worker'], request['worker']['role'])

    if 'provider' in value:
        result['provider'] = _public_provider(value['provider'])

    if 'failure' in value:
        result['failure'] = _public_failure(value['failure'])

    if (exit_status == 0) and (('failure' in result) or (not ({'sdk', *request} <= result.keys()))):
        raise ValueError('Operational probe did not confirm all requested observations')

    return result


def report(rendered: dict, directory: Path) -> dict:
    """Join exact container identities to their declared operational observations."""
    services = {}

    plan = read_record(directory / 'plan.json')

    for (service, planned) in plan['services'].items():
        members = planned['containers']

        observation = {
            'containers': [
                {
                    key: value
                    for (key, value) in member.items()
                    if key not in ('status_descriptor', 'intent')
                }
                for member in members
            ],
            'status': 'unavailable',
            'readiness': planned['readiness'],
        }

        if (planned['readiness'] == 'unsupported') and (len(members) == 1) and members[0]['running']:
            # Older and non-provider images need no new SDK monitoring module.
            # Their image/process state remains observable; readiness is unknown.
            observation['status'] = 'unprobed'

        if 'probe' in planned:
            probe = planned['probe']

            try:
                exit_status = int((directory / (probe + '.exit-status')).read_text())

                observation['probe'] = public_probe(
                    read_record(directory / (probe + '.json')),
                    planned['request'],
                    exit_status
                )

                observation['status'] = 'observed' if exit_status == 0 else 'failed'
                observation['exit_status'] = exit_status
            except (OSError, TypeError, ValueError, KeyError):
                observation['status'] = 'failed'
                observation['failure'] = 'invalid-probe-output'

        services[service] = observation

    passed = (
        (not plan['unexpected']) and
        all(
            (
                (item['status'] in ('observed', 'unprobed')) and
                (item['readiness'] not in ('invalid-declaration', 'declaration-mismatch'))
            )
            for item in services.values()
        )
    )

    return {
        'project': rendered['name'],
        'observed_at': datetime.now(UTC).isoformat(),
        'status': 'observed' if passed else 'degraded',
        'services': services,
        'unexpected_containers': [
            {
                key: value
                for (key, value) in member.items()
                if key not in ('status_descriptor', 'intent')
            }
            for member in plan['unexpected']
        ],
    }


def main() -> None:
    """Prepare literal probes or render their public report and exit status."""
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument('action', choices=('prepare', 'report'))
    parser.add_argument('rendered', type=Path)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--snapshot', type=Path)
    parser.add_argument('--checkout', type=Path)
    arguments = parser.parse_args()
    rendered = read_record(arguments.rendered)

    if arguments.action == 'prepare':
        observations = [json.loads(line) for line in arguments.snapshot.read_text().splitlines()]

        prepare(rendered, observations, arguments.directory, checkout_root=arguments.checkout)
    else:
        observed = report(rendered, arguments.directory)

        print(json.dumps(observed, sort_keys=True, allow_nan=False))
        raise SystemExit(0 if observed['status'] == 'observed' else 1)


if __name__ == '__main__':
    main()
