"""Bind native deployment reconciliation to declared inputs and live services.

Provider bootstrap files are read only to compute digests. Worker data volumes
and scientific dependency directories retain their existing model-update owners;
this does not infer their contents or promise a model reload from Compose up.
"""

import argparse
import hashlib
import json
import os
import stat
from pathlib import Path

from acquisition_tool.context import materialize_git, publish_directory, resolve_context_path
from acquisition_tool.source_update import host_directory
from hub import artifacts
from hub.deployment import (
    inspected_containers,
    observed_service_images,
    provider_configuration_source,
    resource_annotations,
    service_labels,
    service_probe,
    write_argv,
)

from hub.deployment_status import (
    STATUS_LABEL, declared_restart, requires_health, service_ready, status_request, supervision_failure,
)
from hub.work import read_record, write_record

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


def configuration_store(checkout_root: Path) -> Path:
    """Check that the deployment host can keep private settings outside Git."""
    store = host_directory(create=True) / 'configurations'

    if store.is_relative_to(checkout_root.resolve(strict=True)) or ('$' in str(store)):
        raise ValueError(f'Cannot bind configuration from {store}: use an external XDG_DATA_HOME without Compose interpolation')

    private_mode = 0o700

    store.mkdir(mode=private_mode, exist_ok=True)
    store_metadata = store.lstat()

    if not (stat.S_ISDIR(store_metadata.st_mode) and (store_metadata.st_uid == os.getuid()) and (stat.S_IMODE(store_metadata.st_mode) == private_mode)):
        raise ValueError(f'Cannot stage configuration in {store}: expected a private operator-owned directory')

    return store


def _stage_configuration(
    *,
    checkout_root: Path,
    source_revision: str,
    selector: str,
    staged_settings: Path,
) -> str:
    """Check one committed mount and identify the files visible through it."""

    file_inventory = materialize_git(
        repository_root=checkout_root,
        source_revision=source_revision,
        capture_directory=staged_settings,
        source_selectors=[selector],
    )

    if not all((entry['mode'] == '100644') for entry in file_inventory):
        raise ValueError('Deployment configuration must contain only committed, non-executable regular files')

    # Check names without reading untracked files. Git would silently
    # omit a local override from an otherwise valid directory grant.
    granted_directories = {
        parent
        for entry in file_inventory
        for parent in Path(entry['path']).parents
        if parent.is_relative_to(selector)
    }

    for directory in granted_directories:
        checkout_directory = checkout_root / directory

        committed_names = {child.name for child in (staged_settings / directory).iterdir()}
        checkout_names = {child.name for child in checkout_directory.iterdir()}

        if not (committed_names == checkout_names):
            raise ValueError(f'Configuration files in {checkout_directory} differ from Git. Commit settings and keep secrets outside the grant.')

    return digest(file_inventory)


def _verify_generation(*, staged_settings: Path, published_settings: Path) -> None:
    """Never repair a directory that a container may still have mounted."""

    if not (artifacts.tree_inputs(published_settings) == artifacts.tree_inputs(staged_settings)):
        raise ValueError(f'Cannot reuse damaged configuration at {published_settings}')


def _configuration_mounts(
    *,
    checkout_root: Path,
    source_revision: str,
    selectors: set[str],
    probe_directory: Path,
) -> dict[str, Path]:
    """Reuse verified settings or give the probes a private generation."""
    configuration_root = configuration_store(checkout_root)
    mount_sources = {}

    for (index, selector) in enumerate(sorted(selectors)):
        captured_settings = probe_directory / f'settings-{index}'

        inventory_digest = _stage_configuration(
            checkout_root=checkout_root,
            source_revision=source_revision,
            selector=selector,
            staged_settings=captured_settings,
        )

        published_settings = configuration_root / inventory_digest
        probe_settings = probe_directory / inventory_digest

        if os.path.lexists(published_settings):
            _verify_generation(staged_settings=captured_settings, published_settings=published_settings)
            mount_sources[selector] = published_settings / selector
        else:
            # A directory and its only file have the same inventory.
            if not probe_settings.exists():
                captured_settings.rename(probe_settings)

            mount_sources[selector] = probe_settings / selector

    return mount_sources


