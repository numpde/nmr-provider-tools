"""Project Compose grants and bind container inspections to selected identities."""

from collections.abc import Iterable, Sequence
from contextlib import ExitStack
import json
import os
import re
import stat
from pathlib import Path, PurePosixPath
from typing import Any

from hub.work import read_record


def compose_argv(root: str | Path, deployment: str, *, inference: bool, provider: bool) -> list[str]:
    """Order the selected Compose layers and isolate them from the caller's .env."""
    root = Path(root).resolve(strict=True)
    directory = root / 'deployments' / deployment

    if not re.fullmatch(r'[a-z0-9][a-z0-9_-]*', deployment):
        raise ValueError(
            'Cannot select the Compose deployment. Use a directory name starting with a lowercase letter '
            'or digit and containing only lowercase letters, digits, underscores and hyphens.'
        )

    if not directory.is_dir():
        raise ValueError(f'Cannot select {deployment=}. The directory {directory!s} does not exist or is not a directory.')

    if not (inference or provider):
        raise ValueError('Cannot prepare Compose arguments without an inference or provider layer.')

    base = root / 'compose'
    files = [base / ('inference.yaml' if inference else 'provider.yaml'), directory / 'compose.yaml']

    if provider:
        if inference:
            files.append(base / 'provider.yaml')

        files.append(directory / 'provider.yaml')

    arguments = ['compose', '--project-directory', str(root), '--env-file', '/dev/null']

    for path in files:
        arguments.extend(('-f', str(path)))

    return arguments


def write_argv(path: str | Path, arguments: Sequence[str]) -> None:
    """Write literal argv as NUL-separated bytes; the caller never evaluates text."""
    argv_path = Path(path)

    for (argument_index, argument) in enumerate(arguments):
        if not isinstance(argument, str):
            raise ValueError(
                f'Cannot write deployment argv to {argv_path=}: {argument_index=}, {type(argument)=}; '
                f'literal arguments must be strings.'
            )

        if '\0' in argument:
            raise ValueError(
                f'Cannot write deployment argv to {argv_path=}: {argument_index=} contains NUL; '
                f'NUL separates arguments in the retained plan.'
            )

    argv_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(argv_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)

    with os.fdopen(descriptor, "wb") as stream:
        for argument in arguments:
            stream.write(os.fsencode(argument) + b"\0")


def resource_annotations(service: dict) -> dict[str, str]:
    """Keep an explicit no-swap grant through systemd manager reloads.

    Equal memory and combined limits disable swap in the kernel. Some
    runtimes omit the corresponding scope property, so the next reload
    restores unlimited swap (opencontainers/cgroups#74). Use the same
    declaration for Compose services and their one-off probes.
    """
    memory = service.get('mem_limit')

    if (memory is None) or (memory != service.get('memswap_limit')) or (int(memory) <= 0):
        return {}

    return {'org.systemd.property.MemorySwapMax': 'uint64 0'}


def service_labels(service: dict) -> dict[str, str]:
    """Read either Compose label representation without changing literal values."""
    labels = service.get('labels', {})

    if labels is None:
        return {}

    if isinstance(labels, dict):
        return labels

    if isinstance(labels, list) and all(isinstance(label, str) for label in labels):
        return {name: value for (name, _, value) in (label.partition('=') for label in labels)}

    raise ValueError(f'{type(labels)=} must describe a Compose label mapping or list of literal strings')


def inspected_containers(*, inventory: str, observations: str, id_field: str) -> list[dict[str, Any]]:
    """Bind one inspection to every listed container, independent of response order."""
    container_ids = inventory.splitlines()

    if not all(re.fullmatch(r'[0-9a-f]{64}', container_id) for container_id in container_ids):
        raise ValueError('Cannot inspect containers: the engine container inventory contains an incomplete ID')

    observed_containers = [json.loads(observed_line) for observed_line in observations.splitlines()]
    observed_ids = [container[id_field] for container in observed_containers]

    listed_count = len(container_ids)
    inspected_count = len(observed_ids)
    unique_ids = set(container_ids)

    if not ((listed_count == len(unique_ids) == inspected_count) and (unique_ids == set(observed_ids))):
        raise ValueError(
            f'Container inspection does not cover the complete engine inventory. '
            f'Expected one row per distinct ID, received {listed_count=} and {inspected_count=}.'
        )

    return observed_containers


