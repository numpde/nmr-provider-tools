#!/usr/bin/env python3
"""External command outcomes for the deployment lifecycle tests."""

import hashlib
import json
import os
import pathlib
import sys
import time

root = pathlib.Path(os.environ['TEST_ROOT'])
port = pathlib.Path(sys.argv[0]).name

if port == 'git':
    arguments = sys.argv[1:]

    if arguments == ['-C', str(root), 'rev-parse', '--verify', 'HEAD']:
        assert not any(name.startswith('GIT_') for name in os.environ)
        print('0' * 40)
        sys.exit(0)

    prefix = ['-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false', '-C', str(root)]

    assert arguments[:6] == prefix
    assert not any((name in os.environ) for name in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_CONFIG_COUNT'))
    arguments = arguments[6:]
    sources = json.loads(os.environ['TEST_SOURCES'])

    blobs = {
        hashlib.sha1(b'blob ' + str(len(content.encode())).encode() + b'\0' + content.encode()).hexdigest(): (
            name,
            content,
        )
        for (name, content) in sources.items()
    }

    if arguments == ['ls-tree', '0' * 40, '--', 'provider']:
        print('040000 tree ' + 'd' * 40 + '\tprovider')
    elif arguments == ['ls-tree', '0' * 40, '--', 'provider/Dockerfile.dockerignore']:
        pass
    elif arguments == ['ls-tree', '-r', '-z', '0' * 40, '--', 'provider', 'provider/Dockerfile']:
        for (identity, (name, content)) in sorted(blobs.items(), key=lambda item: item[1][0]):
            sys.stdout.buffer.write(f'100644 blob {identity}\t{name}\0'.encode())
    else:
        assert arguments[:2] == ['cat-file', 'blob']
        sys.stdout.write(blobs[arguments[2]][1])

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
    record = {'name': args[-1], 'label': args[args.index('--label') + 1], 'running': False, 'exit': 0}

    (workers / (identifier + '.json')).write_text(json.dumps(record))
    cid = pathlib.Path(args[args.index('--cidfile') + 1])

    cid.write_text(identifier if failure != 'malformed' else 'unadmitted-id')
    print(identifier)
    sys.exit(23 if failure == 'create' else 0)
elif args[0] == 'start':
    path = workers / (args[-1] + '.json')
    record = json.loads(path.read_text())
    name = record['name']

    with (root / 'probes').open('a') as stream:
        stream.write(name + '\n')

    if (failure == 'held') and (name == 'projection'):
        record['running'] = True

        path.write_text(json.dumps(record))
        (root / 'ready').touch()

        while True:
            time.sleep(0.01)

    record['exit'] = 23 if failure == name else 0

    path.write_text(json.dumps(record))

    if (failure == 'null') and (name == 'projection'):
        print('null')
    elif name == 'projection':
        print('{"service":"input-worker","retained_bytes":64,"working_bytes":64}')
    elif name == 'native':
        print('true')

    if (name == 'config') and os.environ.get('TEST_MOVE_ALIAS'):
        (root / 'alias-moved').touch()

    sys.exit(record['exit'])
elif args[0] in ('inspect', 'logs', 'kill', 'wait'):
    path = workers / (args[-1] + '.json')
    record = json.loads(path.read_text())

    if args[0] == 'inspect':
        assert args[1] == '--format'

        if args[2] == '{{.State.Running}} {{.State.ExitCode}}':
            print(str(record['running']).lower(), record['exit'])
        else:
            assert args[2] == '{{index .Config.Labels "org.nmr-provider-tools.operation"}}'
            print(record['label'].removeprefix('org.nmr-provider-tools.operation='))
    elif args[0] == 'kill':
        record.update(running=False, exit=137)
        path.write_text(json.dumps(record))
    elif args[0] == 'wait':
        print(record['exit'])

    sys.exit(0)
elif args[0] == 'ps':
    selected = args[args.index('--filter') + 1]

    assert selected.startswith(('label=org.nmr-provider-tools.operation=', 'id='))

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
        declarations = root / 'compose/images.yaml'

        print((declarations if str(declarations) in args else root / 'rendered.json').read_text())
    elif 'ps' in args:
        if (root / 'compose.completed').exists():
            if (root / 'compose.completed').read_text() != 'down':
                print(os.environ.get('TEST_AFTER_CONTAINERS', os.environ.get('TEST_CONTAINERS', '')), end='')
        else:
            print(os.environ.get('TEST_CONTAINERS', ''), end='')
    elif ('up' in args) or ('down' in args):
        if failure == 'compose':
            sys.exit(7)

        if 'up' in args:
            override = json.loads(pathlib.Path(args[args.index('-f') + 1]).read_text())

            assert override['services']['provider']['image'] == ('sha256:' + 'b' * 64)

            if os.environ.get('TEST_MOVE_ALIAS'):
                assert (root / 'alias-moved').exists()

        (root / 'compose.completed').write_text('up' if 'up' in args else 'down')
elif args[:2] == ['buildx', 'bake']:
    assert ('--print' in args) and (args[-1] == 'provider')
    print(json.dumps({'target': {'provider': json.loads(os.environ['TEST_BUILD_TARGET'])}}))
elif args[:2] == ['image', 'inspect']:
    for ref in args[4:]:
        identity = (
            ref if ref.startswith('sha256:') else 'sha256:' + ('d' if (root / 'alias-moved').exists() else 'b') * 64
        )

        print(json.dumps({'id': identity, 'user': '65532:65532'}))
elif args[0] == 'stop':
    if failure == 'stop':
        sys.exit(7)
elif args[0] == 'exec':
    assert args[2:7] == ['python', '-I', '-B', '-m', 'provider_core.operational_status']
    assert sys.stdin.read() == ''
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
    if failure == 'inspect':
        sys.exit(7)

    if args[3] == '{"Running":{{json .State.Running}},"ExitCode":{{json .State.ExitCode}}}':
        if failure == 'state-inspect':
            sys.exit(7)

        print(json.dumps(json.loads(os.environ.get('TEST_STATE', '{"Running":false,"ExitCode":0}'))))
    else:
        for identifier in args[4:]:
            service = (
                json
                .loads(os.environ.get('TEST_ROLES', '{}'))
                .get(
                    identifier,
                    'worker' if identifier == 'worker' else 'provider'
                )
            )

            declaration = json.loads((root / 'rendered.json').read_text())['services'].get(service, {})

            print(
                json.dumps(
                    {
                        'id': identifier,
                        'working_dir': str(root),
                        'project': os.environ.get('TEST_PROJECT', 'fixture'),
                        'service': service,
                        'name': '/' + identifier,
                        'image': 'sha256:' + ('b' if (root / 'compose.completed').exists() else 'a') * 64,
                        'status': 'running',
                        'running': True,
                        'exit_code': 0,
                        'restarts': 0,
                        'started_at': '2026-12-04T00:01:00Z'
                        if (root / 'compose.completed').exists()
                        else '2026-12-04T00:00:00Z',
                        'health': 'healthy' if identifier == 'worker' else None,
                        'status_descriptor': declaration.get('labels', {}).get('io.nmr-provider-tools.status'),
                    }
                )
            )

            if (root / 'compose.completed').exists() and (failure == 'after-inspect'):
                sys.stderr.write('Fixture cannot finish the resulting container inspection.\n')
                sys.exit(7)
