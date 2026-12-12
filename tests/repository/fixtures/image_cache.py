"""Prepare small valid wheel inputs and inspect native installation-cache proof."""

import base64
import csv
import hashlib
import io
import json
import re
import sys
import zipfile
from pathlib import Path


def wheel_bytes(*, distribution: str, tag: str, value: str, requires: str | None = None) -> bytes:
    """Create a deterministic wheel whose changed contents are observable by import."""
    import_name = distribution.replace('-', '_')
    metadata_directory = import_name + '-1.0.dist-info'

    members = {
        import_name + '.py': f'VALUE = {value!r}\n'.encode(),
        metadata_directory + '/METADATA': (
            f'Metadata-Version: 2.1\n'
            f'Name: {distribution}\n'
            f'Version: 1.0\n' + (f'Requires-Dist: {requires}\n' if requires else '')
        ).encode(),
        metadata_directory + '/WHEEL': f'Wheel-Version: 1.0\n'
            f'Root-Is-Purelib: true\n'
            f'Tag: {tag}\n'.encode(),
    }

    record = io.StringIO(newline='')
    writer = csv.writer(record)

    for (member_name, member_contents) in members.items():
        member_digest = base64.urlsafe_b64encode(hashlib.sha256(member_contents).digest()).rstrip(b'=').decode()

        writer.writerow([member_name, 'sha256=' + member_digest, len(member_contents)])

    writer.writerow([metadata_directory + '/RECORD', '', ''])
    members[metadata_directory + '/RECORD'] = record.getvalue().encode()
    archive_bytes = io.BytesIO()

    with zipfile.ZipFile(archive_bytes, 'w') as wheel_archive:
        for (member_name, member_contents) in members.items():
            wheel_archive.writestr(zipfile.ZipInfo(member_name, date_time=(1980, 1, 1, 0, 0, 0)), member_contents)

    return archive_bytes.getvalue()


def prepare(run: Path, recipe: Path, base_image: str, native_platform: str) -> None:
    """Produce three fixtures whose only changes are one portable or native wheel."""

    if not (re.fullmatch('[A-Za-z0-9_]+', native_platform) is not None):
        raise ValueError('Cannot prepare cache qualification: the observed platform tag must contain only ASCII letters, digits and underscores')

    for (scenario_name, portable_value, native_value) in (
        ('cache-baseline', 'portable-a', 'native-a'),
        ('cache-portable', 'portable-b', 'native-a'),
        ('cache-platform', 'portable-b', 'native-b'),
    ):
        fixture_inputs = run / 'inputs' / scenario_name / 'inputs'

        (fixture_inputs / 'wheels').mkdir(parents=True)
        (fixture_inputs / 'scratch').mkdir()
        (fixture_inputs / 'empty').mkdir()
        entries = []
        requirement_lines = []

        for (distribution, tag, value, requires) in (
            ('cache-native-probe', 'py3-none-' + native_platform, native_value, None),
            ('cache-portable-probe', 'py3-none-any', portable_value, 'cache-native-probe == 1.0'),
        ):
            wheel_filename = distribution.replace('-', '_') + '-1.0-' + tag + '.whl'
            contents = wheel_bytes(distribution=distribution, tag=tag, value=run.name + ':' + value, requires=requires)
            wheel_hash = hashlib.sha256(contents).hexdigest()

            (fixture_inputs / 'wheels' / wheel_filename).write_bytes(contents)
            entries.append({'filename': wheel_filename, 'sha256': wheel_hash})
            requirement_lines.append(f'{(Path("/wheels") / wheel_filename).as_uri()} --hash=sha256:{wheel_hash}\n')

        (fixture_inputs / 'checked.json').write_text(json.dumps({'artifact_entries': entries}))
        (fixture_inputs / 'scratch/install.txt').write_text(''.join(requirement_lines))

        plan = {
            'target': {
                'identity': {
                    'context': str(fixture_inputs / 'empty'),
                    'dockerfile': str(recipe),
                    'target': 'installed',
                    'args': {'PYTHON_BASE': base_image},
                    'tags': ['nmr-provider-tools/cache:' + run.name + '-' + scenario_name],
                    'contexts': {
                        'platform_wheels': str(fixture_inputs / 'installation/platform'),
                        'portable_wheels': str(fixture_inputs / 'installation/portable'),
                        'os_packages': str(fixture_inputs / 'empty'),
                    },
                }
            }
        }

        (run / 'inputs' / (scenario_name + '.json')).write_text(json.dumps(plan))


def platform_install_cached(build_log_path: Path) -> bool:
    """Read the terminal status of the actual native installation instruction."""
    build_log = build_log_path.read_text()

    step_ids = re.findall(
        r'^(#\d+) \[[^\n]+\] RUN [^\n]*--mount=from=platform_wheels,target=/wheels\b',
        build_log,
        re.MULTILINE
    )

    platform_step_count = len(step_ids)

    if not (platform_step_count == 1):
        raise ValueError(f'Cannot qualify installation cache: {build_log_path=} contains {platform_step_count=}, so one platform install cannot be identified')

    return any((line == (step_ids[0] + ' CACHED')) for line in build_log.splitlines())


def check(run: Path) -> None:
    """Require a portable-only cache hit and a native-change cache miss."""
    output_directory = run / 'outputs/cache'

    observed_hits = {
        name: platform_install_cached(output_directory / (name + '.build.log'))
        for name in ('cache-baseline', 'cache-portable', 'cache-platform')
    }

    if not (observed_hits == {'cache-baseline': False, 'cache-portable': True, 'cache-platform': False}):
        raise ValueError(f'Cannot qualify installation cache: {observed_hits=} does not show reuse only for unchanged platform wheels')

    (output_directory / 'qualification.json').write_text(
        json.dumps({'platform_install_cached': observed_hits}, indent=2) + '\n'
    )


if __name__ == '__main__':
    match sys.argv[1:]:
        case ['prepare', run_directory, recipe_path, base_image_id, native_platform_tag]:
            prepare(Path(run_directory), Path(recipe_path), base_image_id, native_platform_tag)
        case ['check', run_directory]:
            check(Path(run_directory))
        case _:
            raise SystemExit('Use image_cache.py prepare RUN RECIPE BASE PLATFORM or check RUN through the native image qualification owner')
