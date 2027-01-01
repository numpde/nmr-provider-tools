"""Shared retirement preserves selected outputs and unowned image aliases."""

import fcntl
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from datetime import UTC, datetime, timedelta

from tools.container_guard import require_container

require_container()

from hub import image_build, image_identity, image_retirement, work  # ruffer: ignore[ruff-E402] -- Container admission.
from tests.repository.fixtures.hub import issued_hub, observe_report_lease  # ruffer: ignore[ruff-E402] -- Container admission.
from tests.repository.quality.sources import ROOT  # ruffer: ignore[ruff-E402] -- Container admission.


class ImageRetirementTests(unittest.TestCase):
    """Keep deletion eligibility tied to recorded ownership and live metadata."""

    def setUp(self) -> None:
        """Seed one owned image that is no longer a current selection."""
        self.image_id = 'sha256:' + 'd' * 64
        self.owned_tag = 'nmr-provider-tools/checker:local'

        self.image = {
            'Id': self.image_id,
            'Labels': {},
            'RepoTags': [self.owned_tag],
            'RepoDigests': [],
        }

        self.ownership = {self.image_id: [self.owned_tag]}

    def test_obsolete_image_is_eligible_without_age_grace(self) -> None:
        """An obsolete owned output needs no age delay before retirement."""
        newly_created = self.image | {'Created': '2099-01-01T00:00:00Z', 'RepoTags': None, 'RepoDigests': None}
        inspected_images = image_retirement.metadata(json.dumps(newly_created))

        self.assertEqual([(self.image_id, self.image_id)], image_retirement.removal_targets(inspected_images, self.ownership))

    def test_build_keeps_one_reference_per_id_and_reuses_redundant_cache_hits(self) -> None:
        """A changed build cannot erase the old selection before retirement."""
        with tempfile.TemporaryDirectory() as directory_name:
            root = pathlib.Path(directory_name)
            request = {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []}
            base_tag = image_identity.build_output_tag(root, 'provider')
            repository = base_tag.split(':')[0]
            bindings = {}
            changed_id = 'sha256:' + 'e' * 64

            for output_id in [self.image_id] * 10 + [changed_id] * 10:
                run = work.allocate_run(root, 'build', request, 'images.json')
                inputs = run / 'inputs'
                inventory = [
                    json.dumps({'Repository': repository, 'Tag': tag.split(':')[1], 'ID': identity, 'Digest': '<none>'})
                    for tag, identity in bindings.items()
                ]
                (inputs / 'image-digests.before.jsonl').write_text('\n'.join(inventory))
                work.write_record(inputs / 'bake.json', {'target': {'provider': {'tags': [self.owned_tag]}}})
                image_build.prepare_build_aliases(run, 'bake.json', 'provider')
                tags = work.read_record(inputs / 'build-execution.json')['target']['provider']['tags']
                self.assertEqual(self.owned_tag, tags[0])
                previous = set(bindings.values())
                bindings[tags[1]] = output_id
                self.assertTrue(previous.issubset(bindings.values()))
                receipt = inputs / 'image.id'

                receipt.write_text(output_id + '\n')
                work.publish_images(root, run, receipt, tags)

            self.assertIn(base_tag, bindings)
            self.assertLessEqual(len(bindings), 3)
            self.assertNotIn(image_identity.build_output_tag(root, 'worker'), bindings)
            self.assertNotIn(image_identity.build_output_tag(root / 'clone', 'provider'), bindings)

    def test_unowned_or_conflicting_private_tags_are_not_rebound(self) -> None:
        """A tag spelling does not grant ownership, even with an identical ID."""
        with tempfile.TemporaryDirectory() as directory_name:
            root = pathlib.Path(directory_name)
            request = {'profile': 'provider', 'engine': 'unix:///fixture.sock', 'dependencies': []}
            run = work.allocate_run(root, 'build', request, 'images.json')
            inputs = run / 'inputs'
            base = image_identity.build_output_tag(root, 'provider')
            row = {'Repository': base.split(':')[0], 'Tag': 'local', 'ID': self.image_id, 'Digest': '<none>'}
            inventory = inputs / 'image-digests.before.jsonl'
            observed = [json.dumps(row), json.dumps(row | {'Tag': 'local-1'})]

            inventory.write_text('\n'.join(observed))
            work.write_record(inputs / 'bake.json', {'target': {'provider': {}}})
            image_build.prepare_build_aliases(run, 'bake.json', 'provider')
            self.assertEqual([base + '-2'], work.read_record(inputs / 'build-execution.json')['target']['provider']['tags'])

            observed.append(json.dumps(row | {'ID': 'sha256:' + 'a' * 64}))
            inventory.write_text('\n'.join(observed))

            with self.assertRaisesRegex(ValueError, 'conflicting Docker image IDs'):
                image_build.prepare_build_aliases(run, 'bake.json', 'provider')

    def test_shared_image_releases_only_owned_private_repository_groups(self) -> None:
        """An external claim preserves bytes and public names without pinning our claim."""
        private_tag = image_identity.build_output_tag(pathlib.Path('/fixture/owner'), 'provider')
        private_repository = image_retirement.reference_repository(private_tag)
        private_digest = private_repository + '@' + self.image_id
        foreign_tag = image_identity.build_output_tag(pathlib.Path('/fixture/other-owner'), 'provider')
        ownership = {self.image_id: [self.owned_tag, private_tag, private_digest]}

        shared_image = self.image | {
            'RepoTags': [self.owned_tag, private_tag, foreign_tag],
            'RepoDigests': [private_digest],
        }

        self.assertEqual(
            [(self.image_id, private_tag), (self.image_id, private_digest)],
            image_retirement.removal_targets([shared_image], ownership),
        )

        for unknown_same_repository in (private_repository + ':external', private_repository + '@sha256:' + 'f' * 64):
            with self.subTest(unknown_same_repository=unknown_same_repository):
                protected_group = shared_image | {'RepoTags': shared_image['RepoTags'] + [unknown_same_repository]}

                self.assertEqual([], image_retirement.removal_targets([protected_group], ownership))

        borrowed = {'aliases_by_id': ownership, 'borrowed': True, 'current_profile': None}

        self.assertEqual(
            [],
            image_retirement.removal_targets([shared_image], image_retirement.retirement_inventory(self.image_id, [borrowed], set())),
        )

        rebound_image = shared_image | {'Id': 'sha256:' + 'e' * 64}

        self.assertEqual([], image_retirement.removal_targets([rebound_image], ownership))

    def test_owned_reference_remains_eligible_after_another_owned_alias_is_removed(self) -> None:
        """Untagging must converge even when the remaining image becomes ID-removable."""
        private_tag = image_identity.build_output_tag(pathlib.Path('/fixture/owner'), 'provider')
        ownership = {self.image_id: [self.owned_tag, private_tag]}
        initial_image = self.image | {'RepoTags': [self.owned_tag, private_tag]}
        remaining_image = self.image | {'RepoTags': [private_tag]}

        self.assertIn((self.image_id, private_tag), image_retirement.removal_targets([initial_image], ownership))
        self.assertIn((self.image_id, private_tag), image_retirement.removal_targets([remaining_image], ownership))

    def test_malformed_alias_map_cannot_grant_removal_authority(self) -> None:
        """Merging claims must never turn mapping keys into owned aliases."""
        private_tag = image_identity.build_output_tag(pathlib.Path('/fixture/owner'), 'provider')
        output_claim = {'aliases_by_id': {self.image_id: {private_tag: False}}, 'borrowed': False, 'current_profile': None}

        with self.assertRaisesRegex(ValueError, 'ownership'):
            image_retirement.retirement_inventory(self.image_id, [output_claim], set())

        with self.assertRaisesRegex(ValueError, 'ownership'):
            image_retirement.removal_targets([self.image], output_claim['aliases_by_id'])

    def test_public_mutable_names_are_never_reference_removal_targets(self) -> None:
        """An engine name that another checkout can rebind grants no deletion authority."""
        private_tag = image_identity.build_output_tag(pathlib.Path('/fixture/owner'), 'provider')
        public_tags = [self.owned_tag, 'registry.example:5000/provider:previous']
        public_digest = 'registry.example:5000/provider@' + self.image_id
        owned_aliases = [*public_tags, private_tag, public_digest]
        ownership = {self.image_id: owned_aliases}
        observed_image = self.image | {'RepoTags': [*public_tags, private_tag], 'RepoDigests': [public_digest]}

        self.assertEqual(
            {(self.image_id, private_tag), (self.image_id, public_digest)},
            set(image_retirement.removal_targets([observed_image], ownership)),
        )

    def test_private_reference_release_plans_a_fresh_id_check_in_the_same_run(self) -> None:
        """Planning may defer an ID target, but live eligibility must still admit it."""
        private_tag = image_identity.build_output_tag(pathlib.Path('/fixture/owner'), 'provider')
        ownership = {self.image_id: [self.owned_tag, private_tag]}
        initial_image = self.image | {'RepoTags': [self.owned_tag, private_tag]}

        with tempfile.TemporaryDirectory() as directory_name:
            operation_run = pathlib.Path(directory_name)
            captured_inputs = operation_run / 'inputs'

            captured_inputs.mkdir()
            work.write_record(captured_inputs / 'ownership.json', ownership)
            inspection_path = captured_inputs / 'inspection.jsonl'

            for (phase, observed_image, requested_target, expected) in (
                ('select', initial_image, [], [self.image_id, private_tag, self.image_id, self.image_id]),
                ('eligible', initial_image, [self.image_id, private_tag], ['release']),
                ('eligible', initial_image, [self.image_id, self.image_id], ['keep']),
                ('eligible', self.image, [self.image_id, self.image_id], ['release']),
                ('eligible', self.image, ['sha256:' + 'f' * 64, self.image_id], ['keep']),
            ):
                with self.subTest(phase=phase, observed_image=observed_image, requested_target=requested_target):
                    inspection_path.write_text(json.dumps(observed_image) + '\n')

                    projected = (
                        subprocess.run(  # ruffer: ignore[ruff-S603] -- Actual projection over owned fixture receipts.
                            [
                                sys.executable,
                                '-B',
                                str(ROOT / 'host/hub/image_retirement.py'),
                                phase,
                                str(operation_run),
                                str(inspection_path),
                                *requested_target,
                            ],
                            capture_output=True,
                            check=False,
                            timeout=10,
                        )
                    )

                    self.assertEqual(0, projected.returncode, projected.stderr)
                    self.assertEqual(expected, projected.stdout.decode().rstrip('\0\n').split('\0'))

    def test_digest_admission_distinguishes_new_native_aliases_from_existing_and_foreign_names(self) -> None:
        """A build claims only new native aliases of its exact declared output."""
        repository = 'registry.example:5000/team/checker'
        native_alias = repository + '@' + self.image_id
        foreign_alias = 'foreign/retained@' + self.image_id
        published_alias = repository + '@sha256:' + 'f' * 64

        for (previous_inventory, observed_aliases, expected_aliases) in (
            ([], [native_alias], [native_alias]),
            ([{'Repository': repository, 'Digest': self.image_id}], [native_alias], []),
            ([], [native_alias, foreign_alias, published_alias], [native_alias]),
            ([{'Repository': '<none>', 'Digest': '<none>'}], None, []),
        ):
            with (
                self.subTest(previous=previous_inventory, observed=observed_aliases),
                tempfile.TemporaryDirectory() as directory_name,
            ):
                captured_inputs = pathlib.Path(directory_name)

                (captured_inputs / 'image-digests.before.jsonl').write_text(
                    ''.join(
                        (json.dumps(entry) + '\n')
                        for entry in previous_inventory
                    )
                )

                work.write_record(captured_inputs / 'image-digests.observed.json', observed_aliases)

                self.assertEqual(
                    expected_aliases,
                    image_build.created_digest_aliases(captured_inputs, self.image_id, [repository + ':local']),
                )

    def test_owned_native_digest_retires_but_any_new_foreign_alias_protects_the_output(self) -> None:
        """Digest ownership is exact and does not admit later alias additions."""
        native_alias = self.owned_tag.rsplit(':', 1)[0] + '@' + self.image_id
        ownership = {self.image_id: [self.owned_tag, native_alias]}

        for (additional_alias, expected_targets) in (
            (None, [(self.image_id, self.image_id), (self.image_id, native_alias)]),
            ('foreign/retained@' + self.image_id, []),
        ):
            with self.subTest(additional_alias=additional_alias):
                inspected_images = image_retirement.metadata(
                    json.dumps(
                        self.image | {'RepoDigests': [native_alias] + ([additional_alias] if additional_alias else [])}
                    )
                )

                self.assertEqual(expected_targets, image_retirement.removal_targets(inspected_images, ownership))

    def test_cache_hit_and_compaction_preserve_earlier_digest_ownership(self) -> None:
        """A newer cache hit cannot erase older distinct ownership facts."""

        with tempfile.TemporaryDirectory() as directory_name:
            checkout_root = pathlib.Path(directory_name)
            endpoint = 'unix:///fixture.sock'
            native_alias = self.owned_tag.rsplit(':', 1)[0] + '@' + self.image_id

            for digest_names in ([native_alias], []):
                build_run = work.allocate_run(
                    checkout_root,
                    'build',
                    {'profile': 'checker', 'engine': endpoint, 'dependencies': []},
                    'images.json',
                )

                receipt = build_run / 'inputs/image.id'

                receipt.write_text(self.image_id + '\n')
                work.publish_images(checkout_root, build_run, receipt, [self.owned_tag], digest_names=digest_names)

            work.clean_runs(checkout_root, now=datetime.now(UTC) + timedelta(days=31))

            output_claims = image_retirement.image_claims(*work.run_snapshot(checkout_root / 'tmp'), endpoint)
            ownership = image_retirement.retirement_inventory(self.image_id, output_claims, set())

            self.assertIn(native_alias, ownership[self.image_id])

            self.assertIn(
                (self.image_id, self.image_id),
                image_retirement.removal_targets([self.image | {'RepoDigests': [native_alias]}], ownership),
            )

    def test_engine_inventory_omits_foreign_and_missing_images_and_deduplicates_aliases(self) -> None:
        """Inspect each present owned ID once, regardless of foreign images or aliases."""
        foreign_image_id = 'sha256:' + 'e' * 64
        missing_image_id = 'sha256:' + 'f' * 64
        aliases_by_id = self.ownership | {missing_image_id: []}
        previous_claim = {'aliases_by_id': aliases_by_id, 'borrowed': False, 'current_profile': None}
        current_claim = {'aliases_by_id': self.ownership, 'borrowed': False, 'current_profile': 'provider'}
        image_listing = '\n'.join([foreign_image_id, self.image_id, self.image_id])

        self.assertEqual(self.ownership, image_retirement.retirement_inventory(image_listing, [previous_claim], set()))
        self.assertEqual({}, image_retirement.retirement_inventory('', [previous_claim], set()))
        self.assertEqual({}, image_retirement.retirement_inventory(image_listing, [previous_claim, current_claim], {'provider'}))

    def test_inventory_rejects_malformed_ids_even_when_unowned(self) -> None:
        """A malformed listing cannot prove which images exist or are absent."""

        with self.assertRaisesRegex(ValueError, 'full immutable image ID'):
            image_retirement.retirement_inventory('\n'.join([self.image_id, 'truncated-id']), [], set())

    def test_retirement_marker_waits_for_every_output_id_and_retries(self) -> None:
        """A partial inventory cannot release ownership; a later complete scan can."""

        with tempfile.TemporaryDirectory() as temporary_name:
            checkout_root = pathlib.Path(temporary_name)
            engine_endpoint = 'unix:///fixture.sock'
            first_id = self.image_id
            second_id = 'sha256:' + 'e' * 64

            build_run = work.allocate_run(
                checkout_root,
                'build',
                {'profile': 'provider', 'engine': engine_endpoint, 'dependencies': []},
                'images.json',
            )

            original_facts = {
                'images': [
                    {'id': first_id, 'tag': 'provider:first'},
                    {'id': second_id, 'tag': 'provider:second'},
                ],
            }

            work.complete_run(checkout_root, build_run, original_facts, 'success')
            published_run = build_run.with_name(build_run.name.removesuffix('.in-progress'))
            output_claims = image_retirement.image_claims(*work.run_snapshot(checkout_root / 'tmp'), engine_endpoint)

            self.assertEqual(
                [],
                image_retirement.mark_retired_outputs(
                    repository_root=checkout_root,
                    engine_endpoint=engine_endpoint,
                    image_listing=second_id + '\n',
                    output_claims=output_claims,
                ),
            )

            self.assertNotIn('images_retired', work.read_record(published_run / 'images.json'))

            # This models retry after interruption between removal and the
            # final owner scan: the complete selected-engine inventory proves
            # that both IDs are now absent.
            self.assertEqual(
                [published_run.name],
                image_retirement.mark_retired_outputs(
                    repository_root=checkout_root,
                    engine_endpoint=engine_endpoint,
                    image_listing='',
                    output_claims=output_claims,
                ),
            )

            retired_facts = work.read_record(published_run / 'images.json')

            self.assertTrue(retired_facts['images_retired'])
            self.assertEqual(original_facts['images'], retired_facts['images'])
            self.assertEqual('success', retired_facts['outcome'])

            self.assertEqual(
                published_run.name,
                work.latest_output(checkout_root, 'build', engine_endpoint, 'provider')[0].parent.name,
            )

    def test_admitted_nonbuild_image_survives_failed_phase_until_retirement(self) -> None:
        """A loaded helper image stays owned after a later phase fails."""

        with tempfile.TemporaryDirectory() as temporary_name:
            checkout_root = pathlib.Path(temporary_name)
            engine_endpoint = 'unix:///fixture.sock'
            image_id = self.image_id

            operation_run = work.allocate_run(
                checkout_root,
                'test',
                {'profile': 'resolver', 'engine': engine_endpoint, 'dependencies': []},
                'result.json',
            )

            captured_inputs = operation_run / 'inputs'

            work.write_record(
                captured_inputs / 'build-execution.json',
                {
                    'target': {'resolver': {'tags': []}},
                },
            )

            (captured_inputs / 'image-observed').write_text(image_id + '\n')
            (captured_inputs / 'candidate.id').write_text(image_id + '\n')
            (captured_inputs / 'image-digests.before.jsonl').write_text('')
            work.write_record(captured_inputs / 'image-digests.observed.json', [])

            admission = subprocess.run(  # ruffer: ignore[ruff-S603] -- Fixed local CLI and temporary operation.
                [
                    sys.executable,
                    '-B',
                    str(ROOT / 'host/hub/image_build.py'),
                    'admit',
                    str(operation_run),
                    'resolver',
                ],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )

            self.assertEqual(0, admission.returncode, admission.stderr)

            self.assertEqual(
                [{'id': image_id, 'tag': None, 'digests': []}],
                work.read_record(captured_inputs / 'request.json')['temporary_images'],
            )

            (captured_inputs / 'resolver-context').write_text('temporary build context')
            (operation_run / 'logs/resolver.log').write_text('later phase failed')
            work.complete_run(checkout_root, operation_run, {'exit_status': 17}, 'failure')
            published_run = operation_run.with_name(operation_run.name.removesuffix('.in-progress') + '.failed')

            work.clean_runs(checkout_root, now=datetime.now(UTC) + timedelta(days=31))
            self.assertEqual(['request.json'], sorted(path.name for path in (published_run / 'inputs').iterdir()))
            self.assertEqual([], list((published_run / 'logs').iterdir()))
            (retained_runs, protected_runs) = work.run_snapshot(checkout_root / 'tmp')
            retained_run = retained_runs[published_run.name]

            self.assertEqual(
                {(engine_endpoint, image_id, None)},
                work.unretired_image_facts(retained_run),
            )

            output_claims = image_retirement.image_claims(retained_runs, protected_runs, engine_endpoint)
            ownership = image_retirement.retirement_inventory(image_id, output_claims, set())

            self.assertIn(image_id, ownership)

            self.assertEqual(
                [],
                image_retirement.mark_retired_outputs(
                    repository_root=checkout_root,
                    engine_endpoint=engine_endpoint,
                    image_listing=image_id + '\n',
                    output_claims=output_claims,
                ),
            )

            self.assertEqual(
                [published_run.name],
                image_retirement.mark_retired_outputs(
                    repository_root=checkout_root,
                    engine_endpoint=engine_endpoint,
                    image_listing='',
                    output_claims=output_claims,
                ),
            )

            self.assertEqual(
                set(),
                work.unretired_image_facts(work.run_snapshot(checkout_root / 'tmp')[0][published_run.name])
            )

    def test_current_inputs_and_unknown_aliases_remain(self) -> None:
        """Current, externally tagged and published images stay protected."""
        inspected_images = image_retirement.metadata(json.dumps(self.image))
        current_claim = {'aliases_by_id': self.ownership, 'borrowed': False, 'current_profile': 'provider'}
        current_output = image_retirement.retirement_inventory(self.image_id, [current_claim], {'provider'})

        self.assertEqual([], image_retirement.removal_targets(inspected_images, current_output))

        for foreign_reference in (
            {'RepoTags': ['foreign/retained:latest']},
            {'RepoTags': [self.owned_tag, 'foreign/retained:latest']},
            {'RepoDigests': ['foreign/retained@sha256:' + 'f' * 64]},
        ):
            with self.subTest(reference=foreign_reference):
                inspected_images = image_retirement.metadata(json.dumps(self.image | foreign_reference))

                self.assertEqual([], image_retirement.removal_targets(inspected_images, self.ownership))