def _check_required_binds(rendered: dict) -> None:
    """Refuse missing external grants before the first probe can start."""
    # Docker rejects a missing required bind at create time, when the
    # caller may already have launched other probes and cannot prove that
    # the failed create left no resource. Check metadata before any probe.
    for (role, service) in rendered['services'].items():
        for mount in service.get('volumes', []):
            if (mount.get('type') != 'bind') or (mount.get('bind', {}).get('create_host_path') is not False):
                continue

            try:
                Path(mount['source']).stat()
            except OSError as cause:
                raise ValueError(
                    f"Cannot admit {role!r}. Check the required host bind for {mount['target']!r} "
                    f"on the deployment host before retrying. {cause.strerror}"
                ) from cause


def _configuration_grants(rendered: dict, grant_root: Path) -> tuple[dict, list[tuple[dict, str]]]:
    """Select public grants under one root, preserving references to the rendered model."""
    provider = rendered['services'].get('provider', {})
    descriptor = status_request(service_labels(provider).get(STATUS_LABEL))
    config_path = descriptor.get('provider', {}).get('config')
    overrides = {'services': {}}
    configuration_grants = []

    if config_path:
        provider_source = provider_configuration_source(rendered, config_path)

        for mount in provider.get('volumes', []):
            if (
                (mount.get('type') == 'bind') and
                Path(config_path).is_relative_to(mount['target']) and
                provider_source.is_relative_to(grant_root)
            ):
                overrides['services'].setdefault('provider', {}).setdefault('volumes', []).append(mount)
                configuration_grants.append((mount, 'source'))

    for (name, definition) in rendered.get('configs', {}).items():
        if 'file' not in definition:
            continue

        config_file = Path(definition['file'])

        if config_file.is_relative_to(grant_root) and not config_file.is_relative_to(grant_root / 'secrets'):
            overrides.setdefault('configs', {})[name] = definition

            configuration_grants.append((definition, 'file'))

    return (overrides, configuration_grants)


def capture_configuration(rendered: dict, *, checkout_root: Path, revision: str, probe_directory: Path) -> None:
    """Give admission committed public settings. Keep external grants in place."""
    _check_required_binds(rendered)
    (_, checkout_grants) = _configuration_grants(rendered, checkout_root)

    if checkout_grants:
        selectors = [resolve_context_path(checkout_root, grant[path_key]) for (grant, path_key) in checkout_grants]

        for selector in selectors:
            if (selector == '.') or (Path(selector).parts[0] == 'secrets') or ('$' in selector):
                raise ValueError(f'Cannot bind {selector=}: select public settings outside secrets without Compose interpolation')

        mount_sources = _configuration_mounts(
            checkout_root=checkout_root,
            source_revision=revision,
            selectors=set(selectors),
            probe_directory=probe_directory,
        )

        for ((grant, path_key), selector) in zip(checkout_grants, selectors, strict=True):
            grant[path_key] = str(mount_sources[selector])


def activation_plan(rendered: dict, *, checkout_root: Path, probe_directory: Path) -> tuple[dict, dict[Path, Path]]:
    """Project the final mount paths without publishing anything."""
    configuration_root = configuration_store(checkout_root)

    if not (probe_directory.parent == configuration_root):
        raise ValueError(f'Cannot activate settings from {probe_directory}. Stage them directly under {configuration_root} for atomic publication.')

    (overrides, configuration_grants) = _configuration_grants(rendered, configuration_root)
    generation_moves = {}

    for (grant, path_key) in configuration_grants:
        probe_source = Path(grant[path_key])

        if probe_source.is_relative_to(probe_directory):
            relative_source = probe_source.relative_to(probe_directory)
            inventory_digest = relative_source.parts[0]
            generation_moves[probe_directory / inventory_digest] = configuration_root / inventory_digest
            grant[path_key] = str(configuration_root / relative_source)

    return (overrides, generation_moves)


