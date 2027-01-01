"""Completed build outputs inform menus; retained dependencies survive cleanup."""

import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from hub import image_build, work


class RunLifecycleTests(unittest.TestCase):
    """Exercise durable operation records, output selection, and retention."""

    def test_standalone_image_publication_respects_checkout_leases(self) -> None:
        """A metadata-only CLI cannot replace current selection during a borrower."""
        (consumer_root, cli_script, cli_environment) = self.cli_repository()

        build_run = work.allocate_run(
            consumer_root,
            'build',
            {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []},
            'images.json',
        )

        receipt = build_run / 'inputs/image.id'

        receipt.write_text('sha256:' + 'a' * 64 + '\n')
        publication_arguments = ('publish', str(build_run), '--image-id-file', str(receipt), '--tag', 'provider:local')

        for exclusive in (False, True):
            with self.subTest(exclusive=exclusive), work.directory_lease(consumer_root, exclusive=exclusive):
                refused = self.run_cli(cli_script, cli_environment, *publication_arguments, require_success=False)

                self.assertNotEqual(0, refused.returncode)
                self.assertIn('conflicting lease', refused.stderr)
                self.assertTrue(build_run.is_dir())
                self.assertFalse((build_run / 'images.json').exists())
                self.assertEqual([], work.recent_profiles(consumer_root))

        published = self.run_cli(cli_script, cli_environment, *publication_arguments)

        self.assertEqual('', published.stdout)
        self.assertFalse(build_run.exists())
        self.assertEqual(['provider'], work.recent_profiles(consumer_root))

    def test_unfinished_engine_operation_refuses_image_cleanup_regardless_of_iid(self) -> None:
        """An unfinished operation blocks image retirement even when its IID receipt is absent or readable."""
        engine_endpoint = 'unix:///selected.sock'

        for (operation_name, receipt_state) in (
            ('build', 'missing'),
            ('build', 'complete'),
            ('acquire', 'partial'),
            ('lock', 'fifo'),
        ):
            with self.subTest(operation_name=operation_name, receipt=receipt_state):
                unfinished_run = work.allocate_run(
                    self.root,
                    operation_name,
                    {'profile': 'provider', 'engine': engine_endpoint, 'dependencies': []},
                    'output.json',
                )

                receipt = unfinished_run / 'inputs/image.id'

                match receipt_state:
                    case 'complete':
                        receipt.write_text('sha256:' + 'a' * 64 + '\n')
                    case 'partial':
                        receipt.write_text('sha256:')
                    case 'fifo':
                        os.mkfifo(receipt, 0o600)

                with self.assertRaises(RuntimeError) as retirement_refusal:
                    work.require_settled_engine_runs(self.root, engine_endpoint)

                self.assertEqual(
                    f'Cannot retire images on {engine_endpoint!r}: {unfinished_run} is unfinished',
                    str(retirement_refusal.exception),
                )

                self.assertTrue(unfinished_run.is_dir())
                work.complete_run(self.root, unfinished_run, {'exit_status': 23}, 'failure')
                work.require_settled_engine_runs(self.root, engine_endpoint)
                self.now += timedelta(seconds=1)

    def test_foreign_engine_does_not_block_but_unknown_legacy_engine_does(self) -> None:
        """A different engine endpoint does not block retirement, while unknown legacy ownership does."""
        selected_engine = 'unix:///selected.sock'

        work.allocate_run(
            self.root,
            'build',
            {'profile': 'provider', 'engine': 'unix:///other.sock', 'dependencies': []},
            'images.json',
        )

        work.require_settled_engine_runs(self.root, selected_engine)
        self.now += timedelta(seconds=1)

        unknown_engine_run = work.allocate_run(
            self.root,
            'build',
            {'profile': 'provider', 'engine': None, 'dependencies': []},
            'images.json'
        )

        with self.assertRaisesRegex(RuntimeError, str(unknown_engine_run)):
            work.require_settled_engine_runs(self.root, selected_engine)

    def test_lost_request_refuses_retirement_without_reinterpreting_the_run(self) -> None:
        """A missing request prevents retirement from guessing which engine owns the run."""
        engine_endpoint = 'unix:///selected.sock'

        unfinished_run = work.allocate_run(
            self.root,
            'build',
            {'profile': 'provider', 'engine': engine_endpoint, 'dependencies': []},
            'images.json'
        )

        (unfinished_run / 'inputs/request.json').unlink()

        with self.assertRaises(FileNotFoundError):
            work.require_settled_engine_runs(self.root, engine_endpoint)

        self.assertTrue(unfinished_run.is_dir())

    def setUp(self) -> None:
        """Create a temporary run root and deterministic UTC clock."""
        run_root_name = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(run_root_name)
        self.now = datetime(2026, 12, 2, tzinfo=UTC)

        clock = self.enterContext(patch('hub.work.datetime', wraps=datetime))
        clock.now.side_effect = lambda _zone: self.now

    def publish(
        self,
        profile_name: str = 'provider',
        dependency_names: tuple[str, ...] = (),
        image_id: str | None = None,
    ) -> Path:
        """Create and publish one build using a validated builder receipt."""

        build_request = {
            'profile': profile_name,
            'engine': 'unix:///fixture.sock',
            'dependencies': list(dependency_names),
        }

        build_run = work.allocate_run(self.root, 'build', build_request, 'images.json')

        (build_run / 'inputs/payload').write_text('captured build input')
        (build_run / 'logs/build.log').write_text('build output')
        receipt = build_run / 'inputs/image.id'

        receipt.write_text((image_id or ('sha256:' + 'a' * 64)) + '\n')
        work.publish_images(self.root, build_run, receipt, [profile_name + ':fixture'])
        self.now += timedelta(seconds=1)

        return build_run.with_name(build_run.name.removesuffix('.in-progress'))

    def test_retired_legacy_build_inputs_require_absence_and_no_incoming_dependencies(self) -> None:
        """Old captures can retire while current and borrowed inputs remain intact."""

        for (index, (images_retired, borrower_state)) in enumerate(
            ((False, None), (True, None), (True, 'unfinished'), (True, 'success'), (True, 'failure')),
            start=1,
        ):
            with self.subTest(images_retired=images_retired, borrower_state=borrower_state):
                legacy_build = self.publish(f'legacy-{index}', image_id=f'sha256:{index:064x}')
                producer_output = legacy_build / 'outputs/source'

                producer_output.mkdir(parents=True)
                (producer_output / 'science.txt').write_text('retained producer output')

                if borrower_state is not None:
                    borrower = work.allocate_run(
                        self.root,
                        'prepare',
                        {
                            'profile': f'consumer-{index}',
                            'engine': 'unix:///fixture.sock',
                            'dependencies': [legacy_build.name],
                        },
                        'result.json',
                    )

                    if borrower_state != 'unfinished':
                        work.complete_run(self.root, borrower, {}, borrower_state)

                image_facts = work.read_record(legacy_build / 'images.json')

                work.write_record(legacy_build / 'images.json', image_facts | {'images_retired': images_retired})
                work.clean_runs(self.root)

                self.assertEqual('retained producer output', (producer_output / 'science.txt').read_text())
                self.assertEqual('build output', (legacy_build / 'logs/build.log').read_text())
                remaining_inputs = {input_path.name for input_path in (legacy_build / 'inputs').iterdir()}

                if images_retired and (borrower_state is None):
                    self.assertEqual({'request.json'}, remaining_inputs)
                    self.assertIs(True, work.read_record(legacy_build / 'images.json')['inputs_released'])
                else:
                    self.assertIn('payload', remaining_inputs)

    def test_date_ordered_successes_supply_actual_output_suggestions(self) -> None:
        """Successful builds supply menu suggestions in most-recent completion order."""
        first_build = self.publish()
        second_build = self.publish('worker-cpu')

        self.assertRegex(first_build.name, r'^20261202-000000-000000_build$')
        self.assertLess(first_build.name, second_build.name)
        self.assertEqual('success', work.read_record(second_build / 'images.json')['outcome'])
        self.assertEqual(['worker-cpu', 'provider'], work.recent_profiles(self.root))

    def _captured_build(self, *, environment_only: bool = False) -> Path:
        """Create selector evidence and disposable copies for one pending build."""
        self.now += timedelta(seconds=1)

        build_run = work.allocate_run(
            self.root,
            'build',
            {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []},
            'images.json',
        )

        for selector_name in ('compose.json', 'sources.json', 'target.json', 'bake.json'):
            work.write_record(build_run / 'inputs' / selector_name, {})

        work.write_record(build_run / 'inputs/package.json', {'os-packages': 'os-packages.lock'})
        work.write_record(build_run / 'inputs/base-observed', {'os': 'linux', 'architecture': 'amd64'})
        (build_run / 'inputs/os-packages.lock').write_text('example=1\n')
        (build_run / 'inputs/image.id').write_text('sha256:' + 'a' * 64 + '\n')

        if environment_only:
            (build_run / 'inputs/target.json').unlink()
            (build_run / 'inputs/environment-only').touch()
            work.write_record(build_run / 'inputs/checked.json', {'artifact_entries': []})
            work.write_record(build_run / 'inputs/wheelhouse.lock', {'packages': []})

        for payload_name in ('wheels', 'source-capture', 'hub'):
            payload_directory = build_run / 'inputs' / payload_name

            payload_directory.mkdir()
            (payload_directory / 'captured').write_bytes(b'disposable copy')

        (build_run / 'outputs').mkdir()
        (build_run / 'outputs/producer-data').write_text('published output')

        return build_run

    def test_successful_build_releases_copies_without_releasing_selection(self) -> None:
        """Current builds keep their selector facts and published outputs, not wheel copies."""
        build_run = self._captured_build()

        work.publish_images(self.root, build_run, build_run / 'inputs/image.id', ['provider:fixture'])
        published = build_run.with_name(build_run.name.removesuffix('.in-progress'))

        self.assertFalse((published / 'inputs/wheels').exists())
        self.assertFalse((published / 'inputs/source-capture').exists())
        self.assertFalse((published / 'inputs/hub').exists())
        self.assertTrue((published / 'inputs/compose.json').is_file())
        self.assertTrue((published / 'inputs/os-packages.lock').is_file())
        self.assertTrue((published / 'inputs/base-observed').is_file())
        self.assertEqual('published output', (published / 'outputs/producer-data').read_text())
        self.assertNotIn('inputs_released', work.read_record(published / 'images.json'))

        self.assertEqual(
            published / 'images.json',
            work.latest_output(self.root, 'build', 'unix:///fixture.sock', 'provider')[0]
        )

    def test_incoming_dependency_protects_captured_inputs_until_released(self) -> None:
        """A borrow can name inputs, for both live and completed consumer records."""

        for borrower_state in (None, 'success', 'failure'):
            with self.subTest(borrower_state=borrower_state):
                producer = self._captured_build()

                # Resume from the real publication-before-cleanup interruption point.
                with patch.object(work, 'clean_runs'):
                    work.publish_images(self.root, producer, producer / 'inputs/image.id', ['provider:fixture'])

                published = producer.with_name(producer.name.removesuffix('.in-progress'))

                borrower = work.allocate_run(
                    self.root,
                    'prepare',
                    {'engine': 'unix:///fixture.sock', 'profile': 'consumer', 'dependencies': [published.name]},
                    'result.json',
                )

                if borrower_state is not None:
                    borrower = work.complete_run(self.root, borrower, {}, borrower_state)

                work.clean_runs(self.root)
                captured_payload = published / 'inputs/wheels/captured'

                self.assertEqual(b'disposable copy', captured_payload.read_bytes())
                request_path = borrower / 'inputs/request.json'

                work.write_record(request_path, work.read_record(request_path) | {'dependencies': []})
                work.clean_runs(self.root)

                self.assertFalse(captured_payload.exists())

    def test_resume_requires_retirement_and_retained_files(self) -> None:
        """A resumable run supplies actual files before the consumer moves its copy."""
        archive_request = {'profile': 'archive.zip', 'engine': 'unix:///fixture.sock', 'dependencies': []}
        interrupted = work.allocate_run(self.root, 'archive-download', archive_request, 'result.json')
        self.now += timedelta(seconds=1)
        resume_run = work.allocate_run(self.root, 'archive-download', archive_request, 'result.json')
        downloads = interrupted / 'outputs/download'
        receipt = interrupted / 'logs/acquisition.retired'

        downloads.mkdir(parents=True)

        resume = [
            'snapshot-run',
            str(self.root),
            str(resume_run),
            interrupted.name,
            'archive-download',
            archive_request['profile'],
            archive_request['engine'],
            'logs/acquisition.retired',
            'outputs/download',
            'partial',
            '--all-files',
        ]

        receipt.write_bytes(b'retired\n' + b'extra')

        with self.assertRaisesRegex(ValueError, 'retirement'):
            image_build.main(resume)

        receipt.write_bytes(b'retired\n')

        with self.assertRaisesRegex(ValueError, 'no files'):
            image_build.main(resume)

        (downloads / 'archive.zip.part').write_bytes(b'partial')

        with self.assertRaisesRegex(ValueError, 'no files'):
            image_build.main(resume[:-1])

        self.assertFalse((resume_run / 'inputs/partial.source.json').exists())
        image_build.main(resume)

        self.assertEqual(b'partial', (resume_run / 'inputs/partial/archive.zip.part').read_bytes())

    def test_environment_compaction_preserves_the_sdk_snapshot_contract(self) -> None:
        """Prepared environments release payloads while their real snapshot port still works."""
        build_run = self._captured_build(environment_only=True)

        work.publish_images(self.root, build_run, build_run / 'inputs/image.id', ['provider:fixture'])
        published = build_run.with_name(build_run.name.removesuffix('.in-progress'))

        consumer = work.allocate_run(
            self.root,
            'sdk-build',
            {'profile': 'provider-core', 'engine': 'unix:///fixture.sock', 'dependencies': []},
            'result.json',
        )

        snapshot_members = ['checked.json', 'package.json', 'wheelhouse.lock', 'image.id']

        image_build.snapshot_output(
            repository_root=self.root,
            operation_run=consumer,
            source_operation='build',
            source_profile='provider',
            engine_endpoint='unix:///fixture.sock',
            source_subdirectory='inputs',
            destination_subdirectory='environment',
            member_names=snapshot_members,
        )

        for member_name in snapshot_members:
            self.assertEqual(
                (published / 'inputs' / member_name).read_bytes(),
                (consumer / 'inputs/environment' / member_name).read_bytes(),
            )

        for payload_name in ('wheels', 'source-capture', 'hub'):
            self.assertFalse((published / 'inputs' / payload_name).exists())

    def test_successful_test_releases_capture_but_keeps_result_and_image_ownership(self) -> None:
        """Current and historical test lanes share one success-only retention policy."""
        image_id = 'sha256:' + 'b' * 64

        for operation_name in ('test', 'sdk-unit', 'sdk-native', 'sdk-contract', 'sdk-integration', 'sdk-fuzz'):
            with self.subTest(operation_name=operation_name):
                self.now += timedelta(seconds=1)

                test_run = work.allocate_run(
                    self.root,
                    operation_name,
                    {
                        'profile': 'provider-core',
                        'engine': 'unix:///fixture.sock',
                        'dependencies': [],
                        'temporary_images': [{'id': image_id, 'tag': None}],
                    },
                    'tests.json',
                )

                (test_run / 'inputs/repository').mkdir()
                (test_run / 'inputs/repository/test.py').write_text('captured suite')
                (test_run / 'logs/test.log').write_text('retained test evidence')
                published = work.complete_run(self.root, test_run, {'source_sha256': 'c' * 64}, 'success')

                work.clean_runs(self.root)

                self.assertEqual(['request.json'], sorted(path.name for path in (published / 'inputs').iterdir()))
                self.assertEqual('c' * 64, work.read_record(published / 'tests.json')['source_sha256'])
                self.assertEqual('retained test evidence', (published / 'logs/test.log').read_text())
                retained = work.run_snapshot(self.root / 'tmp')[0][published.name]

                self.assertEqual({('unix:///fixture.sock', image_id, None)}, work.unretired_image_facts(retained))

    def test_success_releases_only_settled_tool_and_selection_copies(self) -> None:
        """Keep selection evidence without retaining another source tree per profile."""
        pin = {'version': '1.2.3', 'archive_sha256': 'a' * 64, 'manifest_sha256': 'b' * 64}

        for (operation_name, profile, output_name, outcome, compact) in (
            ('inspection', 'production/status', 'deployment.json', 'success', True),
            ('inspection', 'production/qualify', 'deployment.json', 'success', True),
            ('deployment', 'production/up', 'deployment.json', 'success', True),
            ('deployment', 'production/down', 'deployment.json', 'success', True),
            ('image-acquire', 'declared-images', 'images.json', 'success', True),
            ('lock', 'worker', 'result.json', 'success', True),
            ('lock-apply', 'worker', 'result.json', 'success', True),
            ('prepare', 'worker', 'result.json', 'success', True),
            ('acquire', 'worker', 'result.json', 'success', True),
            ('check', 'worker', 'result.json', 'success', True),
            ('tool', 'worker', 'result.json', 'success', True),
            ('lock', 'worker', 'result.json', 'failure', False),
            ('check', 'worker', 'result.json', None, False),
            ('release-prepare', 'provider-core', 'result.json', 'success', False),
            ('deployment', 'production/up', 'result.json', 'success', False),
            ('deployment', 'production/up', 'deployment.json', 'failure', False),
            ('deployment', 'production/up', 'deployment.json', None, False),
            ('retire', 'images', 'retirement.json', 'success', True),
            ('cache-gc', 'engine', 'result.json', 'success', True),
            ('retire', 'delivery', 'result.json', 'success', False),
            ('inspection', 'production/status', 'deployment.json', 'failure', False),
            ('cache-gc', 'engine', 'result.json', None, False),
        ):
            with self.subTest(operation_name=operation_name, profile=profile, outcome=outcome):
                self.now += timedelta(seconds=1)
                request = {'profile': profile, 'engine': 'unix:///fixture.sock', 'dependencies': [], 'hub': pin}
                run = work.allocate_run(self.root, operation_name, request, output_name)

                (run / 'inputs/hub').mkdir()
                (run / 'inputs/hub/tool').write_text('runtime copy')
                (run / 'inputs/wheelhouse.pyz').write_bytes(b'unexpected executable')
                work.write_record(run / 'inputs/tool.json', {'sha256': 'c' * 64})
                selection_directory = run / 'inputs/image-selection'

                for profile_name in ('provider', 'worker'):
                    (selection_directory / profile_name / 'source-capture').mkdir(parents=True)
                    (selection_directory / profile_name / 'source-capture/source').write_text('build context')

                for decision_file in ('target.json', 'services.json', 'deployment.json'):
                    (selection_directory / decision_file).write_text('{}')

                (run / 'inputs/other/source-capture').mkdir(parents=True)
                (selection_directory / 'linked').symlink_to('../other', target_is_directory=True)
                (run / 'inputs/observation').write_text('engine evidence')
                (run / 'logs/operation.log').write_text('diagnostics')
                retained = run if outcome is None else work.complete_run(self.root, run, {}, outcome)

                work.clean_runs(self.root)
                self.assertEqual(not compact, (retained / 'inputs/hub').exists())
                self.assertEqual(b'unexpected executable', (retained / 'inputs/wheelhouse.pyz').read_bytes())
                selection_directory = retained / 'inputs/image-selection'
                sources_released = (output_name == 'deployment.json') and (outcome == 'success')

                for profile_name in ('provider', 'worker'):
                    self.assertEqual(not sources_released, (selection_directory / profile_name / 'source-capture').exists())

                for decision_file in ('target.json', 'services.json', 'deployment.json'):
                    self.assertEqual('{}', (selection_directory / decision_file).read_text())

                self.assertTrue((retained / 'inputs/other/source-capture').is_dir())
                self.assertEqual(pin, work.read_record(retained / 'inputs/request.json')['hub'])
                self.assertEqual('engine evidence', (retained / 'inputs/observation').read_text())
                self.assertEqual('diagnostics', (retained / 'logs/operation.log').read_text())

    def test_interrupted_inspection_cleanup_respects_a_new_borrower_on_retry(self) -> None:
        """Publication survives a partial removal and every sweep rechecks dependencies."""

        inspection = work.allocate_run(
            self.root,
            'inspection',
            {
                'profile': 'production/status',
                'engine': 'unix:///fixture.sock',
                'dependencies': [],
                'hub': {'version': '1.2.3', 'archive_sha256': 'a' * 64, 'manifest_sha256': 'b' * 64},
            },
            'deployment.json',
        )

        (inspection / 'inputs/hub').mkdir()
        (inspection / 'inputs/hub/first').touch()
        (inspection / 'inputs/hub/last').touch()
        source_capture = inspection / 'inputs/image-selection/provider/source-capture'

        source_capture.mkdir(parents=True)
        (source_capture / 'first').touch()
        (source_capture / 'last').touch()

        def interrupt_cleanup(capture_directory: Path) -> None:
            (capture_directory / 'first').unlink()
            raise OSError('interrupted compaction')

        with (
            patch('hub.work.shutil.rmtree', side_effect=interrupt_cleanup),
            self.assertRaisesRegex(OSError, 'interrupted compaction'),
        ):
            work.complete_run(self.root, inspection, {}, 'success')

        published = inspection.with_name(inspection.name.removesuffix('.in-progress'))

        self.assertEqual('success', work.read_record(published / 'deployment.json')['outcome'])
        borrower = work.allocate_run(self.root, 'prepare', {'dependencies': [published.name]}, 'result.json')

        work.clean_runs(self.root)
        self.assertTrue((published / 'inputs/hub/last').is_file())
        retained_capture = published / 'inputs/image-selection/provider/source-capture'

        self.assertTrue((retained_capture / 'last').is_file())
        borrower_request = borrower / 'inputs/request.json'

        work.write_record(borrower_request, work.read_record(borrower_request) | {'dependencies': []})
        work.clean_runs(self.root)
        self.assertFalse((published / 'inputs/hub').exists())
        self.assertFalse(retained_capture.exists())

    def test_sdk_compaction_preserves_unsettled_and_non_test_captures(self) -> None:
        """A legacy-looking name alone grants no permission to drop captured inputs."""

        for (operation_name, profile, outcome) in (
            ('sdk-unit', 'provider-core', 'failure'),
            ('sdk-unit', 'provider-core', None),
            ('sdk-native', None, None),
            ('sdk-unit', 'another-product', 'success'),
            ('sdk-build', 'provider-core', 'success'),
            ('sdk-package', 'provider-core', 'success'),
            ('sdk-unrelated', 'provider-core', 'success'),
            ('release-prepare', 'provider-core', 'success'),
        ):
            with self.subTest(operation_name=operation_name, profile=profile, outcome=outcome):
                self.now += timedelta(seconds=1)

                request = {'engine': 'unix:///fixture.sock', 'dependencies': []}

                if profile is not None:
                    request['profile'] = profile

                run = work.allocate_run(self.root, operation_name, request, 'result.json')

                (run / 'inputs/payload').write_text('still required capture')
                retained = run if outcome is None else work.complete_run(self.root, run, {}, outcome)

                work.clean_runs(self.root)
                self.assertEqual('still required capture', (retained / 'inputs/payload').read_text())

    def test_failed_pending_and_incomplete_builds_keep_their_captures(self) -> None:
        """Early compaction cannot reinterpret failure, unfinished work or lost selector evidence."""
        failed = self._captured_build()
        published_failure = work.complete_run(self.root, failed, {'exit_status': 17}, 'failure')
        pending = self._captured_build()
        incomplete = self._captured_build()

        (incomplete / 'inputs/sources.json').unlink()
        work.publish_images(self.root, incomplete, incomplete / 'inputs/image.id', ['provider:incomplete'])
        published_incomplete = incomplete.with_name(incomplete.name.removesuffix('.in-progress'))
        incomplete_environment = self._captured_build(environment_only=True)

        (incomplete_environment / 'inputs/checked.json').unlink()

        work.publish_images(
            self.root,
            incomplete_environment,
            incomplete_environment / 'inputs/image.id',
            ['provider:environment']
        )

        published_incomplete_environment = incomplete_environment.with_name(
            incomplete_environment.name.removesuffix('.in-progress')
        )

        work.clean_runs(self.root)

        for retained_run in (published_failure, pending, published_incomplete, published_incomplete_environment):
            self.assertTrue(
                (retained_run / 'inputs/wheels/captured').is_file(),
                msg=f'{retained_run=} must retain its input capture',
            )

    def test_interrupted_success_compaction_retries_without_changing_the_result(self) -> None:
        """A partial cleanup leaves a published success and can finish on a later sweep."""
        build_run = self._captured_build(environment_only=True)
        remove_tree = shutil.rmtree

        def interrupt_hub(payload_path, *arguments, **options):
            if Path(payload_path).name == 'hub':
                raise OSError(f'{payload_path=} fixture cleanup interruption')

            return remove_tree(payload_path, *arguments, **options)

        with (
            patch('hub.work.shutil.rmtree', side_effect=interrupt_hub),
            self.assertRaisesRegex(OSError, 'cleanup interruption'),
        ):
            work.publish_images(self.root, build_run, build_run / 'inputs/image.id', ['provider:fixture'])

        published = build_run.with_name(build_run.name.removesuffix('.in-progress'))
        original_result = work.read_record(published / 'images.json')

        self.assertEqual('success', original_result['outcome'])
        self.assertTrue((published / 'inputs/hub').exists())
        self.assertTrue((published / 'inputs/environment-only').is_file())
        work.clean_runs(self.root)
        work.clean_runs(self.root)
        self.assertFalse((published / 'inputs/hub').exists())
        self.assertEqual(original_result, work.read_record(published / 'images.json'))

    def test_lost_client_keeps_inputs_unpublished_and_protected(self) -> None:
        """A lost client leaves its captured inputs unfinished and protected from cleanup."""
        selected_build = self.publish()

        unfinished_run = work.allocate_run(
            self.root,
            'build',
            {'profile': 'worker-cpu', 'engine': 'unix:///fixture.sock', 'dependencies': []},
            'images.json',
        )

        (unfinished_run / 'inputs/payload').write_text('engine may still read this')

        work.clean_runs(self.root, now=self.now + timedelta(days=100))
        self.assertTrue(unfinished_run.exists())
        self.assertTrue(selected_build.exists())
        self.assertEqual(['provider'], work.recent_profiles(self.root))

    def test_equal_completion_times_use_the_run_name_as_tie_break(self) -> None:
        request = {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []}
        runs = []

        for _ in range(2):
            run = work.allocate_run(self.root, 'build', request, 'images.json')
            receipt = run / 'inputs/image.id'

            receipt.write_text('sha256:' + 'a' * 64 + '\n')
            runs.append((run, receipt))
            self.now += timedelta(seconds=1)

        for (run, receipt) in runs:
            work.publish_images(self.root, run, receipt, ['provider:fixture'])

        (selected_output, _) = work.latest_output(self.root, 'build', 'unix:///fixture.sock', 'provider')
        expected_run = runs[-1][0].with_name(runs[-1][0].name.removesuffix('.in-progress'))

        self.assertEqual(expected_run / 'images.json', selected_output)

    def test_completion_order_controls_suggestions_and_selected_run_protection(self) -> None:
        """The latest completion selects output, and retention preserves its dependency chain."""
        build_request = {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []}

        slow = work.allocate_run(self.root, 'build', build_request, 'images.json')

        (slow / 'inputs/payload').write_text('slow build input')
        self.now += timedelta(seconds=1)
        fast = self.publish()
        worker_build = self.publish('worker-cpu')
        receipt = slow / 'inputs/image.id'

        receipt.write_text('sha256:' + 'b' * 64 + '\n')
        work.publish_images(self.root, slow, receipt, ['provider:slow'])
        slow = slow.with_name(slow.name.removesuffix('.in-progress'))

        self.assertLess(slow.name, fast.name)
        self.assertEqual(['provider', 'worker-cpu'], work.recent_profiles(self.root))

        (latest_output_path, latest_output_facts) = work.latest_output(
            self.root,
            'build',
            'unix:///fixture.sock',
            'provider'
        )

        self.assertEqual(slow / 'images.json', latest_output_path)
        self.assertEqual('sha256:' + 'b' * 64, latest_output_facts['images'][0]['id'])
        work.clean_runs(self.root, now=self.now + timedelta(days=31))
        self.assertTrue(slow.exists())
        self.assertTrue(worker_build.exists())
        self.assertTrue(fast.exists())
        self.assertFalse((fast / 'inputs/payload').exists())
        self.assertTrue(work.read_record(fast / 'images.json')['inputs_released'])

    def test_obsolete_payload_expires_then_whole_run_is_removed(self) -> None:
        """Retention first removes stale payload and later removes the whole unprotected record."""
        expired_build = self.publish()

        work.write_record(
            expired_build / 'images.json',
            work.read_record(expired_build / 'images.json') | {'images_retired': True},
        )

        self.now += timedelta(days=8)

        with patch('hub.work.clean_runs'):
            newer_build = self.publish()

        self.assertTrue((expired_build / 'inputs/payload').exists())
        work.clean_runs(self.root, now=self.now - timedelta(microseconds=1))
        self.assertTrue((newer_build / 'inputs/payload').exists())

        self.assertFalse((expired_build / 'inputs/payload').exists())
        self.assertTrue(work.read_record(expired_build / 'images.json')['inputs_released'])
        self.assertTrue((expired_build / 'inputs/request.json').exists())
        self.assertTrue((expired_build / 'logs/build.log').exists())
        legacy_layout = self.root / 'tmp/older-layout'

        legacy_layout.mkdir()
        work.clean_runs(self.root, now=self.now + timedelta(days=31))
        self.assertFalse(expired_build.exists())
        self.assertTrue(newer_build.exists())
        self.assertTrue(legacy_layout.exists())

    def test_unretired_image_owner_becomes_a_compact_shell_after_expiry(self) -> None:
        """Old image IDs keep only request/output ownership facts after payload expiry."""
        pending_build = self._captured_build()
        published_at = self.now

        (pending_build / 'logs/build.log').write_text('build output')

        with patch('hub.work.clean_runs'):
            work.publish_images(self.root, pending_build, pending_build / 'inputs/image.id', ['provider:old'])
            self.now += timedelta(seconds=1)
            current_build = self.publish(image_id='sha256:' + 'c' * 64)

        old_build = pending_build.with_suffix('')
        input_expiry = published_at + timedelta(days=7)

        with (
            patch('hub.work.write_record', side_effect=OSError('release interrupted')),
            self.assertRaisesRegex(OSError, 'release interrupted'),
        ):
            work.clean_runs(self.root, now=input_expiry)

        self.assertTrue((old_build / 'inputs/wheels/captured').is_file())
        self.assertNotIn('inputs_released', work.read_record(old_build / 'images.json'))

        work.clean_runs(self.root, now=input_expiry)
        self.assertTrue(work.read_record(old_build / 'images.json')['inputs_released'])
        self.assertEqual('build output', (old_build / 'logs/build.log').read_text())

        (old_build / 'logs/current').symlink_to(current_build / 'inputs', target_is_directory=True)
        work.clean_runs(self.root, now=published_at + timedelta(days=30))

        self.assertTrue(old_build.is_dir())
        self.assertEqual(['request.json'], sorted(input_path.name for input_path in (old_build / 'inputs').iterdir()))
        self.assertEqual([], list((old_build / 'logs').iterdir()))
        old_facts = work.read_record(old_build / 'images.json')

        self.assertTrue(old_facts['inputs_released'])
        self.assertNotIn('images_retired', old_facts)
        self.assertEqual('sha256:' + 'a' * 64, old_facts['images'][0]['id'])
        self.assertTrue((current_build / 'inputs/payload').is_file())

    def test_newer_build_covers_duplicate_image_ownership_facts(self) -> None:
        """A protected newer build prevents duplicate old ownership shells."""
        duplicate_build = self.publish(image_id='sha256:' + 'b' * 64)
        self.now += timedelta(seconds=1)
        current_build = self.publish(image_id='sha256:' + 'b' * 64)

        work.clean_runs(self.root, now=self.now + timedelta(days=31))

        self.assertFalse(duplicate_build.exists())
        self.assertTrue((current_build / 'inputs/payload').is_file())

    def test_selected_output_protects_dependencies_transitively(self) -> None:
        """A selected output keeps all referenced dependency runs."""
        first_build = self.publish()
        self.now += timedelta(days=20)
        second_build = self.publish(dependency_names=[first_build.name])
        self.now += timedelta(days=20)
        third_build = self.publish(dependency_names=[second_build.name])

        work.clean_runs(self.root, now=self.now + timedelta(days=100))

        for dependency_build in (first_build, second_build, third_build):
            self.assertTrue((dependency_build / 'inputs/payload').exists())

    def test_linked_inputs_block_cleanup_without_touching_external_data(self) -> None:
        """A linked input directory aborts cleanup before external files are changed."""
        expired_build = self.publish()
        newer_build = self.publish()
        external_inputs = self.root / 'external-inputs'

        (newer_build / 'inputs').rename(external_inputs)
        (newer_build / 'inputs').symlink_to(external_inputs, target_is_directory=True)

        with self.assertRaisesRegex(ValueError, 'real operator-owned directory'):
            work.clean_runs(self.root, now=self.now + timedelta(days=40))

        self.assertTrue(expired_build.exists())
        self.assertEqual('captured build input', (external_inputs / 'payload').read_text())

    def test_missing_dependency_blocks_the_entire_sweep(self) -> None:
        """A missing dependency prevents the retention sweep from partially deleting records."""
        expired_build = self.publish()
        newer_build = self.publish()
        request_record = newer_build / 'inputs/request.json'

        work.write_record(request_record, work.read_record(request_record) | {'dependencies': ['missing-run']})

        with self.assertRaisesRegex(ValueError, 'requires missing run'):
            work.clean_runs(self.root, now=self.now + timedelta(days=40))

        self.assertTrue(expired_build.exists())

    def test_profile_prompt_uses_success_recency_with_static_allowed_choices(self) -> None:
        """Recent successful profiles are suggested within the static allowed choices."""
        self.publish('worker-cpu')
        self.publish('not-an-allowed-profile')
        menu_result = self.prompt(menu_command='choose PROFILE "provider worker-cpu worker-cuda"')

        self.assertEqual(0, menu_result.returncode, menu_result.stderr)
        self.assertEqual('worker-cpu', (self.root / 'selected').read_text().strip())
        self.assertNotIn('not-an-allowed-profile', menu_result.stdout)

    def prompt(self, *, menu_command: str, menu_input: str = '1') -> subprocess.CompletedProcess[str]:
        """Run the SDK menu against the temporary checkout's own history."""
        operator_script = Path(work.__file__).resolve().parents[1] / 'tools/operator.sh'

        return subprocess.run(  # ruffer: ignore[ruff-S603] -- Invoke the copied operator menu.
            [
                '/usr/bin/script',
                '--quiet',
                '--return',
                '--command',
                shlex.join(
                    [
                        'bash',
                        '-eu',
                        '-c',
                        f'source "$1" "$2"; {menu_command} > "$3"',
                        'bash',
                        str(operator_script),
                        str(self.root),
                        str(self.root / 'selected'),
                    ]
                ),
                '/dev/null',
            ],
            input=menu_input + '\n',
            text=True,
            capture_output=True,
            env={
                'PATH': str(Path(sys.executable).parent) + os.pathsep + '/usr/bin:/bin',
                'REPRO_EXPLICIT_INPUTS': 'WHEELHOUSE',
                'REPRO_WHEELHOUSE': '/ambient',
            },
            timeout=10,
            check=False,
        )

    def test_cache_suggestions_are_bounded_actual_successes_and_never_write_history(self) -> None:
        """The cache menu lists a bounded set of successful paths and leaves history untouched."""
        engine_endpoint = 'unix:///fixture.sock'

        for cache_index in range(7):
            wheelhouse = f'/cache {cache_index}'  # machine-string: Each cache-path fixture includes a literal space to exercise menu forwarding.

            cache_request = {
                'profile': 'provider',
                'engine': engine_endpoint,
                'dependencies': [],
                'wheelhouse': wheelhouse,
            }

            cache_run = work.allocate_run(self.root, 'acquire', cache_request, 'wheelhouse.json')

            work.complete_run(self.root, cache_run, {'artifacts': ['fixture.whl']}, 'success')
            self.now += timedelta(seconds=1)

        unfinished = work.allocate_run(
            self.root,
            'acquire',
            cache_request | {'wheelhouse': '/unconfirmed'},
            'wheelhouse.json'
        )

        self.assertTrue(unfinished.is_dir())

        self.assertEqual(
            ['/cache 6', '/cache 5', '/cache 4', '/cache 3', '/cache 2'],
            work.recent_wheelhouses(self.root)
        )

        outside_directory = self.root / 'outside-history'

        outside_directory.mkdir()
        sentinel = outside_directory / 'WHEELHOUSE'

        sentinel.write_text('operator-owned history\n')
        (self.root / 'tmp/inputs').symlink_to(outside_directory, target_is_directory=True)
        cache_prompt = 'select_wheelhouse; echo "$wheelhouse_directory"'

        for (menu_input, refusal_message) in (('', 'WHEELHOUSE selection cancelled'), ('/', 'below the filesystem root')):
            refused_prompt = self.prompt(menu_command=cache_prompt, menu_input=menu_input)

            self.assertEqual(2, refused_prompt.returncode)
            self.assertIn(refusal_message, refused_prompt.stdout)
            self.assertFalse((self.root / 'selected').exists())

        selection_process = self.prompt(menu_command=cache_prompt)

        self.assertEqual(0, selection_process.returncode, msg=selection_process.stderr)
        self.assertEqual('/cache 6', (self.root / 'selected').read_text().strip())
        self.assertNotIn('/unconfirmed', selection_process.stdout)
        self.assertEqual('operator-owned history\n', sentinel.read_text())

    def test_daily_timer_uses_this_checkout_and_preserves_other_definitions(self) -> None:
        """Timer installation targets this checkout and refuses to overwrite an existing service."""

        with (
            patch('hub.work.Path.home', return_value=self.root),
            patch('hub.work.subprocess.run') as timer_enable_process,
        ):
            work.install_timer(self.root)
            work.install_timer(self.root)

        units = self.root / '.config/systemd/user'
        timer = next(units.glob('*.timer'))

        self.assertIn('OnCalendar=daily\n'
            'Persistent=true',
            timer.read_text())

        service_file = next(units.glob('*.service'))

        self.assertIn(str(self.root / 'hub/bootstrap/acquisition_tool/maintain_source.sh'), service_file.read_text())
        self.assertIn('"exec" "--root"', service_file.read_text())
        self.assertIn('"XDG_DATA_HOME=', service_file.read_text())

        self.assertEqual(
            ['systemctl', '--user', 'enable', '--now', timer.name],
            timer_enable_process.call_args_list[-1].args[0]
        )

        service_file.write_text('operator-owned replacement')

        with (
            patch('hub.work.Path.home', return_value=self.root),
            patch('hub.work.subprocess.run') as timer_enable_process,
            self.assertRaises(FileExistsError),
        ):
            work.install_timer(self.root)

        timer_enable_process.assert_not_called()
        self.assertEqual('operator-owned replacement', service_file.read_text())

    def test_engine_cleanup_explicitly_upgrades_only_the_reviewed_filesystem_timer(self) -> None:
        """An explicit engine grant upgrades the existing unit without adding a second timer."""
        engine_endpoint = 'unix:///selected engine/docker.sock'

        with (
            patch('hub.work.Path.home', return_value=self.root),
            patch('hub.work.subprocess.run'),
        ):
            work.install_timer(self.root)
            work.install_timer(self.root, engine_endpoint=engine_endpoint)
            work.install_timer(self.root, engine_endpoint=engine_endpoint)

        units = self.root / '.config/systemd/user'

        self.assertEqual(1, len(list(units.glob('*.timer'))))
        service_file = next(units.glob('*.service'))

        self.assertIn('image_retirement.sh', service_file.read_text())
        self.assertIn(engine_endpoint, service_file.read_text())
        self.assertEqual(0o600, service_file.stat().st_mode & 0o777)

        with (
            patch('hub.work.Path.home', return_value=self.root),
            patch('hub.work.subprocess.run') as timer_enable_process,
            self.assertRaises(FileExistsError),
        ):
            work.install_timer(self.root, engine_endpoint='unix:///another.sock')

        timer_enable_process.assert_not_called()
        self.assertIn(engine_endpoint, service_file.read_text())

    def test_failed_timer_replacement_preserves_the_previous_unit_and_permits_retry(self) -> None:
        """A failed publication keeps the reviewed service usable and removes temporary files."""

        with (
            patch('hub.work.Path.home', return_value=self.root),
            patch('hub.work.subprocess.run'),
        ):
            work.install_timer(self.root)
            units = self.root / '.config/systemd/user'
            service_file = next(units.glob('*.service'))
            original_service = service_file.read_bytes()

            with (
                patch('hub.work.Path.replace', side_effect=OSError('fixture publication failure')),
                self.assertRaisesRegex(OSError, 'fixture publication failure'),
            ):
                work.install_timer(self.root, engine_endpoint='unix:///selected.sock')

            self.assertEqual(original_service, service_file.read_bytes())
            self.assertEqual([], list(units.glob('.provider-timer-*')))
            work.install_timer(self.root, engine_endpoint='unix:///selected.sock')
            self.assertIn('image_retirement.sh', service_file.read_text())

    def test_other_writers_cannot_replace_trusted_run_directories(self) -> None:
        """Cleanup refuses to coordinate through a run root writable by other users."""
        self.publish()
        (self.root / 'tmp').chmod(0o777)

        with self.assertRaisesRegex(ValueError, 'only the operator'):
            work.clean_runs(self.root)

    def test_timer_arguments_preserve_literal_systemd_special_characters(self) -> None:
        """Unit generation escapes literal systemd-special characters in arguments."""
        unusual = self.root / 'repo $literal%"\\path'

        service_contents = next(
            unit_contents
            for (unit_name, unit_contents) in work.timer_units(unusual).items()
            if unit_name.endswith('.service')
        )

        self.assertIn('$$literal%%\\"\\\\path', service_contents)

    def cli_repository(self) -> tuple[Path, Path, dict[str, str]]:
        """Create an isolated consumer tree for the CLI entrypoint."""
        consumer_repository = self.root / 'consumer'

        (consumer_repository / 'make').mkdir(parents=True)
        cli_script = consumer_repository / 'make/work.py'

        shutil.copyfile(Path(work.__file__).resolve(), cli_script)
        cli_environment = {'PATH': str(Path(sys.executable).parent) + os.pathsep + '/usr/bin:/bin'}

        return (consumer_repository, cli_script, cli_environment)

    def run_cli(
        self,
        cli_script: Path,
        cli_environment: dict[str, str],
        *cli_arguments: str,
        require_success: bool = True
    ) -> subprocess.CompletedProcess[str]:
        """Invoke the copied CLI with the test-owned arguments."""

        return subprocess.run(  # ruffer: ignore[ruff-S603] -- Test-owned interpreter and copied CLI receive fixture arguments.
            [sys.executable, '-B', str(cli_script), '--root', str(self.root / 'consumer'), *cli_arguments],
            capture_output=True,
            text=True,
            check=require_success,
            env=cli_environment,
            timeout=3,
        )

    def test_bash_binding_publishes_exact_iid_without_changing_stdout_contract(self) -> None:
        """The CLI publishes the builder IID and keeps its stdout contract empty."""
        (consumer_repository, cli_script, cli_environment) = self.cli_repository()

        begin = self.run_cli(
            cli_script,
            cli_environment,
            'begin',
            '--operation',
            'build',
            '--profile',
            'provider',
            '--engine',
            'unix:///fixture.sock',
            '--output',
            'images.json',
            '--revision',
            'a' * 40,
        )

        build_run = Path(begin.stdout.strip())

        self.assertEqual('a' * 40, work.read_record(build_run / 'inputs/request.json')['revision'])
        (build_run / 'inputs/build').mkdir()
        receipt = build_run / 'inputs/build/image-id'
        image_identity = 'sha256:' + 'a' * 64

        receipt.write_text(image_identity + '\n')

        publication_result = self.run_cli(
            cli_script,
            cli_environment,
            'publish',
            str(build_run),
            '--image-id-file',
            str(receipt),
            '--tag',
            'provider:inputs-original',
            '--tag',
            'provider:local',
        )

        self.assertEqual('', publication_result.stdout)
        self.assertFalse(build_run.exists())
        completed_build = build_run.with_name(build_run.name.removesuffix('.in-progress'))

        self.assertEqual(
            [
                {'id': image_identity, 'tag': 'provider:inputs-original'},
                {'id': image_identity, 'tag': 'provider:local'},
            ],
            work.read_record(completed_build / 'images.json')['images'],
        )

        self.assertEqual(['provider'], work.recent_profiles(consumer_repository))

        publication_result = self.run_cli(
            cli_script,
            cli_environment,
            'output',
            '--operation',
            'build',
            '--profile',
            'provider',
            '--engine',
            'unix:///fixture.sock',
        )

        self.assertEqual(str(completed_build / 'images.json') + '\n', publication_result.stdout)

    def test_output_selection_never_borrows_another_scope_or_unfinished_run(self) -> None:
        """Output lookup rejects a different operation, endpoint, profile, or unfinished run."""
        self.publish()

        for (operation_name, engine_endpoint, profile_name) in (
            ('prepare', 'unix:///fixture.sock', 'provider'),
            ('build', 'unix:///other.sock', 'provider'),
            ('build', 'unix:///fixture.sock', 'worker-cpu'),
        ):
            with (
                self.subTest(operation_name=operation_name, engine_endpoint=engine_endpoint, profile_name=profile_name),
                self.assertRaisesRegex(work.NoRetainedOutput, 'no successful retained run'),
            ):
                work.latest_output(self.root, operation_name, engine_endpoint, profile_name)

        scope_request = {'profile': 'worker-cpu', 'engine': 'unix:///fixture.sock', 'dependencies': []}
        unfinished_run = work.allocate_run(self.root, 'build', scope_request, 'images.json')

        with self.assertRaises(work.NoRetainedOutput):
            work.latest_output(self.root, 'build', scope_request['engine'], scope_request['profile'])

        work.complete_run(self.root, unfinished_run, {'exit_status': 23}, 'failure')

        with self.assertRaises(work.NoRetainedOutput):
            work.latest_output(self.root, 'build', scope_request['engine'], scope_request['profile'])

    def test_bash_begin_requires_the_owners_captured_revision_before_effects(self) -> None:
        """The CLI requires a captured source revision before allocating work."""
        (consumer_repository, cli_script, cli_environment) = self.cli_repository()

        begin_arguments = [
            'begin',
            '--operation',
            'build',
            '--profile',
            'provider',
            '--engine',
            'unix:///fixture.sock',
            '--output',
            'images.json',
        ]

        for source_revision in ([], ['--revision', 'not-a-commit']):
            begin_result = self.run_cli(
                cli_script,
                cli_environment,
                *begin_arguments,
                *source_revision,
                require_success=False
            )

            self.assertNotEqual(begin_result.returncode, 0)
            self.assertIn('revision', begin_result.stderr)
            self.assertFalse((consumer_repository / 'tmp').exists())

    def test_missing_retained_record_is_not_an_absent_output_scope(self) -> None:
        """A missing record in a retained success is surfaced as corruption."""
        completed_build = self.publish()

        (completed_build / 'images.json').unlink()

        with self.assertRaises(FileNotFoundError):
            work.latest_output(self.root, 'build', 'unix:///fixture.sock', 'provider')

    def test_bash_nonimage_owner_completes_its_declared_actual_output(self) -> None:
        """A non-image operation publishes its declared output through the CLI."""
        (consumer_repository, cli_script, cli_environment) = self.cli_repository()

        begun = self.run_cli(
            cli_script,
            cli_environment,
            'begin',
            '--operation',
            'acquire',
            '--profile',
            'provider',
            '--engine',
            'unix:///fixture.sock',
            '--output',
            'wheelhouse.json',
            '--revision',
            'a' * 40,
        )

        acquisition_run = Path(begun.stdout.strip())
        artifact_facts = {'artifact_entries': [{'filename': 'fixture.whl', 'sha256': 'a' * 64}]}

        work.write_record(acquisition_run / 'wheelhouse.json', artifact_facts)
        completion_result = self.run_cli(cli_script, cli_environment, 'complete', str(acquisition_run))

        self.assertEqual('', completion_result.stdout)

        (output_path, published_facts) = work.latest_output(
            consumer_repository,
            'acquire',
            'unix:///fixture.sock',
            'provider'
        )

        self.assertEqual('wheelhouse.json', output_path.name)
        self.assertEqual(artifact_facts['artifact_entries'], published_facts['artifact_entries'])
        self.assertEqual(['provider'], work.recent_profiles(consumer_repository))

    def test_nonimage_completion_refuses_missing_malformed_or_fifo_outputs(self) -> None:
        """Missing, malformed, and FIFO outputs cannot complete a non-image operation."""
        (_repository, cli_script, cli_environment) = self.cli_repository()

        for output_state in ('missing', 'malformed', 'fifo'):
            with self.subTest(output_state=output_state):
                begun = self.run_cli(
                    cli_script,
                    cli_environment,
                    'begin',
                    '--operation',
                    'check',
                    '--profile',
                    'provider',
                    '--engine',
                    'unix:///fixture.sock',
                    '--output',
                    'wheelhouse.json',
                    '--revision',
                    'a' * 40,
                )

                unfinished_run = Path(begun.stdout.strip())

                if output_state == 'malformed':
                    (unfinished_run / 'wheelhouse.json').write_text('not JSON')
                elif output_state == 'fifo':
                    os.mkfifo(unfinished_run / 'wheelhouse.json', 0o600)

                completion_result = self.run_cli(
                    cli_script,
                    cli_environment,
                    'complete',
                    str(unfinished_run),
                    require_success=False
                )

                self.assertNotEqual(completion_result.returncode, 0)
                self.assertTrue(unfinished_run.is_dir())

    def test_image_build_requires_iid_publication_and_explicit_untagged_choice(self) -> None:
        """Image publication requires a valid IID and an explicit choice for untagged output."""
        (_repository, cli_script, cli_environment) = self.cli_repository()

        begun = self.run_cli(
            cli_script,
            cli_environment,
            'begin',
            '--operation',
            'build',
            '--profile',
            'test-input',
            '--engine',
            'unix:///fixture.sock',
            '--output',
            'images.json',
            '--revision',
            'a' * 40,
        )

        build_run = Path(begun.stdout.strip())

        work.write_record(build_run / 'images.json', {'images': []})

        rejected_publication = self.run_cli(
            cli_script,
            cli_environment,
            'complete',
            str(build_run),
            require_success=False
        )

        self.assertNotEqual(rejected_publication.returncode, 0)
        self.assertIn('builder IID receipt', rejected_publication.stderr)
        receipt = build_run / 'inputs/image.id'

        receipt.write_text('sha256:' + 'a' * 64)

        publication_result = self.run_cli(
            cli_script,
            cli_environment,
            'publish',
            str(build_run),
            '--image-id-file',
            str(receipt),
            '--untagged'
        )

        self.assertEqual('', publication_result.stdout)
        completed_build = build_run.with_name(build_run.name.removesuffix('.in-progress'))

        self.assertEqual(
            [{'id': 'sha256:' + 'a' * 64, 'tag': None}],
            work.read_record(completed_build / 'images.json')['images']
        )

    def test_invalid_iid_stays_unfinished_until_existing_owner_confirms_failure(self) -> None:
        """An invalid IID keeps the build unfinished until the owner confirms failure."""
        (consumer_repository, cli_script, cli_environment) = self.cli_repository()

        begin = self.run_cli(
            cli_script,
            cli_environment,
            'begin',
            '--operation',
            'build',
            '--profile',
            'provider',
            '--engine',
            'unix:///fixture.sock',
            '--output',
            'images.json',
            '--revision',
            'a' * 40,
        )

        build_run = Path(begin.stdout.strip())
        receipt = build_run / 'inputs/image.id'

        receipt.write_text('invalid identity\n')

        publication_result = self.run_cli(
            cli_script,
            cli_environment,
            'publish',
            str(build_run),
            '--image-id-file',
            str(receipt),
            '--tag',
            'provider:local',
            require_success=False,
        )

        self.assertNotEqual(publication_result.returncode, 0)
        self.assertIn('must contain one image ID', publication_result.stderr)
        self.assertTrue(build_run.exists())
        self.assertEqual([], work.recent_profiles(consumer_repository))
        publication_result = self.run_cli(cli_script, cli_environment, 'fail', str(build_run), '--exit-status', '23')

        self.assertEqual('', publication_result.stdout)
        failed_build = build_run.with_name(build_run.name.removesuffix('.in-progress') + '.failed')
        failure_record = work.read_record(failed_build / 'images.json')

        self.assertEqual(('failure', 23), (failure_record['outcome'], failure_record['exit_status']))

    def test_another_operations_iid_cannot_be_claimed_as_this_output(self) -> None:
        """A receipt outside this run cannot establish its image identity."""
        build_request = {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []}
        build_run = work.allocate_run(self.root, 'build', build_request, 'images.json')
        foreign_receipt = self.root / 'other-image-id'

        foreign_receipt.write_text('sha256:' + 'a' * 64)

        with self.assertRaisesRegex(ValueError, 'must belong to'):
            work.publish_images(self.root, build_run, foreign_receipt, ['provider:local'])

        self.assertTrue(build_run.exists())
        self.assertEqual([], work.recent_profiles(self.root))

    def test_iid_whitespace_is_not_silently_normalized(self) -> None:
        """IID receipt validation rejects whitespace outside the accepted format."""
        build_request = {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []}
        build_run = work.allocate_run(self.root, 'build', build_request, 'images.json')
        receipt = build_run / 'inputs/image.id'

        for raw_receipt in (
            ' sha256:' + 'a' * 64,
            'sha256:' + 'a' * 64 + '\n'
                '\n',
            'sha256:' + 'a' * 64 + '\t',
            'sha256:' + 'a' * 64 + '\r\n',
        ):
            with self.subTest(raw_receipt=raw_receipt):
                receipt.write_text(raw_receipt)

                with self.assertRaisesRegex(ValueError, 'one image ID'):
                    work.publish_images(self.root, build_run, receipt, ['provider:local'])

        self.assertTrue(build_run.exists())

    def test_image_publication_cannot_replace_another_operation_output(self) -> None:
        """Only a build declaring images.json can publish an image receipt."""
        lock_request = {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []}
        lock_run = work.allocate_run(self.root, 'lock', lock_request, 'lock.json')
        receipt = lock_run / 'inputs/image.id'

        receipt.write_text('sha256:' + 'a' * 64)

        with self.assertRaisesRegex(ValueError, 'build run declaring images.json'):
            work.publish_images(self.root, lock_run, receipt, ['provider:local'])

        self.assertTrue(lock_run.exists())

    def test_fifo_records_and_iid_receipts_are_refused_without_blocking(self) -> None:
        """FIFO request and IID records are rejected without blocking reads."""
        (_repository, cli_script, cli_environment) = self.cli_repository()

        for record_kind in ('record', 'iid'):
            with self.subTest(record_kind=record_kind):
                begin = self.run_cli(
                    cli_script,
                    cli_environment,
                    'begin',
                    '--operation',
                    'build',
                    '--profile',
                    'provider',
                    '--engine',
                    'unix:///fixture.sock',
                    '--output',
                    'images.json',
                    '--revision',
                    'a' * 40,
                )

                unfinished_run = Path(begin.stdout.strip())

                if record_kind == 'record':
                    record_path = unfinished_run / 'inputs/request.json'

                    record_path.unlink()
                    cli_arguments = ['profiles']
                else:
                    record_path = unfinished_run / 'inputs/image.id'

                    cli_arguments = [
                        'publish',
                        str(unfinished_run),
                        '--image-id-file',
                        str(record_path),
                        '--tag',
                        'provider:local',
                    ]

                os.mkfifo(record_path, 0o600)
                cli_result = self.run_cli(cli_script, cli_environment, *cli_arguments, require_success=False)

                self.assertNotEqual(cli_result.returncode, 0)
                self.assertIn('operator-owned regular file', cli_result.stderr)
                self.assertIn(str(record_path), cli_result.stderr)

    def test_snapshot_recovers_a_success_after_terminal_rename_failure(self) -> None:
        """A durable success output lets the next scan finish its interrupted rename."""

        unfinished = work.allocate_run(
            self.root,
            'build',
            {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []},
            'images.json',
        )

        receipt = unfinished / 'inputs/image.id'

        receipt.write_text('sha256:' + 'a' * 64 + '\n')

        with (
            patch.object(Path, 'rename', side_effect=OSError('rename interrupted')),
            self.assertRaisesRegex(OSError, 'rename interrupted'),
        ):
            work.publish_images(self.root, unfinished, receipt, ['provider:local'])

        recovered_directory = unfinished.with_name(unfinished.name.removesuffix('.in-progress'))

        self.assertTrue(unfinished.is_dir())
        self.assertEqual('success', work.read_record(unfinished / 'images.json')['outcome'])
        work.clean_runs(self.root, now=self.now)
        self.assertTrue(recovered_directory.is_dir())
        self.assertEqual('success', work.read_record(recovered_directory / 'images.json')['outcome'])
        work.require_settled_engine_runs(self.root, 'unix:///fixture.sock')

    def test_snapshot_recovers_a_failure_after_terminal_rename_failure(self) -> None:
        """A durable failure output lets the next scan finish its interrupted rename."""

        unfinished = work.allocate_run(
            self.root,
            'acquire',
            {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []},
            'wheelhouse.json',
        )

        with (
            patch.object(Path, 'rename', side_effect=OSError('rename interrupted')),
            self.assertRaisesRegex(OSError, 'rename interrupted'),
        ):
            work.complete_run(self.root, unfinished, {'exit_status': 23}, 'failure')

        recovered_directory = unfinished.with_name(unfinished.name.removesuffix('.in-progress') + '.failed')

        self.assertTrue(unfinished.is_dir())
        self.assertEqual('failure', work.read_record(unfinished / 'wheelhouse.json')['outcome'])
        work.clean_runs(self.root, now=self.now)
        self.assertTrue(recovered_directory.is_dir())
        self.assertEqual('failure', work.read_record(recovered_directory / 'wheelhouse.json')['outcome'])
        self.assertEqual([], work.recent_profiles(self.root))
        work.require_settled_engine_runs(self.root, 'unix:///fixture.sock')

    def test_snapshot_keeps_malformed_and_domain_only_outputs_unfinished(self) -> None:
        """Malformed or domain-only output does not establish a terminal result."""

        invalid_completion_run = work.allocate_run(
            self.root,
            'acquire',
            {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []},
            'wheelhouse.json',
        )

        domain_only = work.allocate_run(
            self.root,
            'check',
            {'profile': 'worker-cpu', 'engine': 'unix:///fixture.sock', 'dependencies': []},
            'check.json',
        )

        work.write_record(
            invalid_completion_run / 'wheelhouse.json',
            {'artifacts': ['fixture.whl'], 'outcome': 'success', 'completed_at': 'not-a-time'},
        )

        work.write_record(domain_only / 'check.json', {'checks': ['passed']})

        work.clean_runs(self.root, now=self.now)

        self.assertTrue(invalid_completion_run.is_dir())
        self.assertTrue(domain_only.is_dir())
        self.assertEqual([], work.recent_profiles(self.root))

    def test_snapshot_refuses_terminal_name_collision_without_replacing_either_record(self) -> None:
        """Recovery leaves a valid existing terminal record and pending record intact."""

        unfinished = work.allocate_run(
            self.root,
            'acquire',
            {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []},
            'wheelhouse.json',
        )

        self.now += timedelta(seconds=1)

        existing_run = work.allocate_run(
            self.root,
            'acquire',
            {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []},
            'wheelhouse.json',
        )

        valid_terminal = work.complete_run(self.root, existing_run, {'artifacts': ['existing.whl']}, 'success')
        collision = unfinished.with_name(unfinished.name.removesuffix('.in-progress'))

        valid_terminal.rename(collision)

        work.write_record(
            unfinished / 'wheelhouse.json',
            {'artifacts': ['pending.whl'], 'outcome': 'success', 'completed_at': self.now.isoformat()},
        )

        with self.assertRaises(FileExistsError):
            work.clean_runs(self.root, now=self.now)

        self.assertTrue(unfinished.is_dir())
        self.assertEqual(['pending.whl'], work.read_record(unfinished / 'wheelhouse.json')['artifacts'])
        self.assertEqual(['existing.whl'], work.read_record(collision / 'wheelhouse.json')['artifacts'])

    def test_referenced_in_progress_run_remains_protected_and_unfinished(self) -> None:
        """A dependency reference protects its source without settling its unfinished run."""

        dependency_run = work.allocate_run(
            self.root,
            'acquire',
            {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []},
            'wheelhouse.json',
        )

        (dependency_run / 'inputs/payload').write_text('retained dependency input')

        dependent = work.allocate_run(
            self.root,
            'check',
            {'profile': 'worker-cpu', 'engine': 'unix:///fixture.sock', 'dependencies': [dependency_run.name]},
            'check.json',
        )

        referenced_run_name = dependency_run.name
        completed_dependent = work.complete_run(self.root, dependent, {'checks': ['passed']}, 'success')

        self.assertTrue(completed_dependent.is_dir())

        self.assertEqual(
            [referenced_run_name],
            work.read_record(completed_dependent / 'inputs/request.json')['dependencies']
        )

        work.clean_runs(self.root, now=self.now + timedelta(days=100))

        self.assertTrue(dependency_run.is_dir())
        self.assertTrue(dependency_run.name.endswith('.in-progress'))
        self.assertEqual('retained dependency input', (dependency_run / 'inputs/payload').read_text())

    def test_completed_dependency_keeps_its_referenced_name_across_snapshots(self) -> None:
        """A saved dependency name survives repeated recovery and retention scans."""
        dependency_build = self.publish()

        self.publish()

        completed_source = work.allocate_run(
            self.root,
            'acquire',
            {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': [dependency_build.name]},
            'wheelhouse.json',
        )

        (completed_source / 'inputs/payload').write_text('borrowed input')

        dependent_run = work.allocate_run(
            self.root,
            'check',
            {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': [completed_source.name]},
            'check.json',
        )

        with (
            patch.object(Path, 'rename', side_effect=OSError('rename interrupted')),
            self.assertRaisesRegex(OSError, 'rename interrupted'),
        ):
            work.complete_run(self.root, completed_source, {'artifacts': ['fixture.whl']}, 'success')

        published_facts = work.read_record(completed_source / 'wheelhouse.json')

        work.complete_run(self.root, dependent_run, {'checks': ['passed']}, 'success')

        for _snapshot_number in range(2):
            work.clean_runs(self.root, now=self.now + timedelta(days=100))
            work.require_settled_engine_runs(self.root, 'unix:///fixture.sock')

        self.assertEqual('borrowed input', (completed_source / 'inputs/payload').read_text())
        self.assertTrue((dependency_build / 'inputs/payload').is_file())

        self.assertEqual(
            (completed_source / 'wheelhouse.json', published_facts),
            work.latest_output(self.root, 'acquire', 'unix:///fixture.sock', 'provider'),
        )

    def test_write_record_failure_preserves_existing_staging_and_record(self) -> None:
        """A failed update leaves the prior record and unrelated abandoned staging intact."""
        record_path = self.root / 'record.json'
        abandoned_path = record_path.with_suffix('.json.pending')

        work.write_record(record_path, {'value': 'previous'})
        abandoned_path.write_text('operator-owned')

        with (
            patch('hub.work.json.dump', side_effect=OSError('disk full')),
            self.assertRaisesRegex(OSError, 'disk full'),
        ):
            work.write_record(record_path, {'value': 'replacement'})

        self.assertEqual({'value': 'previous'}, work.read_record(record_path))
        self.assertEqual('operator-owned', abandoned_path.read_text())
        self.assertEqual([], list(self.root.glob('.record.json.*.pending')))

    def test_write_record_keeps_existing_staging_while_publishing(self) -> None:
        """An abandoned legacy sibling remains intact without blocking an atomic update."""
        record_path = self.root / 'record.json'
        abandoned_path = record_path.with_suffix('.json.pending')

        abandoned_path.write_text('operator-owned')

        work.write_record(record_path, {'value': 'published'})

        self.assertEqual({'value': 'published'}, work.read_record(record_path))
        self.assertEqual('operator-owned', abandoned_path.read_text())

    def test_write_record_recovers_after_writer_is_killed_before_replace(self) -> None:
        """A killed writer leaves the prior record readable and does not block the next writer."""
        record_path = self.root / 'record.json'
        abandoned_path = record_path.with_suffix('.json.pending')

        abandoned_path.write_text('operator-owned')
        work.write_record(record_path, {'value': 'previous'})
        staged_path_receipts = self.root / 'staged-paths'

        staged_path_receipts.mkdir()

        child_source = '''
import pathlib
import sys
import time
from hub import work

record_path = pathlib.Path(sys.argv[1])
receipt_directory = pathlib.Path(sys.argv[2])
original_replace = pathlib.Path.replace

def pause_before_record_replace(source_path, destination_path):
    if destination_path == record_path:
        (receipt_directory / source_path.name).mkdir()
        while True:
            time.sleep(1)

    return original_replace(source_path, destination_path)

pathlib.Path.replace = pause_before_record_replace
work.write_record(record_path, {'value': 'interrupted'})
'''

        child_environment = os.environ | {'PYTHONPATH': str(Path(work.__file__).resolve().parents[1])}

        publisher_process = subprocess.Popen(  # ruffer: ignore[ruff-S603] -- Literal fixture child, owned interpreter and private paths.
            [sys.executable, '-B', '-c', child_source, str(record_path), str(staged_path_receipts)],
            cwd=self.root,
            env=child_environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        try:
            deadline = time.monotonic() + 10

            while not (
                any(staged_path_receipts.iterdir()) or
                (publisher_process.poll() is not None) or
                (time.monotonic() >= deadline)
            ):
                time.sleep(0.01)

            self.assertTrue(any(staged_path_receipts.iterdir()), 'writer did not reach the atomic replace boundary')
            staged_path_name = next(staged_path_receipts.iterdir()).name
            staged_path = record_path.parent / staged_path_name

            self.assertTrue(staged_path.is_file())
            self.assertEqual({'value': 'interrupted'}, work.read_record(staged_path))
        finally:
            if publisher_process.poll() is None:
                publisher_process.kill()

            publisher_process.communicate(timeout=10)

        self.assertEqual({'value': 'previous'}, work.read_record(record_path))
        self.assertTrue(staged_path.is_file(), 'the killed writer must leave its interrupted staging file')

        work.write_record(record_path, {'value': 'next writer'})

        self.assertEqual({'value': 'next writer'}, work.read_record(record_path))
        self.assertTrue(staged_path.is_file(), 'a later writer must leave unrelated abandoned staging intact')

    def test_allocate_run_is_not_recognized_until_request_is_durable(self) -> None:
        """A killed first request write cannot publish a malformed recognized run."""

        existing_run = work.allocate_run(
            self.root,
            'check',
            {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []},
            'check.json',
        )

        stage_receipts = self.root / 'staged-runs'

        stage_receipts.mkdir()

        child_source = '''
import pathlib
import sys
import time
from hub import work

checkout_root = pathlib.Path(sys.argv[1])
receipt_directory = pathlib.Path(sys.argv[2])
original_replace = pathlib.Path.replace

def pause_before_first_request_replace(source_path, destination_path):
    if destination_path.name == 'request.json':
        staging_name = destination_path.parent.parent.name
        (receipt_directory / staging_name).mkdir()
        while True:
            time.sleep(1)

    return original_replace(source_path, destination_path)

pathlib.Path.replace = pause_before_first_request_replace
work.allocate_run(
    checkout_root,
    'check',
    {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []},
    'check.json',
)
'''

        child_environment = os.environ | {'PYTHONPATH': str(Path(work.__file__).resolve().parents[1])}

        publisher_process = subprocess.Popen(  # ruffer: ignore[ruff-S603] -- Literal fixture child, owned interpreter and private paths.
            [sys.executable, '-B', '-c', child_source, str(self.root), str(stage_receipts)],
            cwd=self.root,
            env=child_environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        try:
            deadline = time.monotonic() + 10

            while not (
                any(stage_receipts.iterdir()) or
                (publisher_process.poll() is not None) or
                (time.monotonic() >= deadline)
            ):
                time.sleep(0.01)

            self.assertTrue(any(stage_receipts.iterdir()), 'allocator did not reach the request-record commit boundary')
            staged_name = next(stage_receipts.iterdir()).name
            staged_run = self.root / 'tmp' / staged_name

            self.assertTrue(staged_run.is_dir())
            self.assertFalse(staged_run.name.endswith('.in-progress'))
        finally:
            if publisher_process.poll() is None:
                publisher_process.kill()

            publisher_process.communicate(timeout=10)

        with work.run_lock(self.root) as run_parent:
            (recognized_runs, _dependencies) = work.run_snapshot(run_parent)

        self.assertEqual({existing_run.name}, set(recognized_runs))
        self.assertTrue(staged_run.is_dir(), 'the killed allocator residue should remain outside run inventory')

        work.clean_runs(self.root, now=self.now)
        self.now += timedelta(microseconds=1)

        next_run = work.allocate_run(
            self.root,
            'check',
            {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []},
            'check.json',
        )

        self.assertTrue(existing_run.is_dir())
        self.assertTrue(next_run.is_dir())
        self.assertTrue(staged_run.is_dir())

    def test_allocated_run_is_private_with_public_or_private_caller_umask(self) -> None:
        """A caller's permissive umask cannot expose a private operation tree."""

        for caller_umask in (0o022, 0o077):
            with self.subTest(caller_umask=caller_umask):
                self.now += timedelta(microseconds=1)
                previous_umask = os.umask(caller_umask)

                try:
                    allocated_run = work.allocate_run(
                        self.root,
                        'check',
                        {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []},
                        'check.json',
                    )
                finally:
                    os.umask(previous_umask)

                self.assertEqual(0o700, allocated_run.stat().st_mode & 0o777)
                self.assertEqual(0o600, (allocated_run / 'inputs/request.json').stat().st_mode & 0o777)

    def test_allocate_run_has_no_surviving_staging_cleanup_after_publication(self) -> None:
        """Finished allocation does not need cleanup of a surviving staging wrapper."""
        original_rmtree = work.shutil.rmtree

        def reject_existing_cleanup(staging_path: Path | str, *cleanup_args: object, **cleanup_options: object) -> None:
            if Path(staging_path).exists():  # ruffer: ignore[expected-condition-guard] -- Fault injection.
                raise OSError('surviving staging cleanup failed')

            original_rmtree(staging_path, *cleanup_args, **cleanup_options)

        with patch.object(work.shutil, 'rmtree', side_effect=reject_existing_cleanup):
            allocated_run = work.allocate_run(
                self.root,
                'check',
                {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []},
                'check.json',
            )

        self.assertTrue((allocated_run / 'inputs/request.json').is_file())
        self.assertEqual('check', work.read_record(allocated_run / 'inputs/request.json')['operation'])

    def test_terminal_timestamp_cannot_be_reallocated_before_effects(self) -> None:
        """Both success and failure outcomes reserve their allocated timestamp."""

        for terminal_outcome in ('success', 'failure'):
            with self.subTest(terminal_outcome=terminal_outcome):
                scenario_root = self.root / terminal_outcome

                scenario_root.mkdir()
                run_request = {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []}
                terminal_run = work.allocate_run(scenario_root, 'build', run_request, 'images.json')

                if terminal_outcome == 'success':
                    image_receipt = terminal_run / 'inputs/image.id'

                    image_receipt.write_text('sha256:' + 'c' * 64 + '\n')
                    work.publish_images(scenario_root, terminal_run, image_receipt, ['provider:fixture'])
                else:
                    work.complete_run(scenario_root, terminal_run, {'exit_status': 23}, terminal_outcome)

                with self.assertRaisesRegex(FileExistsError, 'already allocated'):
                    work.allocate_run(scenario_root, 'build', run_request, 'images.json')

                self.assertFalse(terminal_run.exists())
