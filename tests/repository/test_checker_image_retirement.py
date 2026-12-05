"""SDK image facts preserve current selections before shared retirement."""

from tools.container_guard import require_container

require_container()

import json
import pathlib
import tempfile
import unittest

from operations.docker.adapters.docker_inspection import retained_image_ids, sdk_image_ownership
from host.tools.image_retirement import metadata, select_images

CURRENT = ("a" * 64, "b" * 64, "f" * 64)
OLD = "c" * 64
IDENTIFIER = "sha256:" + "d" * 64


def image(**fields):
    return {
        "Id": IDENTIFIER,
        "Labels": {"org.nmr-provider-tools.inputs": OLD},
        "RepoTags": ["nmr-provider-tools/checker:" + OLD],
        "RepoDigests": [],
    } | fields


def eligible_images(images):
    inspected_images = metadata("\n".join(json.dumps(image) for image in images))

    return select_images(inspected_images, sdk_image_ownership(inspected_images, CURRENT, set()))


class ImageRetirementTests(unittest.TestCase):
    def test_legacy_delivery_metadata_preserves_only_that_image(self):
        legacy = image(Id="sha256:" + "e" * 64, Labels={"org.nmr-provider-tools.role": "delivery"}, RepoTags=[])

        self.assertEqual([IDENTIFIER], eligible_images([legacy, image()]))

    def test_obsolete_image_is_eligible_without_age_grace(self):
        newly_created = image(Created="2099-01-01T00:00:00Z")

        self.assertEqual([IDENTIFIER], eligible_images([newly_created]))

    def test_current_inputs_and_unknown_aliases_remain(self):
        cases = [
            image(
                Labels={"org.nmr-provider-tools.inputs": CURRENT[0]},
                RepoTags=["nmr-provider-tools/checker:" + CURRENT[0]],
            ),
            image(RepoTags=["foreign/retained:latest"]),
            image(RepoTags=["nmr-provider-tools/base-operation:held"]),
            image(RepoDigests=["foreign/retained@sha256:" + "f" * 64]),
            image(RepoTags=["nmr-provider-tools/checker:" + OLD, "foreign/retained:latest"]),
            image(
                Labels={
                    "org.nmr-provider-tools.role": "delivery",
                    "org.nmr-provider-tools.inputs": OLD,
                    "org.nmr-provider-tools.recipe": CURRENT[1],
                },
                RepoTags=[],
            ),
            image(Labels={}, RepoTags=["nmr-provider-tools/wheelhouse-tool:local"]),
        ]

        for image_case in cases:
            with self.subTest(value=image_case):
                self.assertEqual([], eligible_images([image_case]))

        for tags in ([], ["nmr-provider-tools/wheelhouse-tool:local"]):
            with self.subTest(tags=tags):
                retired_owner = image(Labels={"org.nmr-provider-tools.role": "wheelhouse-tool"}, RepoTags=tags)

                self.assertEqual([], eligible_images([retired_owner]))

    def test_known_retained_build_receipt_protects_exact_image(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            operation = root / "nmr-provider-tools.abcdefgh"

            operation.mkdir()
            receipt = operation / "built-image"

            receipt.write_text(IDENTIFIER + "\n")
            self.assertEqual(retained_image_ids(root), {IDENTIFIER})
            receipt.unlink()
            self.assertEqual(retained_image_ids(root), set())
            receipt.write_text("partial")
            self.assertEqual(retained_image_ids(root), set())

            receipt.write_text(IDENTIFIER + ("\n"
                "\n"))

            self.assertEqual(retained_image_ids(root), set())
            unrelated = root / "other-owner"

            unrelated.mkdir()
            (unrelated / "built-image").write_text(IDENTIFIER)
            self.assertEqual(retained_image_ids(root), set())
