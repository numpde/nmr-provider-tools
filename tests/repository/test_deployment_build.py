"""Exercise the offline deployment build from Make through the engine boundary."""

from tools.container_guard import require_container

require_container()

import json
import unittest

from hub.work import directory_lease, read_record, write_record
from tests.repository import test_deployment
from tests.repository.fixtures.hub import observe_report_lease


class DeploymentBuildTests(unittest.TestCase):
    """The selection and builds use the checkout's actual Make and command owners."""

    def setUp(self) -> None:
        """Start with one retained image and two missing profiles for three more roles."""
        self.fixture = test_deployment.DeploymentTests('runTest')

        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.fixture.command = ['make', 'build', 'DEPLOYMENT=local', 'DOCKER_CONTEXT=science']

        (self.fixture.root / 'Makefile').write_text(
            'REPOSITORY_ROOT := $(CURDIR)\n'
            'include hub/bootstrap/tools/hub.mk\n'
        )

        self.fixture.add_missing_builds()
        self.capture_declaration()

    def capture_declaration(self) -> None:
        """Expose the fixture's selected declaration as the committed Git blob."""
        declarations = self.fixture.root / 'compose/images.yaml'
        sources = json.loads(self.fixture.environment['TEST_SOURCES'])
        sources['compose/images.yaml'] = declarations.read_text()
        self.fixture.environment['TEST_SOURCES'] = json.dumps(sources)

    def test_conflicting_selections_refuse_before_engine_queries(self) -> None:
        """Explicit deployment and profile selectors are mutually exclusive."""
        self.fixture.command.append('PROFILE=reader')
        refusal = self.fixture.execute()

        self.assertNotEqual(0, refusal.returncode)
        self.assertIn('Cannot build DEPLOYMENT with PROFILE', refusal.stderr)
        self.assertEqual([], self.fixture.commands())

    def test_competing_build_refuses_before_planning_against_a_busy_checkout(self) -> None:
        """A second planner must not borrow the checkout between another build's profiles."""
        retained_runs = set((self.fixture.root / 'tmp').iterdir())

        with directory_lease(self.fixture.root, exclusive=False):
            refusal = self.fixture.execute()

        self.assertNotEqual(0, refusal.returncode)
        self.assertIn('exclusive checkout lease', refusal.stderr)
        self.assertEqual(retained_runs, set((self.fixture.root / 'tmp').iterdir()))
        self.assertEqual([], self.fixture.commands())

    def test_profile_publication_does_not_expose_the_remaining_plan_to_a_second_builder(self) -> None:
        """Try a competing lock just before each acquisition between profiles."""
        (self.fixture.root / 'bin/flock').symlink_to(test_deployment.ROOT / 'tests/repository/fixtures/deployment_engine.py')
        report_lock = observe_report_lease(self.fixture.environment)
        result = self.fixture.execute()

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual({'busy'}, set((self.fixture.root / 'contender').read_text().splitlines()))
        (*handoffs, final_report) = report_lock.read_text().splitlines()

        self.assertEqual({'1'}, set(handoffs))
        self.assertEqual('0', final_report)
        self.assertEqual(['reader', 'worker'], self.built_profiles())
        retirements = (self.fixture.root / 'tmp').glob('*_retire/retirement.json')

        self.assertEqual(['success', 'success'], [read_record(receipt)['outcome'] for receipt in retirements])

    def test_inventory_failure_and_drift_cannot_authorize_a_build(self) -> None:
        """Refuse uncertain observations and changed inputs before Bake can mutate the engine."""
        rendered = self.fixture.root / 'rendered.json'
        initial_configuration = rendered.read_bytes()

        for (failure, diagnostic) in (
            ('inventory', 'Image inventory unavailable'),
            ('invalid-id', 'Cannot admit image identity'),
            ('config-drift', 'changed during the build'),
            ('declaration-drift', 'Selected source differs from commit: compose/images.yaml'),
        ):
            with self.subTest(failure=failure):
                rendered.write_bytes(initial_configuration)
                refusal = self.fixture.execute(TEST_FAILURE=failure)

                self.assertNotEqual(0, refusal.returncode)
                self.assertIn(diagnostic, refusal.stderr)
                self.assertEqual([], self.built_profiles())

    def test_missing_package_environment_requests_a_pool_before_any_build(self) -> None:
        """A later packaged profile must not leave earlier images half prepared for lack of a pool."""
        declarations = self.fixture.root / 'compose/images.yaml'
        targets = read_record(declarations)

        targets['x-build-targets']['worker']['x-package'] = {
            'project': '../pyproject.toml',
            'base': 'sha256:' + 'a' * 64,
        }

        write_record(declarations, targets)
        self.capture_declaration()
        refusal = self.fixture.execute()

        self.assertNotEqual(0, refusal.returncode)
        self.assertIn('Supply WHEELHOUSE=', refusal.stderr)
        self.assertEqual([], self.built_profiles())

        self.fixture.command.append('WHEELHOUSE=missing-pool')
        refusal = self.fixture.execute()

        self.assertNotEqual(0, refusal.returncode)
        self.assertIn('Cannot open missing-pool', refusal.stderr)
        self.assertEqual([], self.built_profiles())

    def test_stop_during_retirement_preserves_the_first_build_without_starting_the_next(self) -> None:
        """Deliver SIGTERM after image publication, while automatic retirement owns the engine."""
        cancelled = self.fixture.execute(TEST_FAILURE='cancel-after-reader')

        self.assertTrue((self.fixture.root / 'cancelled').exists(), cancelled.stderr)
        self.assertNotEqual(0, cancelled.returncode, cancelled.stderr)
        self.assertEqual(['reader'], self.built_profiles())
        self.fixture.reset_commands()
        retry = self.fixture.execute()

        self.assertEqual(0, retry.returncode, retry.stderr)
        self.assertEqual(['worker'], self.built_profiles())

    def test_missing_engine_output_blocks_success_after_the_last_build(self) -> None:
        """Automatic retirement can discover an absent image before final verification."""
        refusal = self.fixture.execute(TEST_FAILURE='lost-image')

        self.assertNotEqual(0, refusal.returncode)
        self.assertIn('still lacks current images for worker', refusal.stderr)
        self.assertEqual(['reader', 'worker'], self.built_profiles())
        evidence = next((self.fixture.root / 'tmp').glob('*_inspection.failed/deployment.json'))

        self.assertIn(str(evidence), refusal.stderr)
        self.assertIn('released or retired evidence', read_record(evidence)['missing']['worker'])

    def test_retry_builds_only_the_remaining_profile_then_warm_build_has_no_effects(self) -> None:
        """Exercise failure, retry, warm reuse and loss after automatic retirement."""
        failed = self.fixture.execute(TEST_REJECT_TARGET='worker')

        self.assertNotEqual(0, failed.returncode)
        self.assertIn('Bake rejected worker', failed.stderr)
        self.assertEqual(['reader'], self.built_profiles())
        plan = next((self.fixture.root / 'tmp').glob('*_inspection/deployment.json'))

        self.assertEqual({'reader', 'worker'}, set(read_record(plan)['missing']))
        self.assertEqual({'provider': self.fixture.published_image}, read_record(plan)['matched'])

        for expected in (['worker'], []):
            self.fixture.reset_commands()
            result = self.fixture.execute()

            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual(expected, self.built_profiles())

        (self.fixture.root / 'reader.built').unlink()
        self.fixture.reset_commands()
        result = self.fixture.execute()

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(['reader'], self.built_profiles())
        inspections = sorted((self.fixture.root / 'tmp').glob('*_inspection/deployment.json'))

        self.assertIn('absent from the selected engine', read_record(inspections[-2])['missing']['reader'])

    def built_profiles(self) -> list[str]:
        """Count actual build effects separately from read-only Bake projections."""
        builds = []

        for command in self.fixture.commands():
            self.assertFalse(set(command) & {'pull', 'stop', 'up', 'down', 'create'})

            if '--metadata-file' in command:
                self.assertIn('*.pull=false', command)
                self.assertIn('*.network=none', command)
                builds.append(command[command.index('-f') + 2])

        return builds
