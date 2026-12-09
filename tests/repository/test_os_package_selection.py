"""Native APT selects exact archives while failed refreshes preserve usable cache."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tools.container_guard import require_container

require_container()


class OsPackageSelectionTests(unittest.TestCase):
    """Exercise the acquisition and offline-capture CLIs against local HTTP APT."""

    def setUp(self) -> None:
        """Own a disposable repository, cache and loopback-only package server."""
        self.fixture_root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='os-selection-')))
        self.package_repository = self.fixture_root / 'repository'
        self.pool = self.fixture_root / 'pool'
        self.operation = self.fixture_root / 'operation'
        self.downloads = self.fixture_root / 'downloads'
        self.package_records: dict[Path, str] = {}

        for fixture_directory in (
            self.package_repository / 'pool',
            self.pool,
            self.downloads,
            self.operation / 'inputs',
        ):
            fixture_directory.mkdir(parents=True)

        (self.operation / 'inputs/os-pool.txt').write_text(str(self.pool) + '\n')
        self.archive_requests: list[str] = []

        archive_requests = self.archive_requests

        class PackageHandler(SimpleHTTPRequestHandler):
            """Serve synthetic package bytes and observe whether APT reuses cache."""

            def do_GET(self) -> None:
                archive_requests.append(self.path)
                super().do_GET()

            def log_message(self, _format: str, *_log_arguments: object) -> None:
                pass

        package_server = self.enterContext(
            ThreadingHTTPServer(('127.0.0.1', 0), partial(PackageHandler, directory=str(self.package_repository)))
        )

        server_thread = threading.Thread(target=package_server.serve_forever, daemon=True)

        server_thread.start()

        def stop_server() -> None:
            package_server.shutdown()
            server_thread.join()

        self.addCleanup(stop_server)
        sources_list = self.fixture_root / 'sources.list'

        sources_list.write_text(f'deb [trusted=yes] http://127.0.0.1:{package_server.server_port}/ ./\n')

        status_file = self.fixture_root / 'status'

        status_file.touch()

        apt_configuration = self.fixture_root / 'apt.conf'

        apt_configuration.write_text(
            f'Dir::Etc::main "/dev/null";\n'
            f'Dir::Etc::parts "-";\n'
            f'Dir::Etc::sourcelist "{sources_list}";\n'
            f'Dir::Etc::sourceparts "-";\n'
            f'Dir::State::status "{status_file}";\n'
            f'Dir::Cache::pkgcache "";\n'
            f'Dir::Cache::srcpkgcache "";\n'
            f'Acquire::Languages "none";\n'
        )

        self.worker_environment = os.environ | {
            'APT_CONFIG': str(apt_configuration),
            'http_proxy': '',
            'https_proxy': '',
        }

    def build_package(
        self,
        *,
        package_name: str,
        package_version: str,
        dependency_constraint: str | None = None
    ) -> Path:
        """Build the same declared metadata into a real .deb and the APT index."""
        package_root = self.fixture_root / f'{package_name}-{package_version}'
        control_directory = package_root / 'DEBIAN'

        control_directory.mkdir(parents=True)

        control_text = (
            f'Package: {package_name}\n'
            f'Version: {package_version}\n'
            f'Architecture: all\n'
            f'Maintainer: Fixture <fixture@example.invalid>\n'
            + (f'Depends: {dependency_constraint}\n' if dependency_constraint else '')
            + 'Description: disposable archive-selection fixture\n'
        )

        (control_directory / 'control').write_text(control_text)

        package_archive = self.package_repository / 'pool' / f'{package_name}_{package_version}_all.deb'

        subprocess.run(  # ruffer: ignore[ruff-S603] -- Fixed builder and synthetic package paths.
            ['/usr/bin/dpkg-deb', '--root-owner-group', '--build', str(package_root), str(package_archive)],
            check=True,
            capture_output=True,
        )

        archive_bytes = package_archive.read_bytes()

        self.package_records[package_archive] = (
            control_text
            + f'Filename: pool/{package_archive.name}\n'
            + f'Size: {len(archive_bytes)}\n'
            + f'SHA256: {hashlib.sha256(archive_bytes).hexdigest()}\n'
        )

        return package_archive

    def write_index(self, archives: tuple[Path, ...]) -> None:
        """Change repository intent without altering an already-published cache."""

        (self.package_repository / 'Packages').write_text(
            '\n'.join(
                self.package_records[package_archive]
                for package_archive in archives
            )
        )

    def invoke_owner(self, *owner_arguments: str) -> subprocess.CompletedProcess[str]:
        """Run the production CLI, retaining expected failures for assertions."""
        checkout_root = Path(__file__).resolve().parents[2]

        return subprocess.run(  # ruffer: ignore[ruff-S603] -- Fixed CLI and synthetic fixture arguments.
            [sys.executable, '-B', str(checkout_root / 'host/hub/image_build.py'), *owner_arguments],
            env=self.worker_environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=30,
            check=False,
        )

    def pool_blobs(self) -> dict[str, str]:
        """Observe all archive bytes so failure cannot silently replace prior data."""

        return {
            package_archive.name: hashlib.sha256(package_archive.read_bytes()).hexdigest()
            for package_archive in self.pool.glob('*.deb')
        }

    def test_current_apt_closure_reuses_cache_and_failed_refresh_preserves_it(self) -> None:
        """A dependency update excludes stale archives while reusing a missing upstream copy."""

        application_archive = self.build_package(
            package_name='probe-app',
            package_version='1.0',
            dependency_constraint='probe-dep (>= 1)'
        )

        dependency_one = self.build_package(package_name='probe-dep', package_version='1.0')
        dependency_two = self.build_package(package_name='probe-dep', package_version='2.0')
        dependency_three = self.build_package(package_name='probe-dep', package_version='3.0')
        unrelated = self.build_package(package_name='probe-unrelated', package_version='1.0')

        self.write_index((application_archive, dependency_one, dependency_two, unrelated))

        for old_archive in (application_archive, dependency_one, unrelated):
            shutil.copyfile(old_archive, self.pool / old_archive.name)

        selection_path = self.pool / 'selection.json'

        selection_path.write_text(json.dumps(self.pool_blobs()))

        previous_selection = selection_path.read_bytes()
        previous_blobs = self.pool_blobs()

        application_archive.unlink()

        acquired = self.invoke_owner('os-acquire', str(self.pool), str(self.downloads), 'probe-app=1.0')

        self.assertEqual(0, acquired.returncode, acquired.stdout)
        self.assertEqual(previous_selection, selection_path.read_bytes())
        self.assertEqual(previous_blobs, self.pool_blobs())

        self.assertEqual(
            {application_archive.name, dependency_two.name},
            {
                package_archive.name
                for package_archive in self.downloads.glob('*.deb')
            },
        )

        self.assertNotIn('/pool/' + application_archive.name, self.archive_requests)
        self.assertIn('/pool/' + dependency_two.name, self.archive_requests)

        publication_result = self.invoke_owner('os-publish', str(self.operation), str(self.downloads))

        self.assertEqual(0, publication_result.returncode, publication_result.stdout)

        expected_digests = {
            hashlib.sha256((self.pool / application_archive.name).read_bytes()).hexdigest(),
            hashlib.sha256(dependency_two.read_bytes()).hexdigest(),
        }

        expected_cached_archives = {(archive_digest + '.deb'): archive_digest for archive_digest in expected_digests}

        self.assertEqual(expected_cached_archives, json.loads(selection_path.read_text()))

        future_build = self.fixture_root / 'future-build'

        (future_build / 'inputs').mkdir(parents=True)
        (future_build / 'inputs/os-pool.txt').write_text(str(self.pool) + '\n')

        capture_result = self.invoke_owner('os-capture', str(future_build))

        self.assertEqual(0, capture_result.returncode, capture_result.stdout)

        self.assertEqual(
            expected_cached_archives,
            {
                package_archive.name: hashlib.sha256(package_archive.read_bytes()).hexdigest()
                for package_archive in (future_build / 'inputs/os_packages').glob('*.deb')
            },
        )

        self.write_index((application_archive, dependency_one, dependency_two, dependency_three, unrelated))
        dependency_three.unlink()

        previous_selection = selection_path.read_bytes()
        previous_blobs = self.pool_blobs()
        failed_downloads = self.fixture_root / 'failed-downloads'

        failed_downloads.mkdir()

        acquisition_failure = self.invoke_owner('os-acquire', str(self.pool), str(failed_downloads), 'probe-app=1.0')

        self.assertNotEqual(0, acquisition_failure.returncode, acquisition_failure.stdout)
        self.assertIn('/pool/' + dependency_three.name, self.archive_requests)
        self.assertIn('404', acquisition_failure.stdout)
        self.assertEqual(previous_selection, selection_path.read_bytes())
        self.assertEqual(previous_blobs, self.pool_blobs())

        sys.stdout.write('EXPECTED REJECTION: unavailable selected APT archive preserves the published cache.\n')