def service_file_binding(rendered, role, container_path):
    """Map one container file to its unique, declared read-only host source.

    This only projects rendered Compose grants. It does not inspect host files,
    follow links, or grant access outside an existing configuration or bind.
    """
    context = f'Cannot resolve configuration for {role=}'

    def absolute_path(path_text: object, path_role: str) -> PurePosixPath:
        if not isinstance(path_text, str):
            raise ValueError(f'{context}: {path_role} with {type(path_text)=} must be an absolute canonical path')

        parsed_path = PurePosixPath(path_text)

        if (
            not path_text.startswith('/') or
            path_text.startswith('//') or
            (str(parsed_path) != path_text) or
            ('..' in parsed_path.parts) or
            ('\\' in path_text) or
            any(
                ((ord(character) < 32) or (ord(character) == 127))
                for character in path_text
            )
        ):
            raise ValueError(f'{context}: {path_role} must be an absolute canonical path')

        return parsed_path

    requested = absolute_path(container_path, 'container path')
    context += f', {container_path=}'

    try:
        service = rendered['services'][role]
    except (KeyError, TypeError) as cause:
        raise ValueError(f'{context}: the selected service is absent or malformed') from cause

    candidates = []

    for binding in service.get('configs', []):
        configuration_target = PurePosixPath(binding['target'])

        if configuration_target != requested:
            if configuration_target in requested.parents:
                raise ValueError(f'{context}: {configuration_target=} grants a file, so it cannot supply a descendant path')

            continue

        try:
            definition = rendered['configs'][binding['source']]
        except (KeyError, TypeError) as cause:
            raise ValueError(f'{context}: the configuration must name a file-backed definition') from cause

        if 'file' not in definition:
            raise ValueError(f'{context}: the configuration must be an ordinary file-backed grant')

        candidates.append((Path(absolute_path(definition['file'], 'configuration source')), None))

    for binding in service.get('volumes', []):
        mount_target = PurePosixPath(binding['target'])

        if (mount_target != requested) and (mount_target not in requested.parents):
            continue

        if (binding.get('type') != 'bind') or (binding.get('read_only') is not True):
            raise ValueError(f'{context}: covering {mount_target=} must be an ordinary read-only host bind')

        source = absolute_path(binding.get('source'), 'bind source')

        suffix = requested.relative_to(mount_target) if requested != mount_target else None

        candidates.append((Path(source), suffix))

    for binding in service.get('secrets', []):
        secret_target = PurePosixPath(binding['target'])

        if (secret_target == requested) or (secret_target in requested.parents):
            raise ValueError(f'{context}: {secret_target=} is a secret grant, not a configuration source')

    temporary_mounts = service.get('tmpfs', [])

    for binding in temporary_mounts:
        temporary_target = PurePosixPath(binding.split(':', 1)[0])

        if (temporary_target == requested) or (temporary_target in requested.parents):
            raise ValueError(f'{context}: {temporary_target=} is a temporary mount covering the requested file')

    source_count = len(candidates)

    if source_count != 1:
        raise ValueError(f'{context}: {source_count=} must identify exactly one declared host source')

    return candidates[0]


def resolve_service_file(rendered, role, container_path):
    """Project the unique host path without inspecting or following host files."""
    (source, suffix) = service_file_binding(rendered, role, container_path)

    return source / suffix if suffix is not None else source


