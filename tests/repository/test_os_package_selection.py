"""Replay a Debian selection without consulting mutable package indexes."""

import hashlib
import io
import os
import platform
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from tools.container_guard import require_container

require_container()

from hub import debian  # ruffer: ignore[ruff-E402] -- Container admission.
from hub.work import write_record  # ruffer: ignore[ruff-E402] -- Container admission.


class OsPackageSelectionTests(unittest.TestCase):
    """Exercise the archive boundary with an isolated network transport and a real shared pool."""

    def setUp(self) -> None:
        """Prepare a shared pool and a lock with one direct and one transitive package."""
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.pool = self.root / 'pool'
        self.payloads = {'git': b'application', 'libexpat1': b'dependency'}
        self.inputs = {'base': 'sha256:' + 'a' * 64, 'packages': ['git']}

        self.lock = self.inputs | {
            'snapshot': '20261222T000000Z',
            'architecture': 'amd64',
            'archives': {
                name: {
                    'version': '1.0',
                    'architecture': 'amd64',
                    'archive': 'debian',
                    'path': f'pool/main/{name[0]}/{name}/{name}_1.0_amd64.deb',
                    'size': len(content),
                    'sha256': hashlib.sha256(content).hexdigest(),
                }
                for (name, content) in self.payloads.items()
            },
        }

        self.requests = []

    def stage(self, label: str) -> Path:
        """Capture isolated operation inputs."""
        stage = self.root / label

        (stage / 'scratch').mkdir(parents=True)
        write_record(stage / 'os-packages.lock', self.lock)
        write_record(stage / 'package.json', self.inputs)
        write_record(stage / 'base-observed', {'architecture': 'amd64'})
        (stage / 'os-pool.txt').write_text(str(self.pool))

        return stage

    def open_archive(self, url: str, *, timeout: float) -> io.BytesIO:
        """Serve controlled bytes at the external HTTPS boundary."""
        self.assertGreater(timeout, 0)
        self.requests.append(url)

        return io.BytesIO(self.payloads[Path(url).name.split('_')[0]])

    def acquire(self, stage: Path) -> None:
        """Run the cache, transfer and publication steps."""
        debian.cached(stage, acquire=True)

        if (stage / 'os-packages-missing.json').is_file():
            with patch.object(debian, 'open_https', self.open_archive):
                debian.download(stage, stage / 'scratch')

            debian.publish(stage)

    def test_cold_concurrent_publication_offline_replay_and_partial_repair(self) -> None:
        """Retain the exact closure while independent writers fill one shared pool."""
        stages = [self.stage('first'), self.stage('second')]

        with patch.object(debian, 'open_https', self.open_archive):
            for stage in stages:
                debian.cached(stage, acquire=True)
                debian.download(stage, stage / 'scratch')

        with ThreadPoolExecutor(max_workers=2) as workers:
            list(workers.map(debian.publish, stages))

        (self.pool / 'unrelated.deb').write_bytes(b'ignore')
        self.requests.clear()
        warm_stage = self.stage('warm')

        write_record(warm_stage / 'tool-missing.json', ['wheelhouse.pyz'])
        self.acquire(warm_stage)
        self.assertEqual([], self.requests)
        capture = self.stage('build')

        debian.cached(capture, capture=True)

        self.assertEqual(
            set(self.payloads.values()),
            {
                path.read_bytes()
                for path in (capture / 'os_packages').iterdir()
            }
        )

        dependency = self.pool / (self.lock['archives']['libexpat1']['sha256'] + '.deb')

        dependency.write_bytes(b'corruption')

        with self.assertRaisesRegex(ValueError, 'libexpat1.*SHA256'):
            debian.cached(self.stage('check'))

        self.acquire(self.stage('repaired'))
        self.assertEqual(self.payloads['libexpat1'], dependency.read_bytes())

        self.assertEqual(
            [
                'https://snapshot.debian.org/archive/debian/20261222T000000Z/pool/main/l/libexpat1/libexpat1_1.0_amd64.deb'
            ],
            self.requests,
        )

    def test_failed_upgrade_leaves_the_old_lock_replayable(self) -> None:
        """Keep historical archive references valid after an interrupted refresh."""
        self.acquire(self.stage('initial'))
        previous = self.stage('historical')
        item = self.lock['archives']['libexpat1']
        item['sha256'] = 'f' * 64

        with self.assertRaisesRegex(ValueError, 'libexpat1.*SHA256'):
            self.acquire(self.stage('bad-transfer'))

        self.assertFalse((self.pool / (item['sha256'] + '.deb')).exists())
        debian.cached(previous, capture=True)

    def test_truncation_and_oversize_cannot_publish(self) -> None:
        """Bound the transfer and reject incomplete bytes."""

        for (index, payload) in enumerate((b'part', b'too many archive bytes')):
            with self.subTest(payload=payload):
                self.payloads['git'] = payload

                with self.assertRaisesRegex(ValueError, 'expected'):
                    self.acquire(self.stage(str(index)))

                self.assertFalse(list(self.pool.glob('*.deb')))

    def test_mismatched_base_architecture_and_direct_intent_fail_before_download(self) -> None:
        """Refuse a stale lock before consulting the network."""

        for (field, value) in (('base', 'sha256:' + 'b' * 64), ('architecture', 'arm64'), ('packages', ['make'])):
            with self.subTest(field=field):
                stage = self.stage(field)

                write_record(stage / 'os-packages.lock', self.lock | {field: value})

                with self.assertRaisesRegex(ValueError, field):
                    self.acquire(stage)

        self.assertEqual([], self.requests)

    def test_untrusted_path_and_missing_direct_package_are_rejected(self) -> None:
        """Reject path traversal and omissions at selection."""
        self.lock['archives']['libexpat1']['path'] = '../../other'

        with self.assertRaisesRegex(ValueError, 'libexpat1'):
            self.acquire(self.stage('unsafe'))

        del self.lock['archives']['git']

        with self.assertRaisesRegex(ValueError, 'git'):
            self.acquire(self.stage('missing'))

        self.assertEqual([], self.requests)

    def test_apt_plan_replays_the_security_source_path_and_binary_epoch(self) -> None:
        """Use Debian's source directories even when a binary has a different name or an epoch."""
        stage = self.stage('bookworm')
        cutoff = self.lock['snapshot']
        git = self.lock['archives']['git']
        expat = self.lock['archives']['libexpat1']

        plan = (
            f"'https://snapshot.debian.org/archive/debian/{cutoff}/pool/main/g/git/git_2.39.5-0%2bdeb12u3_amd64.deb' "
            f"git_1%3a2.39.5-0+deb12u3_amd64.deb {git['size']} SHA256:{git['sha256']}\n"
            f"'https://snapshot.debian.org/archive/debian-security/{cutoff}/pool/updates/main/e/expat/libexpat1_2.5.0-1%2bdeb12u6_amd64.deb' "
            f"libexpat1_2.5.0-1+deb12u6_amd64.deb {expat['size']} SHA256:{expat['sha256']}\n"
        )

        self.lock['archives'] = debian.archive_plan(plan, timestamp=cutoff)

        write_record(stage / 'os-packages.lock', self.lock)
        self.acquire(stage)
        self.assertEqual('1:2.39.5-0+deb12u3', self.lock['archives']['git']['version'])

        self.assertIn(
            f'https://snapshot.debian.org/archive/debian-security/{cutoff}/pool/updates/main/e/expat/libexpat1_2.5.0-1+deb12u6_amd64.deb',
            self.requests,
        )

        debian.cached(self.stage('offline'), capture=True)

    def test_interruption_preserves_cached_objects_and_retry_fetches_only_the_missing_archive(self) -> None:
        """Keep usable cache bytes when the transport stops before publication."""
        self.acquire(self.stage('original'))
        archive = self.pool / (self.lock['archives']['libexpat1']['sha256'] + '.deb')

        archive.unlink()
        stage = self.stage('interrupted')

        debian.cached(stage, acquire=True)

        with patch.object(debian, 'open_https', side_effect=ConnectionResetError('disconnected')):
            with self.assertRaises(ConnectionResetError) as failure:
                debian.download(stage, stage / 'scratch')

        self.assertIn('libexpat1=1.0', str(failure.exception.__notes__))
        self.requests.clear()
        self.acquire(self.stage('retry'))
        self.assertEqual(1, len(self.requests))
        self.assertEqual(self.payloads['libexpat1'], archive.read_bytes())

    def test_apt_rejects_unsigned_historical_indexes(self) -> None:
        """Allow expired historical dates without dropping APT signature verification."""
        suite = platform.freedesktop_os_release()['VERSION_CODENAME']
        repository = self.root / 'unsigned'

        for distribution in (suite, suite + '-updates', suite + '-security'):
            metadata = repository / 'dists' / distribution

            metadata.mkdir(parents=True)

            (metadata / 'Release').write_text(f'Origin: Debian\n'
                f'Codename: {distribution}\n')

        stage = self.stage('unsigned-source')

        write_record(stage / 'package.json', self.inputs | {'snapshot': self.lock['snapshot']})
        output = stage / 'scratch/os-packages.lock'
        run = subprocess.run

        with (
            patch.object(debian, 'snapshot_url', return_value=repository.as_uri() + '/'),
            patch.dict(os.environ, https_proxy='', LC_ALL='C'),
            patch.object(
                subprocess,
                'run',
                side_effect=lambda *args, **kwargs: run(*args, **kwargs, stderr=subprocess.PIPE)
            ),
            self.assertRaises(subprocess.CalledProcessError) as refusal,
        ):
            debian.resolve(stage, output)

        self.assertIn(b'is not signed', refusal.exception.stderr)
        self.assertFalse(output.exists())