def publish_configuration(generation_moves: dict[Path, Path]) -> None:
    """Promote the exact files admitted by the probes before draining any service."""

    for (probe_generation, published_generation) in generation_moves.items():
        try:
            # Move the ancestor so mounted files and directories keep the
            # exact inodes and timestamps observed during admission.
            publish_directory(probe_generation, published_generation)
        except FileExistsError as cause:
            raise RuntimeError(f'Configuration path {published_generation} appeared after admission. Retry up to verify its contents.') from cause


def startup_requests(rendered: dict) -> dict:
    """Select file grants for the installed digest probes."""
    plans = {}

    for (role, service) in rendered['services'].items():
        paths = [binding['target'] for table in ('configs', 'secrets') for binding in service.get(table, [])]
        mounts = []

        if role == 'provider':
            mounts = [binding for binding in service.get('volumes', []) if binding['type'] == 'bind']

            paths.extend(binding['target'] for binding in mounts)

        descriptor = status_request(service_labels(service).get(STATUS_LABEL))
        config_source = descriptor.get('provider', {}).get('config')

        file_identity_required = bool(paths)

        if not descriptor:
            paths = []
            mounts = []

        plans[role] = {'paths': sorted(set(paths)), 'mounts': mounts, 'config_source': config_source}

        if file_identity_required and (not descriptor):
            # Legacy images have no declared installed digest port. Missing
            # capability disables skipping; file paths alone prove no contents.
            plans[role]['unavailable'] = 'undeclared-sdk'

    return plans


def startup_probes(operation_run: Path) -> None:
    """Describe isolated SDK digest probes; scientific devices stay unborrowed."""
    inputs = operation_run / 'inputs'
    rendered = read_record(inputs / 'rendered.json')
    plans = startup_requests(rendered)
    roles = [role for role in rendered['services'] if plans[role]['paths']]
    images = observed_service_images(rendered, roles, image_facts_path=inputs / 'image-facts.json')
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


def prepare(operation_run: Path, rendered: dict) -> dict:
    """Capture per-service intent before mutation, using admitted immutable images."""
    inputs = operation_run / 'inputs'
    admitted = read_record(inputs / 'image-selection/deployment.json')['services']
    startup_plans = read_record(inputs / 'startup-plan.json')
    services = {}
    overrides = {}

    for (role, declaration) in rendered['services'].items():
        model = dict(declaration)
        annotations = resource_annotations(declaration)

        if annotations:
            model['annotations'] = declaration.get('annotations', {}) | annotations
            overrides[role] = {'annotations': annotations}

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
        restart = declared_restart(model)

        if (
            (restart is not None) and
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
            'restart': restart,
            'health_required': requires_health(model),
        }

    if 'provider' in services:
        dependencies = {role: facts['intent'] for (role, facts) in services.items()}

        if all(dependencies.values()):
            services['provider']['intent'] = digest(dependencies)
        else:
            services['provider']['intent'] = None

    desired = {'project': rendered['name'], 'services': services}

    for role, facts in services.items():
        if facts['intent'] is not None:
            overrides.setdefault(role, {})['labels'] = {INTENT_LABEL: facts['intent']}

    write_record(inputs / 'desired-deployment.json', desired)
    write_record(inputs / 'intent.override.json', {'services': overrides})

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

        failure = supervision_failure(current, expected['restart'])
        if failure:
            raise RuntimeError(failure)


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

        if not service_ready(current, health_required=expected['health_required']):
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


def require_ownership(containers: list[dict], checkout_root: Path, rendered: dict) -> None:
    """Require the checkout, project and service to agree before and after mutation."""
    working_dir = str(checkout_root.resolve(strict=True))

    for container in containers:
        container_id = container['id']

        if not ((container['working_dir'] == working_dir) and (container['project'] == rendered['name'])):
            raise ValueError(f'Cannot change deployment: {container_id=} belongs to another checkout or project')

        role = container['service']

        if not (role in rendered['services']):
            raise ValueError(f'Cannot change deployment with undeclared service {role!r} ({container_id=}). Run make status and resolve its ownership before retrying.')


