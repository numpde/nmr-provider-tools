"""Delivery captures exact artifact identities and requires both build processes."""

from contextlib import redirect_stdout
import hashlib
import io
import json
import re
import pathlib
import subprocess
import tarfile
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from operations.delivery import build_inputs
from acquisition_tool import context as exporter
from acquisition_tool.context import stream_context
from tools.adapters.pip_install import hashed_requirement


class DeliveryReleaseTests(unittest.TestCase):
    def test_failed_offline_check_is_fatal(self):
        output = io.StringIO()

        arguments = [
            "build_inputs",
            "check",
            "--pin",
            "/pin.json",
            "--runtime-lock",
            "/runtime.lock",
            "--pool",
            "/pool",
        ]

        with (
            patch("sys.argv", arguments),
            patch.object(build_inputs, "check_release", side_effect=subprocess.CalledProcessError(1, "pip")),
            redirect_stdout(output),
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                build_inputs.main()

        self.assertEqual("", output.getvalue())

    def test_captured_selection_streams_verified_bytes_and_hashed_installation_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            pool = root / "pool"

            pool.mkdir()
            dependency = pool / "dependency-1.0-py3-none-any.whl"

            dependency.write_bytes(b"dependency")
            pin = root / "release.json"

            pin.write_text("captured release")
            lock = root / "runtime.lock"

            lock.write_text("captured runtime")
            destination = root / "context"
            template = destination / "operations/delivery/image/Dockerfile"

            template.parent.mkdir(parents=True)

            template.write_text("FROM scratch\n"
                "# selected-wheel-inputs\n")

            (destination / "requirements").mkdir()
            installer = {"name": "pip-1-py3-none-any.whl", "sha256": hashlib.sha256(b"pip").hexdigest()}

            (pool / installer["name"]).write_bytes(b"pip")
            checksum = hashlib.sha256(dependency.read_bytes()).hexdigest()

            def checked(captured_pin, captured_lock, selected_pool):
                self.assertEqual("captured release", captured_pin.read_text())
                self.assertEqual("captured runtime", captured_lock.read_text())
                self.assertEqual(pool, selected_pool)

                return {"files": {dependency.name: checksum}}

            with (
                patch.object(build_inputs, "check_release", side_effect=checked),
                patch.object(build_inputs, "installer_release", return_value=installer),
            ):
                build_inputs.capture_image_inputs(pin, lock, pool, destination)

            manifest = json.loads((destination / "provider-core-stream.json").read_text())
            output = io.BytesIO()

            stream_context(manifest, output)

            with tarfile.open(fileobj=io.BytesIO(output.getvalue())) as archive:
                self.assertEqual(b"dependency", archive.extractfile("wheelhouse/" + dependency.name).read())

            self.assertEqual(
                "file:///wheels/" + dependency.name + " --hash=sha256:" + checksum + "\n",
                (destination / "provider-core-install.lock").read_text(),
            )

            dependency.write_bytes(b"mutated")

            with self.assertRaisesRegex(ValueError, "SHA-256"):
                stream_context(manifest, io.BytesIO())

    def test_failed_selection_never_publishes_stream_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            pin = root / "release.json"

            pin.write_text("release")
            lock = root / "runtime.lock"

            lock.write_text("runtime")
            destination = root / "context"

            destination.mkdir()

            with patch.object(build_inputs, "check_release", side_effect=subprocess.CalledProcessError(1, "pip")):
                with self.assertRaises(subprocess.CalledProcessError):
                    build_inputs.capture_image_inputs(pin, lock, root, destination)

            self.assertFalse((destination / "provider-core-stream.json").exists())

    def test_changed_runtime_lock_rejects_recorded_release(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            lock = root / "runtime.lock"

            lock.write_text("changed")
            pin = root / "release.json"

            pin.write_text(json.dumps({"version": "1.2.3", "wheel_sha256": "a" * 64, "install_lock_sha256": "b" * 64}))

            with self.assertRaisesRegex(ValueError, "install_lock_sha256"):
                build_inputs.check_release(pin, lock, root)

    def test_build_pipeline_rejects_late_export_or_builder_failure(self):
        script = pathlib.Path(build_inputs.__file__).with_name("build_image.sh").read_text()
        match = re.search(r"900 stdio bash -o pipefail -c '(.*?)' bash", script, re.DOTALL)

        self.assertIsNotNone(match)

        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            source = root / "payload"

            source.write_bytes(b"verified")
            manifest = root / "manifest.json"

            manifest.write_text(
                json.dumps(
                    [
                        {
                            "path": str(source),
                            "destination": "payload",
                            "sha256": hashlib.sha256(b"verified").hexdigest(),
                            "executable": False,
                        }
                    ]
                )
            )

            for (valid_bytes, builder_status) in ((True, 0), (False, 0), (True, 8)):
                # silent-defaults: allow-contract -- The fixture deliberately chooses matching or corrupted bytes to exercise both exporter outcomes.
                source.write_bytes(b"verified" if valid_bytes else b"mutated!")

                builder_command = f"cat >/dev/null; exit {builder_status}"  # machine-string: The shell exit command requires a numeric status without expression labels.

                pipeline_result = subprocess.run(
                    [
                        "bash",  # Use the same shell as the production pipeline.
                        "-o",  # Enable the production pipeline status policy.
                        "pipefail",  # Require the exporter and builder to succeed.
                        "-c",  # Evaluate the captured production pipeline body.
                        match[1],  # Exercise the actual delivery build command.
                        "bash",  # Name this shell invocation.
                        exporter.__file__,  # Execute the shared context producer.
                        str(manifest),  # Supply the captured file identities.
                        "bash",  # Simulate the receiving builder process.
                        "-c",  # Consume the entire stream before reporting status.
                        builder_command,  # Return the chosen builder outcome.
                    ],
                    stderr=subprocess.PIPE,
                )

                self.assertEqual(valid_bytes and (builder_status == 0), pipeline_result.returncode == 0)


class DeliveryAcquisitionTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()

        self.addCleanup(temporary.cleanup)
        fixture_root = pathlib.Path(temporary.name)
        self.pool = fixture_root / "pool"

        self.pool.mkdir()
        self.sdk_name = "provider_core-1.2.3-py3-none-any.whl"
        self.source_name = "nmr_diagnostics-0.1.1-py3-none-any.whl"

        self.published = {
            self.sdk_name: self.wheel_bytes("provider-core", "1.2.3"),
            self.source_name: self.wheel_bytes("nmr-diagnostics", "0.1.1"),
        }

        self.hashes = {filename: hashlib.sha256(content).hexdigest() for (filename, content) in self.published.items()}
        self.runtime_lock = fixture_root / "runtime.lock"

        self.runtime_lock.write_text(hashed_requirement("nmr-diagnostics", "0.1.1", self.hashes[self.source_name]))

        install_lock = (
            self.runtime_lock.read_text().rstrip()
            + "\n"
            + hashed_requirement("provider-core", "1.2.3", self.hashes[self.sdk_name])
        )

        self.declaration = {
            "version": "1.2.3",
            "wheel_sha256": self.hashes[self.sdk_name],
            "install_lock_sha256": hashlib.sha256(install_lock.encode()).hexdigest(),
            "runtime_wheels": {self.source_name: self.hashes[self.source_name]},
            "runtime_sources": {self.source_name: "https://github.example/releases/" + self.source_name},
        }

        self.pin = fixture_root / "delivery.json"

        self.pin.write_text(json.dumps(self.declaration))

    @staticmethod
    def wheel_bytes(distribution: str, version: str) -> bytes:
        archive_bytes = io.BytesIO()
        prefix = f"{distribution.replace('-', '_')}-{version}.dist-info"

        with zipfile.ZipFile(archive_bytes, "w") as archive:
            archive.writestr(f"{prefix}/METADATA",
                f"Metadata-Version: 2.1\n"
                f"Name: {distribution}\n"
                f"Version: {version}\n")

            archive.writestr(f"{prefix}/WHEEL",
                "Wheel-Version: 1.0\n"
                "Root-Is-Purelib: true\n"
                "Tag: py3-none-any\n")

            archive.writestr(f"{prefix}/RECORD", "")

        return archive_bytes.getvalue()

    def publish_artifact(self, selected_pool: pathlib.Path, artifact: dict[str, str]) -> None:
        self.assertEqual(self.pool, selected_pool)
        filename = artifact["name"]

        self.assertEqual(self.hashes[filename], artifact["sha256"])

        if filename == self.source_name:
            self.assertEqual(self.declaration["runtime_sources"][filename], artifact["url"])

        (self.pool / filename).write_bytes(self.published[filename])

    def test_cold_acquisition_fetches_declared_source_before_pip(self) -> None:
        self.assertEqual([], list(self.pool.iterdir()))

        def require_source(selected_pool: pathlib.Path, lock: pathlib.Path) -> None:
            self.assertEqual(self.pool, selected_pool)
            self.assertEqual(self.published[self.source_name], (selected_pool / self.source_name).read_bytes())
            self.assertIn(self.hashes[self.sdk_name], lock.read_text())

        with (
            patch.object(build_inputs, "acquire_artifact", side_effect=self.publish_artifact) as artifact_transport,
            patch.object(build_inputs, "acquire_requirements", side_effect=require_source),
            patch.object(build_inputs, "check_release", wraps=build_inputs.check_release) as final_selection,
        ):
            build_inputs.acquire_release(self.pin, self.runtime_lock, self.pool)

        self.assertEqual(
            [self.sdk_name, self.source_name],
            [
                call.args[1]["name"]
                for call in artifact_transport.call_args_list
            ]
        )

        final_selection.assert_called_once_with(self.pin, self.runtime_lock, self.pool)
        self.assertEqual(set(self.published), {path.name for path in self.pool.glob("*.whl")})

    def test_invalid_sources_refuse_before_any_download(self) -> None:
        source_url = self.declaration["runtime_sources"][self.source_name]

        invalid_sources = (
            {self.source_name: source_url.replace("https:", "http:")},
            {self.source_name: source_url.replace("https://", "https://user:password@")},
            {self.source_name: source_url + "?token=private"},
            {self.source_name: source_url + "#artifact"},
            {self.source_name: "https://github.example/other.whl"},
            {"unselected-1-py3-none-any.whl": "https://github.example/unselected-1-py3-none-any.whl"},
        )

        for sources in invalid_sources:
            with self.subTest(sources=sources):
                self.pin.write_text(json.dumps(self.declaration | {"runtime_sources": sources}))

                with (
                    patch.object(build_inputs, "acquire_artifact") as artifact_transport,
                    patch.object(build_inputs, "acquire_requirements") as pip_transport,
                ):
                    with self.assertRaises(ValueError):
                        build_inputs.acquire_release(self.pin, self.runtime_lock, self.pool)

                artifact_transport.assert_not_called()
                pip_transport.assert_not_called()
                self.assertEqual([], list(self.pool.iterdir()))

    def test_invalid_source_digest_refuses_before_download(self) -> None:
        self.pin.write_text(json.dumps(self.declaration | {"runtime_wheels": {self.source_name: "not-a-digest"}}))

        with (
            patch.object(build_inputs, "acquire_artifact") as artifact_transport,
            patch.object(build_inputs, "acquire_requirements") as pip_transport,
        ):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                build_inputs.acquire_release(self.pin, self.runtime_lock, self.pool)

        artifact_transport.assert_not_called()

        pip_transport.assert_not_called()

    def test_source_failure_keeps_original_cause_without_pip_or_success(self) -> None:
        transport_failure = subprocess.CalledProcessError(1, ["public-source-download"])

        def fail_source(selected_pool: pathlib.Path, artifact: dict[str, str]) -> None:
            if artifact["name"] == self.source_name:
                raise transport_failure

            self.publish_artifact(selected_pool, artifact)

        with (
            patch.object(build_inputs, "acquire_artifact", side_effect=fail_source),
            patch.object(build_inputs, "acquire_requirements") as pip_transport,
            patch.object(build_inputs, "check_release") as final_selection,
        ):
            with self.assertRaises(subprocess.CalledProcessError) as failure:
                build_inputs.acquire_release(self.pin, self.runtime_lock, self.pool)

        self.assertIs(transport_failure, failure.exception)
        pip_transport.assert_not_called()
        final_selection.assert_not_called()
        self.assertTrue((self.pool / self.sdk_name).exists())
        self.assertFalse((self.pool / self.source_name).exists())


if __name__ == "__main__":
    unittest.main()
