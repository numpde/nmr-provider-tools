#!/usr/bin/env python3
"""External command outcomes for the deployment lifecycle tests."""

import errno
import fcntl
import hashlib
import json
import os
import pathlib
import signal
import sys
import time

root = pathlib.Path(os.environ['TEST_ROOT'])
port = pathlib.Path(sys.argv[0]).name

if port == 'flock':
    # Attempt an independent lock before the real retirement or next profile
    # takes its descriptor. An unlocked checkout here permits a stale plan.
    if (root / 'reader.built').exists() and not (root / 'worker.built').exists():
        competing_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)

        try:
            fcntl.flock(competing_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            outcome = 'acquired'
        except BlockingIOError:
            outcome = 'busy'
        finally:
            os.close(competing_fd)

        with (root / 'contender').open('a') as observations:
            print(outcome, file=observations)

    os.execv('/usr/bin/flock', ['flock', *sys.argv[1:]])

if port == 'git':
    arguments = sys.argv[1:]

    if arguments == ['-C', str(root), 'rev-parse', '--verify', 'HEAD']:
        if any(variable.startswith('GIT_') for variable in os.environ):
            sys.exit('Revision lookup inherited Git environment overrides')

        print('0' * 40)
        sys.exit(0)

    prefix = ['-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false', '-C', str(root)]

    if not (arguments[:len(prefix)] == prefix):
        sys.exit('Expected a checkout-scoped Git command with hooks and fsmonitor disabled')

    if any((variable in os.environ) for variable in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_CONFIG_COUNT')):
        sys.exit('Source capture inherited Git environment overrides')

    arguments = arguments[len(prefix):]
    sources = json.loads(os.environ['TEST_SOURCES'])

    for name in ('compose/images.yaml', 'hub/release.json', 'provider.toml'):
        if not (root / name).is_file():
            continue
        sources.setdefault(name, (root / name).read_text())

    blobs = {
        hashlib.sha1(b'blob ' + str(len(content.encode())).encode() + b'\0' + content.encode(), usedforsecurity=False).hexdigest(): (
            name,
            content,
        )
        for (name, content) in sources.items()
    }

    if arguments == ['ls-tree', '0' * 40, '--', 'provider']:
        print('040000 tree ' + 'd' * 40 + '\tprovider')
    elif arguments == ['ls-tree', '0' * 40, '--', 'provider/Dockerfile.dockerignore']:
        pass
    elif arguments[:5] == ['ls-tree', '-r', '-z', '0' * 40, '--']:
        for (identity, (name, _content)) in sorted(blobs.items(), key=lambda item: item[1][0]):
            if any(((name == selected) or name.startswith(selected + '/')) for selected in arguments[5:]):
                sys.stdout.buffer.write(f'100644 blob {identity}\t{name}\0'.encode())
    else:
        if not (arguments == ['cat-file', '--batch']):
            sys.exit('Expected Git blob lookup after source selection')

        for requested in sys.stdin:
            object_id = requested.strip()
            payload = blobs[object_id][1].encode()

            sys.stdout.buffer.write(f'{object_id} blob {len(payload)}\n'.encode() + payload + b'\n')
            sys.stdout.flush()

    sys.exit(0)

if port == 'rm':
    if (os.environ.get('TEST_FAILURE') == 'cleanup') and sys.argv[-1].startswith('/tmp/nmrnet-docker-client.'):
        (root / 'cleanup-path').write_text(sys.argv[-1])
        sys.exit(9)

    os.execv('/bin/rm', ['rm', *sys.argv[1:]])

args = sys.argv[1:]

if args[:2] == ['context', 'inspect']:
    print('unix:///fixture.sock')
    sys.exit(0)

# Metadata clients inherit a file-size limit. Separate command records prevent
# this fake Engine's cumulative trace from consuming a later client's budget.
commands = root / 'commands'

commands.mkdir(exist_ok=True)
command_path = commands / f'{time.monotonic_ns():020d}-{os.getpid()}.json'

with command_path.open('x') as stream:
    stream.write(json.dumps(args) + '\n')

while args and (args[0] in ('--config', '--host')):
    args = args[2:]

failure = os.environ.get('TEST_FAILURE')

# These are Engine responses only. The production operation owns all create,
# attach, state/log collection, cancellation and removal sequencing.
workers = root / 'engine-workers'

workers.mkdir(exist_ok=True)

if args[0] == 'create':
    counter = root / 'engine-sequence'
    sequence = int(counter.read_text()) + 1 if counter.exists() else 1

    counter.write_text(str(sequence))
    identifier = f'{sequence:064x}'

    if 'provider_core.operational_status' in args:
        name = 'startup'
    elif '--interactive' in args:
        name = args[-2]
    else:
        name = args[-1]

    record = {
        'name': name,
        'label': args[args.index('--label') + 1],
        'running': False,
        'exit': 0,
    }

    for mount_argument in args:
        if mount_argument.startswith('type=bind,src=') and mount_argument.endswith(',dst=/config.toml,readonly'):
            settings_file = pathlib.Path(mount_argument.split(',', 2)[1].removeprefix('src='))

            observed = settings_file.stat()
            generation = [observed.st_dev, observed.st_ino, observed.st_mtime_ns, observed.st_ctime_ns]

            (root / 'probed-settings').write_bytes(settings_file.read_bytes())
            (root / 'probe.json').write_text(json.dumps({'source': str(settings_file), 'generation': generation}))

    if record['name'] == 'startup':
        request = json.loads(args[-1])['startup']
        grants = [value for (index, value) in enumerate(args) if index and (args[index - 1] == '--mount')]
        payload = []

        for requested in request['paths']:
            for grant in grants:
                fields = dict(field.split('=', 1) for field in grant.split(',') if '=' in field)

                if fields.get('dst') == requested:
                    source = pathlib.Path(fields['src'])

                    payload.append(source.read_bytes())

        record['startup_sha256'] = hashlib.sha256(b''.join(payload)).hexdigest()

    (workers / (identifier + '.json')).write_text(json.dumps(record))
    cid = pathlib.Path(args[args.index('--cidfile') + 1])

    cid.write_text(identifier if failure != 'malformed' else 'unadmitted-id')
    print(identifier)
    sys.exit(23 if failure == 'create' else 0)
elif (args[0] == 'start') and (len(args) == 2):
    if failure != 'exited-again':
        (root / 'provider.stopped').unlink()
        if failure == 'warming':
            (root / 'warming').touch()
    sys.exit(0)
elif args[0] == 'start':
    path = workers / (args[-1] + '.json')
    record = json.loads(path.read_text())
    name = record['name']

    if '--interactive' in args:
        (root / f'{name}.received').write_bytes(sys.stdin.buffer.read())

    with (root / 'probes').open('a') as stream:
        stream.write(name + '\n')

    if (failure == 'held') and (name == 'projection'):
        record['running'] = True

        path.write_text(json.dumps(record))
        (root / 'ready').touch()

        while True:
            time.sleep(0.01)

    if (failure == 'client-success') and (name == 'config'):
        record['exit'] = 23

        path.write_text(json.dumps(record))
        sys.exit(0)

    record['exit'] = 23 if failure == name else 0

    path.write_text(json.dumps(record))

    if (failure, name) in (('excess-stdout', 'projection'), ('excess-stderr', 'config')):
        # A client can discard a write error and still report a successful worker.
        output_descriptor = 1 if failure == 'excess-stdout' else 2

        try:
            for _ in range(65):
                os.write(output_descriptor, b'x' * 4096)
        except OSError as write_error:
            if not (write_error.errno == errno.EFBIG):
                raise

        sys.exit(0)

    if (failure == 'null') and (name == 'projection'):
        print('null')
    elif name == 'projection':
        print('{"service":"input-worker","retained_bytes":64,"working_bytes":64}')
    elif name == 'startup':
        print(json.dumps({'startup': {'status': 'observed', 'sha256': record['startup_sha256']}}))
    elif name == 'native':
        print('true')

    if (name == 'config') and os.environ.get('TEST_MOVE_ALIAS'):
        (root / 'alias-moved').touch()

    sys.exit(record['exit'])
elif args[0] in ('inspect', 'logs', 'kill', 'wait'):
    path = workers / (args[-1] + '.json')
    record = json.loads(path.read_text())

    if args[0] == 'inspect':
        if not (args[1] == '--format'):
            sys.exit('Expected a formatted container inspection')

        if args[2] == '{{.State.Running}} {{.State.ExitCode}}':
            print(str(record['running']).lower(), record['exit'])
        elif args[2] == '{{index .Config.Labels "org.nmr-provider-tools.operation"}}':
            print(record['label'].removeprefix('org.nmr-provider-tools.operation='))
        else:
            sys.exit('Expected container state or the operation ownership label')
    elif args[0] == 'kill':
        record.update(running=False, exit=137)
        path.write_text(json.dumps(record))
    elif args[0] == 'wait':
        print(record['exit'])

    sys.exit(0)
elif args[0] == 'ps':
    if '--filter' not in args:
        if failure in ('retiring-worker', 'changing-inventory', 'unreadable-worker'):
            inventory_path = root / 'recovery-inventories'
            inventory_index = int(inventory_path.read_text()) if inventory_path.exists() else 0

            inventory_path.write_text(str(inventory_index + 1))

            if (
                (failure == 'unreadable-worker') or
                (inventory_index == 0) or
                ((failure == 'changing-inventory') and ((inventory_index % 2) == 0))
            ):
                sys.stdout.write('e' * 64 + '\n')

        print(os.environ.get('TEST_CONTAINERS', ''), end='')

        for path in sorted(workers.glob('*.json')):
            print(path.stem)

        sys.exit(0)

    selected = args[args.index('--filter') + 1]

    if not selected.startswith(('label=org.nmr-provider-tools.operation=', 'id=')):
        sys.exit('Expected a container ID or an operation label filter')

    for path in sorted(workers.glob('*.json')):
        if (
            (selected == ('id=' + path.stem)) or
            (
                json.loads(path.read_text())['label'] == selected.removeprefix('label=')
            )
        ):
            print(path.stem)

    sys.exit(0)
elif args[0] == 'rm':
    path = workers / (args[-1] + '.json')
    record = json.loads(path.read_text())

    if (failure == 'held') and (record['name'] == 'projection'):
        (root / 'cleanup').touch()

        while not (root / 'release').exists():
            time.sleep(0.01)

    path.unlink()
    sys.exit(0)

if (args[:2] == ['volume', 'inspect']) and (failure == 'volume'):
    sys.exit(7)

if args[0] == 'compose':
    if 'config' in args:
        declarations = next((pathlib.Path(arg) for arg in args if arg.endswith('/compose/images.yaml')), None)

        sys.stdout.write((declarations or (root / 'rendered.json')).read_text())
    elif 'ps' in args:
        if failure == 'lost-startup-plan':
            (startup_plan,) = (root / 'tmp').glob('*_deployment.in-progress/inputs/startup-plan.json')

            startup_plan.unlink()

        if (root / 'compose.completed').exists():
            if ((root / 'compose.completed').read_text() != 'down') or (failure == 'down-retained'):
                print(os.environ.get('TEST_AFTER_CONTAINERS', os.environ.get('TEST_CONTAINERS', '')), end='')
        else:
            print(os.environ.get('TEST_CONTAINERS', ''), end='')
    elif ('up' in args) or ('down' in args):
        if failure == 'compose':
            sys.exit(7)

        if 'up' in args:
            if os.environ.get('TEST_MOVE_ALIAS') and not (root / 'alias-moved').exists():
                sys.exit('Compose started before the admission probe moved the image alias')

            applied = json.loads((root / 'rendered.json').read_text())

            for (index, argument) in enumerate(args):
                if argument == '-f':
                    override = json.loads(pathlib.Path(args[index + 1]).read_text())

                    applied.setdefault('configs', {}).update(override.get('configs', {}))

                    for (role, changes) in override['services'].items():
                        for (key, value) in changes.items():
                            if isinstance(value, dict):
                                applied['services'][role].setdefault(key, {}).update(value)
                            else:
                                applied['services'][role][key] = value

            applied_image = applied['services']['provider']['image']
            admitted_image = os.environ['TEST_PUBLISHED_IMAGE']

            if not (applied_image == admitted_image):
                sys.exit(f'Compose selected {applied_image=} after all overrides, expected {admitted_image=}')

            (root / 'project.applied.json').write_text(json.dumps(applied))
            (root / 'compose.provenance').write_text(args[len(args) - 1 - args[::-1].index('-f') + 1])
            (root / 'provider.stopped').unlink(missing_ok=True)

        (root / 'compose.completed').write_text('up' if 'up' in args else 'down')

        if failure == 'compose-ack-lost':
            sys.exit(7)
elif args[:2] == ['buildx', 'bake']:
    if '--metadata-file' in args:
        profile = args[args.index('-f') + 2]
        built = {'containerimage.digest': 'sha256:' + hashlib.sha256(profile.encode()).hexdigest()}

        pathlib.Path(args[args.index('--metadata-file') + 1]).write_text(json.dumps({profile: built}))
        (root / (profile + '.built')).write_text(built['containerimage.digest'])
        sys.exit(0)

    if '--' in args:
        requested_profiles = args[args.index('--') + 1 :]
    else:
        requested_profiles = [args[-1]]

        if args[-1] == os.environ.get('TEST_REJECT_TARGET'):
            sys.exit('Bake rejected ' + args[-1])

    build_declarations = json.loads(pathlib.Path(args[args.index('-f') + 1]).read_text())['x-build-targets']

    bake_targets = {
        profile_name: (
            build_declarations[profile_name]['build'] | {'tags': [build_declarations[profile_name]['image']]}
        )
        for profile_name in requested_profiles
    }

    print(json.dumps({'target': bake_targets}))
elif args[:2] == ['image', 'ls']:
    if '--digests' in args:
        sys.exit(0)

    match failure:
        case 'cancel-after-reader':
            if (root / 'reader.built').exists() and not (root / 'cancelled').exists():
                (root / 'cancelled').touch()
                os.kill(int(os.environ['TEST_BUILD_OWNER']), signal.SIGTERM)
        case 'inventory':
            sys.exit('Image inventory unavailable')
        case 'invalid-id':
            sys.stdout.write('truncated-id\n')
        case 'config-drift':
            project_path = root / 'rendered.json'
            project = json.loads(project_path.read_text())

            project['services'].pop('reader', None)
            project_path.write_text(json.dumps(project))
        case 'declaration-drift':
            with (root / 'compose/images.yaml').open('a') as declaration:
                declaration.write('\n')

    for built in root.glob('*.built'):
        if (failure == 'lost-image') and (built.stem == 'worker'):
            continue

        sys.stdout.write(built.read_text() + '\n')

    print('sha256:' + 'b' * 64)
    print('sha256:' + 'c' * 64)
elif args[:2] == ['image', 'inspect']:
    if args[3] in ('{{.Id}}', '{{json .RepoDigests}}'):
        sys.stdout.write((args[4] if args[3] == '{{.Id}}' else '[]') + '\n')
        sys.exit(0)
    for ref in args[4:]:
        identity = (
            ref if ref.startswith('sha256:') else 'sha256:' + ('d' if (root / 'alias-moved').exists() else 'b') * 64
        )

        if (failure == 'image-observation') and args[3].startswith('{"id":'):
            identity = 'sha256:' + 'd' * 64

        if args[3].startswith('{"Id":'):
            print(json.dumps({'Id': identity, 'Labels': {}, 'RepoTags': ['provider:fixture'], 'RepoDigests': []}))
        else:
            print(json.dumps({'id': identity, 'user': os.environ.get('TEST_IMAGE_USER', '65532:65532')}))
elif args[0] == 'stop':
    (root / 'provider.stopped').touch()

    if failure == 'stop':
        sys.exit(7)
elif args[0] == 'exec':
    if not (args[2:7] == ['python', '-I', '-B', '-m', 'provider_core.operational_status']):
        sys.exit('Expected the isolated installed operational status probe')

    if sys.stdin.read(1):
        sys.exit('The status probe received unexpected input on stdin')

    request = json.loads(args[7])

    if 'TEST_STATUS_OUTPUT' in os.environ:
        print(os.environ['TEST_STATUS_OUTPUT'])
        sys.exit(int(os.environ.get('TEST_STATUS_EXIT', '0')))

    observed = {
        'sdk': {'version': os.environ.get('TEST_STATUS_VERSION', '0.17.22'), 'content_sha256': 'd' * 64, 'files': 160}
    }

    if 'worker' in request:
        observed['worker'] = {
            'status': 'ready',
            'role': request['worker']['role'],
            'phase': 'working',
            'pid': 7,
            'start_ticks': 123,
            'observation_age_seconds': 1.5,
        }

    if 'provider' in request:
        observed['provider'] = {'status': 'connected', 'provider_ref': 'provider:fixture'}

    print(json.dumps(observed))
elif args[:2] == ['container', 'inspect']:
    if 'State.Health' in args[3] and not args[3].startswith('{"id"'):
        if (root / 'warming').exists():
            (root / 'warming').unlink()
            print('starting')
        else:
            print('healthy')
        sys.exit(0)

    if failure == 'inspect':
        sys.exit(7)

    if args[3] == '{"Running":{{json .State.Running}},"OOMKilled":{{json .State.OOMKilled}},"ExitCode":{{json .State.ExitCode}}}':
        if failure == 'state-inspect':
            sys.exit(7)

        state = json.loads(os.environ.get('TEST_STATE', '{"Running":false,"ExitCode":0}'))
        print(json.dumps({'OOMKilled': failure == 'oom', **state}))
    else:
        for identifier in args[4:]:
            service = json.loads(os.environ['TEST_ROLES']).get(identifier, 'provider')
            model = root / 'project.applied.json'

            declaration = json.loads((model if model.exists() else root / 'rendered.json').read_text())['services'].get(
                service,
                {}
            )

            if args[3] == '{"Id":{{json .Id}},"Labels":{{json .Config.Labels}},"Mounts":{{json .Mounts}}}':
                if identifier == ('e' * 64):
                    sys.exit('Docker could not inspect the unrelated worker')

                mounts = (
                    [{'Source': str(root / 'tmp' / os.environ['TEST_BORROWED_RUN'] / 'inputs')}]
                    if os.environ.get('TEST_BORROWED_RUN')
                    else []
                )

                labels = (
                    {'com.docker.compose.project.config_files': (root / 'compose.provenance').read_text()}
                    if (root / 'compose.provenance').exists()
                    else {}
                )

                if (workers / (identifier + '.json')).exists():
                    owner = json.loads((workers / (identifier + '.json')).read_text())['label']
                    (label_name, label_value) = owner.split('=', 1)
                    labels[label_name] = label_value

                print(json.dumps({'Id': identifier, 'Labels': labels, 'Mounts': mounts}))
                continue

            if (failure == 'missing-container') and (service != 'provider'):
                continue

            if (failure == 'after-incomplete') and (root / 'compose.completed').exists():
                continue

            running = not ((service == 'provider') and (root / 'provider.stopped').exists())
            if (failure == 'after-exit') and (service == 'provider') and (root / 'compose.completed').exists():
                running = False

            health = 'healthy' if service == 'input-worker' or declaration.get('healthcheck') else None
            if (root / 'warming').exists() or (failure == 'starting'):
                health = 'starting'
            elif failure == 'unhealthy':
                health = 'unhealthy'

            print(
                json.dumps(
                    {
                        'id': identifier,
                        'working_dir': '/other' if (failure == 'after-foreign') and (root / 'compose.completed').exists() else str(root),
                        'project': os.environ.get('TEST_PROJECT', 'fixture'),
                        'service': service,
                        'name': '/' + identifier,
                        'image': declaration.get('image') if model.exists() else 'sha256:' + 'a' * 64,
                        'status': failure if failure in ('restarting', 'paused') else 'running' if running else 'exited',
                        'running': None if failure == 'unknown-state' else running,
                        'exit_code': 0 if running else json.loads(os.environ.get('TEST_STATE', '{"ExitCode":0}'))['ExitCode'],
                        'oom_killed': failure == 'oom',
                        'restart_policy': {'Name': 'always' if failure == 'drift' else 'no', 'MaximumRetryCount': 0},
                        'restarts': 0,
                        'started_at': '2026-12-04T00:01:00Z'
                        if (root / 'compose.completed').exists()
                        else '2026-12-04T00:00:00Z',
                        'health': health,
                        'status_descriptor': declaration.get('labels', {}).get('io.nmr-provider-tools.status'),
                        'intent': declaration.get('labels', {}).get('io.nmr-provider-tools.deployment-intent'),
                    }
                )
            )

            if (root / 'compose.completed').exists() and (failure == 'after-inspect'):
                sys.stderr.write('Fixture cannot finish the resulting container inspection.\n')
                sys.exit(7)

else:
    raise SystemExit(f'Unsupported fixture Engine command: {args=}')
