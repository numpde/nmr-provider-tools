"""Pinned host releases install once and remain leased through actual execution."""

from tools.container_guard import require_container

require_container()

import hashlib
import importlib
import json
import os
from pathlib import Path
import select
import signal
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from tests.repository import test_acquisition_bundle as bundle_tests


class HubInstallationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        """Use the real bundle builder and execute its issued source owner."""
        fixture_directory = tempfile.TemporaryDirectory()

        cls.addClassCleanup(fixture_directory.cleanup)
        cls.fixture_root = Path(fixture_directory.name)
        fixture = bundle_tests.AcquisitionBundleTests()
        (source, wheel, _identity, bootstrap_pin) = fixture.fixture(cls.fixture_root)
        cls.archive = cls.fixture_root / 'release.tar.gz'
        record = fixture.build(cls.fixture_root, cls.archive, source, wheel, bootstrap_pin)
        cls.issued_source = cls.fixture_root / 'issued'

        cls.issued_source.mkdir()

        with tarfile.open(cls.archive) as archive:
            archive.extractall(cls.issued_source, filter='data')

        cls.manifest_bytes = (cls.issued_source / 'acquisition-manifest.json').read_bytes()
        cls.manifest = json.loads(cls.manifest_bytes)

        cls.release_pin = {
            'version': cls.manifest['release_version'],
            'archive_sha256': hashlib.sha256(cls.archive.read_bytes()).hexdigest(),
            'manifest_sha256': record['source_files']['acquisition-manifest.json']['sha256'],
        }

        # Build a second real issued archive so adoption must replace a different
        # selected release, rather than only reselecting the current fixture.
        cls.update_version = '0.6.1'

        update_wheel = cls.fixture_root / f'provider_core-{cls.update_version}-py3-none-any.whl'

        update_wheel.write_bytes(wheel.read_bytes())
        cls.update_archive = cls.fixture_root / f'acquisition-owner-{cls.update_version}.tar.gz'

        cls.update_record = fixture.build(
            cls.fixture_root,
            cls.update_archive,
            source,
            update_wheel,
            bootstrap_pin,
        )

        cls.update_issued_source = cls.fixture_root / 'update-issued'

        cls.update_issued_source.mkdir()

        with tarfile.open(cls.update_archive) as archive:
            archive.extractall(cls.update_issued_source, filter='data')

        cls.update_manifest = json.loads((cls.update_issued_source / 'acquisition-manifest.json').read_bytes())

        cls.update_pin = {
            'version': cls.update_version,
            'archive_sha256': hashlib.sha256(cls.update_archive.read_bytes()).hexdigest(),
            'manifest_sha256': cls.update_record['source_files']['acquisition-manifest.json']['sha256'],
        }

        cls.public_release_record = {
            'source_revision': cls.update_manifest['source_revision'],
            'files': {cls.update_archive.name: cls.update_pin['archive_sha256']},
            'acquisition_source_files': cls.update_record['source_files'],
            'acquisition_dependency_inputs': cls.update_record['dependency_inputs'],
        }

        cls.public_release_record_bytes = (
            json.dumps(cls.public_release_record, indent=2, sort_keys=True) + '\n'
        ).encode()

        module_cache = patch.dict(sys.modules)

        module_cache.start()
        cls.addClassCleanup(module_cache.stop)

        for module_name in tuple(sys.modules):
            if (
                (module_name in {'acquisition_tool', 'provider_core', 'hub'}) or
                module_name.startswith(
                    ('acquisition_tool.', 'provider_core.', 'hub.')
                )
            ):
                del sys.modules[module_name]

        import_path = patch.object(sys, 'path', [str(cls.issued_source), *sys.path])

        import_path.start()
        cls.addClassCleanup(import_path.stop)
        cls.owner = importlib.import_module('acquisition_tool.source_update')

        if not Path(cls.owner.__file__).resolve().is_relative_to(cls.issued_source):
            raise AssertionError('Installation must execute the owner issued by the actual bundle builder')

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data_home = self.root / 'data'

        self.enterContext(patch.dict(os.environ, {'XDG_DATA_HOME': str(self.data_home)}))
        self.checkout = self.new_checkout('checkout')

    def new_checkout(self, name: str) -> Path:
        """Create a fresh nongit caller with only its public release pin."""
        checkout = self.root / name

        (checkout / 'hub').mkdir(parents=True)
        (checkout / 'hub/release.json').write_text(json.dumps(self.release_pin) + '\n')

        return checkout

    def install(self, checkout: Path) -> Path:
        """Run the existing setup phases with explicit offline archive bytes."""
        run = self.owner.begin_setup(checkout, archive=self.archive)

        self.assertEqual(self.manifest, self.owner.install_setup(run))
        terminal = self.owner.finish_setup(run, 0)

        self.assertFalse(terminal.name.endswith(('.in-progress', '.failed')))

        return terminal

    def command(self, *arguments: str) -> list[str]:
        """Invoke the cold issued CLI without ambient Python package paths."""

        return [
            sys.executable,
            '-I',
            '-S',
            '-B',
            str(self.issued_source / 'acquisition_tool/source_update.py'),
            *arguments,
        ]

    def update_from_public_release(
        self,
        run: Path,
        *,
        archive_bytes: bytes | None = None,
        release_record_bytes: bytes | None = None,
    ) -> None:
        """Exercise the issued downloader with the public-asset boundary substituted."""
        downloader = importlib.import_module('acquisition_tool.source_download')

        assets = {
            f'provider_core-{self.update_version}-release.json': (
                self.public_release_record_bytes if release_record_bytes is None else release_record_bytes
            ),
            self.update_archive.name: (self.update_archive.read_bytes() if archive_bytes is None else archive_bytes),
        }

        def download_asset(
            repository: str,
            tag: str,
            asset_name: str,
            destination: Path,
            *,
            timeout_seconds: float,
            proxy_port: int,
            maximum_bytes: int,
        ) -> None:
            self.assertEqual('numpde/nmr-provider-tools', repository)
            self.assertEqual(f'v{self.update_version}', tag)
            self.assertGreater(timeout_seconds, 0)
            self.assertGreater(maximum_bytes, 0)
            self.assertEqual(43127, proxy_port)
            self.assertIn(asset_name, assets)
            destination.write_bytes(assets[asset_name])

        with (
            patch.object(downloader, 'capture_dns_servers', return_value=('192.0.2.53',)),
            patch.object(downloader, 'bound_proxy', return_value=nullcontext(43127)),
            patch.object(downloader, 'download_asset', side_effect=download_asset),
        ):
            downloader.update(run=run, network_interface='wlan0')

    def test_missing_release_hash_identifies_the_public_asset_before_switching(self) -> None:
        """Preserve the previous selection and identify the incomplete release."""
        pin_path = self.checkout / 'hub/release.json'
        previous_pin = pin_path.read_bytes()
        run = self.owner.begin_update(self.checkout, self.update_version)
        incomplete_record = self.public_release_record | {'files': {}}

        with self.assertRaises(ValueError) as failure:
            self.update_from_public_release(run, release_record_bytes=json.dumps(incomplete_record).encode())

        self.assertIn(self.update_archive.name, str(failure.exception))
        self.assertIn(f'provider_core-{self.update_version}-release.json', str(failure.exception))
        self.assertIsInstance(failure.exception.__cause__, KeyError)
        self.assertFalse((run / 'inputs/selector.json').exists())
        self.assertEqual(previous_pin, pin_path.read_bytes())

    def test_selected_public_version_updates_pin_only_after_verified_install(self) -> None:
        """One explicit version choice installs exact published bytes then refreshes cold files."""
        hub_directory = self.checkout / 'hub'

        hub_directory.chmod(0o775)
        prior_hub_stat = hub_directory.stat()
        pin_path = self.checkout / 'hub/release.json'
        previous_pin_bytes = pin_path.read_bytes()
        run = self.owner.begin_update(self.checkout, self.update_version)

        self.assertEqual(
            previous_pin_bytes,
            (run / 'inputs/previous-selector.json').read_bytes(),
        )

        self.assertEqual(previous_pin_bytes, pin_path.read_bytes())

        self.update_from_public_release(run)
        self.assertEqual(self.update_pin, json.loads((run / 'inputs/selector.json').read_bytes()))
        terminal = self.owner.finish_update(run, 0)

        self.assertFalse(terminal.name.endswith(('.in-progress', '.failed')))
        self.assertEqual(self.update_pin, json.loads(pin_path.read_bytes()))
        updated_hub_stat = hub_directory.stat()

        self.assertEqual(prior_hub_stat.st_uid, updated_hub_stat.st_uid)
        self.assertEqual(prior_hub_stat.st_gid, updated_hub_stat.st_gid)
        self.assertEqual(prior_hub_stat.st_mode & 0o7777, updated_hub_stat.st_mode & 0o7777)
        release = self.data_home / 'hub/releases' / self.update_pin['archive_sha256']
        selected_members = json.loads((release / 'bootstrap-files.json').read_bytes())
        bootstrap = self.checkout / 'hub/bootstrap'

        self.assertEqual(
            set(selected_members) | {'acquisition-manifest.json'},
            {
                path.relative_to(bootstrap).as_posix()
                for path in bootstrap.rglob('*')
                if path.is_file()
            },
        )

        for member_name in selected_members:
            self.assertEqual((release / member_name).read_bytes(), (bootstrap / member_name).read_bytes())

        with self.owner.installed_release(self.checkout) as (selected, pin, _descriptor):
            self.assertEqual(release, selected)
            self.assertEqual(self.update_pin, pin)

            self.assertEqual(
                self.update_manifest,
                self.owner.verify(selected, expected_manifest_sha256=self.update_pin['manifest_sha256']),
            )

        self.assertEqual('success', json.loads((terminal / 'result.json').read_bytes())['outcome'])

    def test_failed_hub_exchange_preserves_old_pair_and_retry_publishes_new_pair(self) -> None:
        """The pin and bootstrap remain one unit through a failed and successful exchange."""
        self.install(self.checkout)
        self.owner.refresh_bootstrap(self.checkout)
        pin_path = self.checkout / 'hub/release.json'
        hub_directory = self.checkout / 'hub'
        previous_pin_bytes = pin_path.read_bytes()

        old_hub = {
            path.relative_to(hub_directory).as_posix(): path.read_bytes()
            for path in hub_directory.rglob('*')
            if path.is_file()
        }

        failed_run = self.owner.begin_update(self.checkout, self.update_version)

        self.update_from_public_release(failed_run)

        with patch.object(self.owner, '_exchange_directories', side_effect=OSError('exchange refused')):
            with self.assertRaisesRegex(OSError, 'exchange refused'):
                self.owner.finish_update(failed_run, 0)

        self.assertEqual(
            old_hub,
            {
                path.relative_to(hub_directory).as_posix(): path.read_bytes()
                for path in hub_directory.rglob('*')
                if path.is_file()
            },
        )

        failed_records = list((self.checkout / 'tmp').glob('*_update.failed'))

        self.assertEqual(1, len(failed_records))
        failed_facts = json.loads((failed_records[0] / 'result.json').read_bytes())

        self.assertEqual('failure', failed_facts['outcome'])
        self.assertEqual(1, failed_facts['exit_status'])
        self.assertEqual(self.update_pin, json.loads((failed_records[0] / 'inputs/selector.json').read_bytes()))
        self.assertEqual(self.update_pin, json.loads((failed_records[0] / 'inputs/hub/release.json').read_bytes()))

        retry_run = self.owner.begin_update(self.checkout, self.update_version)
        cached_release = self.data_home / 'hub/releases' / self.update_pin['archive_sha256']

        with patch.object(self.owner, 'verify', wraps=self.owner.verify) as authenticate:
            self.update_from_public_release(retry_run, archive_bytes=b'no second download')

        authenticate.assert_called_once_with(cached_release, expected_manifest_sha256=self.update_pin['manifest_sha256'])
        terminal = self.owner.finish_update(retry_run, 0)

        self.assertEqual(self.update_pin, json.loads(pin_path.read_bytes()))
        self.assertFalse(terminal.name.endswith(('.in-progress', '.failed')))
        self.assertEqual(previous_pin_bytes, (terminal / 'inputs/hub/release.json').read_bytes())
        self.assertEqual('success', json.loads((terminal / 'result.json').read_bytes())['outcome'])
        selected_members = json.loads((cached_release / 'bootstrap-files.json').read_bytes())
        cold_manifest = json.loads((hub_directory / 'bootstrap/acquisition-manifest.json').read_bytes())

        expected_manifest = self.update_manifest | {
            'dependency_inputs': {},
            'payload_files': {
                name: self.update_manifest['payload_files'][name]
                for name in selected_members
            },
        }

        self.assertEqual(expected_manifest, cold_manifest)

        for member_name in selected_members:
            self.assertEqual(
                (cached_release / member_name).read_bytes(),
                (hub_directory / f'bootstrap/{member_name}').read_bytes()
            )

    def test_failed_update_does_not_claim_an_unconfirmed_selector_was_unchanged(self) -> None:
        """Both update kinds preserve uncertainty on either side of publication."""

        for kind in ('hub', 'tool'):
            for publish_before_failure in (False, True):
                with self.subTest(kind=kind, publish_before_failure=publish_before_failure):
                    checkout = self.root / f'{kind}-{publish_before_failure}'

                    checkout.mkdir()

                    version = self.update_version if kind == 'hub' else '0.3.3'
                    run = self.owner.begin_update(checkout, version, kind=kind)

                    if kind == 'hub':
                        self.update_from_public_release(run)
                        selector = checkout / 'hub/release.json'
                        expected_selection = self.update_pin
                        publication_owner = self.owner
                        publication_name = 'publish_directory'
                    else:
                        selector = checkout / 'builds/wheelhouse-release.json'

                        expected_selection = {
                            'name': 'wheelhouse-0.3.3.pyz',
                            'url': 'https://github.com/numpde/wheelhouse/releases/download/v0.3.3/wheelhouse.pyz',
                            'sha256': 'a' * 64,
                        }

                        (run / 'inputs/selector.json').write_text(json.dumps(expected_selection))
                        publication_owner = Path
                        publication_name = 'replace'

                    publish = getattr(publication_owner, publication_name)
                    failure = OSError('publication acknowledgement lost')

                    def fail_publication(*arguments: Path, **options: object) -> Path | None:
                        if (kind == 'tool') and (arguments[1] != selector):
                            return publish(*arguments, **options)

                        if publish_before_failure:
                            publish(*arguments, **options)

                        raise failure

                    with (
                        patch.object(publication_owner, publication_name, new=fail_publication),
                        self.assertRaises(OSError) as raised,
                    ):
                        self.owner.finish_update(run, 0)

                    self.assertIs(failure, raised.exception)
                    self.assertEqual(publish_before_failure, selector.exists())

                    if publish_before_failure:
                        self.assertEqual(expected_selection, json.loads(selector.read_bytes()))

                    self.assertIn("selector_changed='unknown'", '\n'.join(raised.exception.__notes__))
                    terminal = checkout / 'tmp' / run.name.replace('.in-progress', '.failed')
                    facts = json.loads((terminal / 'result.json').read_bytes())

                    self.assertEqual(('failure', 1), (facts['outcome'], facts['exit_status']))
                    self.assertNotIn('selector_changed', facts)

    def test_interrupted_hub_finalization_rebuilds_the_pair_offline(self) -> None:
        """A stopped finalizer can leave an incomplete tree before the exchange."""
        self.install(self.checkout)
        self.owner.refresh_bootstrap(self.checkout)
        hub_directory = self.checkout / 'hub'
        previous_pin = (hub_directory / 'release.json').read_bytes()
        update_run = self.owner.begin_update(self.checkout, self.update_version)

        self.update_from_public_release(update_run)

        interrupt_finalizer = '''import os, pathlib, signal, sys

sys.path.insert(0, sys.argv[1])
from acquisition_tool import source_update

def stop(*args, **kwargs):
    os.kill(os.getpid(), signal.SIGKILL)

setattr(source_update, sys.argv[3], stop)
source_update.finish_update(pathlib.Path(sys.argv[2]), 0)
'''

        interrupted_inodes = set()

        for boundary in ('_write_payload', '_exchange_directories'):
            finalizer = subprocess.run(
                [sys.executable, '-I', '-S', '-B', '-c', interrupt_finalizer, self.issued_source, update_run, boundary],
                check=False,
                timeout=10,
            )

            self.assertEqual(-signal.SIGKILL, finalizer.returncode)
            self.assertEqual(previous_pin, (hub_directory / 'release.json').read_bytes())
            interrupted_inodes.add((update_run / 'inputs/hub').stat().st_ino)

        # Resume with the checkout's real cold command after both children die.
        maintenance = hub_directory / 'bootstrap/acquisition_tool/maintain_source.sh'
        receipt = subprocess.check_output(
            ['bash', maintenance, 'finish-update', '--run', update_run, '--status', '0'],
            text=True,
            timeout=10,
        )
        completed_run = Path(receipt.strip())

        self.assertEqual('success', json.loads((completed_run / 'result.json').read_bytes())['outcome'])
        self.assertEqual(self.update_pin, json.loads((hub_directory / 'release.json').read_bytes()))
        self.assertEqual(self.update_version, self.owner.verify(hub_directory / 'bootstrap')['release_version'])
        self.assertEqual(previous_pin, (completed_run / 'inputs/hub/release.json').read_bytes())
        self.assertEqual(2, len(interrupted_inodes))
        retained_stages = (completed_run / 'inputs').glob('interrupted-hub-*')

        self.assertEqual(interrupted_inodes, {stage.stat().st_ino for stage in retained_stages})

    def test_interrupted_hub_finalization_refuses_a_link_to_another_checkout(self) -> None:
        """Only a real directory in the retained run can be moved aside."""
        self.install(self.checkout)
        update_run = self.owner.begin_update(self.checkout, self.update_version)

        self.update_from_public_release(update_run)
        other_hub = self.new_checkout('other') / 'hub'

        (update_run / 'inputs/hub').symlink_to(other_hub)

        with self.assertRaisesRegex(ValueError, 'Cannot publish directory'):
            self.owner.finish_update(update_run, 0)

        for hub_directory in (other_hub, self.checkout / 'hub'):
            self.assertEqual(self.release_pin, json.loads((hub_directory / 'release.json').read_bytes()))
            self.assertFalse((hub_directory / 'bootstrap').exists())

    def test_finalization_refuses_redirected_run_inputs(self) -> None:
        """A moved inputs directory cannot authorize publication through a link."""
        update_run = self.owner.begin_update(self.checkout, self.update_version)
        captured_inputs = update_run / 'inputs'
        moved_inputs = self.root / 'moved'

        captured_inputs.rename(moved_inputs)
        captured_inputs.symlink_to(moved_inputs)

        with self.assertRaisesRegex(ValueError, 'canonical unfinished record'):
            self.owner.finish_update(update_run, 1)

        self.assertTrue(update_run.is_dir())

    def test_published_hub_retry_does_not_exchange_pair_twice(self) -> None:
        """A failed run rename retries record publication without swapping the hub again."""
        self.install(self.checkout)
        self.owner.refresh_bootstrap(self.checkout)
        hub_directory = self.checkout / 'hub'
        run = self.owner.begin_update(self.checkout, self.update_version)

        self.update_from_public_release(run)
        original_rename = os.rename
        fail_run_rename = True

        def fail_terminal_rename(
            source: str | bytes | os.PathLike[str] | os.PathLike[bytes],
            target: str | bytes | os.PathLike[str] | os.PathLike[bytes],
            *args: object,
            **kwargs: object,
        ) -> None:
            nonlocal fail_run_rename

            if (Path(source) == run) and fail_run_rename:
                fail_run_rename = False

                raise OSError('terminal record rename refused')

            original_rename(source, target, *args, **kwargs)

        with patch.object(os, 'rename', side_effect=fail_terminal_rename):
            with self.assertRaisesRegex(OSError, 'terminal record rename refused'):
                self.owner.finish_update(run, 0)

        self.assertFalse(fail_run_rename)
        self.assertTrue(run.name.endswith('_update.in-progress'))
        self.assertEqual('success', json.loads((run / 'result.json').read_bytes())['outcome'])
        self.assertEqual(self.update_pin, json.loads((hub_directory / 'release.json').read_bytes()))
        published_hub_inode = hub_directory.stat().st_ino

        retained_old_hub = {
            path.relative_to(run / 'inputs/hub').as_posix(): path.read_bytes()
            for path in (run / 'inputs/hub').rglob('*')
            if path.is_file()
        }

        self.assertTrue(retained_old_hub)

        terminal = self.owner.finish_update(run, 0)

        self.assertFalse(terminal.name.endswith(('.in-progress', '.failed')))
        self.assertEqual(published_hub_inode, hub_directory.stat().st_ino)

        self.assertEqual(
            retained_old_hub,
            {
                path.relative_to(terminal / 'inputs/hub').as_posix(): path.read_bytes()
                for path in (terminal / 'inputs/hub').rglob('*')
                if path.is_file()
            },
        )

    def test_make_update_acquisition_failure_retires_before_failing_without_changing_selector(self) -> None:
        """A dispatched acquisition failure is recorded only after its native worker exits."""
        self.install(self.checkout)
        self.owner.refresh_bootstrap(self.checkout)
        pin_path = self.checkout / 'hub/release.json'
        previous_pin_bytes = pin_path.read_bytes()

        (self.checkout / 'Makefile').write_text(
            'override REPOSITORY_ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))\n'
            'include $(REPOSITORY_ROOT)/hub/bootstrap/tools/hub.mk\n'
        )

        update_result = subprocess.run(
            [
                '/usr/bin/make',
                '--no-print-directory',
                'hub/update',
                f'VERSION={self.update_version}',
                'NETWORK_INTERFACE=lo',
            ],
            cwd=self.checkout,
            env={**os.environ, 'XDG_DATA_HOME': str(self.data_home)},
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

        self.assertNotEqual(0, update_result.returncode, update_result.stdout + update_result.stderr)
        self.assertEqual(previous_pin_bytes, pin_path.read_bytes())

        failed_records = list((self.checkout / 'tmp').glob('*_update.failed'))

        self.assertEqual(1, len(failed_records))
        failed_record = failed_records[0]
        failed_facts = json.loads((failed_record / 'result.json').read_bytes())
        failed_request = json.loads((failed_record / 'inputs/request.json').read_bytes())

        self.assertEqual('failure', failed_facts['outcome'])
        self.assertNotEqual(0, failed_facts['exit_status'])
        self.assertEqual(self.update_version, failed_request['version'])
        self.assertEqual(previous_pin_bytes, (failed_record / 'inputs/previous-selector.json').read_bytes())
        self.assertFalse((failed_record / 'inputs/selector.json').exists())
        self.assertIn('acquisition_tool/source_download.py', (failed_record / 'logs/setup.stderr').read_text())
        self.assertIn(f"Update failed with exit status {failed_facts['exit_status']}", update_result.stderr)
        self.assertIn(str(failed_record / 'logs/setup.stderr'), update_result.stderr)
        self.assertNotIn('Traceback', update_result.stderr)
        self.assertEqual([], list((self.checkout / 'tmp').glob('*_update.in-progress')))

    def test_cold_update_rejects_system_before_allocating_or_downloading(self) -> None:
        """The issued cold front door only admits routes its downloader can bind."""
        pin_path = self.checkout / 'hub/release.json'
        previous_pin = pin_path.read_bytes()

        rejected = subprocess.run(
            [
                'bash',
                str(self.issued_source / 'acquisition_tool/maintain_source.sh'),
                'update',
                '--root',
                str(self.checkout),
                '--version',
                self.update_version,
            ],
            cwd=self.checkout,
            env=os.environ | {'NETWORK_INTERFACE_INPUT': 'system', 'NETWORK_INTERFACE_INPUT_ORIGIN': 'command line'},
            start_new_session=True,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )

        self.assertEqual(2, rejected.returncode, rejected.stderr)
        self.assertIn('Invalid NETWORK_INTERFACE=system', rejected.stderr)
        self.assertEqual(previous_pin, pin_path.read_bytes())
        self.assertFalse((self.checkout / 'tmp').exists())
        self.assertFalse(self.data_home.exists())

    def test_tool_update_publishes_the_resolved_existing_descriptor(self) -> None:
        """An explicit Tool update uses its resolver and existing build descriptor."""
        build_directory = self.checkout / 'builds'

        build_directory.mkdir()
        selector = build_directory / 'wheelhouse-release.json'

        descriptor = {
            'name': 'wheelhouse-0.3.3.pyz',
            'url': 'https://github.com/numpde/wheelhouse/releases/download/v0.3.3/wheelhouse.pyz',
            'sha256': 'a' * 64,
        }

        run = self.owner.begin_update(self.checkout, '0.3.3', kind='tool')
        downloader = importlib.import_module('acquisition_tool.source_download')

        with (
            patch.object(downloader, 'bound_proxy', return_value=nullcontext(43127)),
            patch.object(downloader, 'capture_dns_servers', return_value=('192.0.2.53',)),
            patch.object(downloader, 'resolve_wheelhouse_release', return_value=descriptor) as resolve_release,
        ):
            downloader.update(run=run, network_interface='wlan0')

        resolve_release.assert_called_once_with(
            '0.3.3',
            run / 'inputs',
            timeout_seconds=60,
            proxy_port=43127,
            maximum_bytes=8 * 1024 * 1024,
        )

        self.assertFalse(selector.exists(), 'Resolution must not edit the checkout before joined success.')
        self.assertEqual(descriptor, json.loads((run / 'inputs/selector.json').read_bytes()))

        terminal = self.owner.finish_update(run, 0)

        self.assertEqual(descriptor, json.loads(selector.read_bytes()))
        self.assertEqual('success', json.loads((terminal / 'result.json').read_bytes())['outcome'])

    def test_cooperating_update_finalizers_serialize_selector_compare_and_swap(self) -> None:
        """The first finalizer keeps the checkout lease through selector publication."""
        self.install(self.checkout)
        self.owner.refresh_bootstrap(self.checkout)
        pin_path = self.checkout / 'hub/release.json'
        previous_pin_bytes = pin_path.read_bytes()
        first_run = self.owner.begin_update(self.checkout, self.update_version)

        self.update_from_public_release(first_run)
        second_run = self.owner.begin_update(self.checkout, self.release_pin['version'])

        self.owner.write_record(second_run / 'inputs/selector.json', self.release_pin)
        stale_run = self.owner.begin_update(self.checkout, self.release_pin['version'])

        self.owner.write_record(stale_run / 'inputs/selector.json', self.release_pin)
        first_checkout_lease_entered = threading.Event()
        release_first_checkout_lease = threading.Event()
        original_directory_lease = self.owner.directory_lease

        @contextmanager
        def hold_first_checkout_lease(
            directory: Path,
            *,
            exclusive: bool,
            blocking: bool = False,
        ) -> Iterator[int]:
            with original_directory_lease(directory, exclusive=exclusive, blocking=blocking) as descriptor:
                if (directory == self.checkout) and exclusive:
                    first_checkout_lease_entered.set()

                    if not release_first_checkout_lease.wait(timeout=10):
                        raise TimeoutError

                yield descriptor

        with (
            ThreadPoolExecutor(max_workers=2) as finalizers,
            patch.object(self.owner, 'directory_lease', side_effect=hold_first_checkout_lease),
        ):
            first_finalizer = finalizers.submit(self.owner.finish_update, first_run, 0)

            try:
                self.assertTrue(first_checkout_lease_entered.wait(timeout=10))

                # A repeated finish command must not close the active owner's run.
                with self.assertRaisesRegex(RuntimeError, 'conflicting lease'):
                    self.owner.finish_update(first_run, 0)

                self.assertTrue(first_run.is_dir())
                second_finalizer = finalizers.submit(self.owner.finish_update, second_run, 0)

                with self.assertRaisesRegex(RuntimeError, 'conflicting lease'):
                    second_finalizer.result(timeout=10)
            finally:
                release_first_checkout_lease.set()

            first_terminal = first_finalizer.result(timeout=10)

        second_failed = second_run.with_name(second_run.name.removesuffix('.in-progress') + '.failed')

        self.assertTrue(second_failed.is_dir())
        self.assertEqual(previous_pin_bytes, (second_failed / 'inputs/previous-selector.json').read_bytes())
        self.assertEqual(self.update_pin, json.loads(pin_path.read_bytes()))
        self.assertEqual('success', json.loads((first_terminal / 'result.json').read_bytes())['outcome'])

        with self.assertRaisesRegex(RuntimeError, 'changed during release acquisition'):
            self.owner.finish_update(stale_run, 0)

        stale_failed = stale_run.with_name(stale_run.name.removesuffix('.in-progress') + '.failed')

        self.assertTrue(stale_failed.is_dir())
        self.assertEqual(previous_pin_bytes, (stale_failed / 'inputs/previous-selector.json').read_bytes())
        self.assertEqual(self.update_pin, json.loads(pin_path.read_bytes()))
        self.assertEqual('failure', json.loads((second_failed / 'result.json').read_bytes())['outcome'])
        self.assertEqual('failure', json.loads((stale_failed / 'result.json').read_bytes())['outcome'])

        self.assertTrue(
            (self.data_home / 'hub/releases' / self.update_pin['archive_sha256']).is_dir(),
            'The complete candidate may remain in the content-addressed host cache after a lost selector race.',
        )

    def test_candidate_lease_protects_install_until_selector_publication(self) -> None:
        """Removal cannot retire an installed candidate during selector publication."""
        run = self.owner.begin_update(self.checkout, self.update_version)

        self.update_from_public_release(run)
        candidate = self.data_home / 'hub/releases' / self.update_pin['archive_sha256']
        publication_started = threading.Event()
        allow_publication = threading.Event()
        verify_release = self.owner.verify
        timeout_message = 'Timed out waiting to finish the candidate lease test.'

        def pause_candidate_verification(release_path: Path, **verification_options: object) -> object:
            publication_started.set()

            if not allow_publication.wait(timeout=10):
                raise TimeoutError(timeout_message)

            return verify_release(release_path, **verification_options)

        with (
            ThreadPoolExecutor(max_workers=1) as publisher,
            patch.object(
                self.owner,
                'verify',
                side_effect=pause_candidate_verification,
            ),
        ):
            update_result = publisher.submit(self.owner.finish_update, run, 0)

            try:
                self.assertTrue(publication_started.wait(timeout=10), 'Update did not reach candidate verification.')

                with self.assertRaisesRegex(RuntimeError, 'conflicting lease'):
                    self.owner.remove_release(self.update_pin['archive_sha256'])

                self.assertTrue(candidate.is_dir())
            finally:
                allow_publication.set()

            terminal = update_result.result(timeout=10)

        self.assertEqual(self.update_pin, json.loads((self.checkout / 'hub/release.json').read_bytes()))
        self.assertTrue(candidate.is_dir())
        self.assertEqual('success', json.loads((terminal / 'result.json').read_bytes())['outcome'])

    def test_offline_install_and_another_checkout_reuse_one_exact_leaf(self) -> None:
        """Frozen setup inputs and one authenticated installation serve both callers."""
        run = self.owner.begin_setup(self.checkout, archive=self.archive)

        self.assertEqual(self.release_pin, json.loads((run / 'inputs/release.json').read_text()))
        self.assertEqual(self.archive.read_bytes(), (run / 'inputs/release.tar.gz').read_bytes())
        self.assertEqual(self.manifest, self.owner.install_setup(run))
        terminal = self.owner.finish_setup(run, 0)

        self.assertFalse(terminal.name.endswith(('.in-progress', '.failed')))
        self.assertFalse((terminal / 'inputs/release.tar.gz').exists())
        release = self.data_home / 'hub/releases' / self.release_pin['archive_sha256']
        original_inode = release.stat().st_ino

        original_files = {
            path.relative_to(release): (path.read_bytes(), path.stat().st_mode & 0o777)
            for path in release.rglob('*')
            if path.is_file()
        }

        self.install(self.new_checkout('second'))
        self.assertEqual(original_inode, release.stat().st_ino)

        warm_environment = dict(os.environ)

        for variable in ('NETWORK_INTERFACE_INPUT', 'NETWORK_INTERFACE_INPUT_ORIGIN', 'NETWORK_INTERFACE'):
            warm_environment.pop(variable, None)

        warm_setup = subprocess.run(
            [
                'bash',
                str(self.issued_source / 'acquisition_tool/maintain_source.sh'),
                'setup',
                '--root',
                str(self.checkout),
            ],
            env=warm_environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
        )

        self.assertEqual(0, warm_setup.returncode, warm_setup.stderr)
        downloader = importlib.import_module('acquisition_tool.source_download')
        warm_run = self.owner.begin_setup(self.checkout)

        with (
            patch.object(
                downloader,
                'capture_dns_servers',
                side_effect=AssertionError('Warm reuse must not capture DNS')
            ),
            patch.object(
                downloader,
                'download_asset',
                side_effect=AssertionError('Warm reuse must not transfer bytes')
            ),
        ):
            downloader.setup(run=warm_run, network_interface='')

        self.assertTrue(json.loads((warm_run / 'result.json').read_text())['reused'])
        self.owner.finish_setup(warm_run, 0)

        self.assertEqual(
            original_files,
            {
                path.relative_to(release): (path.read_bytes(), path.stat().st_mode & 0o777)
                for path in release.rglob('*')
                if path.is_file()
            },
        )

        with self.owner.installed_release(self.checkout) as (selected, pin, descriptor):
            self.assertEqual(release, selected)
            self.assertEqual(self.release_pin, pin)
            self.assertEqual(release.stat().st_ino, os.fstat(descriptor).st_ino)
            self.assertEqual(self.manifest_bytes, (selected / 'acquisition-manifest.json').read_bytes())

    def test_concurrent_offline_installs_admit_the_same_completed_leaf(self) -> None:
        """Two independent setup owners can win or reuse the same immutable release."""

        runs = [
            self.owner.begin_setup(checkout, archive=self.archive)
            for checkout in (self.checkout, self.new_checkout('second'))
        ]

        program = '''import pathlib,sys
sys.path.insert(0,sys.argv[1])
from acquisition_tool.source_update import install_setup,finish_setup
print('ready',flush=True)
if sys.stdin.readline() != 'install\\n': raise SystemExit(2)
run=pathlib.Path(sys.argv[2])
install_setup(run)
finish_setup(run,0)
'''

        processes = []

        try:
            for run in runs:
                processes.append(
                    subprocess.Popen(
                        [sys.executable, '-I', '-S', '-B', '-c', program, str(self.issued_source), str(run)],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                )

            for process in processes:
                self.assertTrue(select.select([process.stdout], [], [], 5)[0])
                self.assertEqual('ready\n', process.stdout.readline())

            for process in processes:
                process.stdin.write('install\n')
                process.stdin.flush()

            for process in processes:
                (stdout, stderr) = process.communicate(timeout=15)

                self.assertEqual(0, process.returncode, stdout + stderr)
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill()

                process.communicate(timeout=5)

        with self.owner.installed_release(self.checkout) as (release, _pin, _descriptor):
            self.assertEqual(
                self.manifest,
                self.owner.verify(release, expected_manifest_sha256=self.release_pin['manifest_sha256'])
            )

            self.assertEqual([release], list(release.parent.iterdir()))

    def test_damaged_occupied_release_is_never_overwritten_or_executed(self) -> None:
        """An occupied digest pathname cannot redefine its authenticated payload."""
        self.install(self.checkout)
        release = self.data_home / 'hub/releases' / self.release_pin['archive_sha256']
        member = release / 'tools/hub.mk'

        member.write_bytes(b'locally changed installed source\n')
        original_inode = release.stat().st_ino
        run = self.owner.begin_setup(self.checkout, archive=self.archive)

        with self.assertRaises(ValueError):
            self.owner.install_setup(run)

        self.owner.finish_setup(run, 1)
        marker = self.root / 'must-not-execute'

        result = subprocess.run(
            self.command(
                'exec',
                '--root',
                str(self.checkout),
                '--',
                sys.executable,
                '-I',
                '-S',
                '-B',
                '-c',
                'import pathlib,sys;pathlib.Path(sys.argv[1]).touch()',
                str(marker),
            ),
            capture_output=True,
            text=True,
            timeout=10,
        )

        self.assertNotEqual(0, result.returncode)
        self.assertFalse(marker.exists())
        self.assertEqual(original_inode, release.stat().st_ino)
        self.assertEqual(b'locally changed installed source\n', member.read_bytes())

    def test_exec_inherits_the_leaf_lease_and_remove_refuses_a_live_borrower(self) -> None:
        """Exec keeps the shared inode lease until the actual command exits."""
        self.install(self.checkout)
        release = self.data_home / 'hub/releases' / self.release_pin['archive_sha256']

        program = '''import json,os,pathlib,sys
release=pathlib.Path(os.environ['HUB_RELEASE_ROOT'])
identity=release.stat()
inherited=[]
for name in os.listdir('/proc/self/fd'):
    try: observed=os.fstat(int(name))
    except OSError: continue
    if (observed.st_dev,observed.st_ino)==(identity.st_dev,identity.st_ino): inherited.append(int(name))
assert inherited
print(json.dumps({'release':str(release),'pid':os.getpid()}),flush=True)
sys.stdin.readline()
'''

        with subprocess.Popen(
            self.command('exec', '--root', str(self.checkout), '--', sys.executable, '-I', '-S', '-B', '-c', program),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ) as borrower:
            try:
                self.assertTrue(select.select([borrower.stdout], [], [], 5)[0])
                self.assertEqual({'release': str(release), 'pid': borrower.pid}, json.loads(borrower.stdout.readline()))

                with self.assertRaisesRegex(RuntimeError, 'conflicting lease'):
                    self.owner.remove_release(self.release_pin['archive_sha256'])

                self.assertTrue(release.is_dir())
            finally:
                try:
                    (stdout, stderr) = borrower.communicate(input='release\n', timeout=10)
                finally:
                    if borrower.poll() is None:
                        borrower.kill()
                        borrower.communicate(timeout=5)

            self.assertEqual(0, borrower.returncode, stdout + stderr)

        pin_path = self.checkout / 'hub/release.json'

        pin_path.write_text(json.dumps(self.release_pin | {'manifest_sha256': 'f' * 64}))
        marker = self.root / 'must-not-execute'

        result = subprocess.run(
            self.command(
                'exec',
                '--root',
                str(self.checkout),
                '--',
                sys.executable,
                '-I',
                '-S',
                '-B',
                '-c',
                'import pathlib,sys;pathlib.Path(sys.argv[1]).touch()',
                str(marker),
            ),
            capture_output=True,
            text=True,
            timeout=10,
        )

        self.assertNotEqual(0, result.returncode)
        self.assertFalse(marker.exists())
        self.owner.remove_release(self.release_pin['archive_sha256'])
        self.assertFalse(release.exists())

    def test_remove_release_failure_before_publish_keeps_canonical_install(self) -> None:
        """A failed detach leaves the authenticated cache entry intact."""
        self.install(self.checkout)
        digest = self.release_pin['archive_sha256']
        release = self.data_home / 'hub/releases' / digest
        temporary_runs = self.data_home / 'hub/tmp'
        previous_runs = {run.name for run in temporary_runs.iterdir()}

        with patch.object(self.owner, 'publish_directory', side_effect=OSError('detach failed')):
            with self.assertRaisesRegex(OSError, 'detach failed'):
                self.owner.remove_release(digest)

        failed_runs = [run for run in temporary_runs.iterdir() if run.name not in previous_runs]

        self.assertEqual(1, len(failed_runs))
        facts = self.owner.read_record(failed_runs[0] / 'result.json')

        self.assertEqual(
            (digest, 'failure', 1, False, False),
            (
                facts['release'],
                facts['outcome'],
                facts['exit_status'],
                facts['detach_confirmed'],
                facts['cleanup_confirmed'],
            ),
        )

        self.assertEqual(
            self.manifest,
            self.owner.verify(release, expected_manifest_sha256=self.release_pin['manifest_sha256'])
        )

        self.assertFalse((failed_runs[0] / 'inputs/retired-release').exists())

    def test_remove_release_detach_and_partial_cleanup_failures_preserve_truth(self) -> None:
        """Post-rename failures retain private evidence and allow cache recovery."""
        digest = self.release_pin['archive_sha256']
        temporary_runs = self.data_home / 'hub/tmp'

        for failure_point in ('after-detach', 'during-cleanup'):
            with self.subTest(failure_point=failure_point):
                self.install(self.checkout)
                release = self.data_home / 'hub/releases' / digest
                previous_runs = {run.name for run in temporary_runs.iterdir()}

                if failure_point == 'after-detach':
                    publish_directory = self.owner.publish_directory

                    def detach_then_fail(source: Path, destination: Path) -> None:
                        publish_directory(source, destination)
                        raise OSError('parent sync failed after detach')

                    failure = patch.object(self.owner, 'publish_directory', side_effect=detach_then_fail)
                else:
                    original_rmtree = self.owner.shutil.rmtree

                    def partially_remove(retired: Path | str, *cleanup_args: object, **cleanup_options: object) -> None:
                        retired_path = Path(retired)

                        if retired_path.name == 'retired-release':
                            first_payload = next(iter(self.manifest['payload_files']))

                            (retired_path / first_payload).unlink()
                            raise OSError('partial private cleanup failed')

                        original_rmtree(retired, *cleanup_args, **cleanup_options)

                    failure = patch.object(self.owner.shutil, 'rmtree', side_effect=partially_remove)

                with failure, self.assertRaises(OSError):
                    self.owner.remove_release(digest)

                failed_runs = [run for run in temporary_runs.iterdir() if run.name not in previous_runs]

                self.assertEqual(1, len(failed_runs))
                failed_run = failed_runs[0]
                facts = self.owner.read_record(failed_run / 'result.json')

                self.assertEqual(
                    (digest, 'failure', 1, True, False),
                    (
                        facts['release'],
                        facts['outcome'],
                        facts['exit_status'],
                        facts['detach_confirmed'],
                        facts['cleanup_confirmed'],
                    ),
                )

                retired = failed_run / 'inputs/retired-release'

                self.assertFalse(release.exists())

                if failure_point == 'after-detach':
                    self.assertEqual(
                        self.manifest,
                        self.owner.verify(retired, expected_manifest_sha256=self.release_pin['manifest_sha256']),
                    )
                else:
                    first_payload = next(iter(self.manifest['payload_files']))

                    self.assertFalse((retired / first_payload).exists())

                    with self.assertRaises((ValueError, FileNotFoundError)):
                        self.owner.verify(retired, expected_manifest_sha256=self.release_pin['manifest_sha256'])

                    self.install(self.checkout)

                    self.assertEqual(
                        self.manifest,
                        self.owner.verify(release, expected_manifest_sha256=self.release_pin['manifest_sha256']),
                    )

    def test_bootstrap_refresh_uses_only_the_authenticated_projection(self) -> None:
        """The issued membership list, rather than a consumer roster, selects cold files."""
        self.install(self.checkout)
        release = self.data_home / 'hub/releases' / self.release_pin['archive_sha256']
        selected_members = json.loads((release / 'bootstrap-files.json').read_text())
        pin_bytes = (self.checkout / 'hub/release.json').read_bytes()

        self.owner.refresh_bootstrap(self.checkout)
        bootstrap = self.checkout / 'hub/bootstrap'

        self.assertEqual(
            set(selected_members) | {'acquisition-manifest.json'},
            {
                path.relative_to(bootstrap).as_posix()
                for path in bootstrap.rglob('*')
                if path.is_file()
            },
        )

        for member_name in selected_members:
            self.assertEqual((release / member_name).read_bytes(), (bootstrap / member_name).read_bytes())

            self.assertEqual(
                (release / member_name).stat().st_mode & 0o777,
                (bootstrap / member_name).stat().st_mode & 0o777
            )

        self.owner.verify(bootstrap)
        self.assertEqual(pin_bytes, (self.checkout / 'hub/release.json').read_bytes())

        record_program = '''import json,os,pathlib,sys
from datetime import UTC,datetime,timedelta
sys.path.insert(0,os.environ['HUB_RELEASE_ROOT'])
from hub.work import allocate_run,complete_run,clean_runs,read_record
root=pathlib.Path(sys.argv[1])
request={'profile':'provider','engine':'host','dependencies':[]}
run=allocate_run(root,'inspection',request,'configuration.json')
configuration={'services':{f'worker-{index}':{'image':'scientific-worker:local','command':['--role','prediction']} for index in range(1024)}}
completed=complete_run(root,run,configuration,'success')
result=read_record(completed/'configuration.json')
assert result['services']==configuration['services']
assert result['outcome']=='success'
clean_runs(root,now=datetime.now(UTC)+timedelta(days=31))
assert read_record(completed/'configuration.json')==result
print(completed/'configuration.json')
'''

        record_result = subprocess.run(
            [
                'bash',
                str(bootstrap / 'acquisition_tool/maintain_source.sh'),
                'exec',
                '--root',
                str(self.checkout),
                '--',
                sys.executable,
                '-I',
                '-S',
                '-B',
                '-c',
                record_program,
                str(self.checkout),
            ],
            capture_output=True,
            text=True,
            timeout=10,
        )

        self.assertEqual(0, record_result.returncode, record_result.stderr)
        self.assertGreater(Path(record_result.stdout.strip()).stat().st_size, 65536)
        prior_manifest = (bootstrap / 'acquisition-manifest.json').read_bytes()

        (release / 'bootstrap-files.json').write_text('[]\n')

        with self.assertRaises(ValueError):
            self.owner.refresh_bootstrap(self.checkout)

        self.assertEqual(prior_manifest, (bootstrap / 'acquisition-manifest.json').read_bytes())

    def test_early_setup_cancellation_finishes_without_installation_dispatch(self) -> None:
        """TERM before native dispatch finalizes setup and the real Make update."""
        shell_environment = self.root / 'bash-env.sh'

        shell_environment.write_text(r'''mktemp() {
    local allocated
    if [[ $# == 2 && $1 == -d && $2 == /tmp/container-tools-inference-native.XXXXXXXX ]]; then
        # Command substitution keeps $$ bound to the actual maintenance shell.
        printf '%s\n' "$$" > "$HUB_TEST_OWNER_PID"
        printf 'ready\n' > "$HUB_TEST_READY"
        while [[ ! -e $HUB_TEST_RELEASE ]]; do sleep 0.01; done
    fi
    allocated=$(command mktemp "$@") || return "$?"
    printf '%s\n' "$allocated" > "$HUB_TEST_READY"
    printf '%s\n' "$allocated"
}
export -f mktemp
''')

        host = self.data_home / 'hub'

        for operation in ('setup-import', 'make-update'):
            with self.subTest(operation=operation):
                ready = self.root / f'{operation}-scratch-ready'
                release_gate = self.root / f'{operation}-scratch-release'
                owner_pid = self.root / f'{operation}-owner-pid'
                environment = os.environ.copy()

                environment.pop('BASH_ENV', None)

                environment.update(
                    HUB_TEST_READY=str(ready),
                    HUB_TEST_RELEASE=str(release_gate),
                    HUB_TEST_OWNER_PID=str(owner_pid),
                    XDG_DATA_HOME=str(self.data_home),
                )

                if operation == 'setup-import':
                    arguments = [
                        'bash',
                        str(self.issued_source / 'acquisition_tool/maintain_source.sh'),
                        'setup-import',
                        '--root',
                        str(self.checkout),
                        '--archive',
                        str(self.archive),
                    ]

                    command = arguments
                    cwd = self.root
                    pin_path = None
                    previous_pin_bytes = None
                else:
                    self.install(self.checkout)
                    self.owner.refresh_bootstrap(self.checkout)
                    pin_path = self.checkout / 'hub/release.json'
                    previous_pin_bytes = pin_path.read_bytes()

                    (self.checkout / 'Makefile').write_text(
                        'override REPOSITORY_ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))\n'
                        'include $(REPOSITORY_ROOT)/hub/bootstrap/tools/hub.mk\n'
                    )

                    command = [
                        'make',
                        '--no-print-directory',
                        'hub/update',
                        f'VERSION={self.update_version}',
                        'NETWORK_INTERFACE=lo',
                    ]

                    cwd = self.checkout

                # Instrument only the controlled utility port. The real Make
                # front door still scrubs ambient Bash startup hooks.
                command = [
                    'bash',
                    '-c',
                    'set -euo pipefail; source "$1"; shift; exec "$@"',
                    'maintenance-cancellation-fixture',
                    str(shell_environment),
                    *command,
                ]

                with subprocess.Popen(
                    command,
                    cwd=cwd,
                    env=environment,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                ) as process:
                    cancellation_sent = False

                    try:
                        deadline = time.monotonic() + 10

                        while not ready.exists() and (time.monotonic() < deadline):
                            observed_status = process.poll()

                            if observed_status is not None:
                                (stdout, stderr) = process.communicate()

                                self.fail(
                                    f'Cannot exercise early cancellation: {operation=} exited with {observed_status=} before native scratch allocation.\n'
                                    f'{stdout}{stderr}'
                                )

                            time.sleep(0.01)

                        self.assertTrue(ready.exists(), 'The operation did not reach native scratch allocation.')
                        self.assertEqual('ready\n', ready.read_text())

                        if operation == 'make-update':
                            replacement = self.root / 'replacement-hub'

                            shutil.copytree(self.checkout / 'hub', replacement)

                            (replacement / 'bootstrap/acquisition_tool/source_update.py').write_text(
                                'raise SystemExit(199)\n'
                            )

                            self.owner._exchange_directories(self.checkout / 'hub', replacement)

                        os.kill(int(owner_pid.read_text()), signal.SIGTERM)
                        cancellation_sent = True
                    finally:
                        if (not cancellation_sent) and owner_pid.exists() and (process.poll() is None):
                            try:
                                os.kill(int(owner_pid.read_text()), signal.SIGTERM)
                            except ProcessLookupError:
                                pass

                        release_gate.touch()
                        (stdout, stderr) = process.communicate(timeout=15)

                expected_process_status = 143 if operation == 'setup-import' else 2

                self.assertEqual(expected_process_status, process.returncode, stdout + stderr)
                scratch = Path(ready.read_text().strip())

                self.assertEqual(Path('/tmp'), scratch.parent)
                self.assertTrue(scratch.name.startswith('container-tools-inference-native.'))

                if scratch.exists():
                    self.assertEqual([], list(scratch.iterdir()))
                    scratch.rmdir()

                if operation == 'setup-import':
                    self.assertFalse((host / 'releases' / self.release_pin['archive_sha256']).exists())
                    setup_records = list((host / 'tmp').glob('*_setup.failed'))

                    self.assertEqual(1, len(setup_records))
                    self.assertEqual(143, json.loads((setup_records[0] / 'result.json').read_text())['exit_status'])
                else:
                    self.assertEqual(previous_pin_bytes, pin_path.read_bytes())
                    update_records = list((self.checkout / 'tmp').glob('*_update.failed'))

                    self.assertEqual(1, len(update_records))
                    update_record = update_records[0]
                    update_request = json.loads((update_record / 'inputs/request.json').read_bytes())
                    update_result = json.loads((update_record / 'result.json').read_bytes())

                    self.assertEqual(self.update_version, update_request['version'])
                    self.assertEqual('hub', update_request['profile'])

                    self.assertEqual(
                        previous_pin_bytes,
                        (update_record / 'inputs/previous-selector.json').read_bytes(),
                    )

                    self.assertFalse((update_record / 'inputs/selector.json').exists())
                    self.assertEqual(143, update_result['exit_status'])

    def import_with_released_bootstrap(self) -> Path:
        """Upgrade the checkout's existing caller without changing either selected pin."""
        repository = Path(__file__).resolve().parents[2]
        shutil.copytree(repository / 'hub/bootstrap', self.checkout / 'hub/bootstrap')
        tool = self.checkout / 'builds/wheelhouse-release.json'
        tool.parent.mkdir()
        shutil.copyfile(repository / 'builds/wheelhouse-release.json', tool)
        selector = self.checkout / 'hub/release.json'
        original = (selector.read_bytes(), tool.read_bytes())

        release = self.data_home / 'hub/releases' / self.release_pin['archive_sha256']

        def make(*goals: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                ['make', '--no-print-directory', *goals],
                cwd=self.checkout,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )

        truncated = self.root / 'truncated.tar.gz'
        truncated.write_bytes(self.archive.read_bytes()[:-1])
        refused = make('hub/import', f'ARCHIVE={truncated}')
        self.assertNotEqual(0, refused.returncode, msg=refused.stdout)
        self.assertFalse(release.exists())
        self.assertEqual(original, (selector.read_bytes(), tool.read_bytes()))

        for arguments in (('hub/import', f'ARCHIVE={self.archive}'), ('hub/bootstrap/update',), ('hub/verify',)):
            result = make(*arguments)
            self.assertEqual(0, result.returncode, msg=result.stderr)
            self.assertEqual(original, (selector.read_bytes(), tool.read_bytes()))

        refreshed = self.owner.verify(self.checkout / 'hub/bootstrap')
        self.assertEqual(self.release_pin['version'], refreshed['release_version'])

        return release

    def test_generated_make_frontdoor_keeps_cold_help_and_verified_borrowing(self) -> None:
        """One cold fragment owns help and leases ordinary recipes before evaluation."""
        (
            self.checkout / 'Makefile'
        ).write_text('''override REPOSITORY_ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
include $(REPOSITORY_ROOT)/hub/bootstrap/tools/hub.mk
ifneq ($(MAKECMDGOALS),help)
PARSED_RELEASE := $(shell printf '%s' "$$HUB_RELEASE_ROOT")
endif
.PHONY: help borrow change-pin mark multiline
.SILENT: multiline
help:
\t@printf '%s\\n' cold-help
borrow:
\t@printf '%s\\n' "$$HUB_RELEASE_ROOT"; read -r reply
change-pin:
\t@python3 -I -S -B -c 'import json,pathlib,sys; p=pathlib.Path(sys.argv[1]); p.write_text(json.dumps(json.loads(p.read_text()) | {"version":"9.0.0"})); print("pin-changed")' "$(REPOSITORY_ROOT)/hub/release.json"
mark:
\t@printf '%s\\n' ran > "$(REPOSITORY_ROOT)/must-not-execute"
multiline:
\tselected="$$HUB_RELEASE_ROOT"; \\
\tprintf '%s\\n' "$$selected" "$(PARSED_RELEASE)"
\tprintf '%s\\n' second-line
''')

        release = self.import_with_released_bootstrap()

        (self.checkout / 'oneshell.mk').write_text('.ONESHELL:\n')

        for makefiles in (['-f', 'Makefile'], ['-f', 'Makefile', '-f', 'oneshell.mk']):
            with self.subTest(makefiles=makefiles):
                multiline = subprocess.run(
                    ['make', '--no-print-directory', *makefiles, 'multiline'],
                    cwd=self.checkout,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )

                self.assertEqual(0, multiline.returncode, multiline.stderr)

                self.assertEqual(f'{release}\n'
                    f'{release}\n'
                    f'second-line\n',
                    multiline.stdout)

        with subprocess.Popen(
            ['make', '--no-print-directory', 'borrow'],
            cwd=self.checkout,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ) as borrower:
            try:
                self.assertTrue(select.select([borrower.stdout], [], [], 5)[0])
                self.assertEqual(str(release) + '\n', borrower.stdout.readline())

                with self.assertRaisesRegex(RuntimeError, 'conflicting lease'):
                    self.owner.remove_release(self.release_pin['archive_sha256'])
            finally:
                try:
                    (stdout, stderr) = borrower.communicate(input='release\n', timeout=10)
                finally:
                    if borrower.poll() is None:
                        borrower.kill()
                        borrower.communicate(timeout=5)

            self.assertEqual(0, borrower.returncode, stdout + stderr)

        self.owner.remove_release(self.release_pin['archive_sha256'])

        help_result = subprocess.run(
            ['make', '--no-print-directory', 'help'],
            cwd=self.checkout,
            capture_output=True,
            text=True,
            timeout=10
        )

        self.assertEqual(0, help_result.returncode, help_result.stderr)
        self.assertEqual('cold-help\n', help_result.stdout)
        self.assertFalse(release.exists())
        self.install(self.checkout)
        pin_path = self.checkout / 'hub/release.json'
        original_pin = pin_path.read_bytes()

        drift_result = subprocess.run(
            ['make', '--no-print-directory', '-j1', 'change-pin', 'mark'],
            cwd=self.checkout,
            capture_output=True,
            text=True,
            timeout=10,
        )

        self.assertNotEqual(0, drift_result.returncode)
        self.assertIn('pin-changed', drift_result.stdout)
        self.assertEqual('9.0.0', json.loads(pin_path.read_text())['version'])
        self.assertIn('pin changed since this command started', drift_result.stderr)
        self.assertFalse((self.checkout / 'must-not-execute').exists())
        pin_path.write_bytes(original_pin)
        (release / 'tools/operator.sh').write_bytes(b'changed installed source\n')

        mark_result = subprocess.run(
            ['make', '--no-print-directory', 'mark'],
            cwd=self.checkout,
            capture_output=True,
            text=True,
            timeout=10
        )

        self.assertNotEqual(0, mark_result.returncode)
        self.assertFalse((self.checkout / 'must-not-execute').exists())
        self.assertIn('tools/operator.sh', mark_result.stderr)
