"""Check independent recovery and freshness of each declared Debian lock."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path


def lock_owners(compose: bytes) -> dict[str, str]:
    """Use the same rendered targets as packages/stage. Shared locks need identical intent."""
    declaration = subprocess.check_output([
        'docker', '--context', os.environ['DOCKER_CONTEXT'], 'compose', '--project-directory', str(Path.cwd()),
        '--env-file', '/dev/null', '-f', '-', 'config', '--no-path-resolution', '--no-interpolate', '--format', 'json',
    ], input=compose)
    owners = {}
    intent = {}

    for name, target in json.loads(declaration)['x-build-targets'].items():
        package = target.get('x-package', {})
        if 'os-packages' not in package:
            continue

        selection = package['os-packages']
        lock = selection['lock']
        requested = package['base'], set(selection['packages'])
        if not (intent.setdefault(lock, requested) == requested):
            raise ValueError(f'Cannot check {lock} shared by {owners[lock]} and {name} with different bases or package lists')
        owners[lock] = name

    if not owners:
        raise ValueError(f'No Debian package declarations found in {Path.cwd() / "compose/images.yaml"}')

    return owners


def recorded_lock(path: Path, expected_sha256: str) -> dict:
    """Read each retained selection once, checking its stage digest before comparison."""
    content = path.read_bytes()
    actual_sha256 = hashlib.sha256(content).hexdigest()
    if not (actual_sha256 == expected_sha256):
        raise ValueError(f'{actual_sha256=} should match {expected_sha256=} for {path}')

    return json.loads(content)


def changes(*, profile: str, snapshot: str, lock: str, compose_sha256: str) -> list[str]:
    """Compare the predecessor captured by this operation with its authenticated selection."""
    output = subprocess.check_output([
        'make', '--no-print-directory', 'packages/stage', f'PROFILE={profile}', f'DEBIAN_SNAPSHOT={snapshot}',
        *(f'{name}={os.environ[name]}' for name in ('DOCKER_CONTEXT', 'WHEELHOUSE', 'NETWORK_INTERFACE')),
    ], text=True)
    stage = Path(output.strip())
    if not (stage.parent == Path.cwd() / 'tmp' and stage.name.endswith('_lock')):
        raise ValueError(f'Cannot locate the completed {profile} stage in {Path.cwd() / "tmp"}. Check the host tools version.')

    inputs = stage / 'inputs'
    result = json.loads((stage / 'result.json').read_bytes())
    package = json.loads((inputs / 'package.json').read_bytes())
    staged_sha256 = package['input_hashes']['compose/images.yaml']
    if not (staged_sha256 == compose_sha256):
        raise ValueError(f'Compose changed during {stage}. Expected {compose_sha256}, staged {staged_sha256}.')

    if not (
        (Path('compose') / lock).resolve() == Path.cwd() / result['target'] and
        package['snapshot'] == snapshot
    ):
        raise ValueError(f'Expected {lock} at {snapshot}, received {result["target"]} at {package["snapshot"]} in {stage}')

    # The checkout lease ends when Make returns. Compare only the bytes it recorded.
    previous = recorded_lock(inputs / 'previous.lock', package['previous_lock_sha256'])
    current = recorded_lock(inputs / 'os-packages.lock', result['sha256'])

    for key in ('base', 'architecture', 'packages'):
        if not (previous[key] == current[key]):
            raise ValueError(f'Debian {key} changed from {previous[key]!r} to {current[key]!r} for {profile}. Review {stage}.')

    before = previous['archives']
    after = current['archives']
    if not (isinstance(before, dict) and before and isinstance(after, dict) and after):
        raise ValueError(f'Cannot compare missing or malformed archive selections in {stage}')

    differences = []

    for name in sorted(before.keys() | after.keys()):
        old = before.get(name)
        new = after.get(name)
        if (name in before and not old) or (name in after and not new):
            raise ValueError(f'Empty Debian archive record for {name} in {stage}')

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


def replay(profile: str) -> None:
    """Exercise the real acquisition and offline verifier without access to warm archives."""
    with tempfile.TemporaryDirectory(prefix='debian-replay-') as empty_pool:
        subprocess.check_call([
            'make', '--no-print-directory', 'packages/acquire-debian', f'PROFILE={profile}', f'WHEELHOUSE={empty_pool}',
            *(f'{name}={os.environ[name]}' for name in ('DOCKER_CONTEXT', 'NETWORK_INTERFACE')),
        ])


def main(*, only: str | None = None) -> int:
    """Check other locks after a failure and retry only the failed selections once."""
    snapshot = datetime.now(UTC).strftime('%Y%m%dT000000Z')
    compose = Path('compose/images.yaml').read_bytes()
    compose_sha256 = hashlib.sha256(compose).hexdigest()
    owners = lock_owners(compose)
    # Send update notices before testing potentially slow historical mirrors.
    tasks = (only,) if only else ('freshness', 'replay')
    pending = [(lock, profile, task) for task in tasks for lock, profile in owners.items()]
    updates_need_attention = False

    for attempt in range(2):
        if not pending:
            break
        if attempt:
            time.sleep(60)

        for (lock, profile, task) in pending.copy():
            cutoff = f' at {snapshot}' if task == 'freshness' else ''
            print(f'Checking {task} for {lock} ({profile}){cutoff}', flush=True)
            try:
                if task == 'replay':
                    replay(profile)
                    selection = []
                else:
                    selection = changes(
                        profile=profile, snapshot=snapshot, lock=lock, compose_sha256=compose_sha256,
                    )
            except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError) as error:
                print(f'Cannot check {task} for {lock} with {profile}: {error}', file=sys.stderr)
                continue

            pending.remove((lock, profile, task))
            if not selection:
                continue

            message = ', '.join(selection)
            print(f'{profile}: {message}', flush=True)
            if only == 'freshness':
                updates_need_attention = True
                continue

            try:
                subprocess.run(
                    ['notify-send', f'Debian updates for {Path.cwd().name} ({profile})', message],
                    check=True, timeout=10,
                )
            except (OSError, subprocess.SubprocessError) as error:
                print(f'Cannot display Debian updates for {profile}: {error}', file=sys.stderr)
                updates_need_attention = True

    return int(bool(pending) or updates_need_attention)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--replay-only', dest='only', action='store_const', const='replay',
                      help='Check recovery without staging updates or sending desktop notifications.')
    mode.add_argument('--diff', dest='only', action='store_const', const='freshness',
                      help='Compare signed selections without replaying archives. Exit nonzero on changes or errors.')
    only = parser.parse_args().only
    required = ['DOCKER_CONTEXT', 'NETWORK_INTERFACE']
    if not (only == 'replay'):
        required.append('WHEELHOUSE')
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        parser.error(f'Set {", ".join(missing)} in the environment before checking Debian packages.')

    sys.exit(main(only=only))