def read_service_file(rendered, role, container_path, *, maximum_bytes):
    """Capture one bounded regular file inside its declared directory grant.

    A directory bind grants its own relative namespace. Keep its descriptor
    while opening suffix directories without links; a host symlink must not
    redirect capture outside the container's granted view.
    """
    context = f'Cannot capture configuration for {role=}, {container_path=}'

    if type(maximum_bytes) is not int:
        raise ValueError(f'{context}: {type(maximum_bytes)=} must be int to bound captured bytes')

    if maximum_bytes < 1:
        raise ValueError(f'{context}: {maximum_bytes=} must be positive to bound captured bytes')

    (source, suffix) = service_file_binding(rendered, role, container_path)

    try:
        with ExitStack() as directories:
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK

            if suffix is None:
                descriptor = os.open(source, flags)
            else:
                directory = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)

                directories.callback(os.close, directory)

                for part in suffix.parts[:-1]:
                    directory = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)

                    directories.callback(os.close, directory)

                descriptor = os.open(suffix.name, flags, dir_fd=directory)

            with os.fdopen(descriptor, 'rb') as stream:
                metadata = os.fstat(stream.fileno())

                if not stat.S_ISREG(metadata.st_mode):
                    raise ValueError(f'{context}: the selected source is not a regular file')

                source_size_bytes = metadata.st_size

                if source_size_bytes > maximum_bytes:
                    raise ValueError(f'{context}: {source_size_bytes=} exceeds {maximum_bytes=}')

                contents = stream.read(maximum_bytes + 1)
                captured_size_bytes = len(contents)

                if (captured_size_bytes != source_size_bytes) or (captured_size_bytes > maximum_bytes):
                    raise ValueError(
                        f'{context}: {captured_size_bytes=} must match {source_size_bytes=} and stay within {maximum_bytes=}; '
                        f'the source changed during capture or exceeded its byte allowance'
                    )

                return contents
    except OSError as cause:
        # The planner prints chained exceptions. Keep the original error,
        # errno and traceback, but omit the host path from its rendering.
        del cause.filename

        raise ValueError(f'{context}: the selected source could not be read and closed') from cause


def _probe_filesystem_grants(
    rendered_deployment: dict[str, Any],
    *,
    service_name: str,
    mounts: list[dict[str, Any]],
    readonly_mounts: bool,
) -> tuple[list[str], list[str]]:
    """Project declared mounts and config/secret files, retaining volume identity."""
    service_declaration = rendered_deployment['services'][service_name]
    mount_arguments = []
    volume_names = []

    for (selected_mount_index, mount_binding) in enumerate(mounts):
        if mount_binding not in service_declaration.get('volumes', []):
            raise ValueError(
                f'Cannot project {service_name=} mount with {selected_mount_index=}: '
                f'the selected mount must be declared by that service.'
            )

        mount_read_only = mount_binding.get('read_only')

        if (readonly_mounts is not False) and (mount_read_only is not True):
            raise ValueError(
                f'Cannot project {service_name=} mount with {selected_mount_index=}, {mount_read_only=}: '
                f'configuration probes require a read-only mount.'
            )

        mount_kind = mount_binding['type']

        match mount_kind:
            case 'bind':
                unsupported_mount_fields = sorted(
                    mount_binding.keys() - {'type', 'source', 'target', 'read_only', 'bind'}
                )

                if unsupported_mount_fields:
                    raise ValueError(
                        f'Cannot project {service_name=} bind mount with {selected_mount_index=}: '
                        f'{unsupported_mount_fields=} cannot be represented by the offline probe.'
                    )

                unsupported_bind_options = sorted(set(mount_binding.get('bind', {})) - {'create_host_path'})

                if unsupported_bind_options:
                    raise ValueError(
                        f'Cannot project {service_name=} bind mount with {selected_mount_index=}: '
                        f'{unsupported_bind_options=} cannot be represented by the offline probe.'
                    )

                mount_arguments.extend(
                    _probe_mount(
                        'bind',
                        mount_binding['source'],
                        mount_binding['target'],
                        readonly=mount_binding.get('read_only', False),
                    )
                )
            case 'volume':
                unsupported_mount_fields = sorted(
                    mount_binding.keys() - {'type', 'source', 'target', 'read_only', 'volume'}
                )

                if unsupported_mount_fields:
                    raise ValueError(
                        f'Cannot project {service_name=} volume mount with {selected_mount_index=}: '
                        f'{unsupported_mount_fields=} cannot be represented by the offline probe.'
                    )

                unsupported_volume_options = sorted(set(mount_binding.get('volume', {})) - {'nocopy'})

                if unsupported_volume_options:
                    raise ValueError(
                        f'Cannot project {service_name=} volume mount with {selected_mount_index=}: '
                        f'{unsupported_volume_options=} cannot be represented by the offline probe.'
                    )

                volume_reference = mount_binding['source']
                volume_definition = rendered_deployment['volumes'][volume_reference]
                volume_external = volume_definition.get('external')

                if volume_external is not True:
                    raise ValueError(
                        f'Cannot project {service_name=} volume mount with {selected_mount_index=}, {volume_reference=}: '
                        f'{volume_external=} must be True; the probe only borrows externally provisioned volumes.'
                    )

                volume_name = volume_definition['name']

                mount_arguments.extend(
                    _probe_mount(
                        'volume',
                        volume_name,
                        mount_binding['target'],
                        readonly=mount_binding.get('read_only', False)
                    )
                )

                volume_names.append(volume_name)
            case _:
                raise ValueError(f'Cannot project {service_name=} mount with {selected_mount_index=}: {mount_kind=} must be bind or volume.')

    for file_kind in ('configs', 'secrets'):
        for (grant_index, file_binding) in enumerate(service_declaration.get(file_kind, [])):
            unsupported_file_options = sorted(file_binding.keys() - {'source', 'target'})

            if unsupported_file_options:
                raise ValueError(
                    f'Cannot project {service_name=} {file_kind} grant with {grant_index=}: '
                    f'{unsupported_file_options=} cannot be represented by the offline probe.'
                )

            file_reference = file_binding['source']
            file_definition = rendered_deployment[file_kind][file_reference]
            file_definition_fields = sorted(file_definition)

            if (file_definition.keys() - {'name', 'file'}) or ('file' not in file_definition):
                raise ValueError(
                    f'Cannot project {service_name=} {file_kind} grant with {grant_index=}, {file_reference=}: '
                    f'{file_definition_fields=} must describe a file-backed grant using only name and file.'
                )

            mount_arguments.extend(_probe_mount('bind', file_definition['file'], file_binding['target']))

    return (mount_arguments, volume_names)


