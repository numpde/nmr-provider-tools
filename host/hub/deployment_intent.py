"""Bind native deployment reconciliation to declared inputs and live services.

Provider bootstrap files are read only to compute digests. Worker data volumes
and scientific dependency directories retain their existing model-update owners;
this does not infer their contents or promise a model reload from Compose up.
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

from hub.deployment import (
    inspected_containers,
    observed_service_images,
    provider_config_warning,
    service_labels,
    service_probe,
    write_argv,
)

from hub.deployment_status import STATUS_LABEL, status_request
from hub.work import read_record, run_snapshot, write_record

INTENT_LABEL = 'io.nmr-provider-tools.deployment-intent'


def digest(value: object) -> str:
    """Hash canonical declarative inputs without preserving their bytes."""

    return (
        hashlib
        .sha256(
            json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
        )
        .hexdigest()
    )


def startup_requests(operation_run: Path) -> None:
    """Project only file grants, using their normal in-container owner identity."""
    inputs = operation_run / 'inputs'
    rendered = read_record(inputs / 'rendered.json')
    plans = {}
    images = []

    for (role, service) in rendered['services'].items():
        paths = [binding['target'] for table in ('configs', 'secrets') for binding in service.get(table, [])]
        mounts = []

        if role == 'provider':
            mounts = [binding for binding in service.get('volumes', []) if binding['type'] == 'bind']

            paths.extend(binding['target'] for binding in mounts)

        descriptor = status_request(service_labels(service).get(STATUS_LABEL))
        config_source = descriptor.get('provider', {}).get('config')

        if (role == 'provider') and config_source and (warning := provider_config_warning(rendered, config_source)):
            sys.stderr.write(f'Warning: {warning}\n')

        file_identity_required = bool(paths)

        if not descriptor:
            paths = []
            mounts = []

        plans[role] = {'paths': sorted(set(paths)), 'mounts': mounts, 'config_source': config_source}

        if file_identity_required and (not descriptor):
            # Legacy images have no declared installed digest port. Missing
            # capability disables skipping; file paths alone prove no contents.
            plans[role]['unavailable'] = 'undeclared-sdk'

        if paths:
            images.append(service['image'])

    write_record(inputs / 'startup-plan.json', plans)
    write_argv(inputs / 'startup-images.argv', images)


def startup_probes(operation_run: Path) -> None:
    """Describe isolated SDK digest probes; scientific devices stay unborrowed."""
    inputs = operation_run / 'inputs'
    plans = read_record(inputs / 'startup-plan.json')
    rendered = read_record(inputs / 'rendered.json')
    roles = [role for role in rendered['services'] if plans[role]['paths']]
    images = observed_service_images(rendered, roles, image_facts_path=inputs / 'startup-images.json')
    prefixes = []

    for (index, (role, image)) in enumerate(images.items()):
        # Digest probes keep the service's file grants and limits. They need
        # neither the application's environment nor its accelerator requests.
        service = rendered['services'][role].copy()

        service.pop('deploy', None)
        service['environment'] = {'PROVIDER_CORE_IN_CONTAINER': '1', 'PYTHONDONTWRITEBYTECODE': '1'}

        prefix = 'startup-' + str(index)
        plan = plans[role]
        request = {'startup': {'paths': plan['paths'], 'config_source': plan['config_source']}}

        try:
            service_probe(
                rendered | {'services': {role: service}},
                role,
                image,
                inputs / prefix,
                ['-I', '-B', '-m', 'provider_core.operational_status', json.dumps(request, separators=(',', ':'))],
                plan['mounts'],
                entrypoint='python',
            )
        except (ValueError, TypeError) as unsupported_projection:
            # Identity is optional evidence. Ordinary domain admission still
            # owns whether Compose may start services using these grants.
            plan['unavailable'] = type(unsupported_projection).__name__

            continue

        plan['probe'] = prefix

        prefixes.append(prefix)

    write_record(inputs / 'startup-plan.json', plans)
    write_argv(inputs / 'startup-probes.argv', prefixes)


def _resources(*, rendered: dict, service: dict) -> dict:
    volumes = {
        binding['source']
        for binding in service.get('volumes', [])
        if (binding['type'] == 'volume') and binding.get('source')
    }

    networks = service.get('networks', {})

    return {
        'volumes': {
            name: rendered.get('volumes', {}).get(name)
            for name in sorted(volumes)
        },
        'networks': {
            name: rendered.get('networks', {}).get(name)
            for name in sorted(networks)
        },
    }


def prepare(operation_run: Path) -> dict:
    """Capture per-service intent before mutation, using admitted immutable images."""
    inputs = operation_run / 'inputs'
    rendered = read_record(inputs / 'rendered.json')
    admitted = read_record(inputs / 'image-selection/deployment.json')['services']
    startup_plans = read_record(inputs / 'startup-plan.json')
    services = {}

    for (role, declaration) in rendered['services'].items():
        model = dict(declaration)
        model['image'] = admitted[role]['image'] if role in admitted else declaration['image']
        model['labels'] = {key: value for (key, value) in service_labels(declaration).items() if key != INTENT_LABEL}
        startup_plan = startup_plans[role]

        startup = (
            {'status': 'unavailable'}
            if startup_plan.get('unavailable') or startup_plan.get('paths')
            else {'status': 'observed', 'sha256': digest({})}
        )

        if 'probe' in startup_plan:
            observed = read_record(operation_run / 'logs' / (startup_plan['probe'] + '.stdout'))
            startup = observed.get('startup') if isinstance(observed, dict) else None

            if not isinstance(startup, dict):
                startup = {'status': 'unavailable'}

        file_definitions = {
            table: {
                binding['source']: rendered[table][binding['source']]
                for binding in declaration.get(table, [])
            }
            for table in ('configs', 'secrets')
        }

        token = None

        if (
            ('restart_policy' not in model.get('deploy', {})) and
            (not ((role == 'provider') and (startup_plan['config_source'] is None))) and
            (startup.get('status') == 'observed') and
            isinstance(startup.get('sha256'), str) and
            (len(startup['sha256']) == 64) and
            all(
                (character in '0123456789abcdef')
                for character in startup['sha256']
            )
        ):
            token = digest(
                {
                    'project': rendered['name'],
                    'service': model,
                    'resources': _resources(rendered=rendered, service=model),
                    'file_definitions': file_definitions,
                    'startup': startup['sha256'],
                }
            )

        services[role] = {
            'image': model['image'],
            'intent': token,
            'restart': None if 'restart_policy' in model.get('deploy', {}) else (model.get('restart') or 'no'),
            'health_required': bool(model.get('healthcheck')) and not model['healthcheck'].get('disable', False),
        }

    if 'provider' in services:
        dependencies = {role: facts['intent'] for (role, facts) in services.items()}

        if all(dependencies.values()):
            services['provider']['intent'] = digest(dependencies)
        else:
            services['provider']['intent'] = None

    desired = {'project': rendered['name'], 'services': services}

    override = {
        'services': {
            role: {'labels': {INTENT_LABEL: facts['intent']}}
            for (role, facts) in services.items()
            if facts['intent'] is not None
        }
    }

    write_record(inputs / 'desired-deployment.json', desired)
    write_record(inputs / 'intent.override.json', override)

    return desired


def require_supervision(desired: dict, observations: list[dict], *, applied: bool) -> None:
    """Check every reusable container before up and every declared policy afterward."""
    for current in observations:
        role = current['service']
        expected = desired['services'].get(role)

        if (expected is None) or (expected['restart'] is None):
            continue

        if not applied and ((expected['intent'] is None) or (current.get('intent') != expected['intent'])):
            continue

        # Docker can change supervision in place without changing Compose labels.
        policy = current['restart_policy']
        retries = policy['MaximumRetryCount']
        restart = policy['Name'] or 'no'

        if retries:
            restart += f':{retries}'

        if restart != expected['restart']:
            raise RuntimeError(
                f"Cannot confirm {role} supervision. Docker reports {restart!r}, "
                f"expected {expected['restart']!r}. Restore the declared restart policy before retrying."
            )


def converged(
    desired: dict, observations: list[dict], *, resume_provider: bool = False, applied: bool = False
) -> bool:
    """Require complete per-service live evidence; one provider token is insufficient."""
    services = desired['services']
    require_supervision(desired, observations, applied=applied)

    if len(observations) != len(services):
        return False

    for (role, expected) in services.items():
        members = [container for container in observations if container['service'] == role]

        if (len(members) != 1) or ((expected['intent'] is None) and not applied):
            return False

        current = members[0]

        if not (
            (current['project'] == desired['project']) and
            (current['image'] == expected['image']) and
            (current.get('intent') == expected['intent'])
        ):
            return False

        if resume_provider and (role == 'provider'):
            if not (
                (current['running'] is False) and
                (current['status'] == 'exited') and
                (current['oom_killed'] is False) and
                (type(current['exit_code']) is int) and
                (current['exit_code'] == 1)
            ):
                return False
            continue

        if not (
            (current['running'] is True) and
            (current['status'] == 'running') and
            (
                current['health'] == 'healthy'
                if expected['health_required']
                else current['health'] in (None, 'healthy')
            )
        ):
            return False

    return True


def publish_snapshot(operation_run: Path, phase: str) -> list[dict]:
    """Keep incomplete observations partial, including after a successful mutation."""
    snapshot = operation_run / 'logs' / f'containers.{phase}.jsonl'
    partial = snapshot.with_suffix('.jsonl.partial')

    containers = inspected_containers(
        inventory=snapshot.with_suffix('.ids').read_text(),
        observations=partial.read_text(),
        id_field='id',
    )

    for container in containers:
        if not isinstance(container['running'], bool):
            container_id = container['id']

            raise TypeError(f'Cannot admit {phase=} snapshot: {container_id=} must report a boolean running state')

    partial.replace(snapshot)

    return containers


def require_ownership(containers: list[dict], checkout_root: Path, project: str) -> None:
    """Apply the same checkout and project boundary to both observations."""
    working_dir = str(checkout_root.resolve(strict=True))

    for container in containers:
        container_id = container['id']

        if not ((container['working_dir'] == working_dir) and (container['project'] == project)):
            raise ValueError(f'Cannot change deployment: {container_id=} belongs to another checkout or project')

def retirement_plan(*, operation_run: Path, checkout_root: Path, starting: bool) -> list[str]:
    """Choose the next effect only after admitting one complete Compose snapshot."""
    inputs = operation_run / 'inputs'
    containers = publish_snapshot(operation_run, 'before')
    project = read_record(inputs / 'rendered.json')['name']
    require_ownership(containers, checkout_root, project)

    providers = [container for container in containers if container['service'] == 'provider']

    if containers and (not providers):
        raise RuntimeError('Cannot change deployment: workers remain without a provider. Inspect the retained services before retrying.')

    if len(providers) > 1:
        provider_count = len(providers)

        raise ValueError(f'Cannot change deployment: {provider_count=} exceeds one provider per project')

    if starting:
        for container in containers:
            if container['status'] in ('restarting', 'paused'):
                raise RuntimeError(
                    f"Cannot apply deployment while {container['service']} is {container['status']}. "
                    "Check make status and retry once the service has resumed."
                )

        desired = read_record(inputs / 'desired-deployment.json')
        if converged(desired, containers):
            return ['converged']
        # An application exit is not a clean stop. Only resume the exact
        # incumbent with unchanged startup inputs and live dependencies.
        if providers and converged(desired, containers, resume_provider=True):
            return ['resume', providers[0]['id']]

    if not providers:
        return ['empty']

    (provider,) = providers

    return ['stop' if provider['running'] else 'verify', provider['id']]


def require_stopped(operation_run: Path) -> None:
    """Check a fresh state observation even when the provider had already exited."""
    state = read_record(operation_run / 'inputs/provider-state.json')
    running = state['Running']
    exit_code = state['ExitCode']
    oom_killed = state['OOMKilled']

    if not ((running is False) and (oom_killed is False) and (type(exit_code) is int) and (exit_code == 0)):
        raise RuntimeError(f'Provider retirement is unconfirmed: {running=}, {exit_code=}, {oom_killed=}')


def pending(*, checkout_root: Path, operation_run: Path) -> list[str]:
    """Select only earlier unfinished deployments of this exact profile and engine."""
    current = read_record(operation_run / 'inputs/request.json')
    selected = []

    (retained, _) = run_snapshot(checkout_root / 'tmp')

    for candidate in sorted(retained.values(), key=lambda item: item.run_directory.name):
        if (
            (candidate.run_directory == operation_run) or
            not candidate.run_directory.name.endswith(
                '_deployment.in-progress'
            )
        ):
            continue

        request = candidate.request_facts

        if (
            (request['operation'] == 'deployment') and
            (request['profile'] == current['profile']) and
            (request['engine'] == current['engine'])
        ):
            selected.append(candidate.run_directory.name)

    return selected


def main() -> None:
    """Run one native planning phase without generating executable source."""
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument(
        'action',
        choices=(
            'startup-requests',
            'startup-probes',
            'prepare',
            'up',
            'down',
            'status',
            'after',
            'require-stopped',
            'pending',
        ),
    )

    parser.add_argument('run', type=Path)
    parser.add_argument('--root', type=Path)
    parser.add_argument('--resumed-provider')
    parser.add_argument('--completed', choices=('up', 'down'))
    arguments = parser.parse_args()

    match arguments.action:
        case 'startup-requests':
            startup_requests(arguments.run)
        case 'startup-probes':
            startup_probes(arguments.run)
        case 'prepare':
            prepare(arguments.run)
        case 'pending':
            for name in pending(checkout_root=arguments.root, operation_run=arguments.run):
                print(name)
        case 'up' | 'down':
            plan = retirement_plan(
                operation_run=arguments.run,
                checkout_root=arguments.root,
                starting=(arguments.action == 'up')
            )

            write_argv(arguments.run / 'inputs/retirement.argv', plan)
        case 'status' | 'after':
            observed = publish_snapshot(arguments.run, arguments.action)
            if arguments.action == 'after':
                rendered = read_record(arguments.run / 'inputs/rendered.json')
                require_ownership(observed, arguments.root, rendered['name'])

                if arguments.completed == 'down':
                    retained = sorted({item['service'] for item in observed}.intersection(rendered['services']))
                    if retained:
                        raise RuntimeError(f'Declared services still present after Compose down: {retained}. Inspect make status.')

            if (arguments.completed == 'up') or (arguments.resumed_provider is not None):
                desired = read_record(arguments.run / 'inputs/desired-deployment.json')
                provider_ids = [item['id'] for item in observed if item['service'] == 'provider']
                if (arguments.resumed_provider is not None) and (provider_ids != [arguments.resumed_provider]):
                    raise RuntimeError('Provider identity changed during restart. Inspect make status and make logs.')

                if not converged(desired, observed, applied=(arguments.completed == 'up')):
                    raise RuntimeError('Cannot confirm the admitted deployment after startup. Inspect make status and make logs.')
        case 'require-stopped':
            require_stopped(arguments.run)


if __name__ == '__main__':
    main()
