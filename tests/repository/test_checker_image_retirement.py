"""Shared retirement preserves selected outputs and unowned image aliases."""

from tools.container_guard import require_container

require_container()

import json
import unittest

from host.tools.image_retirement import metadata, select_images


class ImageRetirementTests(unittest.TestCase):
    def setUp(self) -> None:
        self.image_id = 'sha256:' + 'd' * 64
        self.owned_tag = 'nmr-provider-tools/checker:local'

        self.image = {
            'Id': self.image_id,
            'Labels': {},
            'RepoTags': [self.owned_tag],
            'RepoDigests': [],
        }

        self.ownership = {'owned': {self.image_id: [self.owned_tag]}, 'protected': []}

    def test_obsolete_image_is_eligible_without_age_grace(self) -> None:
        newly_created = self.image | {'Created': '2099-01-01T00:00:00Z'}
        inspected_images = metadata(json.dumps(newly_created))

        self.assertEqual([self.image_id], select_images(inspected_images, self.ownership))

    def test_current_inputs_and_unknown_aliases_remain(self) -> None:
        inspected_images = metadata(json.dumps(self.image))
        current_output = self.ownership | {'protected': [self.image_id]}

        self.assertEqual([], select_images(inspected_images, current_output))

        for foreign_reference in (
            {'RepoTags': ['foreign/retained:latest']},
            {'RepoTags': [self.owned_tag, 'foreign/retained:latest']},
            {'RepoDigests': ['foreign/retained@sha256:' + 'f' * 64]},
        ):
            with self.subTest(reference=foreign_reference):
                inspected_images = metadata(json.dumps(self.image | foreign_reference))

                self.assertEqual([], select_images(inspected_images, self.ownership))
