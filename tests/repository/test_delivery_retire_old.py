"""Exercise old delivery socket retirement without a Docker daemon."""

from tools.container_guard import require_container

require_container()

import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import unittest

from tests.repository.fixtures.hub import issued_hub
from tests.repository.quality.sources import ROOT


class DeliveryRetireOldTests(unittest.TestCase):
    def run_retirement(self, scenario, names):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)

            for source_relative_path in (
                'operations/delivery/retire_old.sh',
                'operations/delivery/deploy.sh',
                'operations/delivery/image_identity.sh',
                'requirements/delivery-release.json',
            ):
                target = root / source_relative_path

                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / source_relative_path, target)

            hub_environment = issued_hub(self, root)
            binary = root / 'bin'

            binary.mkdir()
            engine_script = ROOT / 'tests/repository/fixtures/delivery_retirement_engine.py'

            for port_name in ('docker', 'git'):
                (binary / port_name).symlink_to(engine_script)

            (root / 'volumes').write_text(''.join((name + '\n') for name in names))
            retirement_script = root / 'operations/delivery/retire_old.sh'

            environment = (
                os.environ
                | hub_environment
                | {
                    'PATH': str(binary) + os.pathsep + os.environ['PATH'],
                    'NMR_SELECTED_DOCKER_ENDPOINT': 'unix:///fixture.sock',
                    'PROBE_ROOT': str(root),
                    'PROBE_PROJECT': 'delivery-test',
                    'PROBE_IMAGE': 'sha256:' + 'a' * 64,
                    'PROBE_DIGEST': 'b' * 64,
                    'PROBE_SCENARIO': scenario,
                }
            )

            completed_process = subprocess.run(
                ['bash', str(retirement_script), environment['PROBE_PROJECT'], environment['PROBE_IMAGE']],
                env=environment,
                text=True,
                capture_output=True,
                check=False,
            )

            remaining = (root / 'volumes').read_text().splitlines()
            removed = []

            if (root / 'removed').exists():
                removed = (root / 'removed').read_text().splitlines()

            completed_process.reservation_retained = (root / 'reservation').exists()

            for owned_path in set(
                re.findall(
                    r'/tmp/(?:nmr-provider-tools|nmrnet-docker-client)\.[A-Za-z0-9]{8}(?![A-Za-z0-9])',
                    completed_process.stderr,
                )
            ):
                self.addCleanup(shutil.rmtree, pathlib.Path(owned_path), ignore_errors=True)

            for fact_name in ('image-inspected', 'release-checked', 'reservation-created'):
                admission_fact = root / fact_name

                self.assertTrue(
                    admission_fact.is_file(),
                    msg=f'{admission_fact=} must record admission; {completed_process.stderr=}',
                )

            self.assertEqual(scenario == 'interrupted', completed_process.reservation_retained)

            return (completed_process, remaining, removed)

    def test_removes_only_owned_old_sockets(self):
        (project, digest) = ('delivery-test', 'b' * 64)
        old = [f'{project}-ipc-{digest}', f'{project}-route-{digest}']
        protected = [f'{project}-queue', f'{project}-proxy-socket', f'{project}-outbox-socket']
        (retirement_process, remaining, removed) = self.run_retirement('normal', old + protected)

        self.assertEqual(0, retirement_process.returncode, msg=retirement_process.stderr)
        self.assertEqual(old, removed)
        self.assertEqual(protected, remaining)

    def test_uncertain_ownership_borrowers_and_changes_refuse_before_removal(self):
        name = 'delivery-test-ipc-' + 'b' * 64

        for scenario in ('foreign', 'bad-driver', 'borrowed', 'changed'):
            with self.subTest(scenario=scenario):
                (retirement_process, remaining, removed) = self.run_retirement(scenario, [name])

                self.assertNotEqual(0, retirement_process.returncode)
                self.assertEqual([name], remaining)
                self.assertEqual([], removed)

    def test_later_borrower_prevents_all_removals(self):
        digest = 'b' * 64
        old = [f'delivery-test-ipc-{digest}', f'delivery-test-route-{digest}']
        (retirement_process, remaining, removed) = self.run_retirement('later-borrowed', old)

        self.assertNotEqual(0, retirement_process.returncode)
        self.assertEqual(old, remaining)
        self.assertEqual([], removed)

    def test_interrupted_removal_reports_possible_effect_and_preserves_status(self):
        name = 'delivery-test-ipc-' + 'b' * 64
        (retirement_process, remaining, removed) = self.run_retirement('interrupted', [name])

        self.assertEqual(130, retirement_process.returncode)
        self.assertEqual([], remaining)
        self.assertEqual([name], removed)
        self.assertIn('may already be removed', retirement_process.stderr)
        self.assertIn('including its project reservation', retirement_process.stderr)
        self.assertTrue(retirement_process.reservation_retained)

    def test_malformed_final_inventory_cannot_claim_success(self):
        name = 'delivery-test-ipc-' + 'b' * 64
        (retirement_process, _, _) = self.run_retirement('malformed-final', [name])

        self.assertNotEqual(0, retirement_process.returncode)
        self.assertIn('final volume inventory could not be confirmed', retirement_process.stderr)

    def test_no_old_volumes_is_idempotent(self):
        (retirement_process, remaining, removed) = self.run_retirement('normal', ['delivery-test-queue'])

        self.assertEqual(0, retirement_process.returncode, msg=retirement_process.stderr)
        self.assertEqual(['delivery-test-queue'], remaining)
        self.assertEqual([], removed)