def _compose_arguments(service_name: str, field: str, arguments: object) -> list[str]:
    """Decode inherited Compose arguments once, without exposing their values."""

    if not (isinstance(arguments, list) and all(isinstance(word, str) for word in arguments)):
        raise ValueError(
            f'Cannot project {service_name=} {field} (received {type(arguments).__name__}). '
            f'Set the Compose {field} to a list of literal strings.'
        )

    return [word.replace('$$', '$') for word in arguments]


def _probe_application(
    service_declaration: dict[str, Any],
    *,
    service_name: str,
    application_override: list[str] | tuple[str, ...] | None,
    entrypoint: str | None,
) -> tuple[list[str], list[str]]:
    """Resolve inherited Compose command/entrypoint and literal overrides once."""
    entrypoint_arguments = []

    if application_override is None:
        command = service_declaration.get('command')
        application_arguments = [] if command is None else _compose_arguments(service_name, 'command', command)
    else:
        application_arguments = list(application_override)

    if entrypoint is not None:
        if not isinstance(entrypoint, str):
            raise ValueError(f'Cannot project {service_name=} entrypoint override: {type(entrypoint)=} must be str.')

        if not entrypoint:
            raise ValueError(f'Cannot project {service_name=} entrypoint override: {entrypoint=} must name an executable.')

        entrypoint_arguments.extend(['--entrypoint', entrypoint])
    elif service_declaration.get('entrypoint') is not None:
        selected_entrypoint = _compose_arguments(service_name, 'entrypoint', service_declaration['entrypoint'])

        if selected_entrypoint:
            entrypoint_arguments.extend(['--entrypoint', selected_entrypoint[0]])
            application_arguments = selected_entrypoint[1:] + application_arguments
        else:
            entrypoint_arguments.extend(['--entrypoint', ''])

    return (entrypoint_arguments, application_arguments)


