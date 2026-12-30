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


class StatusRejectedError(ValueError):
    """A host-authored rejection reason safe for the public status report."""


def status_request(value: str | None) -> dict:
    """Admit the small declarative probe contract before container execution."""
    request = json.loads(value) if value else {}

    if not isinstance(request, dict):
        raise StatusRejectedError(f'Cannot observe readiness: {type(request)=} must be a JSON object containing worker or provider status inputs')

    unexpected_section_count = len(request.keys() - {'worker', 'provider'})

    if unexpected_section_count:
        raise StatusRejectedError(f'Cannot observe readiness: {unexpected_section_count=}; only worker and provider status sections are supported')

    for (kind, settings) in request.items():
        required = {'path', 'role'} if kind == 'worker' else {'config'}
        optional = set() if kind == 'worker' else {'clients_factory', 'proxy_socket'}

        if not isinstance(settings, dict):
            raise StatusRejectedError(f'Cannot observe {kind=}: {type(settings)=} must be a status-settings object')

        missing_status_fields = sorted(required - settings.keys())
        unexpected_status_field_count = len(settings.keys() - (required | optional))

        if missing_status_fields or unexpected_status_field_count:
            allowed_status_fields = sorted(required | optional)

            raise StatusRejectedError(
                f'Cannot observe {kind=}: {missing_status_fields=}, {unexpected_status_field_count=}; '
                f'use only {allowed_status_fields=} with every required field present'
            )

        for (input_field, input_value) in settings.items():
            if not isinstance(input_value, str):
                raise StatusRejectedError(f'Cannot observe {kind=}: {input_field=}, {type(input_value)=}; status inputs must be literal strings')

            if (not input_value) or ('\0' in input_value):
                raise StatusRejectedError(f'Cannot observe {kind=}: {input_field=} must be a nonempty literal string without NUL')

        path_field = 'path' if kind == 'worker' else 'config'

        if not settings[path_field].startswith('/'):
            raise StatusRejectedError(f'Cannot observe {kind=}: {path_field=} must name an absolute container path')

        if (kind == 'provider') and (bool('clients_factory' in settings) != bool('proxy_socket' in settings)):
            missing_proxy_field = 'proxy_socket' if 'clients_factory' in settings else 'clients_factory'

            raise StatusRejectedError(
                f'Cannot observe provider connectivity: {missing_proxy_field=} is required; '
                f'clients_factory and proxy_socket must be supplied together'
            )

        if (
            ('clients_factory' in settings) and
            (
                re.fullmatch(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*:[A-Za-z_]\w*', settings['clients_factory']) is None
            )
        ):
            raise StatusRejectedError('Cannot observe provider connectivity: select a literal module:function clients factory')

    return request


def declared_restart(service: dict) -> str | None:
    """Compose owns deploy.restart_policy translation to Engine options."""
    return None if 'restart_policy' in service.get('deploy', {}) else (service.get('restart') or 'no')


def supervision_failure(current: dict, expected: str | None) -> str | None:
    """Docker can change supervision without updating Compose identity labels."""
    if expected is None:
        return None

    policy = current['restart_policy']
    retries = policy['MaximumRetryCount']
    restart = policy['Name'] or 'no'

    if retries:
        restart += f':{retries}'

    if restart != expected:
        return (
            f"Cannot confirm {current['service']} supervision. Docker reports {restart!r}, "
            f"expected {expected!r}. Restore the declared restart policy before retrying."
        )

    return None


def service_ready(current: dict, *, health_required: bool) -> bool:
    """Running alone cannot satisfy a declared health check."""
    return (
        (current['running'] is True) and (current['status'] == 'running') and
        (current['health'] == 'healthy' if health_required else current['health'] in (None, 'healthy'))
    )


def requires_health(service: dict) -> bool:
    check = service.get('healthcheck')
    return bool(check) and not check.get('disable', False) and (check.get('test') != ['NONE'])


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
        except StatusRejectedError as rejection:
            planned['readiness'] = 'invalid-declaration'
            planned['readiness_detail'] = str(rejection)

            continue
        except (TypeError, ValueError, RecursionError):
            planned['readiness'] = 'invalid-declaration'
            planned['readiness_detail'] = 'Cannot read the status declaration as a valid JSON object'

            continue

        if (len(members) == 1) and members[0]['running']:
            member = members[0]
            engine_failures = []
            restart_failure = supervision_failure(member, declared_restart(declaration))

            if restart_failure:
                engine_failures.append(restart_failure)

            if not service_ready(member, health_required=requires_health(declaration)):
                engine_failures.append(f"Docker has not confirmed {service} is running and healthy. Inspect make logs.")

            if engine_failures:
                planned['engine_failure'] = ' '.join(engine_failures)

        if 'provider' in request:
            # Older SDKs ignore this nested option. A new SDK keeps the old
            # output shape until the host explicitly requests the receipt.
            request['provider']['include_last_hello'] = True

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
        raise StatusRejectedError('Cannot admit SDK identity: version, content_sha256 and files must be the only fields')

    if not isinstance(sdk['version'], str) or (re.fullmatch(r'[A-Za-z0-9.!+_-]{1,128}', sdk['version']) is None):
        raise StatusRejectedError('Cannot admit SDK version: use 1 to 128 letters, digits or .!+_- characters')

    if not isinstance(sdk['content_sha256'], str) or (re.fullmatch(r'[0-9a-f]{64}', sdk['content_sha256']) is None):
        raise StatusRejectedError('Cannot admit SDK content_sha256: use exactly 64 lowercase hexadecimal characters')

    if (type(sdk['files']) is not int) or (sdk['files'] < 1):
        raise StatusRejectedError('Cannot admit SDK files: the count must be a positive integer, excluding bool')

    return sdk


def _public_worker(worker: object, expected_role: str) -> dict:
    if (
        not isinstance(worker, dict) or
        (
            set(worker) != {'status', 'role', 'phase', 'pid', 'start_ticks', 'observation_age_seconds'}
        )
    ):
        raise StatusRejectedError('Cannot admit worker observation: status, role, phase, pid, start_ticks and observation_age_seconds must be the only fields')

    if (worker['status'] != 'ready') or (worker['role'] != expected_role):
        raise StatusRejectedError('Cannot admit worker observation: status must be ready and role must match the requested worker')

    if not isinstance(worker['phase'], str) or (re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,31}', worker['phase']) is None):
        raise StatusRejectedError('Cannot admit worker phase: use 1 to 32 letters, digits, underscores or hyphens, starting with a letter')

    for identity_field in ('pid', 'start_ticks'):
        if (type(worker[identity_field]) is not int) or (worker[identity_field] < 1):
            raise StatusRejectedError(f'Cannot admit worker process identity: {identity_field=} must be a positive integer, excluding bool')

    age = worker['observation_age_seconds']

    # The installed SDK owns phase/freshness policy. The host only admits the
    # public scalar shape, retaining compatibility with that SDK's limits.
    if (type(age) not in (int, float)) or ((type(age) is float) and not math.isfinite(age)) or (age < 0):
        raise StatusRejectedError('Cannot admit worker observation_age_seconds: use a finite nonnegative int or float, excluding bool')

    return worker


def _public_provider(provider: object) -> dict:
    required = {'status', 'provider_ref'}

    if not (isinstance(provider, dict) and (set(provider) in (required, required | {'last_accepted_hello'}))):
        raise StatusRejectedError('Cannot admit provider observation: expected status, provider_ref and optional last_accepted_hello')

    if (
        (provider['status'] != 'connected') or
        not isinstance(provider['provider_ref'], str) or
        (re.fullmatch(r'provider:[A-Za-z0-9_.:-]{1,128}', provider['provider_ref']) is None)
    ):
        raise StatusRejectedError('Cannot admit provider identity: status must be connected and provider_ref must be a provider: identity token')

    receipt = provider.get('last_accepted_hello')

    if receipt is not None:
        if not (isinstance(receipt, dict) and (set(receipt) == {'accepted_at', 'offering_count'})):
            raise StatusRejectedError('Cannot admit Hello observation: expected only accepted_at and offering_count')

        accepted_at = receipt['accepted_at']
        offering_count = receipt['offering_count']
        max_offerings = 64

        if not ((type(offering_count) is int) and (0 <= offering_count <= max_offerings)):
            raise StatusRejectedError(f'Cannot admit Hello observation: offering_count must be an integer from 0 through {max_offerings}')

        try:
            timestamp = datetime.fromisoformat(accepted_at)
        except (ValueError, TypeError) as cause:
            raise StatusRejectedError('Cannot admit Hello observation: expected an ISO 8601 accepted_at') from cause

        if not ((timestamp.tzinfo is UTC) and (timestamp.isoformat() == accepted_at)):
            raise StatusRejectedError('Cannot admit Hello observation: expected a canonical UTC accepted_at')

    return provider


def _public_failure(failure: object) -> dict:
    if (
        not isinstance(failure, dict) or
        (set(failure) != {'exception_type'}) or
        not isinstance(failure['exception_type'], str) or
        (re.fullmatch(r'[A-Za-z_]\w{0,127}', failure['exception_type']) is None)
    ):
        raise StatusRejectedError('Cannot admit probe failure: exception_type must be the only field and contain a class-name token up to 128 characters')

    return failure


def public_probe(value: object, request: dict, exit_status: int) -> dict:
    """Project public fields while retaining truthful partial failure evidence."""

    if not isinstance(value, dict) or (value.keys() - {'sdk', 'failure', *request}):
        raise StatusRejectedError('Cannot admit probe output: use an object containing only SDK identity, failure and the requested observations')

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
        raise StatusRejectedError('Cannot admit successful probe output: SDK identity and every requested observation must be present without a failure')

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

        if 'readiness_detail' in planned:
            observation['readiness_detail'] = planned['readiness_detail']

        if (planned['readiness'] == 'unsupported') and (len(members) == 1) and members[0]['running']:
            # Older and non-provider images need no new SDK monitoring module.
            # Their image/process state remains observable; readiness is unknown.
            observation['status'] = 'unprobed'

        if 'probe' in planned:
            probe = planned['probe']

            probe_stage = 'exit-status'

            try:
                exit_status = int((directory / (probe + '.exit-status')).read_text())
                observation['exit_status'] = exit_status
                probe_stage = 'output'

                observation['probe'] = public_probe(
                    read_record(directory / (probe + '.json')),
                    planned['request'],
                    exit_status
                )

                if not ((exit_status == 0) or ('failure' in observation['probe'])):
                    raise StatusRejectedError(f'Probe exited with status {exit_status} without a failure record. Inspect logs/status/{probe}.stderr')

                observation['status'] = 'observed' if exit_status == 0 else 'failed'
            except StatusRejectedError as rejection:
                observation['status'] = 'failed'
                observation['failure'] = 'invalid-probe-output'
                observation['failure_detail'] = str(rejection)
            except (OSError, TypeError, ValueError, KeyError, RecursionError):
                observation['status'] = 'failed'
                observation['failure'] = 'invalid-probe-output'

                observation['failure_detail'] = (
                    f'Cannot read the probe {probe_stage} record: it is unavailable or malformed'
                )

        if 'engine_failure' in planned:
            observation['status'] = 'failed'
            observation.setdefault('failure', 'engine-state')

            if 'failure_detail' in observation:
                observation['failure_detail'] += ' ' + planned['engine_failure']
            else:
                observation['failure_detail'] = planned['engine_failure']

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
