#!/usr/bin/env python3
"""External command outcomes for the deployment lifecycle tests."""

import json
import os
import pathlib
import sys

root = pathlib.Path(os.environ['TEST_ROOT'])
port = pathlib.Path(sys.argv[0]).name

if port == 'git':
    if any(name.startswith('GIT_') for name in os.environ):
        sys.exit(88)

    assert sys.argv[1:] == ['-C', str(root), 'rev-parse', '--verify', 'HEAD']
    print('0' * 40)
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

with (root / 'commands.jsonl').open('a') as stream:
    stream.write(json.dumps(args) + '\n')

while args and (args[0] in ('--config', '--host')):
    args = args[2:]

failure = os.environ.get('TEST_FAILURE')

if (args[:2] == ['volume', 'inspect']) and (failure == 'volume'):
    sys.exit(7)

if args[0] == 'compose':
    if 'config' in args:
        print((root / 'rendered.json').read_text())
    elif 'ps' in args:
        if (root / 'compose.completed').exists():
            if (root / 'compose.completed').read_text() != 'down':
                print(os.environ.get('TEST_AFTER_CONTAINERS', os.environ.get('TEST_CONTAINERS', '')), end='')
        else:
            print(os.environ.get('TEST_CONTAINERS', ''), end='')
    elif ('up' in args) or ('down' in args):
        if failure == 'compose':
            sys.exit(7)

        (root / 'compose.completed').write_text('up' if 'up' in args else 'down')
elif args[:2] == ['image', 'inspect']:
    for ref in args[4:]:
        print(json.dumps({'id': 'sha256:' + 'a' * 64, 'user': '65532:65532'}))
elif args[0] == 'stop':
    if failure == 'stop':
        sys.exit(7)
elif args[:2] == ['container', 'inspect']:
    if failure == 'inspect':
        sys.exit(7)

    if args[3] == '{"Running":{{json .State.Running}},"ExitCode":{{json .State.ExitCode}}}':
        if failure == 'state-inspect':
            sys.exit(7)

        print(json.dumps(json.loads(os.environ.get('TEST_STATE', '{"Running":false,"ExitCode":0}'))))
    else:
        for identifier in args[4:]:
            print(
                json.dumps(
                    {
                        'id': identifier,
                        'working_dir': str(root),
                        'project': os.environ.get('TEST_PROJECT', 'fixture'),
                        'service': 'worker' if identifier == 'worker' else 'provider',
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
                    }
                )
            )

            if (root / 'compose.completed').exists() and (failure == 'after-inspect'):
                sys.stderr.write('Fixture cannot finish the resulting container inspection.\n')
                sys.exit(7)