def _probe_device_grants(service_declaration: dict[str, Any], *, role: str, include_devices: bool) -> list[str]:
    """Project explicit GPU selections only. Swarm placement does not apply to a one-off worker."""
    declared_resources = service_declaration.get('deploy', {}).get('resources', {})

    if not declared_resources:
        return []

    if include_devices is not True:
        raise ValueError(
            f'Cannot project {role=} device resources. Set include_devices=True '
            f'before the probe may borrow scientific devices.'
        )

    resource_fields = sorted(declared_resources)

    if not (resource_fields == ['reservations']):
        raise ValueError(f'Cannot project {role=} device resources: {resource_fields=} must contain only reservations')

    reservation_fields = sorted(declared_resources['reservations'])

    if not (reservation_fields == ['devices']):
        raise ValueError(f'Cannot project {role=} device reservations: {reservation_fields=} must contain only devices')

    device_arguments = []

    for (device_request_index, device_request) in enumerate(declared_resources['reservations']['devices']):
        device_context = f'Cannot project {role=} device request with {device_request_index=}'
        device_request_fields = sorted(device_request)

        if not (device_request_fields == ['capabilities', 'device_ids', 'driver']):
            raise ValueError(
                f'{device_context}: {device_request_fields=} must contain '
                f'exactly driver, device_ids and capabilities.'
            )

        if not (device_request['driver'] == 'nvidia'):
            raise ValueError(f'{device_context}: driver must select nvidia')

        if not (device_request['capabilities'] == ['gpu']):
            raise ValueError(f'{device_context}: capabilities must select only gpu')

        device_identifiers = device_request['device_ids']

        if not (isinstance(device_identifiers, list) and device_identifiers):
            raise ValueError(f'{device_context}: device_ids must explicitly select at least one GPU in a list')

        for (device_identifier_index, device_identifier) in enumerate(device_identifiers):
            if not isinstance(device_identifier, str):
                raise ValueError(
                    f'{device_context}: {device_identifier_index=}, {type(device_identifier)=}; '
                    f'each GPU identifier must be a literal string.'
                )

            if not (
                (device_identifier not in ('all', 'none', 'void')) and
                re.fullmatch(r'[A-Za-z0-9_./-]+', device_identifier)
            ):
                raise ValueError(
                    f'{device_context}: {device_identifier_index=} must name an explicit GPU '
                    f'by index, GPU UUID or MIG identifier.'
                )

        device_arguments.extend(['--gpus', '"device=' + ','.join(device_identifiers) + '"'])

    return device_arguments


def _require_probe_isolation(service: dict[str, Any], *, role: str) -> None:
    """Only carry private namespaces and privilege restrictions into an offline worker."""
    if ('ipc' in service) and (service['ipc'] not in ('private', 'none')):
        raise ValueError(f'Cannot project {role=} ipc namespace. Use private or none for an offline probe.')

    if ('cgroup' in service) and (service['cgroup'] != 'private'):
        raise ValueError(f'Cannot project {role=} cgroup namespace. Use private for an offline probe.')

    for (option_index, security_option) in enumerate(service.get('security_opt', [])):
        if security_option not in ('no-new-privileges', 'no-new-privileges:true', 'no-new-privileges=true'):
            raise ValueError(f'Cannot project {role=} security_opt at {option_index=}. Only no-new-privileges is supported.')


