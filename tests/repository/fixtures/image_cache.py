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


def prepare_installation(operation_run: Path, artifacts: list[tuple[str, bytes]]) -> None:
    """Supply the checked Wheelhouse outputs and pool to the real export operation."""
    captured_inputs = operation_run / 'inputs'

    (operation_run / 'pool').mkdir(parents=True)
    (captured_inputs / 'scratch').mkdir(parents=True)
    selected_entries = []
    requirement_lines = []

    for (wheel_filename, wheel_contents) in artifacts:
        wheel_hash = hashlib.sha256(wheel_contents).hexdigest()

        source_path = Path('/pool') / wheel_filename
        selected_entries.append({'filename': wheel_filename, 'sha256': wheel_hash, 'source_path': str(source_path)})
        requirement_lines.append(f'{source_path.as_uri()} --hash=sha256:{wheel_hash}\n')
        (operation_run / 'pool' / wheel_filename).write_bytes(wheel_contents)

    if not (captured_inputs / 'request.json').exists():
        (captured_inputs / 'request.json').write_text('{}')
        (captured_inputs / 'package.json').write_text('{"input_hashes": {}}')

    (captured_inputs / 'checked.json').write_text(json.dumps({'artifact_entries': selected_entries}))
    (captured_inputs / 'scratch/selected.txt').write_text(''.join(requirement_lines))


def prepare(run: Path, recipe: Path, base_image: str, native_platform: str) -> None:
    """Change one installation input at a time across the build sequence."""

    if not (re.fullmatch('[A-Za-z0-9_]+', native_platform) is not None):
        raise ValueError('Cannot prepare cache qualification: the observed platform tag must contain only ASCII letters, digits and underscores')

    for (scenario_name, portable_value, native_value) in (
        ('cache-baseline', 'portable-a', 'native-a'),
        ('cache-portable', 'portable-b', 'native-a'),
        ('cache-platform', 'portable-b', 'native-b'),
        ('cache-debian', 'portable-b', 'native-b'),
    ):
        fixture_inputs = run / 'inputs' / scenario_name / 'inputs'

        probe_wheels = []

        for (distribution, tag, value, requires) in (
            ('cache-native-probe', 'py3-none-' + native_platform, native_value, None),
            ('cache-portable-probe', 'py3-none-any', portable_value, 'cache-native-probe == 1.0'),
        ):
            wheel_filename = distribution.replace('-', '_') + '-1.0-' + tag + '.whl'
            contents = wheel_bytes(distribution=distribution, tag=tag, value=run.name + ':' + value, requires=requires)

            probe_wheels.append((wheel_filename, contents))

        prepare_installation(fixture_inputs.parent, probe_wheels)
        (fixture_inputs / 'empty').mkdir()
        os_packages = fixture_inputs / 'empty'

        if scenario_name == 'cache-debian':
            os_packages = fixture_inputs / 'debian'
            os_packages.mkdir()
            (os_packages / 'probe.deb').write_bytes(base64.b64decode((run / 'inputs/probe.b64').read_bytes()))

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
                        'os_packages': str(os_packages),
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
    """Keep the platform install reusable until its own wheel changes."""
    output_directory = run / 'outputs/cache'
    expected_hits = {'cache-baseline': False, 'cache-portable': True, 'cache-platform': False, 'cache-debian': True}

    observed_hits = {
        name: platform_install_cached(output_directory / (name + '.build.log'))
        for name in expected_hits
    }

    if not (observed_hits == expected_hits):
        raise ValueError(f'Cannot qualify installation cache: {observed_hits=} does not show reuse only for unchanged platform wheels')

    (output_directory / 'qualification.json').write_text(
        json.dumps({'platform_install_cached': observed_hits}, indent=2) + '\n'
    )


def check_shared_owner(repository_root: Path, run: Path, shared_image: str) -> None:
    """Require actual reference release while another producer retains the bytes."""
    sys.path.insert(0, str(repository_root / 'host'))
    from hub.image_identity import build_output_tag

    shared_owner = run / 'inputs/shared-owner'
    own_repository = build_output_tag(repository_root, 'identity').rsplit(':', 1)[0]
    tags = json.loads((run / 'inputs/image-tags.json').read_text())
    (own_tag,) = (tag for tag in tags if tag.startswith(own_repository + ':'))
    other_tag = build_output_tag(shared_owner, 'identity')
    observed = json.loads((run / 'outputs/shared-owner/image.json').read_text())
    public_tags = json.loads((run / 'inputs/cache-debian.json').read_text())['target']['identity']['tags']
    retained_tags = {own_tag, *public_tags}

    if not (
        (observed['Id'] == shared_image) and
        retained_tags.issubset(observed['RepoTags'] or []) and
        (other_tag not in (observed['RepoTags'] or []))
    ):
        raise ValueError(f'Cannot qualify shared image ownership: {observed=}, {retained_tags=}, {other_tag=}')

    other_repository = other_tag.rsplit(':', 1)[0]

    if any(name.startswith(other_repository + '@') for name in observed['RepoDigests'] or []):
        raise ValueError('Cannot qualify shared image ownership: retired producer digest references remain')

    builds = list((shared_owner / 'tmp').glob('*_build'))
    retirements = list((shared_owner / 'tmp').glob('*_retire'))

    if (len(builds) != 1) or (len(retirements) != 1):
        raise ValueError(f'Cannot qualify shared image ownership: expected one completed producer and retirement, {builds=}, {retirements=}')

    facts = json.loads((builds[0] / 'images.json').read_text())
    retirement = json.loads((retirements[0] / 'retirement.json').read_text())

    if not (
        ({
            image['id']
            for image in facts['images']
        } == {shared_image}) and
        (other_tag in {
            image['tag']
            for image in facts['images']
        }) and
        (other_tag in retirement.get('removed', [])) and
        (retirement['outcome'] == 'success') and
        not facts.get('images_retired')
    ):
        raise ValueError(f'Cannot qualify shared image ownership: producer and removal receipts do not establish separate reference and content lifetimes, {facts=}, {retirement=}')

    (run / 'outputs/shared-owner/qualification.json').write_text(
        json.dumps(
            {
                'shared_image': shared_image,
                'retained_reference': own_tag,
                'released_reference': other_tag,
                'content_retired': False,
            },
            indent=2,
        )
        + '\n'
    )


if __name__ == '__main__':
    match sys.argv[1:]:
        case ['prepare', run_directory, recipe_path, base_image_id, native_platform_tag]:
            prepare(Path(run_directory), Path(recipe_path), base_image_id, native_platform_tag)
        case ['check', run_directory]:
            check(Path(run_directory))
        case ['shared', repository_directory, run_directory, shared_image_id]:
            check_shared_owner(Path(repository_directory), Path(run_directory), shared_image_id)
        case _:
            raise SystemExit('Use image_cache.py prepare RUN RECIPE BASE PLATFORM or check RUN through the native image qualification owner')
