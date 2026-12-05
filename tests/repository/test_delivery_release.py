"""Delivery admits its issued SDK artifact from the common checked environment."""

from contextlib import redirect_stdout
import io
import json
import pathlib
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from operations.delivery import build_inputs


class DeliveryReleaseTests(unittest.TestCase):
    def test_failed_offline_check_is_fatal(self):
        output = io.StringIO()
        failure = ValueError("issued SDK artifact differs")
        arguments = ["build_inputs", "--pin", "/pin.json", "--checked", "/checked.json"]

        with (
            patch("sys.argv", arguments),
            patch.object(build_inputs, "check_release", side_effect=failure) as admission,
            redirect_stdout(output),
        ):
            with self.assertRaises(ValueError) as caught:
                build_inputs.main()

        self.assertIs(failure, caught.exception)
        admission.assert_called_once_with(release_pin=pathlib.Path("/pin.json"), checked_selection=pathlib.Path("/checked.json"))
        self.assertEqual("", output.getvalue())

    def test_checked_selection_rejects_a_different_issued_release(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            pin = root / "release.json"
            checked = root / "checked.json"
            release = {"version": "1.2.3", "wheel_sha256": "a" * 64}
            artifact = {"filename": "provider_core-1.2.3-py3-none-any.whl", "sha256": "a" * 64}

            pin.write_text(json.dumps(release))
            checked.write_text(json.dumps({"artifact_entries": [artifact]}))

            self.assertEqual(release, build_inputs.check_release(release_pin=pin, checked_selection=checked))

            for entries in (
                [],
                [artifact | {"filename": "provider_core-1.2.4-py3-none-any.whl"}],
                [artifact | {"sha256": "b" * 64}],
                [artifact, artifact],
            ):
                with self.subTest(entries=entries):
                    checked.write_text(json.dumps({"artifact_entries": entries}))

                    with self.assertRaisesRegex(ValueError, "issued SDK wheel"):
                        build_inputs.check_release(release_pin=pin, checked_selection=checked)


class DeliveryAcquisitionTests(unittest.TestCase):
    def test_declared_source_matches_the_issued_sdk_identity(self) -> None:
        repository = pathlib.Path(build_inputs.__file__).resolve().parents[2]
        release = json.loads((repository / "requirements/delivery-release.json").read_bytes())
        declaration = tomllib.loads((repository / "requirements/delivery.pyproject.toml").read_text())
        filename = f"provider_core-{release['version']}-py3-none-any.whl"
        source = declaration["tool"]["wheelhouse"]["sources"]["provider-core"]

        self.assertEqual([f"provider-core[api]=={release['version']}"], declaration["project"]["dependencies"])

        self.assertEqual(
            {
                "wheel": f"https://github.com/numpde/nmr-provider-tools/releases/download/v{release['version']}/{filename}",
                "sha256": release["wheel_sha256"],
            },
            source,
        )


if __name__ == "__main__":
    unittest.main()
