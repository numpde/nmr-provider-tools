"""Stage one signed snapshot per Debian lock and report archive changes on this desktop."""

import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path


def profiles() -> dict[str, str]:
    """Use the same rendered targets as packages/stage. Shared locks need identical intent."""
    declaration = subprocess.check_output([
        'docker', '--context', os.environ['DOCKER_CONTEXT'], 'compose', '--project-directory', str(Path.cwd()),
        '--env-file', '/dev/null', '-f', 'compose/images.yaml', 'config', '--no-path-resolution', '--format', 'json',
    ])
    owners = {}
    intent = {}

    for name, target in json.loads(declaration)['x-build-targets'].items():
        package = target.get('x-package', {})
        if 'os-packages' not in package:
            continue

        selection = package['os-packages']
        lock = selection['lock']
        requested = package['base'], set(selection['packages'])
        if intent.setdefault(lock, requested) != requested:
            raise ValueError(f'Cannot check {lock} shared by {owners[lock]} and {name} with different bases or package lists')
        owners[lock] = name

    if not owners:
        raise ValueError(f'No Debian package declarations found in {Path.cwd() / "compose/images.yaml"}')

    return owners


def changes(profile: str, snapshot: str) -> list[str]:
    """Compare the predecessor captured by this operation with its authenticated selection."""
    output = subprocess.check_output([
        'make', '--no-print-directory', 'packages/stage', f'PROFILE={profile}', f'DEBIAN_SNAPSHOT={snapshot}',
        *(f'{name}={os.environ[name]}' for name in ('DOCKER_CONTEXT', 'WHEELHOUSE', 'NETWORK_INTERFACE')),
    ], text=True)
    stage = Path(output.strip())
    if stage.parent != Path.cwd() / 'tmp' or not stage.name.endswith('_lock'):
        raise ValueError(f'Cannot locate the completed {profile} stage in {Path.cwd() / "tmp"}. Check the host tools version.')

    inputs = stage / 'inputs'
    previous = json.loads((inputs / 'previous.lock').read_bytes())
    current = json.loads((inputs / 'os-packages.lock').read_bytes())
    for key in ('base', 'architecture', 'packages'):
        if previous[key] != current[key]:
            raise ValueError(f'Debian {key} changed for {profile}. Review {stage} before comparing versions.')

    before = previous['archives']
    after = current['archives']
    if not isinstance(before, dict) or not before or not isinstance(after, dict) or not after:
        raise ValueError(f'Cannot compare missing or malformed archive selections in {stage}')

    differences = []
    for name in sorted(before.keys() | after.keys()):
        old = before.get(name)
        new = after.get(name)
        if old == new:
            continue

        source = old['version'] if old else 'absent'
        target = new['version'] if new else 'removed'
        if source == target:
            differences.append(f'{name} {source} archive metadata changed')
        else:
            origin = new['archive'] if new else old['archive']
            differences.append(f'{name} {source} → {target} ({origin})')

    if differences:
        print(f'Review {stage}', flush=True)

    return differences


def main() -> int:
    """Check other locks after a failure and retry only the failed selections once."""
    snapshot = datetime.now(UTC).strftime('%Y%m%dT000000Z')
    pending = profiles()
    updates = []
    for attempt in range(2):
        if not pending:
            break
        if attempt:
            time.sleep(60)

        for lock, profile in list(pending.items()):
            print(f'Checking {profile} at {snapshot} for {lock}', flush=True)
            try:
                selection = changes(profile, snapshot)
            except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
                print(f'Cannot check {lock} with {profile}: {error}', file=sys.stderr)
                continue

            del pending[lock]
            if selection:
                updates.append(f'{profile}: ' + ', '.join(selection))

    if updates:
        message = '\n'.join(updates)
        print(message, flush=True)
        subprocess.run(['notify-send', f'Debian updates for {Path.cwd().name}', message], check=True)

    return int(bool(pending))


if __name__ == '__main__':
    sys.exit(main())
