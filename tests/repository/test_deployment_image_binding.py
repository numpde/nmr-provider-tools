"""Engine response order cannot decide which admitted image a role receives."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.container_guard import require_container

require_container()

from hub import image_build, image_identity  # ruffer: ignore[ruff-E402] -- Container admission precedes test imports.

from hub.deployment import (
    observed_service_images,
)  # ruffer: ignore[ruff-E402] -- Container admission precedes test imports.

from hub.work import (
    read_record,
    write_record,
)  # ruffer: ignore[ruff-E402] -- Container admission precedes test imports.


class DeploymentImageBindingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.run = self.root / 'tmp/run'
        self.inputs = self.run / 'inputs'

        (self.inputs / 'image-selection').mkdir(parents=True)
        self.output = self.inputs / 'image-facts.json'
        self.references = ['fixture:geometry', 'fixture:provider', 'fixture:geometry']

        self.rendered = {
            'services': {
                'provider': {'image': 'fixture:provider'},
                'reader': {'image': 'fixture:geometry'},
                'smiles': {'image': 'fixture:geometry'},
                'manual': {'image': 'fixture:provider', 'profiles': ['manual']},
            }
        }

        self.provider = {'id': 'sha256:' + 'a' * 64, 'user': '65532:65532', 'labels': {}}
        self.geometry = {'id': 'sha256:' + 'b' * 64, 'user': '65532:65532', 'labels': {}}

        self.selection = {
            'services': {
                role: {
                    'reference': service['image'],
                    'image': (self.geometry if role in ('reader', 'smiles') else self.provider)['id'],
                }
                for (role, service) in self.rendered['services'].items()
            }
        }

        write_record(self.inputs / 'rendered.json', self.rendered)
        write_record(self.inputs / 'image-selection/deployment.json', self.selection)

    def request(self):
        image_build.main(
            [
                'deployment-inspection-images',
                str(self.run),
                str(self.output) + '.argv',
                *self.references,
            ]
        )

    def bind(self, observations):
        Path(str(self.output) + '.raw.jsonl').write_text(''.join((json.dumps(row) + '\n') for row in observations))
        image_build.main(['deployment-inspection-facts', str(self.run), str(self.output), *self.references])

    def test_reordered_and_repeated_observations_bind_shared_images_without_adding_roles(self):
        self.geometry['user'] = '1000:1001'

        self.request()
        self.bind([self.provider, self.geometry, self.geometry])
        images = observed_service_images(self.rendered, ('smiles', 'provider', 'reader'), image_facts_path=self.output)

        self.assertEqual(
            ['1000:1001', '65532:65532', '1000:1001', ''],
            (self.inputs / 'image-users.argv').read_text().split('\0'),
        )

        self.assertEqual(['smiles', 'provider', 'reader'], list(images))
        self.assertEqual(self.geometry, images['reader'])
        self.assertEqual(self.geometry, images['smiles'])
        self.assertEqual(self.provider, images['provider'])
        self.assertNotIn('manual', images)
        self.assertEqual({'fixture:provider', 'fixture:geometry'}, set(read_record(self.output)))

    def test_missing_unexpected_or_conflicting_observations_never_replace_verified_facts(self):
        private_label = 'PRIVATE-ENGINE-LABEL-CANARY'
        unexpected = self.provider | {'id': 'sha256:' + 'c' * 64, 'labels': {'private': private_label}}
        conflicting = self.geometry | {'user': '1000:1000'}

        for (observations, reason) in (
            ([self.provider], 'missing_ids='),
            ([self.provider, self.geometry, unexpected], 'unexpected_ids='),
            ([self.provider, self.geometry, conflicting], 'conflicting observations'),
            ([self.provider, self.geometry | {'id': private_label}], 'image identity'),
            ([self.provider, {}], 'observation_index='),
            ([self.provider, []], 'observation_index='),
        ):
            with self.subTest(reason=reason):
                self.request()
                write_record(self.output, {'previous': 'verified facts'})
                original = self.output.read_bytes()

                with self.assertRaises(ValueError) as refusal:
                    self.bind(observations)

                self.assertIn(reason, str(refusal.exception))
                self.assertNotIn(private_label, str(refusal.exception))
                self.assertEqual(original, self.output.read_bytes())

    def test_explicit_role_projection_requires_every_requested_role_before_returning_a_map(self):
        self.references = ['fixture:provider']

        self.request()
        self.bind([self.provider])

        with self.assertRaisesRegex(ValueError, "role='reader'"):
            observed_service_images(self.rendered, ('provider', 'reader'), image_facts_path=self.output)

    def test_non_json_engine_output_keeps_its_parse_cause_without_publishing_facts(self):
        self.request()

        Path(str(self.output) + '.raw.jsonl').write_text('not JSON')

        with self.assertRaises(ValueError) as refusal:
            image_build.main(['deployment-inspection-facts', str(self.run), str(self.output), *self.references])

        self.assertIsInstance(refusal.exception.__cause__, json.JSONDecodeError)
        self.assertIn('observation_index=0', str(refusal.exception))
        self.assertFalse(self.output.exists())

    def test_role_reference_or_identity_disagreement_is_rejected_before_publishing(self):
        for (field, value) in (('reference', 'fixture:another'), ('image', self.geometry['id'])):
            with self.subTest(field=field):
                self.request()
                changed = json.loads(json.dumps(self.selection))
                changed['services']['provider'][field] = value

                write_record(self.inputs / 'image-selection/deployment.json', changed)

                with self.assertRaises(ValueError) as refusal:
                    self.bind([self.geometry, self.provider])

                self.assertIn("role='provider'", str(refusal.exception))
                self.assertFalse(self.output.exists())
                write_record(self.inputs / 'image-selection/deployment.json', self.selection)

    def test_shared_reference_cannot_hide_a_conflicting_admitted_role_id(self):
        self.selection['services']['manual']['image'] = self.geometry['id']

        write_record(self.inputs / 'image-selection/deployment.json', self.selection)
        self.request()

        with self.assertRaisesRegex(ValueError, "role='manual'"):
            self.bind([self.provider, self.geometry])

        self.assertFalse(self.output.exists())

    def test_repository_digest_uses_acquired_config_identity_and_keeps_its_original_key(self):
        external_reference = 'registry.example/sidecar@sha256:' + 'd' * 64
        self.rendered['services']['sidecar'] = {'image': external_reference}
        self.references = [external_reference]

        write_record(self.inputs / 'rendered.json', self.rendered)
        write_record(self.inputs / 'request.json', {'engine': 'fixture-engine'})

        with patch.object(image_identity, 'acquired_image', return_value=self.provider['id']) as acquired:
            self.request()

        acquired.assert_called_once_with(self.root, 'fixture-engine', external_reference)
        self.bind([self.provider])

        self.assertEqual({external_reference: self.provider}, read_record(self.output))

        self.assertEqual(
            {'sidecar': self.provider},
            observed_service_images(self.rendered, ('sidecar',), image_facts_path=self.output),
        )