class ImageRetirementOwnerTests(unittest.TestCase):
    """Exercise the real retirement owner through a small fake engine port."""

    def test_successful_removal_publishes_the_removed_id(self) -> None:
        """A successful exact-ID removal publishes a successful terminal record."""
        self._assert_retirement_scenario('normal')

    def test_foreign_aliases_and_container_borrowers_protect_owned_digest_outputs(self) -> None:
        """Reinspection and borrower checks prevent removal after eligibility changes."""

        for scenario_name in ('foreign-digest', 'raced-digest', 'borrowed'):
            with self.subTest(scenario_name=scenario_name):
                self._assert_retirement_scenario(scenario_name)

    def test_lost_ack_confirms_retirement_and_retains_command_failure(self) -> None:
        """Confirmed absence completes cleanup while preserving the failed command."""
        self._assert_retirement_scenario('lost-ack')

    def test_other_engine_records_need_no_docker_observation(self) -> None:
        """Ignore claims belonging to a different engine."""
        self._assert_retirement_scenario('other-engine', recorded_engine='unix:///other.sock')

    def test_absent_old_image_is_retired_from_one_inventory(self) -> None:
        """Only current and foreign images remain. No command can change the inventory."""
        self._assert_retirement_scenario('already-absent')

    def test_concurrent_disappearance_needs_no_repeated_removal(self) -> None:
        """Exact absence settles stale inventory, recheck and removal observations."""

        for disappearance_phase in ('initial-inspect', 'recheck-inspect', 'raced-rm'):
            with self.subTest(disappearance_phase=disappearance_phase):
                self._assert_retirement_scenario(disappearance_phase)

    def test_external_removal_cannot_hide_a_failure_to_start_rm(self) -> None:
        """A missing ID is not a receipt for a command that never started."""
        self._assert_retirement_scenario('unstarted')

    def test_present_image_keeps_the_effect_unresolved(self) -> None:
        """A failed rm with a still-present ID retains the unfinished operation."""
        self._assert_retirement_scenario('fail-present')

    def test_reintroduced_image_waits_for_a_new_ownership_decision(self) -> None:
        """Keep the returned image and its build record when an old reference reappears."""

        for scenario_name in ('reappeared-initial', 'reappeared', 'reappeared-after-release'):
            with self.subTest(scenario_name=scenario_name):
                self._assert_retirement_scenario(scenario_name)

    def test_cancellation_survives_absence_reconciliation(self) -> None:
        """Interruption stops later work even when the image is already absent."""

        for interrupted_phase in ('cancel-inspect', 'cancel-rm'):
            with self.subTest(interrupted_phase=interrupted_phase):
                self._assert_retirement_scenario(interrupted_phase)

    def test_failed_followup_inventory_keeps_the_effect_unresolved(self) -> None:
        """A failed absence query cannot manufacture a removal receipt."""
        self._assert_retirement_scenario('query-fail')

    def test_partial_metadata_failure_stops_before_image_removal(self) -> None:
        """A failed batch inspection cannot authorize deletion from its partial output."""
        self._assert_retirement_scenario('partial-inspect')

    def test_conflicting_image_inspection_cannot_authorize_removal(self) -> None:
        """One ID cannot be both fully owned and held under a foreign digest."""
        self._assert_retirement_scenario('conflicting-recheck')

    def test_automatic_retirement_defers_before_dispatch_when_the_checkout_is_busy(self) -> None:
        """A competing checkout lease defers automatic cleanup without touching the engine."""

        with tempfile.TemporaryDirectory() as temporary_name:
            fixture_root = pathlib.Path(temporary_name)
            checkout_root = fixture_root / 'project'
            engine_endpoint = 'unix:///fixture.sock'
            hub_environment = self._seed_checkout(checkout_root, engine_endpoint)
            tools_directory = self._prepare_owner_tools(fixture_root)
            checkout_descriptor = os.open(checkout_root, os.O_RDONLY | os.O_DIRECTORY)

            try:
                fcntl.flock(checkout_descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)

                retirement_process = subprocess.run(  # ruffer: ignore[ruff-S603] -- Owned fixture argv.
                    [
                        '/bin/bash',
                        str(tools_directory / 'image_retirement.sh'),
                        str(checkout_root),
                        engine_endpoint,
                        'true',
                    ],
                    env=os.environ | hub_environment,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
            finally:
                os.close(checkout_descriptor)

            self.assertEqual(0, retirement_process.returncode, retirement_process.stderr)
            self.assertEqual('', retirement_process.stdout)
            self.assertEqual([], list((checkout_root / 'tmp').glob('*_retire*')))

    def _seed_checkout(self, checkout_root: pathlib.Path, engine_endpoint: str) -> dict[str, str]:
        """Issue the actual host bundle and record two successful provider builds."""
        checkout_root.mkdir()
        hub_environment = issued_hub(self, checkout_root)

        (checkout_root / 'compose').mkdir()

        (checkout_root / 'compose/images.yaml').write_text('services:\n'
            '  provider: {}\n')

        for (image_id, image_tag) in (
            ('sha256:' + 'a' * 64, 'provider:old'),
            ('sha256:' + 'b' * 64, 'provider:current'),
        ):
            build_run = work.allocate_run(
                checkout_root,
                'build',
                {'profile': 'provider', 'engine': engine_endpoint, 'dependencies': []},
                'images.json',
            )

            receipt = build_run / 'inputs/image.id'
            image_tags = [image_tag, image_identity.build_output_tag(checkout_root, 'provider')]

            receipt.write_text(image_id + '\n')
            work.publish_images(checkout_root, build_run, receipt, image_tags, digest_names=['provider@' + image_id])

        return hub_environment

    def _prepare_owner_tools(self, fixture_root: pathlib.Path) -> pathlib.Path:
        """Copy exact owners and replace only the Docker client process seam."""
        owner_root = fixture_root / 'host'
        tools_directory = owner_root / 'tools'

        for owner in ('tools', 'hub'):
            shutil.copytree(ROOT / 'host' / owner, owner_root / owner)

        client_path = tools_directory / 'docker_context.sh'
        client_source = client_path.read_text()

        self.assertEqual(1, client_source.count('docker_client_prepare() {'))
        client_source = client_source.replace('docker_client_prepare() {', 'fixture_client_prepare() {', 1)

        client_source += (
            '\n'
            'docker_client_prepare() {\n'
            '    fixture_client_prepare "$@" || return "$?"\n'
            '    engine=(env -u BUILDX_CONFIG "$PROOF_REAL_PYTHON" "$PROOF_ENGINE")\n'
            '}\n'
        )

        client_path.write_text(client_source)

        return tools_directory

    def _write_fake_engine(self, fixture_root: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
        """Write a stable CLI fixture that models only retirement's Docker calls."""
        engine_script = fixture_root / 'engine.py'

        engine_script.write_text(
            textwrap.dedent("""\
            import json
            import os
            import pathlib
            import signal
            import sys

            arguments = sys.argv[1:]
            call_path = pathlib.Path(os.environ['RETIREMENT_CALLS'])
            with call_path.open('a', encoding='utf-8') as calls:
                calls.write(json.dumps(arguments) + '\\n')
            state_path = pathlib.Path(os.environ['RETIREMENT_STATE'])
            state = json.loads(state_path.read_text())
            mode = os.environ['RETIREMENT_MODE']

            if arguments[:1] == ['compose']:
                print(json.dumps({'services': {'provider': {}}}))
            elif arguments[:2] == ['image', 'ls']:
                state['list_calls'] += 1
                state_path.write_text(json.dumps(state))
                if mode == 'query-fail' and state['list_calls'] == 2:
                    print('injected inventory failure', file=sys.stderr)
                    raise SystemExit(19)
                if mode == 'reappeared-after-release' and state['list_calls'] == 2:
                    state['images'].remove(os.environ['RETIREMENT_OLD_ID'])
                print('\\n'.join(state['images']))
                if mode.startswith('reappeared') and state['list_calls'] == 2:
                    state['images'].append(os.environ['RETIREMENT_OLD_ID'])
                    state_path.write_text(json.dumps(state))
            elif arguments[:2] == ['image', 'inspect']:
                tags = {
                    os.environ['RETIREMENT_OLD_ID']: 'provider:old',
                    os.environ['RETIREMENT_CURRENT_ID']: 'provider:current',
                }
                for image_id in arguments[4:]:
                    if image_id == os.environ['RETIREMENT_FOREIGN_ID']:
                        print('foreign metadata must not be inspected', file=sys.stderr)
                        raise SystemExit(91)
                    if image_id == os.environ['RETIREMENT_CURRENT_ID']:
                        raise SystemExit('protected current metadata must not be inspected')
                    if image_id == os.environ['RETIREMENT_OLD_ID']:
                        state['old_inspections'] = state.get('old_inspections', 0) + 1
                        if mode == 'cancel-inspect' and state['old_inspections'] == 2:
                            state['images'].remove(image_id)
                            state_path.write_text(json.dumps(state))
                            os.kill(int(os.environ['RETIREMENT_PARENT']), signal.SIGTERM)
                            signal.pause()
                        if (
                            (mode in ('initial-inspect', 'reappeared-initial') and state['old_inspections'] == 1)
                            or (mode in ('recheck-inspect', 'reappeared') and state['old_inspections'] == 2)
                        ):
                            state['images'].remove(image_id)
                            state['external_removals'] = [image_id]
                            state_path.write_text(json.dumps(state))
                            print('No such image: ' + image_id, file=sys.stderr)
                            raise SystemExit(1)
                        state_path.write_text(json.dumps(state))
                    image_tags = [tags[image_id]]
                    if (
                        (mode == 'reappeared' and state['old_inspections'] == 1)
                        or (mode == 'reappeared-after-release' and state['old_inspections'] < 3)
                    ):
                        image_tags.append(os.environ['RETIREMENT_PRIVATE_TAG'])
                    print(json.dumps({
                        'Id': image_id,
                        'Labels': {},
                        'RepoTags': image_tags,
                        'RepoDigests': [] if mode.startswith('reappeared') else ['provider@' + image_id] + (
                            ['foreign/retained@' + image_id]
                            if mode == 'foreign-digest' or (mode == 'raced-digest' and state.get('old_inspections', 0) == 2)
                            else []
                        ),
                    }))
                    if mode == 'unstarted' and state['old_inspections'] == 2:
                        state['images'].remove(image_id)
                        state_path.write_text(json.dumps(state))
                    if mode == 'conflicting-recheck' and state['old_inspections'] == 2:
                        print(json.dumps({'Id': image_id, 'RepoTags': [tags[image_id]],
                                          'RepoDigests': ['foreign/retained@' + image_id]}))
                    if mode == 'partial-inspect':
                        print('injected partial inspection failure', file=sys.stderr)
                        raise SystemExit(19)
            elif arguments[:1] == ['ps']:
                if mode == 'borrowed':
                    print('d' * 64)
            elif arguments[:2] == ['image', 'rm']:
                image_id = arguments[-1]
                if mode == 'reappeared-after-release' and image_id == os.environ['RETIREMENT_PRIVATE_TAG']:
                    raise SystemExit(0)
                if image_id != os.environ['RETIREMENT_OLD_ID']:
                    raise SystemExit('owner attempted to remove a noncandidate image')
                if mode != 'fail-present':
                    state['images'].remove(image_id)
                    if mode == 'raced-rm':
                        state['external_removals'] = [image_id]
                    state_path.write_text(json.dumps(state))
                if mode == 'cancel-rm':
                    os.kill(int(os.environ['RETIREMENT_PARENT']), signal.SIGTERM)
                    signal.pause()
                if mode == 'raced-rm':
                    print('No such image: ' + image_id, file=sys.stderr)
                    raise SystemExit(1)
                if mode in ('lost-ack', 'fail-present', 'query-fail'):
                    raise SystemExit(7)
            else:
                raise SystemExit('unsupported fake engine call: ' + repr(arguments))
        """)
        )

        state_path = fixture_root / 'engine.json'

        state_path.write_text(
            json.dumps(
                {
                    'images': [
                        'sha256:' + 'a' * 64,
                        'sha256:' + 'b' * 64,
                        'sha256:' + 'c' * 64,
                    ],
                    'list_calls': 0,
                }
            )
        )

        return (engine_script, state_path)

    def _assert_retirement_scenario(self, scenario_name: str, *, recorded_engine: str | None = None) -> None:
        """Run one native scenario and verify its exact retained result."""
        engine_endpoint = 'unix:///fixture.sock'
        old_id = 'sha256:' + 'a' * 64
        current_id = 'sha256:' + 'b' * 64
        foreign_id = 'sha256:' + 'c' * 64

        with tempfile.TemporaryDirectory() as temporary_name:
            fixture_root = pathlib.Path(temporary_name)
            checkout_root = fixture_root / 'project'
            private_tag = image_identity.build_output_tag(checkout_root, 'provider')

            # Exit, outcome, old image remains, attempted removals, inspections, inventories.
            expected_results = {
                'other-engine': (0, 'success', True, [], 0, 0),
                'normal': (0, 'success', False, [old_id], 2, 2),
                'unstarted': (17, 'failure', False, [], 2, 1),
                'lost-ack': (0, 'success', False, [old_id], 2, 2),
                'already-absent': (0, 'success', False, [], 0, 1),
                'initial-inspect': (0, 'success', False, [], 1, 3),
                'recheck-inspect': (0, 'success', False, [], 2, 3),
                'reappeared-initial': (0, 'success', True, [], 1, 3),
                'reappeared': (0, 'success', True, [], 2, 3),
                'reappeared-after-release': (0, 'success', True, [private_tag], 3, 3),
                'raced-rm': (0, 'success', False, [old_id], 2, 2),
                'cancel-inspect': (143, 'failure', False, [], 2, 1),
                'cancel-rm': (143, 'failure', False, [old_id], 2, 2),
                'fail-present': (7, None, True, [old_id], 2, 2),
                'query-fail': (7, None, False, [old_id], 2, 2),
                'partial-inspect': (19, 'failure', True, [], 1, 2),
                'conflicting-recheck': (1, 'failure', True, [], 2, 1),
                'foreign-digest': (0, 'success', True, [], 1, 1),
                'raced-digest': (0, 'success', True, [], 2, 1),
                'borrowed': (0, 'success', True, [], 1, 1),
            }

            (expected_exit_status, expected_outcome, old_remains, expected_removed_ids, inspections, inventories) = expected_results[scenario_name]

            hub_environment = self._seed_checkout(checkout_root, recorded_engine or engine_endpoint)
            tools_directory = self._prepare_owner_tools(fixture_root)
            (engine_script, state_path) = self._write_fake_engine(fixture_root)
            call_path = fixture_root / 'calls.jsonl'

            call_path.touch()

            if scenario_name == 'already-absent':
                work.write_record(state_path, {'images': [current_id, foreign_id], 'list_calls': 0})

            process_environment = (
                os.environ
                | hub_environment
                | {
                    'PROOF_REAL_PYTHON': sys.executable,
                    'PROOF_ENGINE': str(engine_script),
                    'RETIREMENT_CALLS': str(call_path),
                    'RETIREMENT_STATE': str(state_path),
                    'RETIREMENT_MODE': scenario_name,
                    'RETIREMENT_OLD_ID': old_id,
                    'RETIREMENT_CURRENT_ID': current_id,
                    'RETIREMENT_FOREIGN_ID': foreign_id,
                    'RETIREMENT_PROJECT': str(checkout_root),
                    'RETIREMENT_PRIVATE_TAG': private_tag,
                }
            )

            report_lock = observe_report_lease(process_environment)

            retirement_process = subprocess.run(  # ruffer: ignore[ruff-S603] -- Fixed Bash recipe and paths belong to this private fixture.
                [
                    '/bin/bash',
                    '-c',
                    '''set -euo pipefail
git() {
    [[ $# == 5 && $1 == -C && $2 == "$RETIREMENT_PROJECT" && $3 == rev-parse && $4 == --verify && $5 == HEAD ]]
    printf 'a%.0s' {1..40}; printf '\\n'
}
mktemp() {
    if [[ $RETIREMENT_MODE == unstarted && ${external_effect-false} == true ]]; then return 17; fi
    command mktemp "$@"
}
export -f git mktemp
export RETIREMENT_PARENT=$BASHPID
exec bash "$@"
''',
                    'bash',
                    str(tools_directory / 'image_retirement.sh'),
                    str(checkout_root),
                    engine_endpoint,
                ],
                env=process_environment,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )

            retained_paths = re.search(r'Kept operation (/\S+) and client (/\S+);', retirement_process.stderr)

            if retained_paths is not None:
                for retained_path in retained_paths.groups():
                    self.addCleanup(shutil.rmtree, retained_path, ignore_errors=True)

            self.assertEqual('0\n', report_lock.read_text(), retirement_process.stderr)

            if expected_exit_status == 0:
                self.assertRegex(retirement_process.stdout, r'[^\n]\n\Z')

            engine_calls = [json.loads(call_line) for call_line in call_path.read_text().splitlines()]

            if scenario_name == 'other-engine':
                self.assertEqual([], engine_calls)
            else:
                self.assertEqual(1, sum((arguments[:1] == ['compose']) for arguments in engine_calls))

            inspected_ids = [
                image_id
                for engine_arguments in engine_calls
                if engine_arguments[:2] == ['image', 'inspect']
                for image_id in engine_arguments[4:]
            ]

            removed_ids = [
                engine_arguments[-1]
                for engine_arguments in engine_calls
                if engine_arguments[:2] == ['image', 'rm']
            ]

            self.assertEqual(expected_removed_ids, removed_ids)
            self.assertEqual([old_id] * inspections, inspected_ids)
            self.assertEqual(expected_exit_status, retirement_process.returncode, msg=retirement_process.stderr)
            engine_state = json.loads(state_path.read_text())

            self.assertIn(current_id, engine_state['images'])
            self.assertIn(foreign_id, engine_state['images'])
            self.assertEqual(old_remains, old_id in engine_state['images'])

            if scenario_name in ('initial-inspect', 'recheck-inspect', 'raced-rm'):
                self.assertEqual([old_id], engine_state['external_removals'])

            build_records = [
                work.read_record(run_directory / 'images.json')
                for run_directory in sorted((checkout_root / 'tmp').glob('*_build'))
            ]

            old_output = next(
                build_output
                for build_output in build_records
                if build_output['images'][0]['id'] == old_id
            )

            current_output = next(
                build_output
                for build_output in build_records
                if build_output['images'][0]['id'] == current_id
            )

            self.assertEqual(
                (expected_outcome == 'success') and (not old_remains),
                old_output.get('images_retired') is True
            )

            self.assertNotIn('images_retired', current_output)

            self.assertEqual(inventories, engine_state['list_calls'])

            retirement_runs = list((checkout_root / 'tmp').glob('*_retire*'))

            self.assertEqual(1, len(retirement_runs))
            retirement_run = retirement_runs[0]

            if expected_outcome is None:
                self.assertTrue(retirement_run.name.endswith('.in-progress'))
                receipt_path = retirement_run / 'retirement.json'

                if receipt_path.exists():
                    self.assertNotIn('removed', work.read_record(receipt_path))

                self.assertIsNotNone(retained_paths, msg=retirement_process.stderr)
            else:
                if expected_outcome == 'failure':
                    self.assertTrue(retirement_run.name.endswith('.failed'))
                else:
                    self.assertFalse(retirement_run.name.endswith(('.failed', '.in-progress')))

                retirement_facts = work.read_record(retirement_run / 'retirement.json')

                self.assertEqual(expected_outcome, retirement_facts['outcome'])
                self.assertEqual(expected_exit_status, retirement_facts['exit_status'])
                self.assertEqual(expected_removed_ids, retirement_facts.get('removed', []))

                if scenario_name in ('lost-ack', 'raced-rm', 'cancel-rm'):
                    original_status = {'lost-ack': 7, 'raced-rm': 1, 'cancel-rm': 143}[scenario_name]

                    self.assertIn(
                        f'image removal exited with status {original_status}',
                        (retirement_run / 'logs/image-commands.log').read_text(),
                    )
