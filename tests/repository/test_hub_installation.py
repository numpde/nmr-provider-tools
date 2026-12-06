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
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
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
        """TERM before native trap installation preserves a known failed setup."""
        ready = self.root / 'scratch-ready'
        release_gate = self.root / 'scratch-release'

        program = r'''set -euo pipefail
mktemp() {
    local allocated
    if [[ $# == 2 && $1 == -d && $2 == /tmp/nmrnet-inference-native.XXXXXXXX ]]; then
        printf 'ready\n' > "$HUB_TEST_READY"
        while [[ ! -e $HUB_TEST_RELEASE ]]; do sleep 0.01; done
    fi
    allocated=$(command mktemp "$@") || return "$?"
    printf '%s\n' "$allocated" > "$HUB_TEST_READY"
    printf '%s\n' "$allocated"
}
export -f mktemp
exec bash "$@"
'''

        with subprocess.Popen(
            [
                'bash',
                '-c',
                program,
                'bash',
                str(self.issued_source / 'acquisition_tool/maintain_source.sh'),
                'setup-import',
                '--root',
                str(self.checkout),
                '--archive',
                str(self.archive),
            ],
            env=os.environ | {'HUB_TEST_READY': str(ready), 'HUB_TEST_RELEASE': str(release_gate)},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ) as setup:
            try:
                deadline = time.monotonic() + 5

                while not ready.exists() and (time.monotonic() < deadline):
                    self.assertIsNone(setup.poll())
                    time.sleep(0.01)

                self.assertEqual('ready\n', ready.read_text())
                os.kill(setup.pid, signal.SIGTERM)
            finally:
                release_gate.touch()

                try:
                    (stdout, stderr) = setup.communicate(timeout=10)
                finally:
                    if setup.poll() is None:
                        setup.kill()
                        setup.communicate(timeout=5)

            self.assertEqual(143, setup.returncode, stdout + stderr)

        host = self.data_home / 'hub'

        self.assertFalse((host / 'releases' / self.release_pin['archive_sha256']).exists())
        records = list((host / 'tmp').glob('*_setup*'))

        self.assertEqual(1, len(records))
        record = records[0]

        self.assertTrue(record.name.endswith('.failed'))
        facts = json.loads((record / 'result.json').read_text())

        self.assertEqual(143, facts['exit_status'])
        self.assertEqual('failure', facts['outcome'])
        self.assertNotIn('release', facts)
        self.assertFalse((record / 'inputs/release').exists())
        self.assertEqual(self.release_pin, json.loads((record / 'inputs/release.json').read_text()))
        self.assertEqual(self.archive.read_bytes(), (record / 'inputs/release.tar.gz').read_bytes())
        scratch = Path(ready.read_text().strip())

        self.assertEqual(Path('/tmp'), scratch.parent)
        self.assertTrue(scratch.name.startswith('nmrnet-inference-native.'))

        if scratch.exists():
            self.assertEqual([], list(scratch.iterdir()))
            scratch.rmdir()

    def test_generated_make_frontdoor_keeps_cold_help_and_verified_borrowing(self) -> None:
        """One cold fragment owns help and leases ordinary recipes before evaluation."""
        self.install(self.checkout)
        self.owner.refresh_bootstrap(self.checkout)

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

        release = self.data_home / 'hub/releases' / self.release_pin['archive_sha256']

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