def service_probe(
    rendered: dict[str, Any],
    role: str,
    image: dict[str, Any],
    prefix: str | Path,
    application: list[str] | tuple[str, ...] | None,
    mounts: list[dict[str, Any]],
    *,
    entrypoint: str | None = None,
    environment_overrides: dict[str, str] | None = None,
    include_devices: bool = False,
    readonly_mounts: bool = True,
) -> None:
    """Project one declared offline worker, with read-only configuration defaults.

    The adapter selects the role, command and retained Compose volume bindings.
    All selected service configs/secrets remain file grants. Runtime network and
    orchestration are intentionally absent: the acquisition owner supplies an
    isolated one-off worker. Named volumes must be external, pre-inspected by
    the shell owner and mounted without image-to-volume population.
    Scientific suites opt into their declared writable mounts/device requests;
    these grants are never inferred for configuration-only preflight.
    A None application inherits the rendered Compose command. Compose dollar
    escapes are decoded once in inherited command, entrypoint and environment
    values; explicit command, entrypoint and environment overrides are literal.
    """
    service = rendered['services'][role]

    supported = {
        'image',
        'user',
        'command',
        'working_dir',
        'entrypoint',
        'init',
        'read_only',
        'cap_drop',
        'security_opt',
        'pids_limit',
        'cpus',
        'mem_limit',
        'memswap_limit',
        'shm_size',
        'ipc',
        'cgroup',
        'tmpfs',
        'group_add',
        'environment',
        'volumes',
        'configs',
        'secrets',
        'platform',
        'depends_on',
        'logging',
        'network_mode',
        'networks',
        'pull_policy',
        'stop_grace_period',
        'stop_signal',
        'restart',
        'labels',
        'healthcheck',
        'profiles',
        'stdin_open',
        'deploy',
    }

    unsupported_settings = sorted(service.keys() - supported)

    if unsupported_settings:
        raise ValueError(f'Cannot project {role=} configuration probe: {unsupported_settings=} cannot be represented')

    if (application is not None) and (not isinstance(application, (list, tuple))):
        raise TypeError(
            f'Cannot project {role=} application override: {type(application)=} must be list or tuple '
            f'to preserve literal arguments.'
        )

    _require_probe_isolation(service, role=role)

    user = service.get('user', image.get('user'))

    if not (isinstance(user, str) and re.fullmatch(r'[0-9]+:[0-9]+', user)):
        raise ValueError(f'Cannot project {role=} container identity. Set a numeric UID:GID in the service or its image.')

    grants = _probe_device_grants(service, role=role, include_devices=include_devices)

    for (key, option) in (('init', '--init'), ('read_only', '--read-only')):
        if service.get(key):
            grants.append(option)

    for (key, option) in (
        ('cap_drop', '--cap-drop'),
        ('security_opt', '--security-opt'),
        ('tmpfs', '--tmpfs'),
        ('group_add', '--group-add'),
    ):
        for value in service.get(key, []):
            grants.extend([option, str(value)])

    for (key, option) in (
        ('pids_limit', '--pids-limit'),
        ('cpus', '--cpus'),
        ('mem_limit', '--memory'),
        ('memswap_limit', '--memory-swap'),
        ('shm_size', '--shm-size'),
        ('ipc', '--ipc'),
        ('cgroup', '--cgroupns'),
        ('platform', '--platform'),
        ('working_dir', '--workdir'),
    ):
        if key in service:
            grants.extend([option, str(service[key])])

    for name, value in resource_annotations(service).items():
        grants.extend(['--annotation', f'{name}={value}'])

    environment = service.get('environment', {}) | (environment_overrides or {})

    for (environment_name, environment_value) in environment.items():
        if not isinstance(environment_name, str):
            raise ValueError(f'Cannot project {role=} environment: {type(environment_name)=} must be str naming an environment variable')

        if not isinstance(environment_value, str):
            raise ValueError(
                f'Cannot project {role=} environment with {environment_name=}: {type(environment_value)=} must be str; '
                f'Compose must resolve the value before the probe runs.'
            )

        if environment_name not in (environment_overrides or {}):
            environment_value = environment_value.replace('$$', '$')

        grants.extend(['--env', f'{environment_name}={environment_value}'])

    (filesystem_grants, volume_names) = _probe_filesystem_grants(
        rendered,
        service_name=role,
        mounts=mounts,
        readonly_mounts=readonly_mounts,
    )

    grants.extend(filesystem_grants)

    (entrypoint_grants, application_arguments) = _probe_application(
        service,
        service_name=role,
        application_override=application,
        entrypoint=entrypoint,
    )

    grants.extend(entrypoint_grants)

    prefix = Path(prefix)

    write_argv(prefix.with_suffix('.image'), [image['id']])
    write_argv(prefix.with_suffix('.options'), ['--container-user', user])
    write_argv(prefix.with_suffix('.grants'), grants)
    write_argv(prefix.with_suffix('.application'), application_arguments)
    write_argv(prefix.with_suffix('.volumes'), list(dict.fromkeys(volume_names)))


def configuration_probe(
    rendered: dict[str, Any],
    role: str,
    image: dict[str, Any],
    prefix: str | Path,
    *,
    mounts: list[dict[str, Any]] | None = None,
    environment_overrides: dict[str, str] | None = None,
) -> None:
    """Check the service command offline, excluding runtime volumes by default."""
    service = rendered['services'][role]
    command = _compose_arguments(role, 'command', service.get('command'))

    if mounts is None:
        # Keep unknown mount types for the projector to reject.
        mounts = [mount for mount in service.get('volumes', []) if mount['type'] != 'volume']

    service_probe(
        rendered,
        role,
        image,
        prefix,
        [*command, '--check-config'],
        mounts,
        environment_overrides=environment_overrides,
    )


