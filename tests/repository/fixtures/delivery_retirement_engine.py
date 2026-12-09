#!/usr/bin/env python3
"""Provide only the engine effects used by old delivery socket retirement."""

import json
import os
from pathlib import Path
import sys


root = Path(os.environ['PROBE_ROOT'])
scenario = os.environ['PROBE_SCENARIO']
project = os.environ['PROBE_PROJECT']
port = Path(sys.argv[0]).name
arguments = sys.argv[1:]

if port == 'git':
    expected_arguments = ['-C', str(root), 'rev-parse', '--verify', 'HEAD']

    if arguments != expected_arguments:
        raise AssertionError(f'{arguments=} must match {expected_arguments=}')

    print('0' * 40)
    sys.exit(0)

while arguments and (arguments[0] in ('--config', '--host')):
    arguments = arguments[2:]

containers = root / 'containers'

containers.mkdir(exist_ok=True)

if arguments[:2] == ['image', 'inspect']:
    expected_arguments = [
        'image',
        'inspect',
        '--format',
        '{{.Id}} {{index .Config.Labels "org.nmr-provider-tools.role"}}',
        os.environ['PROBE_IMAGE'],
    ]

    if arguments != expected_arguments:
        raise AssertionError(f'{arguments=} must match {expected_arguments=}')

    (root / 'image-inspected').touch()
    print(os.environ['PROBE_IMAGE'], 'delivery')
elif arguments[0] == 'create':
    sequence_path = root / 'sequence'
    sequence = int(sequence_path.read_text()) + 1 if sequence_path.exists() else 1

    sequence_path.write_text(str(sequence))
    identifier = f'{sequence:064x}'
    reservation = ('--name' in arguments)

    record = {
        'label': arguments[arguments.index('--label') + 1],
        'entrypoint': arguments[arguments.index('--entrypoint') + 1],
        'reservation': reservation,
    }

    (containers / identifier).write_text(json.dumps(record))
    Path(arguments[arguments.index('--cidfile') + 1]).write_text(identifier + '\n')

    if reservation:
        (root / 'reservation-created').touch()
        (root / 'reservation').touch()

    print(identifier)
elif arguments[0] == 'start':
    record = json.loads((containers / arguments[-1]).read_text())

    if record['entrypoint'] == '/usr/local/bin/python':
        (root / 'release-checked').touch()
        release = json.loads((root / 'requirements/delivery-release.json').read_text())

        print(json.dumps({key: release[key] for key in ('version', 'wheel_sha256')}, sort_keys=True))
elif arguments[0] == 'inspect':
    record = json.loads((containers / arguments[-1]).read_text())

    if arguments[2] == '{{.State.Running}} {{.State.ExitCode}}':
        print('false 0')
    elif arguments[2] == '{{index .Config.Labels "org.nmr-provider-tools.operation"}}':
        print(record['label'].removeprefix('org.nmr-provider-tools.operation='))
    else:
        raise AssertionError(f'{arguments=} requests an unsupported container projection')
elif arguments[0] == 'logs':
    pass
elif arguments[0] == 'ps':
    selected = arguments[arguments.index('--filter') + 1]

    if selected.startswith('volume='):
        if (scenario == 'borrowed') or ((scenario == 'later-borrowed') and ('-route-' in selected)):
            print('0' * 64)
    else:
        for container_path in sorted(containers.iterdir()):
            record = json.loads(container_path.read_text())

            if selected in ('id=' + container_path.name, 'label=' + record['label']):
                print(container_path.name)
elif arguments[0] == 'rm':
    container_path = containers / arguments[-1]
    record = json.loads(container_path.read_text())

    container_path.unlink()

    if record['reservation']:
        (root / 'reservation').unlink()
elif arguments[:2] == ['volume', 'ls']:
    prefix = arguments[arguments.index('--filter') + 1].removeprefix('name=^')

    for volume_name in (root / 'volumes').read_text().splitlines():
        if volume_name.startswith(prefix):
            print(volume_name)

    if (scenario == 'malformed-final') and (root / 'removed').exists() and ('-ipc-' in prefix):
        print(project + '-ipc-' + os.environ['PROBE_DIGEST'], end='')
elif arguments[:2] == ['volume', 'inspect']:
    volume_name = arguments[-1]
    owner = 'other' if scenario == 'foreign' else project
    driver = 'other' if scenario == 'bad-driver' else 'local'
    seen = root / ('seen-' + volume_name)
    created = 'second' if (scenario == 'changed') and seen.exists() else 'first'

    seen.touch()
    print(f'{volume_name}|{owner}|{volume_name}|{driver}|null|{created}')
elif arguments[:2] == ['volume', 'rm']:
    volume_name = arguments[-1]

    with (root / 'removed').open('a') as removed:
        removed.write(volume_name + '\n')

    remaining = [name for name in (root / 'volumes').read_text().splitlines() if name != volume_name]

    (root / 'volumes').write_text(''.join((name + '\n') for name in remaining))

    if scenario == 'interrupted':
        sys.exit(130)
else:
    raise AssertionError(f'{arguments=} requests an unsupported engine operation')
