"""Pinned setup authenticates retained inputs and preserves honest publication."""

from tools.container_guard import require_container

require_container()

import hashlib
import gzip
import http.client
import http.server
import importlib
import io
import json
import os
import pathlib
import shutil
import socket
import socketserver
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from contextlib import nullcontext
from unittest.mock import patch

from acquisition_tool.adapters import public_release
from tests.repository import test_acquisition_bundle as bundle_tests
from tests.repository.quality.sources import ROOT


def asset_response(payload: bytes) -> io.BytesIO:
    response = io.BytesIO(payload)
    response.headers = {"Content-Length": str(len(payload))}

    return response


class SourceUpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        """Import the cold proxy from its built archive and restore import state."""
        captured_bundle = tempfile.TemporaryDirectory()

        cls.addClassCleanup(captured_bundle.cleanup)
        bundle_root = pathlib.Path(captured_bundle.name)
        bundle_fixture = bundle_tests.AcquisitionBundleTests()
        (bundle_source, sdk_wheel, _identity, bootstrap_pin) = bundle_fixture.fixture(bundle_root)
        acquisition_archive = bundle_root / "acquisition.tar.gz"

        bundle_fixture.build(bundle_root, acquisition_archive, bundle_source, sdk_wheel, bootstrap_pin)
        extracted_source = bundle_root / "extracted"

        extracted_source.mkdir()

        with tarfile.open(acquisition_archive) as bundled_members:
            bundled_members.extractall(extracted_source, filter="data")

        module_cache = patch.dict(sys.modules)

        module_cache.start()
        cls.addClassCleanup(module_cache.stop)

        for module_name in tuple(sys.modules):
            if (
                (module_name in {"acquisition_tool", "provider_core", "hub"}) or
                module_name.startswith(
                    ("acquisition_tool.", "provider_core.", "hub.")
                )
            ):
                del sys.modules[module_name]

        import_path = patch.object(sys, "path", [str(extracted_source), *sys.path])

        import_path.start()
        cls.addClassCleanup(import_path.stop)
        cls.downloader = importlib.import_module("acquisition_tool.source_download")
        cls.source_updates = importlib.import_module("acquisition_tool.source_update")
        cls.public_release = importlib.import_module("acquisition_tool.adapters.public_release")

        for owner in (cls.downloader, cls.source_updates, cls.public_release):
            if not pathlib.Path(owner.__file__).resolve().is_relative_to(extracted_source):
                raise AssertionError("Source maintenance must execute from the captured acquisition archive")

    def test_downloader_help_lists_the_update_command(self) -> None:
        """The issued CLI must advertise version selection alongside cold setup."""

        with (
            patch.object(sys, "argv", ["source_download", "--help"]),
            patch.object(sys, "stdout", new_callable=io.StringIO) as command_help,
            self.assertRaises(SystemExit) as help_exit,
        ):
            self.downloader.main()

        self.assertEqual(0, help_exit.exception.code)
        self.assertIn("update", command_help.getvalue())

    def test_digest_pinned_images_reuse_native_cache_without_hiding_lookup_or_integrity_failure(self) -> None:
        expected_digest = "sha256:" + "a" * 64
        image_reference = "registry.example/image@" + expected_digest
        exported_digest = "sha256:" + "d" * 64

        for (scenario, lookup_status, observed_digest, expected_error) in (
            ("cached", 0, expected_digest, None),
            ("missing", 1, expected_digest, None),
            ("lookup failure", 125, expected_digest, subprocess.CalledProcessError),
            ("wrong cached digest", 0, "sha256:" + "b" * 64, ValueError),
            ("registry name in archive", 0, expected_digest, ValueError),
        ):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as temporary:
                output_directory = pathlib.Path(temporary) / "images"
                native_commands: list[list[str]] = []

                def invoke_podman(command_arguments: list[str], **options: object) -> subprocess.CompletedProcess[str]:
                    native_commands.append(command_arguments)

                    if command_arguments[2:4] == ["image", "exists"]:
                        return subprocess.CompletedProcess(command_arguments, lookup_status)

                    if command_arguments[2:4] == ["image", "inspect"]:
                        image_metadata = {
                            "Digest": observed_digest,
                            "Id": "c" * 64,
                            "Os": "linux",
                            "Architecture": "amd64",
                        }

                        return subprocess.CompletedProcess(command_arguments, 0, stdout=json.dumps([image_metadata]))

                    if command_arguments[2] == "push":
                        self.assertEqual(image_reference, command_arguments[-2])
                        transport, archive_name, archive_reference = command_arguments[-1].split(":", 2)
                        self.assertEqual("oci-archive", transport)
                        self.assertEqual("localhost/nmr-provider-tools/input:" + "c" * 64, archive_reference)
                        if scenario == "registry name in archive":
                            archive_reference = image_reference
                        descriptor = {
                            "digest": exported_digest,
                            "annotations": {"org.opencontainers.image.ref.name": archive_reference},
                        }
                        archive_index = json.dumps({"manifests": [descriptor]}).encode()
                        archive_member = tarfile.TarInfo("index.json")
                        archive_member.size = len(archive_index)

                        with tarfile.open(options["cwd"] / archive_name, "w") as archive:
                            archive.addfile(archive_member, io.BytesIO(archive_index))

                    return subprocess.CompletedProcess(command_arguments, 0)

                image_command = [
                    "source_download",
                    "images",
                    "--interface",
                    "selected-wlan",
                    "--destination",
                    str(output_directory),
                    image_reference,
                ]

                with (
                    patch.object(sys, "argv", image_command),
                    patch.object(self.downloader, "bound_proxy") as proxy,
                    patch.object(self.downloader, "capture_dns_servers", return_value=("192.0.2.1",)),
                    patch.object(self.downloader.subprocess, "run", side_effect=invoke_podman),
                ):
                    proxy.return_value.__enter__.return_value = 32123

                    with self.assertRaises(expected_error) if expected_error else nullcontext() as failure:
                        self.downloader.main()

                    proxy.assert_called_once_with("selected-wlan", dns_servers=("192.0.2.1",))

                pulls = [command_arguments for command_arguments in native_commands if command_arguments[2] == "pull"]

                self.assertEqual(1 if lookup_status == 1 else 0, len(pulls))
                self.assertEqual(image_reference, native_commands[0][-1])

                if expected_error is None:
                    selection = json.loads((output_directory / "selection.json").read_text())

                    self.assertEqual(image_reference, selection[0]["reference"])
                    self.assertEqual(exported_digest, selection[0]["id"])
                    self.assertTrue((output_directory / selection[0]["archive"]).is_file())
                else:
                    self.assertFalse((output_directory / "selection.json").exists())
                    if scenario == "registry name in archive":
                        self.assertIn("archive_reference", str(failure.exception))
                    else:
                        self.assertFalse((output_directory / "0.tar").exists())

    def test_manifest_distinguishes_record_types_from_unsupported_values(self):
        manifest = self.manifest("1.0.0", self.old)

        for changes in ({"source_revision": []}, {"payload_files": []}, {"dependency_inputs": []}):
            with self.subTest(changes=changes), self.assertRaises(TypeError):
                self.source_updates.read_manifest(json.dumps(manifest | changes))

        for changes in ({"source_revision": "bad"}, {"payload_files": {}}, {"dependency_inputs": {"wheel.pyz": "bad"}}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.source_updates.read_manifest(json.dumps(manifest | changes))

    def test_manifest_reports_invalid_payload_metadata_fields(self):
        member_name = "acquisition_tool/old.py"

        for (field_changes, exception_type, diagnostic) in (
            ({"sha256": "bad"}, ValueError, "sha256"),
            ({"sha256": []}, ValueError, "sha256"),
            ({"size": -1}, ValueError, "entry_size=-1"),
            ({"size": True}, TypeError, "entry_size"),
            ({"mode": 0o600}, ValueError, "entry_mode=600 (octal); JSON mode must be 420 or 493"),
            ({"mode": True}, TypeError, "entry_mode"),
        ):
            with self.subTest(field_changes=field_changes):
                manifest = self.manifest("1.0.0", self.old)

                manifest["payload_files"][member_name].update(field_changes)

                with self.assertRaises(exception_type) as caught:
                    self.source_updates.read_manifest(json.dumps(manifest))

                self.assertIn(diagnostic, str(caught.exception))
                self.assertIn(member_name, str(caught.exception))

        manifest = self.manifest("1.0.0", self.old)

        del manifest["payload_files"][member_name]["sha256"]

        with self.assertRaisesRegex(ValueError, "metadata must contain exactly sha256, size and mode"):
            self.source_updates.read_manifest(json.dumps(manifest))

    def test_manifest_reports_missing_and_unexpected_top_level_fields(self):
        manifest = self.manifest("1.0.0", self.old)

        del manifest["source_revision"]
        manifest["unexpected"] = True

        with self.assertRaises(ValueError) as caught:
            self.source_updates.read_manifest(json.dumps(manifest))

        self.assertIn("missing_manifest_fields=['source_revision']", str(caught.exception))
        self.assertIn("unexpected_manifest_fields=['unexpected']", str(caught.exception))

    def test_manifest_identifies_inventory_conflicts(self):
        manifest = self.manifest("1.0.0", self.old)
        metadata = manifest["payload_files"]["acquisition_tool/old.py"]

        for payload_files in [
            {},
            {"acquisition-manifest.json": metadata},
            {"ancestor": metadata, "ancestor/child": metadata},
        ]:
            with self.subTest(payload_files=payload_files):
                with self.assertRaises(ValueError):
                    self.source_updates.read_manifest(json.dumps(manifest | {"payload_files": payload_files}))

    def test_manifest_reports_the_invalid_release_identity(self):
        for (changes, expected_requirement, expected_field) in (
            (
                {"release_version": "latest"},
                "must be X.Y.Z in ASCII digits without leading zeroes",
                "manifest_release_version='latest'",
            ),
            (
                {"source_revision": "not-a-revision"},
                "revision must be 40 lowercase hexadecimal characters",
                "manifest_source_revision='not-a-revision'",
            ),
        ):
            with self.subTest(changes=changes):
                manifest = self.manifest("1.0.0", self.old)

                with self.assertRaises(ValueError) as caught:
                    self.source_updates.read_manifest(json.dumps(manifest | changes))

                self.assertIn(expected_field, str(caught.exception))
                self.assertIn(expected_requirement, str(caught.exception))

    def test_manifest_identifies_invalid_dependency_metadata(self):
        for (dependencies, expected_diagnostic) in (
            ({"": "a" * 64}, "dependency_name=''"),
            ({"wheel.pyz": "bad"}, "dependency_name='wheel.pyz': dependency_sha256='bad'"),
        ):
            with self.subTest(dependencies=dependencies):
                manifest = self.manifest("1.0.0", self.old)
                manifest["dependency_inputs"] = dependencies

                with self.assertRaises(ValueError) as caught:
                    self.source_updates.read_manifest(json.dumps(manifest))

                self.assertIn(expected_diagnostic, str(caught.exception))

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()

        self.addCleanup(temporary.cleanup)
        self.root = pathlib.Path(temporary.name)
        self.source = self.root / "source"

        self.source.mkdir()
        self.old = {"acquisition_tool/old.py": b"old source\n"}
        self.new = {"acquisition_tool/new.py": b"new source\n", "compose/worker.yml": b"services: {}\n"}

        self.write_snapshot(self.source, "1.0.0", self.old)
        self.archive = self.root / "candidate.tar.gz"
        self.checkout = self.root / "checkout"

        (self.checkout / "hub").mkdir(parents=True)
        self.pin = self.checkout / "hub/release.json"

        self.enterContext(patch.dict(os.environ, {"XDG_DATA_HOME": str(self.root / "data")}))

        resolver_capture = patch.object(self.downloader, "capture_dns_servers", return_value=("192.0.2.53",))

        resolver_capture.start()
        self.addCleanup(resolver_capture.stop)

        self.write_archive(extra=())

    def manifest(self, version, payload):
        return {
            "release_version": version,
            "source_revision": "a" * 40,
            "payload_files": {
                name: {"sha256": hashlib.sha256(payload_bytes).hexdigest(), "size": len(payload_bytes), "mode": 0o644}
                for (name, payload_bytes) in payload.items()
            },
            "dependency_inputs": {"wheelhouse-tool-0.9.0.pyz": "b" * 64},
        }

    def write_snapshot(self, root, version, payload):
        for (name, payload_bytes) in payload.items():
            snapshot_file_path = root / name

            snapshot_file_path.parent.mkdir(parents=True, exist_ok=True)
            snapshot_file_path.write_bytes(payload_bytes)
            snapshot_file_path.chmod(0o644)

        (root / "acquisition-manifest.json").write_text(json.dumps(self.manifest(version, payload)))
        (root / "acquisition-manifest.json").chmod(0o644)

    def write_archive(self, *, extra, manifest_bytes: bytes | None = None) -> None:
        candidate_files = dict(self.new)

        if manifest_bytes is None:
            manifest_bytes = json.dumps(self.manifest("2.0.0", self.new)).encode()

        candidate_files["acquisition-manifest.json"] = manifest_bytes

        with tarfile.open(self.archive, "w:gz") as archive:
            for (member_name, archive_member_bytes) in candidate_files.items():
                archive_member = tarfile.TarInfo(member_name)
                (archive_member.mode, archive_member.size) = (0o644, len(archive_member_bytes))

                archive.addfile(archive_member, io.BytesIO(archive_member_bytes))

            for (member_name, member_kind) in extra:
                archive_member = tarfile.TarInfo(member_name)
                (archive_member.mode, archive_member.type) = (0o644, member_kind)

                if archive_member.isfile():
                    archive.addfile(archive_member, io.BytesIO())
                else:
                    archive.addfile(archive_member)

        self.pin.write_text(
            json.dumps(
                {
                    "version": "2.0.0",
                    "archive_sha256": hashlib.sha256(self.archive.read_bytes()).hexdigest(),
                    "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
                }
            )
        )

    def assert_old_source(self):
        self.assertEqual("1.0.0", self.source_updates.verify(self.source)["release_version"])
        self.assertEqual(b"old source\n", (self.source / "acquisition_tool/old.py").read_bytes())

    def install_candidate(self) -> dict:
        """Admit an explicit archive through the actual host setup phases."""
        run = self.source_updates.begin_setup(self.checkout, archive=self.archive)
        manifest = self.source_updates.install_setup(run)

        self.source_updates.finish_setup(run, 0)

        return manifest

    def assert_no_release(self) -> None:
        """Refused admission must leave the host release store empty."""
        self.assertEqual([], list((self.source_updates.host_directory() / 'releases').iterdir()))

    def published_source(self, run: pathlib.Path) -> pathlib.Path:
        """Read the operation's publication, even if the caller pin later changed."""

        return pathlib.Path(json.loads((run / 'result.json').read_text())['release'])

    def prepare_bootstrap(self) -> pathlib.Path:
        """Install a declared cold subset and create its previous reviewed tree."""
        self.new['bootstrap-files.json'] = json.dumps(sorted(self.new)).encode()

        self.write_archive(extra=())
        self.install_candidate()
        bootstrap = self.checkout / 'hub/bootstrap'

        bootstrap.mkdir()
        self.write_snapshot(bootstrap, '1.0.0', self.old)

        return bootstrap

    def test_release_pin_errors_identify_the_invalid_field(self):
        valid_pin = json.loads(self.pin.read_text())

        for (release_pin, expected_message) in (
            ({"version": "2.0.0"}, "require exactly version, archive_sha256 and manifest_sha256"),
            (valid_pin | {"source_revision": 'b' * 40}, "require exactly version, archive_sha256 and manifest_sha256"),
            (valid_pin | {"version": "latest"}, "must be X.Y.Z in ASCII digits without leading zeroes"),
            (valid_pin | {"archive_sha256": "bad"}, "archive_sha256"),
            (valid_pin | {"manifest_sha256": "bad"}, "manifest_sha256"),
        ):
            with self.subTest(release_pin=release_pin):
                self.pin.write_text(json.dumps(release_pin))

                with self.assertRaises(ValueError) as caught:
                    self.source_updates.read_pin(self.pin)

                self.assertIn(expected_message, str(caught.exception))
                self.assertIn(str(self.pin), str(caught.exception))

    def test_directory_scan_failure_is_propagated(self):
        acquisition_directory = self.source / "acquisition_tool"
        scan_failure = PermissionError(13, "Permission denied", str(acquisition_directory))
        original_scandir = os.scandir

        def scan_directory(directory):
            if os.fspath(directory) == str(acquisition_directory):
                raise scan_failure

            return original_scandir(directory)

        with patch.object(os, "scandir", side_effect=scan_directory), self.assertRaises(PermissionError) as caught:
            self.source_updates.verify(self.source)

        self.assertIs(scan_failure, caught.exception)

    def test_payload_mismatch_identifies_size_or_digest(self):
        acquisition_file = self.source / "acquisition_tool/old.py"
        recorded_bytes = self.old["acquisition_tool/old.py"]
        release_sha256 = hashlib.sha256(recorded_bytes).hexdigest()

        acquisition_file.write_bytes(recorded_bytes + b"x")

        with self.assertRaises(ValueError) as caught:
            self.source_updates.verify(self.source)

        self.assertIn("acquisition_tool/old.py", str(caught.exception))

        self.assertIn(
            f"actual_size={len(recorded_bytes) + 1} exceeds maximum_bytes={len(recorded_bytes)}",
            str(caught.exception)
        )

        modified_bytes = b"X" + recorded_bytes[1:]

        acquisition_file.write_bytes(modified_bytes)

        with self.assertRaises(ValueError) as caught:
            self.source_updates.verify(self.source)

        self.assertIn("acquisition_rel_path='acquisition_tool/old.py'", str(caught.exception))
        self.assertIn(f"actual_sha256='{hashlib.sha256(modified_bytes).hexdigest()}'", str(caught.exception))
        self.assertIn(f"release_sha256='{release_sha256}'", str(caught.exception))

    def assert_source_read_refused(self, *, action, target, fault_path):
        result = subprocess.run(
            [
                sys.executable,
                '-I',
                '-S',
                '-B',
                str(ROOT / 'tests/repository/fixtures/bounded_source_read.py'),
                self.source_updates.__file__,
                action,
                str(target),
                str(fault_path),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )

        self.assertEqual(0, result.returncode, f'{action=} {target=} {result.stdout=} {result.stderr=}')

    def test_source_file_roles_refuse_oversized_inputs_before_allocation(self):
        retained_run = self.source_updates.begin_setup(self.checkout, archive=self.archive)

        cases = (
            ('source member', self.source / 'acquisition_tool/old.py', 'verify', self.source),
            ('manifest', self.source / 'acquisition-manifest.json', 'verify', self.source),
            ('selector', self.pin, 'pin', self.pin),
            ('offline archive', self.archive, 'capture', self.checkout),
            ('retained archive', retained_run / 'inputs/release.tar.gz', 'install', retained_run),
            ('growing member', self.source / 'acquisition_tool/old.py', 'growing', self.source),
        )

        for (role, fault_path, action, target) in cases:
            with self.subTest(role=role):
                original_bytes = fault_path.read_bytes()

                try:
                    if action != 'growing':
                        with fault_path.open('wb') as fault_file:
                            fault_file.truncate(512 * 1024 * 1024)

                    self.assert_source_read_refused(action=action, target=target, fault_path=fault_path)
                finally:
                    fault_path.write_bytes(original_bytes)

        self.assertEqual('1.0.0', self.source_updates.verify(self.source)['release_version'])
        self.assertEqual('2.0.0', self.source_updates.read_pin(self.pin)['version'])

    def test_manifest_size_claims_cannot_increase_the_payload_memory_budget(self):
        manifest_path = self.source / 'acquisition-manifest.json'
        payload_path = self.source / 'acquisition_tool/old.py'
        original_manifest = manifest_path.read_bytes()
        original_payload = payload_path.read_bytes()

        for oversized_file in (False, True):
            with self.subTest(oversized_file=oversized_file):
                try:
                    manifest = json.loads(original_manifest)
                    manifest['payload_files']['acquisition_tool/old.py']['size'] = 512 * 1024 * 1024

                    manifest_path.write_text(json.dumps(manifest))

                    if oversized_file:
                        with payload_path.open('wb') as payload_file:
                            payload_file.truncate(512 * 1024 * 1024)

                    self.assert_source_read_refused(action='verify', target=self.source, fault_path=payload_path)
                finally:
                    manifest_path.write_bytes(original_manifest)
                    payload_path.write_bytes(original_payload)

    def test_compressed_archive_expansion_is_bounded_before_payload_allocation(self):
        shared_payload = b'\0' * (4 * 1024 * 1024)
        self.new = {f'acquisition_tool/member-{index}.py': shared_payload for index in range(128)}

        self.write_archive(extra=())
        retained_run = self.source_updates.begin_setup(self.checkout, archive=self.archive)

        self.assert_source_read_refused(
            action='install',
            target=retained_run,
            fault_path=retained_run / 'inputs/release.tar.gz'
        )

        pin = self.source_updates.read_pin(self.pin)

        self.assertFalse((self.source_updates.host_directory() / 'releases' / pin['archive_sha256']).exists())

    def test_sparse_archive_logical_payloads_share_the_expansion_budget(self):
        member_bytes = self.source_updates.policy_default('acquisition', 'maximum_payload_file_bytes')
        archive_budget = self.source_updates.policy_default('acquisition', 'maximum_archive_expanded_bytes')
        member_count = archive_budget // member_bytes + 1
        shared_payload = b'\0' * member_bytes
        payload = {f'acquisition_tool/sparse-{index}.py': shared_payload for index in range(member_count)}
        manifest_bytes = json.dumps(self.manifest('2.0.0', payload)).encode()
        manifest_member = tarfile.TarInfo('acquisition-manifest.json')
        manifest_member.size = len(manifest_bytes)
        tar_bytes = bytearray(manifest_member.tobuf(format=tarfile.GNU_FORMAT))

        tar_bytes.extend(manifest_bytes)
        tar_bytes.extend(b'\0' * (-len(manifest_bytes) % 512))

        for name in payload:
            sparse_member = tarfile.TarInfo(name)
            sparse_member.type = tarfile.GNUTYPE_SPARSE
            header = bytearray(sparse_member.tobuf(format=tarfile.GNU_FORMAT))

            # GNU sparse headers retain logical size at 483..495. Empty extents
            # represent a zero-filled file without physical payload bytes.
            header[483:495] = tarfile.itn(member_bytes, 12, format=tarfile.GNU_FORMAT)

            header[148:156] = b'        '
            header[148:156] = f'{sum(header):06o}\0 '.encode('ascii')

            tar_bytes.extend(header)

        tar_bytes.extend(b'\0' * 1024)
        self.archive.write_bytes(gzip.compress(tar_bytes))
        pin = json.loads(self.pin.read_bytes())
        pin['archive_sha256'] = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        pin['manifest_sha256'] = hashlib.sha256(manifest_bytes).hexdigest()

        self.pin.write_text(json.dumps(pin))
        retained_run = self.source_updates.begin_setup(self.checkout, archive=self.archive)

        self.assertLess(len(tar_bytes), archive_budget)

        self.assert_source_read_refused(
            action='admit',
            target=retained_run,
            fault_path=retained_run / 'inputs/release.tar.gz'
        )

    def test_verify_cli_preserves_payload_mismatch_evidence(self):
        acquisition_file = self.source / "acquisition_tool/old.py"

        acquisition_file.write_bytes(b"changed")

        command_result = subprocess.run(
            [
                sys.executable,  # Use the contained interpreter
                "-I",  # Exclude ambient Python paths
                "-S",  # Require only the standard library and explicit source
                "-B",  # Keep the checkout free of bytecode
                str(pathlib.Path(self.source_updates.__file__)),  # Run the actual issued owner
                "verify",  # Check the selected source snapshot
                "--source-dir",  # Name the input snapshot explicitly
                str(self.source),  # Use the test's private snapshot
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertNotEqual(0, command_result.returncode)
        self.assertEqual("", command_result.stdout)
        self.assertIn("acquisition_rel_path='acquisition_tool/old.py'", command_result.stderr)
        self.assertIn("actual_size=7 ≠ release_size=11", command_result.stderr)

    def test_snapshot_reports_unobserved_recorded_files(self):
        (self.source / "acquisition_tool/old.py").unlink()

        with self.assertRaisesRegex(ValueError, r"unobserved_files=\['acquisition_tool/old\.py'\]"):
            self.source_updates.verify(self.source)

    def test_checksum_failure_precedes_tar_parsing_and_publication(self):
        self.archive.write_bytes(b"not an authenticated archive")

        with (
            patch.object(self.source_updates.tarfile, "open") as parse,
            self.assertRaisesRegex(ValueError, "checksum mismatch"),
        ):
            self.install_candidate()

        parse.assert_not_called()
        self.assert_no_release()

    def test_reviewed_digest_authenticates_archive_without_a_version_comparison(self) -> None:
        release_pin = json.loads(self.pin.read_text())
        release_pin['version'] = '9.0.0'

        self.pin.write_text(json.dumps(release_pin))
        manifest = self.install_candidate()

        self.assertEqual('2.0.0', manifest['release_version'])

        with self.source_updates.installed_release(self.checkout) as (installed, _pin, _descriptor):
            self.assertEqual('2.0.0', self.source_updates.verify(installed)['release_version'])

    def test_crossed_manifest_pin_refuses_before_parsing_or_publication(self) -> None:
        """A trusted download cannot supply a different, even malformed, inventory."""
        expected_manifest = json.dumps(self.manifest('2.0.0', self.new)).encode()

        self.write_archive(extra=(), manifest_bytes=b'{')
        release_pin = json.loads(self.pin.read_text())
        release_pin['manifest_sha256'] = hashlib.sha256(expected_manifest).hexdigest()

        self.pin.write_text(json.dumps(release_pin))

        with self.assertRaisesRegex(ValueError, 'Cannot admit tooling manifest.*pinned'):
            self.install_candidate()

        self.assert_no_release()

    def test_pinned_verification_rejects_changed_manifest_offline(self) -> None:
        """Rewriting an installed inventory cannot redefine the selected source."""
        self.install_candidate()
        expected_sha256 = json.loads(self.pin.read_text())['manifest_sha256']

        with self.source_updates.installed_release(self.checkout) as (installed, _pin, _descriptor):
            manifest_path = installed / 'acquisition-manifest.json'
            installed_manifest = json.loads(manifest_path.read_text())
            installed_manifest['source_revision'] = 'b' * 40

            manifest_path.write_text(json.dumps(installed_manifest))

            with self.assertRaisesRegex(ValueError, 'Cannot admit tooling manifest.*pinned'):
                self.source_updates.verify(installed, expected_manifest_sha256=expected_sha256)

    def test_pinned_verification_checks_payload_under_authentic_manifest(self) -> None:
        """An authentic inventory still requires the installed files to match it."""
        self.install_candidate()
        expected_sha256 = json.loads(self.pin.read_text())['manifest_sha256']

        with self.source_updates.installed_release(self.checkout) as (installed, _pin, _descriptor):
            member = installed / 'acquisition_tool/new.py'

            member.write_bytes(member.read_bytes().replace(b'new', b'bad'))

            with self.assertRaisesRegex(ValueError, 'actual_sha256'):
                self.source_updates.verify(installed, expected_manifest_sha256=expected_sha256)

    def test_capture_retains_exact_bytes_and_modes_after_source_removal(self) -> None:
        """Retained inputs preserve the authenticated release independently."""

        payload = self.old | {
            'tools/helper.sh': b'#!/bin/sh\n'
            b'printf "retained\\n"\n'
        }

        self.write_snapshot(self.source, '1.0.0', payload)
        manifest = self.manifest('1.0.0', payload)
        manifest['payload_files']['tools/helper.sh']['mode'] = 0o755
        manifest_bytes = (json.dumps(manifest, indent=3) + '\n').encode()

        (self.source / 'acquisition-manifest.json').write_bytes(manifest_bytes)
        (self.source / 'tools/helper.sh').chmod(0o755)
        expected_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
        destination = self.root / 'captured'

        captured = self.source_updates.capture_source(
            source_dir=self.source,
            destination=destination,
            expected_manifest_sha256=expected_sha256,
        )

        self.assertEqual(manifest, captured)
        (self.source / 'acquisition_tool/old.py').write_bytes(b'changed after capture\n')
        self.assertEqual(manifest, self.source_updates.verify(destination, expected_manifest_sha256=expected_sha256))
        shutil.rmtree(self.source)

        self.assertEqual(manifest_bytes, (destination / 'acquisition-manifest.json').read_bytes())
        self.assertEqual(0o644, (destination / 'acquisition-manifest.json').stat().st_mode & 0o777)

        for (member_name, member_bytes) in payload.items():
            with self.subTest(member=member_name):
                self.assertEqual(member_bytes, (destination / member_name).read_bytes())

                self.assertEqual(
                    manifest['payload_files'][member_name]['mode'],
                    (destination / member_name).stat().st_mode & 0o777
                )

        self.assertEqual(manifest, self.source_updates.verify(destination, expected_manifest_sha256=expected_sha256))

    def test_capture_rejects_crossed_or_malformed_manifest_hash_before_creation(self) -> None:
        """An unauthenticated inventory cannot allocate retained payloads."""
        crossed_sha256 = hashlib.sha256(json.dumps(self.manifest('2.0.0', self.new)).encode()).hexdigest()
        destination = self.root / 'captured'

        for expected_sha256 in (crossed_sha256, 'bad'):
            with self.subTest(expected_sha256=expected_sha256):
                with self.assertRaisesRegex(ValueError, 'Cannot admit tooling manifest.*pinned'):
                    self.source_updates.capture_source(
                        source_dir=self.source,
                        destination=destination,
                        expected_manifest_sha256=expected_sha256,
                    )

                self.assertFalse(destination.exists())

        self.assert_old_source()

    def test_capture_member_mismatch_keeps_incomplete_evidence(self) -> None:
        """A member failure retains the admitted inventory without success."""
        payload = self.old | {'tools/changed.py': b'expected member\n'}

        self.write_snapshot(self.source, '1.0.0', payload)
        manifest_bytes = (self.source / 'acquisition-manifest.json').read_bytes()
        expected_sha256 = hashlib.sha256(manifest_bytes).hexdigest()

        (self.source / 'tools/changed.py').write_bytes(b'tampered member\n')
        destination = self.root / 'captured'

        with self.assertRaisesRegex(ValueError, 'actual_sha256'):
            self.source_updates.capture_source(
                source_dir=self.source,
                destination=destination,
                expected_manifest_sha256=expected_sha256,
            )

        self.assertTrue(destination.is_dir())
        self.assertEqual(manifest_bytes, (destination / 'acquisition-manifest.json').read_bytes())
        self.assertFalse((destination / 'tools/changed.py').exists())

        for (member_name, member_bytes) in self.old.items():
            if (destination / member_name).exists():
                self.assertEqual(member_bytes, (destination / member_name).read_bytes())

        with self.assertRaises(ValueError):
            self.source_updates.verify(destination, expected_manifest_sha256=expected_sha256)

    def test_nonregular_archive_is_rejected_without_waiting_for_input(self) -> None:
        fifo = self.root / 'archive-fifo'

        os.mkfifo(fifo, 0o600)

        result = subprocess.run(
            [
                sys.executable,
                '-I',
                '-S',
                '-B',
                str(pathlib.Path(self.source_updates.__file__)),
                'begin-setup',
                '--root',
                str(self.checkout),
                '--archive',
                str(fifo),
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )

        self.assertNotEqual(0, result.returncode)
        self.assertIn('regular file', result.stderr)
        self.assert_no_release()

    def test_archive_metadata_errors_report_the_actual_mismatch(self):
        member_name = "acquisition_tool/new.py"
        member_bytes = self.new[member_name]

        for (declared_size, declared_mode, mismatch) in (
            (len(member_bytes) + 1, 0o644, "size"),
            (len(member_bytes), 0o755, "mode"),
            (len(member_bytes) + 1, 0o755, "size"),
        ):
            with self.subTest(mismatch=mismatch, declared_size=declared_size, declared_mode=declared_mode):
                manifest = self.manifest("2.0.0", self.new)

                manifest["payload_files"][member_name].update(size=declared_size, mode=declared_mode)
                payload = self.new | {"acquisition-manifest.json": json.dumps(manifest).encode()}

                with tarfile.open(self.archive, "w:gz") as archive:
                    for (archive_name, archive_bytes) in payload.items():
                        archive_member = tarfile.TarInfo(archive_name)
                        (archive_member.mode, archive_member.size) = (0o644, len(archive_bytes))

                        archive.addfile(archive_member, io.BytesIO(archive_bytes))

                pin = json.loads(self.pin.read_text())
                pin["archive_sha256"] = hashlib.sha256(self.archive.read_bytes()).hexdigest()
                pin['manifest_sha256'] = hashlib.sha256(payload['acquisition-manifest.json']).hexdigest()

                self.pin.write_text(json.dumps(pin))

                with self.assertRaises(ValueError) as caught:
                    self.install_candidate()

                diagnostic = str(caught.exception)

                self.assertIn(f"member.{mismatch}=", diagnostic)

                if mismatch == "mode":
                    self.assertIn("(octal)", diagnostic)

                other_field = {"size": "member.mode=", "mode": "member.size="}[mismatch]

                self.assertNotIn(other_field, diagnostic)
                self.assert_no_release()

    def test_archive_manifest_mode_is_reported_before_manifest_parsing(self):
        with tarfile.open(self.archive, "w:gz") as archive:
            archive_member = tarfile.TarInfo("acquisition-manifest.json")
            (archive_member.mode, archive_member.size) = (0o755, 1)

            archive.addfile(archive_member, io.BytesIO(b"{"))

        pin = json.loads(self.pin.read_text())
        pin["archive_sha256"] = hashlib.sha256(self.archive.read_bytes()).hexdigest()

        self.pin.write_text(json.dumps(pin))

        with self.assertRaisesRegex(ValueError, "manifest_member.mode=0755 ≠ 0644"):
            self.install_candidate()

        self.assert_no_release()

    def test_archive_reports_missing_and_unrecorded_members(self):
        self.write_archive(extra=(("unexpected", tarfile.REGTYPE),))

        with self.assertRaisesRegex(ValueError, r"unrecorded_members=\['unexpected'\]"):
            self.install_candidate()

        self.assert_no_release()
        manifest_bytes = json.dumps(self.manifest("2.0.0", self.new)).encode()

        with tarfile.open(self.archive, "w:gz") as archive:
            for (archive_name, archive_bytes) in (
                ("acquisition-manifest.json", manifest_bytes),
                ("compose/worker.yml", self.new["compose/worker.yml"]),
            ):
                archive_member = tarfile.TarInfo(archive_name)
                (archive_member.mode, archive_member.size) = (0o644, len(archive_bytes))

                archive.addfile(archive_member, io.BytesIO(archive_bytes))

        pin = json.loads(self.pin.read_text())
        pin["archive_sha256"] = hashlib.sha256(self.archive.read_bytes()).hexdigest()

        self.pin.write_text(json.dumps(pin))

        with self.assertRaisesRegex(ValueError, r"missing_members=\['acquisition_tool/new\.py'\]"):
            self.install_candidate()

        self.assert_no_release()

    def test_unsafe_archive_members_never_publish(self):
        for (name, kind) in (
            ("../escape", tarfile.REGTYPE),
            ("/absolute", tarfile.REGTYPE),
            ("linked", tarfile.SYMTYPE),
            ("hardlinked", tarfile.LNKTYPE),
            ("special", tarfile.FIFOTYPE),
            ("acquisition-manifest.json/child", tarfile.REGTYPE),
        ):
            with self.subTest(name=name):
                self.write_archive(extra=((name, kind),))

                with self.assertRaises(ValueError):
                    self.install_candidate()

                self.assert_no_release()

    def test_duplicate_archive_member_reports_extra_occurrences(self):
        self.write_archive(extra=(("acquisition_tool/new.py", tarfile.REGTYPE),))

        with self.assertRaises(ValueError) as caught:
            self.install_candidate()

        self.assertIn("extra_member_occurrences=Counter({'acquisition_tool/new.py': 1})", str(caught.exception))
        self.assert_no_release()

    def test_git_checkout_modes_preserve_only_the_executable_contract(self):
        old_source_path = self.source / "acquisition_tool/old.py"

        old_source_path.chmod(0o664)
        self.source_updates.verify(self.source)
        old_source_path.chmod(0o755)

        with self.assertRaisesRegex(ValueError, "actual_execute_bits=111.*release_execute_bits=000"):
            self.source_updates.verify(self.source)

    def test_manifest_rejects_execute_bits_and_accepts_checkout_write_bits(self):
        manifest_path = self.source / "acquisition-manifest.json"

        manifest_path.chmod(0o664)
        self.source_updates.verify(self.source)
        manifest_path.chmod(0o654)

        with self.assertRaisesRegex(ValueError, "manifest_execute_bits=010"):
            self.source_updates.verify(self.source)

    def test_manifest_rejects_a_hard_link_outside_the_snapshot(self):
        manifest_path = self.source / "acquisition-manifest.json"

        os.link(manifest_path, self.root / "manifest-alias")

        with self.assertRaisesRegex(ValueError, "manifest_link_count=2"):
            self.source_updates.verify(self.source)

    def test_payload_rejects_a_hard_link_outside_the_snapshot(self):
        acquisition_file = self.source / "acquisition_tool/old.py"
        acquisition_alias = self.root / "payload-alias"

        os.link(acquisition_file, acquisition_alias)

        with self.assertRaisesRegex(
            ValueError,
            "acquisition_rel_path='acquisition_tool/old.py'.*acquisition_link_count=2"
        ):
            self.source_updates.verify(self.source)

        acquisition_alias.unlink()
        self.assert_old_source()

    def test_unrecorded_directory_or_symlink_is_not_admitted(self):
        extra = self.source / "extra"

        extra.mkdir()

        with self.assertRaisesRegex(ValueError, "unrecorded acquisition_rel_directory='extra'"):
            self.source_updates.verify(self.source)

        extra.rmdir()
        extra.symlink_to(self.root, target_is_directory=True)

        with self.assertRaisesRegex(ValueError, "directory is a symlink"):
            self.source_updates.verify(self.source)

    def test_missing_exchange_candidate_preserves_the_reviewed_bootstrap(self) -> None:
        bootstrap = self.checkout / 'hub/bootstrap'

        bootstrap.mkdir()
        self.write_snapshot(bootstrap, '1.0.0', self.old)
        missing_candidate = self.root / 'missing-candidate'

        with self.assertRaises(FileNotFoundError) as caught:
            self.source_updates._exchange_directories(bootstrap, missing_candidate)

        self.assertEqual(str(bootstrap), caught.exception.filename)
        self.assertEqual(str(missing_candidate), caught.exception.filename2)
        self.assertEqual('1.0.0', self.source_updates.verify(bootstrap)['release_version'])
        self.assertFalse(missing_candidate.exists())

    def test_exchange_failure_keeps_reviewed_bootstrap_and_retained_candidate(self) -> None:
        bootstrap = self.prepare_bootstrap()
        failure = PermissionError('exchange denied')

        with (
            patch.object(self.source_updates, '_exchange_directories', side_effect=failure),
            self.assertRaises(PermissionError) as caught,
        ):
            self.source_updates.refresh_bootstrap(self.checkout)

        self.assertIs(failure, caught.exception)
        self.assertEqual('1.0.0', self.source_updates.verify(bootstrap)['release_version'])
        (run,) = (self.checkout / 'tmp').glob('*_bootstrap.failed')
        stage = run / 'inputs/hub/bootstrap'

        self.assertEqual('2.0.0', self.source_updates.verify(stage)['release_version'])
        self.assertIn(str(run), ' '.join(failure.__notes__))

    def test_refresh_retains_the_displaced_hub_pair_for_normal_retention(self) -> None:
        bootstrap = self.prepare_bootstrap()
        previous_selector = self.pin.read_bytes()

        self.source_updates.refresh_bootstrap(self.checkout)

        self.assertEqual('2.0.0', self.source_updates.verify(bootstrap)['release_version'])
        (run,) = (self.checkout / 'tmp').glob('*_bootstrap')

        self.assertEqual('1.0.0', self.source_updates.verify(run / 'inputs/hub/bootstrap')['release_version'])
        self.assertEqual(previous_selector, (run / 'inputs/hub/release.json').read_bytes())

    def download(self, asset_request: public_release.urllib.request.Request, *, timeout: float) -> io.BytesIO:
        self.assertEqual(
            "https://github.com/numpde/nmr-provider-tools/releases/download/v2.0.0/acquisition-owner-2.0.0.tar.gz",
            asset_request.full_url,
        )

        self.assertEqual(60, timeout)
        proxy_endpoint = self.public_release.urllib.parse.urlsplit("http://" + asset_request.host)

        self.assertEqual("127.0.0.1", proxy_endpoint.hostname)
        self.assertGreater(proxy_endpoint.port, 0)

        return asset_response(self.archive.read_bytes())

    def test_remote_setup_downloads_one_asset_through_the_common_admission_path(self) -> None:
        run = self.source_updates.begin_setup(self.checkout)

        with (
            patch.object(sys, 'argv', ['source_download', 'setup', '--run', str(run), '--interface', 'lo']),
            patch.object(self.public_release.urllib.request, 'build_opener') as opener,
            patch.object(self.downloader, 'download_asset', wraps=self.downloader.download_asset) as download,
            patch.object(subprocess, 'run', side_effect=AssertionError('Cold setup must not invoke external commands')),
        ):
            opener.return_value.open.side_effect = self.download

            self.downloader.main()

        self.assertEqual(1, download.call_count)
        self.assertEqual('2.0.0', self.source_updates.verify(self.published_source(run))['release_version'])
        self.assertFalse((run / 'inputs/release.tar.gz').exists())
        self.assertTrue((run / 'inputs/release.json').is_file())
        self.source_updates.finish_setup(run, 0)

    def test_route_capture_failure_refuses_before_transfer_or_publication(self) -> None:
        """A missing selected DNS route never delegates to the host default."""
        run = self.source_updates.begin_setup(self.checkout)
        resolver_failure = OSError('selected interface DNS capture failed')

        with (
            patch.object(self.downloader, 'capture_dns_servers', side_effect=resolver_failure),
            patch.object(self.downloader, 'download_asset') as source_transfer,
            self.assertRaises(OSError) as rejected,
        ):
            self.downloader.setup(run=run, network_interface='lo')

        self.assertIs(resolver_failure, rejected.exception)
        source_transfer.assert_not_called()
        self.assert_no_release()
        self.source_updates.finish_setup(run, 1)

    def test_setup_waits_for_the_last_actual_route_handler(self) -> None:
        """A downloaded archive cannot publish while its route still has work."""
        from provider_core import bound_http_proxy

        run = self.source_updates.begin_setup(self.checkout)

        request_admitted = threading.Event()
        release_request = threading.Event()
        transfer_returned = threading.Event()
        handler_finished = threading.Event()
        closing_route = threading.Event()
        setup_finished = threading.Event()
        setup_failures: list[BaseException] = []
        proxy_connections: list[socket.socket] = []

        class HeldRequest(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                request_admitted.set()
                release_request.wait(timeout=10)
                handler_finished.set()

        class HeldRouteServer(bound_http_proxy.ProxyServer):
            request_handler = HeldRequest

            def server_close(self) -> None:
                closing_route.set()
                super().server_close()

        def capture_archive(
            _repository: str,
            _tag: str,
            _name: str,
            archive_path: pathlib.Path,
            *,
            timeout_seconds: float,
            proxy_port: int,
            maximum_bytes: int,
        ) -> None:
            proxy_connections.append(socket.create_connection(("127.0.0.1", proxy_port), timeout=2))

            if not request_admitted.wait(timeout=3):
                raise AssertionError("The actual proxy did not admit its request")

            archive_path.write_bytes(self.archive.read_bytes())
            transfer_returned.set()

        def setup_source() -> None:
            try:
                self.downloader.setup(run=run, network_interface="lo")
            except BaseException as setup_failure:
                setup_failures.append(setup_failure)
            finally:
                setup_finished.set()

        with (
            patch.object(bound_http_proxy, "ProxyServer", HeldRouteServer),
            patch.object(self.downloader, "download_asset", side_effect=capture_archive),
        ):
            setup_thread = threading.Thread(target=setup_source, daemon=True)

            setup_thread.start()

            try:
                self.assertTrue(transfer_returned.wait(timeout=3), f"{setup_failures=}")
                self.assertTrue(closing_route.wait(timeout=3))
                self.assertFalse(setup_finished.wait(timeout=0.15))
                self.assertFalse(handler_finished.is_set())
                self.assert_no_release()
            finally:
                release_request.set()

                for connection in proxy_connections:
                    connection.close()

                setup_thread.join(timeout=5)
                self.assertFalse(setup_thread.is_alive())

        self.assertEqual([], setup_failures)
        self.assertTrue(handler_finished.is_set())
        self.assertEqual("2.0.0", self.source_updates.verify(self.published_source(run))["release_version"])

        self.source_updates.finish_setup(run, 0)

    def test_downloaded_bytes_must_match_the_frozen_pin_before_installation(self) -> None:
        run = self.source_updates.begin_setup(self.checkout)

        with (
            patch.object(self.public_release.urllib.request, 'build_opener') as opener,
            self.assertRaises(ValueError),
        ):
            opener.return_value.open.return_value = asset_response(b'untrusted response bytes')

            self.downloader.setup(run=run, network_interface='lo')

        self.assert_no_release()
        self.assertEqual(b'untrusted response bytes', (run / 'inputs/release.tar.gz').read_bytes())
        self.source_updates.finish_setup(run, 1)

    def test_pin_edit_during_download_does_not_retarget_the_selected_archive(self) -> None:
        run = self.source_updates.begin_setup(self.checkout)
        selected_pin = json.loads((run / 'inputs/release.json').read_text())
        changed_pin = {'version': '3.0.0', 'archive_sha256': '0' * 64, 'manifest_sha256': 'f' * 64}

        def download_and_change_pin(url, *, timeout):
            response = self.download(url, timeout=timeout)

            self.pin.write_text(json.dumps(changed_pin))

            return response

        with patch.object(self.public_release.urllib.request, 'build_opener') as opener:
            opener.return_value.open.side_effect = download_and_change_pin

            self.downloader.setup(run=run, network_interface='lo')

        self.assertEqual('2.0.0', self.source_updates.verify(self.published_source(run))['release_version'])
        self.assertEqual(changed_pin, json.loads(self.pin.read_text()))
        self.assertEqual(selected_pin, json.loads((run / 'inputs/release.json').read_text()))
        self.source_updates.finish_setup(run, 0)

    def test_archive_cleanup_failure_preserves_published_release_and_cause(self) -> None:
        run = self.source_updates.begin_setup(self.checkout)
        captured_archive = run / 'inputs/release.tar.gz'
        cleanup_failure = PermissionError('captured archive cleanup denied')
        unlink = pathlib.Path.unlink

        def deny_archive_cleanup(candidate_path, *arguments, **options):
            if candidate_path == captured_archive:
                raise cleanup_failure

            return unlink(candidate_path, *arguments, **options)

        with (
            patch.object(pathlib.Path, 'unlink', deny_archive_cleanup),
            patch.object(self.public_release.urllib.request, 'build_opener') as opener,
            self.assertRaises(PermissionError) as caught,
        ):
            opener.return_value.open.side_effect = self.download

            self.downloader.setup(run=run, network_interface='lo')

        self.assertIs(cleanup_failure, caught.exception)
        self.assertEqual('2.0.0', self.source_updates.verify(self.published_source(run))['release_version'])
        self.assertTrue(captured_archive.is_file())
        terminal = self.source_updates.finish_setup(run, 1)
        facts = json.loads((terminal / 'result.json').read_text())

        self.assertEqual('failure', facts['outcome'])
        self.assertEqual(1, facts['exit_status'])
        self.assertTrue(pathlib.Path(facts['release']).is_dir())


class PinnedSourceRouteTests(unittest.TestCase):
    """The source transfer and redirects cannot acquire ambient network authority."""

    def test_ambient_proxy_and_no_proxy_cannot_bypass_owned_tunnel(self) -> None:
        """Exercise urllib CONNECT while forbidding every non-proxy socket."""
        observed_targets: list[str] = []
        observed_origin_hosts: list[str] = []
        standard_request = http.client.HTTPSConnection.request

        def request_origin(
            https_connection: http.client.HTTPSConnection,
            request_method: str,
            request_target: str,
            request_body: bytes | None,
            request_headers: dict[str, str],
            *,
            encode_chunked: bool = False,
        ) -> None:
            # Observe the exact HTTP headers urllib hands to its TLS client.
            observed_origin_hosts.append(request_headers["Host"])

            standard_request(
                https_connection,
                request_method,
                request_target,
                request_body,
                request_headers,
                encode_chunked=encode_chunked,
            )

        class RejectTunnel(http.server.BaseHTTPRequestHandler):
            def do_CONNECT(self) -> None:
                observed_targets.append(self.path)
                self.send_response(502)
                self.end_headers()
                self.close_connection = True

            def log_message(self, _format: str, *_arguments: object) -> None:
                pass

        with http.server.HTTPServer(("127.0.0.1", 0), RejectTunnel) as tunnel_probe:
            probe_thread = threading.Thread(target=tunnel_probe.serve_forever)

            probe_thread.start()
            proxy_address = tunnel_probe.server_address
            system_connect = socket.create_connection

            def connect_owned_proxy(
                peer_address: tuple[str, int],
                timeout: float,
                source_address: tuple[str, int] | None = None,
            ) -> socket.socket:
                self.assertEqual(proxy_address, peer_address, "An unowned direct connection was attempted")

                return system_connect(peer_address, timeout, source_address)

            try:
                with (
                    tempfile.TemporaryDirectory() as destination_directory,
                    patch.dict(
                        os.environ,
                        {
                            "HTTPS_PROXY": "http://unowned.invalid:1",
                            "https_proxy": "http://unowned.invalid:1",
                            "ALL_PROXY": "http://unowned.invalid:2",
                            "all_proxy": "http://unowned.invalid:2",
                            "NO_PROXY": "*",
                            "no_proxy": "*",
                        },
                    ),
                    patch.object(socket, "create_connection", side_effect=connect_owned_proxy),
                    patch.object(http.client.HTTPSConnection, "request", request_origin),
                    self.assertRaisesRegex(public_release.urllib.error.URLError, "Tunnel connection failed: 502"),
                ):
                    public_release.download_asset(
                        "numpde/nmr-provider-tools",
                        "v1",
                        "source.tar.gz",
                        pathlib.Path(destination_directory) / "source.tar.gz",
                        timeout_seconds=2,
                        proxy_port=proxy_address[1],
                        maximum_bytes=4096,
                    )
            finally:
                tunnel_probe.shutdown()
                probe_thread.join(timeout=3)
                self.assertFalse(probe_thread.is_alive())

        self.assertEqual(["github.com:443"], observed_targets)
        self.assertEqual(["github.com"], observed_origin_hosts)

    def test_https_redirects_preserve_transport_in_both_owned_modes(self) -> None:
        """Redirects keep explicit routing where required and never allow downgrade."""

        for proxy_authority in (None, "127.0.0.1:41237"):
            with self.subTest(proxy_authority=proxy_authority):
                redirects = public_release._HttpsRedirects(proxy_authority=proxy_authority)
                routed_request = public_release.urllib.request.Request("https://github.com/example/release")

                if proxy_authority is not None:
                    routed_request.set_proxy(proxy_authority, "https")

                for redirect_url in ("https://first.invalid/payload", "https://second.invalid/final"):
                    routed_request = redirects.redirect_request(routed_request, None, 302, "redirect", {}, redirect_url)

                    self.assertEqual(redirect_url, routed_request.full_url)

                    self.assertEqual(
                        proxy_authority or public_release.urllib.parse.urlsplit(redirect_url).netloc,
                        routed_request.host,
                    )

                    if proxy_authority is not None:
                        self.assertEqual(
                            public_release.urllib.parse.urlsplit(redirect_url).netloc,
                            routed_request.get_header("Host"),
                        )

                with self.assertRaises(ValueError):
                    redirects.redirect_request(
                        routed_request,
                        None,
                        302,
                        "redirect",
                        {},
                        "http://downgrade.invalid/payload"
                    )


class WheelhouseReleaseTests(unittest.TestCase):
    """Explicit Tool updates derive their pin only from retained public bytes."""

    def test_release_verification_uses_the_callers_transfer_budget(self):
        bundle = b'x' * (8 * 1024 * 1024 + 1)
        checksum = hashlib.sha256(bundle).hexdigest()
        metadata = f'{checksum}  wheelhouse.pyz\n'.encode()

        with tempfile.TemporaryDirectory() as temporary:
            retained = pathlib.Path(temporary)

            with patch.object(public_release.urllib.request, 'build_opener') as opener:
                opener.return_value.open.side_effect = [asset_response(metadata), asset_response(bundle)]

                descriptor = public_release.resolve_wheelhouse_release(
                    '0.3.3',
                    retained,
                    timeout_seconds=3,
                    proxy_port=43127,
                    maximum_bytes=len(bundle)
                )

            self.assertEqual(checksum, descriptor['sha256'])
            self.assertEqual(bundle, (retained / 'wheelhouse.pyz').read_bytes())

    def test_release_uses_owned_proxy_and_retains_both_verified_downloads(self):
        bundle = b"published Tool bundle\n"
        checksum = hashlib.sha256(bundle).hexdigest()

        assets = {
            "SHA256SUMS": f"{checksum}  wheelhouse.pyz\n".encode(),
            "wheelhouse.pyz": bundle,
        }

        with tempfile.TemporaryDirectory() as temporary:
            retained = pathlib.Path(temporary)

            with patch.object(public_release.urllib.request, "build_opener") as opener:
                opener.return_value.open.side_effect = [asset_response(assets[name]) for name in assets]

                descriptor = public_release.resolve_wheelhouse_release(
                    "0.3.3",
                    retained,
                    timeout_seconds=23,
                    proxy_port=27123,
                    maximum_bytes=4096,
                )

            self.assertEqual(
                {
                    "name": "wheelhouse-0.3.3.pyz",
                    "url": "https://github.com/numpde/wheelhouse/releases/download/v0.3.3/wheelhouse.pyz",
                    "sha256": checksum,
                },
                descriptor,
            )

            self.assertEqual(2, opener.call_count)

            for (transfer, (name, contents)) in zip(opener.return_value.open.call_args_list, assets.items(), strict=True):
                request = transfer.args[0]

                self.assertEqual("127.0.0.1:27123", request.host)
                self.assertEqual("github.com", request.get_header("Host"))
                self.assertTrue(request.full_url.endswith("/v0.3.3/" + name))
                self.assertEqual({"timeout": 23}, transfer.kwargs)
                self.assertEqual(contents, (retained / name).read_bytes())

    def test_refused_release_retains_cause_bytes_and_never_returns_a_pin(self):
        bundle = b"published Tool bundle\n"
        checksum = hashlib.sha256(bundle).hexdigest()

        for (scenario, metadata, expected_downloads) in (
            ("mismatch", f"{'0' * 64}  wheelhouse.pyz\n".encode(), 2),
            (
                "duplicate",
                f"{checksum}  wheelhouse.pyz\n"
                f"{checksum}  wheelhouse.pyz\n".encode(),
                1
            ),
            ("missing", f"{checksum}  other.pyz\n".encode(), 1),
            ("malformed", b"not-a-digest  wheelhouse.pyz\n", 1),
        ):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as temporary:
                retained = pathlib.Path(temporary)

                with patch.object(public_release.urllib.request, "build_opener") as opener:
                    opener.return_value.open.side_effect = [asset_response(metadata), asset_response(bundle)]

                    with self.assertRaises(ValueError):
                        public_release.resolve_wheelhouse_release(
                            "0.3.3",
                            retained,
                            timeout_seconds=23,
                            proxy_port=27123,
                            maximum_bytes=4096,
                        )

                self.assertEqual(expected_downloads, opener.return_value.open.call_count)
                self.assertEqual(metadata, (retained / "SHA256SUMS").read_bytes())
                self.assertEqual(expected_downloads == 2, (retained / "wheelhouse.pyz").exists())

    def test_noncanonical_version_refuses_before_network_or_files(self):
        for version in ("v0.3.3", "00.3.3", "0.3", "0.3.3/other", "0.3.3\n"):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as temporary:
                with patch.object(public_release, "download_asset") as transfer:
                    with self.assertRaises(ValueError):
                        public_release.resolve_wheelhouse_release(
                            version,
                            pathlib.Path(temporary),
                            timeout_seconds=23,
                            proxy_port=27123,
                            maximum_bytes=4096,
                        )

                transfer.assert_not_called()
                self.assertEqual([], list(pathlib.Path(temporary).iterdir()))


class ReleaseDownloadTests(unittest.TestCase):
    """Release transfer admission observes actual HTTP framing and written bytes."""

    def test_release_download_bounds_streams_and_refuses_truncated_declared_bodies(self):
        class AssetHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)

                if self.server.declared_length is not None:
                    self.send_header('Content-Length', str(self.server.declared_length))

                self.end_headers()
                self.wfile.write(self.server.response_body)
                self.close_connection = True

            def log_message(self, _format, *_arguments):
                pass

        payload = b'{"valid": "metadata prefix"}'

        cases = (
            ('complete', payload, len(payload), len(payload), None),
            ('unframed', payload, None, len(payload), None),
            ('truncated valid prefix', payload, len(payload) + 1, len(payload) + 1, ValueError),
            ('unframed oversized', payload, None, len(payload) - 1, ValueError),
            ('framed oversized', payload, len(payload), len(payload) - 1, ValueError),
            ('empty', b'', 0, 0, None),
            ('invalid length', payload, 'invalid', len(payload), ValueError),
            ('negative length', payload, -1, len(payload), ValueError),
        )

        with http.server.HTTPServer(('127.0.0.1', 0), AssetHandler) as origin:
            serving_thread = threading.Thread(target=origin.serve_forever, kwargs={'poll_interval': 0.01})

            serving_thread.start()

            try:
                for (scenario, body, declared_length, maximum_bytes, expected_error) in cases:
                    with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as temporary:
                        origin.response_body = body
                        origin.declared_length = declared_length
                        destination = pathlib.Path(temporary) / 'release-asset'
                        connection = http.client.HTTPConnection(*origin.server_address, timeout=3)

                        try:
                            connection.request('GET', '/')

                            with patch.object(public_release.urllib.request, 'build_opener') as opener:
                                opener.return_value.open.return_value = connection.getresponse()
                                arguments = ('example/repository', 'v1.0.0', 'release-asset', destination)
                                options = {'timeout_seconds': 3, 'proxy_port': 43127, 'maximum_bytes': maximum_bytes}

                                if expected_error is None:
                                    public_release.download_asset(*arguments, **options)
                                    self.assertEqual(body, destination.read_bytes())
                                else:
                                    with self.assertRaises(expected_error):
                                        public_release.download_asset(*arguments, **options)

                                    self.assertLessEqual(destination.stat().st_size, maximum_bytes)
                        finally:
                            connection.close()
            finally:
                origin.shutdown()
                serving_thread.join(timeout=3)
                self.assertFalse(serving_thread.is_alive())


class SizedPublicArtifactTests(unittest.TestCase):
    """The common resumable transfer owns cache verification and publication."""

    def setUp(self):
        self.pool = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.name = 'artifact.whl'
        self.payload = b'verified artifact'
        self.digest = hashlib.sha256(self.payload).hexdigest()
        self.destination = self.pool / self.name
        self.partial = self.pool / (self.name + '.part')

    def fetch(self, opener):
        public_release.fetch_sized_artifact(
            self.pool,
            url='https://example.invalid/artifact.whl',
            name=self.name,
            size=len(self.payload),
            digest=self.digest,
            algorithm='sha256',
            opener=opener,
        )

    def test_cached_winner_is_verified_without_network_or_inode_replacement(self):
        self.destination.write_bytes(self.payload)
        inode = self.destination.stat().st_ino

        with patch.object(public_release, 'open_https') as network:
            self.fetch(network)
            network.assert_not_called()
            self.assertEqual(inode, self.destination.stat().st_ino)
            self.destination.write_bytes(b'x' * len(self.payload))

            with self.assertRaises(ValueError):
                self.fetch(network)

            network.assert_not_called()

        self.assertEqual(b'x' * len(self.payload), self.destination.read_bytes())

    def test_cached_symlink_is_refused_without_replacing_it(self):
        target = self.pool / 'foreign'

        target.write_bytes(self.payload)
        self.destination.symlink_to(target)

        with patch.object(public_release, 'open_https') as network:
            with self.assertRaises(OSError):
                self.fetch(network)

            network.assert_not_called()

        self.assertTrue(self.destination.is_symlink())
        self.assertEqual(self.payload, target.read_bytes())

    def test_partial_resume_publishes_exact_bytes_and_retires_the_partial(self):
        prefix_size = 5

        self.partial.write_bytes(self.payload[:prefix_size])
        response = io.BytesIO(self.payload[prefix_size:])
        response.status = 206
        response.headers = {'Content-Range': f'bytes {prefix_size}-{len(self.payload) - 1}/{len(self.payload)}'}

        with patch.object(public_release, 'open_https', return_value=response) as network:
            self.fetch(network)

        request = network.call_args.args[0]

        self.assertEqual(f'bytes={prefix_size}-', request.get_header('Range'))
        self.assertEqual(self.payload, self.destination.read_bytes())
        self.assertFalse(self.partial.exists())

    def test_publication_cannot_replace_a_winner_created_during_transfer(self):
        def publish_foreign_winner(_request, *, timeout):
            self.assertEqual(60, timeout)
            self.destination.write_bytes(b'foreign winner')
            response = io.BytesIO(self.payload)
            response.status = 200
            response.headers = {}

            return response

        with self.assertRaises(FileExistsError):
            self.fetch(publish_foreign_winner)

        self.assertEqual(b'foreign winner', self.destination.read_bytes())
        self.assertEqual(self.payload, self.partial.read_bytes())


class VerifiedPublicArtifactTests(unittest.TestCase):
    """Build-tool bytes are accepted once, before an atomic pool publication."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()

        self.addCleanup(temporary.cleanup)
        self.pool = pathlib.Path(temporary.name)
        self.payload = b"pinned build tool\n"
        self.digest = hashlib.sha256(self.payload).hexdigest()
        self.name = "tool.pyz"
        self.url = "https://example.invalid/tool.pyz"

    def fetch(self):
        public_release.fetch_verified_artifact(self.pool, self.url, self.name, self.digest)

    def test_download_then_cache_reuse_never_redownloads(self):
        with patch.object(public_release.urllib.request, "build_opener") as opener:
            opener.return_value.open.return_value = io.BytesIO(self.payload)

            self.fetch()
            opener.return_value.open.assert_called_once_with(self.url, timeout=120)

        destination = self.pool / self.name

        self.assertEqual(self.payload, destination.read_bytes())
        self.assertEqual(0o644, destination.stat().st_mode & 0o777)
        inode = destination.stat().st_ino

        with patch.object(
            public_release.urllib.request,
            "build_opener",
            side_effect=AssertionError("cached bytes need no network")
        ):
            self.fetch()

        self.assertEqual(inode, destination.stat().st_ino)
        self.assertEqual([destination], list(self.pool.iterdir()))

    def test_concurrent_publication_keeps_the_winner_and_verifies_its_bytes(self) -> None:
        """A second publisher can finish after the worker checked the pool."""
        published_tool = self.pool / self.name
        concurrent_download = self.pool / "incoming"

        def download(_url: str, *, timeout: float) -> io.BytesIO:
            self.assertEqual(120, timeout)
            concurrent_download.rename(published_tool)

            return io.BytesIO(self.payload)

        for winner in (b"foreign", self.payload):
            with self.subTest(winner=winner), patch.object(public_release.urllib.request, "build_opener") as build_opener:
                concurrent_download.write_bytes(winner)
                winner_inode = concurrent_download.stat().st_ino
                build_opener.return_value.open.side_effect = download
                expected_outcome = nullcontext() if winner == self.payload else self.assertRaisesRegex(ValueError, "SHA-256")

                with expected_outcome:
                    self.fetch()

                self.assertEqual(winner, published_tool.read_bytes())
                self.assertEqual(winner_inode, published_tool.stat().st_ino)
                self.assertEqual([published_tool], list(self.pool.iterdir()))
                published_tool.unlink()

    def test_wrong_download_never_publishes_and_removes_temporary(self):
        with patch.object(public_release.urllib.request, "build_opener") as opener:
            opener.return_value.open.return_value = io.BytesIO(b"wrong bytes")

            with self.assertRaisesRegex(ValueError, "different SHA-256"):
                self.fetch()

        self.assertEqual([], list(self.pool.iterdir()))

    def test_wrong_cache_is_preserved_and_never_replaced(self):
        destination = self.pool / self.name

        destination.write_bytes(b"wrong cache")

        with patch.object(
            public_release.urllib.request,
            "build_opener",
            side_effect=AssertionError("refuse corrupt cache")
        ):
            with self.assertRaisesRegex(ValueError, "different SHA-256"):
                self.fetch()

        self.assertEqual(b"wrong cache", destination.read_bytes())

    def test_transfer_failure_retains_cause_and_no_partial_publication(self):
        failure = OSError("fixture transport failure")

        with patch.object(public_release.urllib.request, "build_opener") as opener:
            opener.return_value.open.side_effect = failure

            with self.assertRaises(OSError) as caught:
                self.fetch()

        self.assertIs(failure, caught.exception)
        self.assertEqual([], list(self.pool.iterdir()))

    def test_cleanup_failure_retains_partial_path_and_integrity_cause(self):
        def refuse_cleanup(path, **options):
            raise PermissionError(13, "fixture cleanup refused", str(path))

        with patch.object(public_release.urllib.request, "build_opener") as opener:
            opener.return_value.open.return_value = io.BytesIO(b"wrong bytes")

            with patch.object(pathlib.Path, "unlink", refuse_cleanup):
                with self.assertRaises(PermissionError) as caught:
                    self.fetch()

        retained = pathlib.Path(caught.exception.filename)

        self.assertEqual(self.pool, retained.parent)
        self.assertEqual(b"wrong bytes", retained.read_bytes())
        self.assertIsInstance(caught.exception.__context__, ValueError)
        self.assertIn("different SHA-256", str(caught.exception.__context__))
        self.assertFalse((self.pool / self.name).exists())

    def test_download_and_cache_have_the_same_byte_bound(self):
        oversized = b"x" * (8 * 1024 * 1024 + 1)

        with patch.object(public_release.urllib.request, "build_opener") as opener:
            opener.return_value.open.return_value = io.BytesIO(oversized)

            with self.assertRaisesRegex(ValueError, "maximum_bytes="):
                self.fetch()

        self.assertEqual([], list(self.pool.iterdir()))
        destination = self.pool / self.name

        destination.write_bytes(oversized)

        with self.assertRaisesRegex(ValueError, "maximum_bytes="):
            self.fetch()

        self.assertEqual(len(oversized), destination.stat().st_size)

    def test_invalid_declaration_cannot_open_network_or_write_pool(self):
        for changes in (
            {"name": "../outside"},
            {"name": "/absolute"},
            {"name": "."},
            {"digest": "bad"},
            {"url": "http://example.invalid/tool"},
        ):
            with self.subTest(changes=changes):
                values = {"name": self.name, "digest": self.digest, "url": self.url} | changes

                with patch.object(
                    public_release.urllib.request,
                    "build_opener",
                    side_effect=AssertionError("invalid declaration")
                ):
                    with self.assertRaises(ValueError):
                        public_release.fetch_verified_artifact(
                            self.pool,
                            values["url"],
                            values["name"],
                            values["digest"]
                        )

        self.assertEqual([], list(self.pool.iterdir()))

    def test_cached_symlink_is_refused_without_touching_target(self):
        target = self.pool / "target"

        target.write_bytes(self.payload)
        (self.pool / self.name).symlink_to(target)

        with self.assertRaises(OSError):
            self.fetch()

        self.assertEqual(self.payload, target.read_bytes())

    def _run_standalone_adapter(self) -> subprocess.CompletedProcess[str]:
        """Run the captured script as ChefNMR2 does, outside the installed package."""
        copied_adapter = self.pool / "public_release.py"
        declaration_path = self.pool / "source.json"

        shutil.copyfile(public_release.__file__, copied_adapter)
        declaration_path.write_text(json.dumps({"url": self.url, "name": self.name, "sha256": self.digest}))

        return subprocess.run(
            [sys.executable, "-I", "-S", str(copied_adapter), "--declaration", str(declaration_path), "--pool", str(self.pool)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )

    def test_cached_fifo_refuses_with_a_bounded_subprocess(self):
        os.mkfifo(self.pool / self.name)
        cache_refusal = self._run_standalone_adapter()

        self.assertNotEqual(0, cache_refusal.returncode)
        self.assertIn("not a regular file", cache_refusal.stderr)

    def test_publisher_verifies_worker_output_without_network_access(self) -> None:
        """Neither an untrusted file nor an indirect reference can enter the pool."""
        worker_scratch = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        downloaded = worker_scratch / self.name
        published_tool = self.pool / self.name
        tool_release = {"name": self.name, "url": self.url, "sha256": self.digest}

        with patch.object(public_release.urllib.request, "build_opener", side_effect=AssertionError("host network")):
            downloaded.write_bytes(b"corrupt worker output")

            with self.assertRaisesRegex(ValueError, "SHA-256"):
                public_release.publish_download(tool_release, artifact_pool=self.pool, worker_scratch=worker_scratch)

            self.assertFalse(list(self.pool.iterdir()))
            downloaded.unlink()
            link_target = worker_scratch / "link_target"

            link_target.write_bytes(self.payload)
            downloaded.symlink_to(link_target)

            with self.assertRaises(OSError):
                public_release.publish_download(tool_release, artifact_pool=self.pool, worker_scratch=worker_scratch)

            self.assertFalse(list(self.pool.iterdir()))
            downloaded.unlink()
            downloaded.write_bytes(self.payload)
            public_release.publish_download(tool_release, artifact_pool=self.pool, worker_scratch=worker_scratch)
            self.assertEqual(self.payload, published_tool.read_bytes())
            self.assertFalse(downloaded.exists())

    def test_standalone_adapter_rejects_unverified_consumer_cache(self) -> None:
        """ChefNMR2 runs a captured copy in an otherwise empty worker directory."""
        cached_source = self.pool / self.name

        cached_source.write_bytes(b"unexpected archive")
        cache_refusal = self._run_standalone_adapter()

        self.assertNotEqual(0, cache_refusal.returncode)
        self.assertIn("different SHA-256", cache_refusal.stderr)
        self.assertEqual(b"unexpected archive", cached_source.read_bytes())
        cached_source.write_bytes(self.payload)
        verification = self._run_standalone_adapter()

        self.assertEqual(0, verification.returncode, verification.stderr)