def _launcher_option(*, launcher_arguments: object, option: str, default_value: str | None = None) -> str:
    """Read one launcher option without interpreting scientific child arguments."""

    if not isinstance(launcher_arguments, list):
        raise ValueError(f'Cannot read {option=} from the launcher: {type(launcher_arguments)=} must be a literal Compose argument list')

    for (argument_index, launcher_argument) in enumerate(launcher_arguments):
        if not isinstance(launcher_argument, str):
            raise ValueError(
                f'Cannot read {option=} from the launcher: {argument_index=}, {type(launcher_argument)=}; '
                f'launcher arguments must be literal strings.'
            )

    launcher_options = launcher_arguments[: launcher_arguments.index('--')] if '--' in launcher_arguments else launcher_arguments

    option_positions = [
        argument_index
        for (argument_index, launcher_argument) in enumerate(launcher_options)
        if launcher_argument.partition('=')[0] == option
    ]

    if (not option_positions) and (default_value is not None):
        return default_value

    launcher_argument_count = len(launcher_options)

    if len(option_positions) == 1:
        (option_position,) = option_positions
        (_, separator, attached) = launcher_options[option_position].partition('=')

        if separator and attached:
            return attached

        if (not separator) and ((option_position + 1) < launcher_argument_count):
            return launcher_options[option_position + 1]

    raise ValueError(
        f'Cannot read {option=} from the launcher: {option_positions=}, {launcher_argument_count=}; '
        f'supply the option exactly once with its value before the scientific child separator.'
    )


def provider_configuration_source(rendered_deployment: dict, status_config: str) -> Path:
    """Snapshot the file the provider starts with, without disclosing its arguments."""
    provider_command = rendered_deployment['services']['provider'].get('command')

    match provider_command:
        case ['run', str() as startup_config] | ['run', '--', str() as startup_config]:
            pass
        case None:
            startup_config = status_config
        case _:
            startup_config = _launcher_option(launcher_arguments=provider_command, option='--config', default_value=status_config)

    if not (startup_config == status_config):
        raise ValueError(f'Provider {status_config=} differs from startup. Align the status label with the command.')

    (configuration_source, _) = service_file_binding(rendered_deployment, 'provider', status_config)

    return configuration_source


def capacity_projection_request(
    rendered_deployment: dict[str, Any],
    *,
    environment_names: tuple[str, ...] = ()
) -> tuple[str, bytes]:
    """Capture provider policy and only the domain's declared environment markers.

    Resolve the existing read-only config grant, capture its bounded bytes, then
    pass those bytes to the installed application. The application owns Upload
    policy; this host helper neither parses that policy nor reserves capacity.
    """
    provider_service = rendered_deployment['services']['provider']
    container_path = _launcher_option(launcher_arguments=provider_service['command'], option='--config')
    configuration_bytes = read_service_file(rendered_deployment, 'provider', container_path, maximum_bytes=1048576)
    provider_environment = provider_service.get('environment', {})

    capacity_request = {
        'configuration': configuration_bytes.decode('utf-8'),
        'environment': {
            environment_name: provider_environment[environment_name]
            for environment_name in environment_names
            if environment_name in provider_environment
        },
    }

    return (provider_service['image'], json.dumps(capacity_request).encode('utf-8'))


def capacity_native_request(
    rendered_deployment: dict[str, Any],
    capacity_projection: object
) -> tuple[str, bytes] | None:
    """Bind application allowances to the selected runner's actual scratch grant.

    Only the application's explicit null means no source duty. Otherwise use
    its selected service and inspect launcher arguments before the child split;
    the installed SDK remains the sole capacity arithmetic owner.
    """

    if capacity_projection is None:
        return None

    if not (
        isinstance(capacity_projection, dict) and
        (set(capacity_projection) == {'service', 'retained_bytes', 'working_bytes'})
    ):
        raise ValueError('Application source capacity must select a service and retained/working byte counts')

    source_service = rendered_deployment['services'][capacity_projection['service']]
    runner_entrypoint = source_service.get('entrypoint') or []
    runner_command = source_service['command']

    if not (isinstance(runner_entrypoint, list) and isinstance(runner_command, list)):
        raise ValueError('Source capacity preflight requires literal runner entrypoint and command lists')

    launcher_arguments = runner_entrypoint + runner_command

    if not (
        all(
            isinstance(launcher_argument, str)
            for launcher_argument in launcher_arguments
        ) and
        ('--' in launcher_arguments)
    ):
        raise ValueError('Source capacity preflight requires the explicit runner/child -- separator')

    launcher = launcher_arguments[: launcher_arguments.index('--')]

    if not ('--source-cache' in launcher):
        raise ValueError('Source capacity preflight requires --source-cache on the selected runner')

    capacity_request = {
        'service': source_service,
        'scratch_path': _launcher_option(launcher_arguments=launcher_arguments, option='--scratch'),
        'retained_bytes': capacity_projection['retained_bytes'],
        'working_bytes': capacity_projection['working_bytes'],
    }

    return (source_service['image'], json.dumps(capacity_request).encode('utf-8'))