def retirement_plan(*, operation_run: Path, checkout_root: Path, probe_directory: Path | None) -> list[str]:
    """Choose the next effect only after admitting one complete Compose snapshot."""
    inputs = operation_run / 'inputs'
    containers = publish_snapshot(operation_run, 'before')

    rendered = read_record(inputs / 'rendered.json')

    require_ownership(containers, checkout_root, rendered)

    providers = [container for container in containers if container['service'] == 'provider']

    if containers and (not providers):
        raise RuntimeError('Cannot change deployment: workers remain without a provider. Inspect the retained services before retrying.')

    if len(providers) > 1:
        provider_count = len(providers)

        raise ValueError(f'Cannot change deployment: {provider_count=} exceeds one provider per project')

    if probe_directory is not None:
        for container in containers:
            if container['running'] and (container['health'] == 'starting'):
                raise RuntimeError(f"Cannot apply deployment while {container['service']} is starting. Retry after its health check.")

            if container['status'] in ('restarting', 'paused'):
                raise RuntimeError(
                    f"Cannot apply deployment while {container['service']} is {container['status']}. "
                    "Check make status and retry once the service has resumed."
                )

        (overrides, generation_moves) = activation_plan(rendered, checkout_root=checkout_root, probe_directory=probe_directory)
        desired = prepare(operation_run, rendered)

        write_record(inputs / 'configuration.override.json', overrides)
        write_record(inputs / 'rendered.json', rendered)

        if converged(desired, containers) and (not generation_moves):
            return ['converged']

        # An application exit is not a clean stop. Only resume the exact
        # incumbent with unchanged startup inputs and live dependencies.
        if providers and (not generation_moves) and converged(desired, containers, resume_provider=True):
            wait = ['health'] if desired['services']['provider']['health_required'] else []

            return ['resume', providers[0]['id'], *wait]

        publish_configuration(generation_moves)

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


def main() -> None:
    """Run one native planning phase without generating executable source."""
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument(
        'action',
        choices=(
            'settings-store',
            'startup-probes',
            'up',
            'down',
            'status',
            'after',
            'require-stopped',
        ),
    )

    parser.add_argument('run', type=Path)
    parser.add_argument('--root', type=Path)
    parser.add_argument('--probe-directory', type=Path)
    parser.add_argument('--resumed-provider')
    parser.add_argument('--completed', choices=('up', 'down'))
    arguments = parser.parse_args()

    if (arguments.action in ('up', 'startup-probes')) and (arguments.probe_directory is None):
        parser.error(f'{arguments.action} requires --probe-directory')

    match arguments.action:
        case 'settings-store':
            print(configuration_store(arguments.run))
        case 'startup-probes':
            inputs = arguments.run / 'inputs'
            rendered = read_record(inputs / 'rendered.json')

            capture_configuration(
                rendered,
                checkout_root=arguments.root,
                revision=read_record(inputs / 'request.json')['revision'],
                probe_directory=arguments.probe_directory,
            )

            write_record(inputs / 'rendered.json', rendered)
            startup_probes(arguments.run)
        case 'up' | 'down':
            plan = retirement_plan(
                operation_run=arguments.run,
                checkout_root=arguments.root,
                probe_directory=arguments.probe_directory if arguments.action == 'up' else None,
            )

            write_argv(arguments.run / 'inputs/retirement.argv', plan)
        case 'status' | 'after':
            observed = publish_snapshot(arguments.run, arguments.action)
            if arguments.action == 'after':
                rendered = read_record(arguments.run / 'inputs/rendered.json')

                require_ownership(observed, arguments.root, rendered)

                if arguments.completed == 'down':
                    retained = sorted({item['service'] for item in observed})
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