def observed_service_images(
    rendered_deployment: dict[str, Any],
    roles: Iterable[str],
    *,
    image_facts_path: Path
) -> dict[str, dict[str, Any]]:
    """Project verified observations into the roles selected by the application."""
    images_by_reference = read_record(image_facts_path)

    role_images = {}

    for role in roles:
        reference = rendered_deployment['services'][role]['image']

        try:
            role_images[role] = images_by_reference[reference]
        except KeyError as missing_observation:
            raise ValueError(
                f'Cannot prepare deployment {role=}: its selected image has no verified engine observation.'
            ) from missing_observation

    return role_images


def capacity_probe(
    probe_prefix: str | Path,
    capacity_request: tuple[str, bytes] | None,
    application: list[str]
) -> None:
    """Capture a private request and stream it to the offline probe.

    Application adapters own the request bytes and Python arguments; this owner
    lends the retained bytes on stdin. The last argument remains a readable
    path for both the application and the installed SDK.
    """
    probe_prefix = Path(probe_prefix)

    if capacity_request is None:
        write_argv(probe_prefix.with_suffix('.image'), [])
        write_argv(probe_prefix.with_suffix('.volumes'), [])

        return

    (image_reference, request_bytes) = capacity_request
    request_path = probe_prefix.with_suffix('.json')
    request_descriptor = os.open(request_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)

    with os.fdopen(request_descriptor, 'wb') as request_stream:
        request_stream.write(request_bytes)

    write_argv(probe_prefix.with_suffix('.image'), [image_reference])
    write_argv(probe_prefix.with_suffix('.options'), ['--stdin'])
    write_argv(probe_prefix.with_suffix('.volumes'), [])

    write_argv(
        probe_prefix.with_suffix('.grants'),
        [
            '--read-only',
            '--cap-drop',
            'ALL',
            '--security-opt',
            'no-new-privileges:true',
            '--pids-limit',
            '32',
            '--cpus',
            '1',
            '--memory',
            '256m',
            '--tmpfs',
            '/tmp:rw,nosuid,nodev,noexec,size=16m',
            '--env',
            'PROVIDER_CORE_IN_CONTAINER=1',
            '--env',
            'PYTHONDONTWRITEBYTECODE=1',
            '--env',
            'OPENBLAS_NUM_THREADS=1',
            '--env',
            'OMP_NUM_THREADS=1',
            '--env',
            'MKL_NUM_THREADS=1',
            '--entrypoint',
            'python',
        ],
    )

    write_argv(probe_prefix.with_suffix('.application'), ['-B', *application, '/dev/stdin'])


def _probe_mount(mount_kind: str, source: str, target: str, *, readonly: bool = True) -> list[str]:
    """Encode one native mount without interpreting delimiters as new options."""

    for (mount_field, mount_path) in (('source', source), ('target', target)):
        if not isinstance(mount_path, str):
            raise ValueError(
                f'Cannot project {mount_kind=} mount: {mount_field=}, {type(mount_path)=}; '
                f'mount paths must be literal strings.'
            )

        if not mount_path:
            raise ValueError(f'Cannot project {mount_kind=} mount: {mount_field=} must name a nonempty path.')

        if ',' in mount_path:
            raise ValueError(
                f'Cannot project {mount_kind=} mount: {mount_field=} contains a comma; '
                f'commas delimit Docker mount options.'
            )

        if '\0' in mount_path:
            raise ValueError(
                f'Cannot project {mount_kind=} mount: {mount_field=} contains NUL; '
                f'NUL cannot occur inside a literal native argument.'
            )

    options = f'type={mount_kind},src={source},dst={target}'

    if readonly:
        options += ',readonly'

    if mount_kind == 'volume':
        options += ',volume-nocopy'

    return ['--mount', options]
