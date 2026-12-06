"""A pinned replacement preserves old-source admission and honest publication."""

from tools.container_guard import require_container

require_container()

import hashlib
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
from unittest.mock import patch

from acquisition_tool.adapters import public_release
from tests.repository import test_acquisition_bundle as bundle_tests
from tests.repository.quality.sources import ROOT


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
                (module_name in {"acquisition_tool", "provider_core"}) or
                module_name.startswith(
                    ("acquisition_tool.", "provider_core.")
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
        self.pin = self.root / "release-pin.json"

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

    def test_old_snapshot_and_next_pin_replace_membership_without_rewriting_pin(self):
        pin_bytes = self.pin.read_bytes()
        manifest = self.source_updates.import_archive(self.source, self.pin, self.archive)

        self.assertEqual("2.0.0", manifest["release_version"])
        self.assertEqual(self.new.keys(), self.source_updates.verify(self.source)["payload_files"].keys())
        self.assertFalse((self.source / "acquisition_tool/old.py").exists())
        self.assertEqual(pin_bytes, self.pin.read_bytes())
        self.assertEqual([], list(self.root.glob(".acquisition-next-*")))

    def test_local_edit_refuses_update_before_download(self):
        self.install_reviewed_updater()
        (self.source / "acquisition_tool/old.py").write_bytes(b"local edit")

        with patch.object(self.downloader, "download_asset") as download, self.assertRaises(ValueError):
            self.downloader.update(source_directory=self.source, pin_file=self.pin, interface="lo")

        download.assert_not_called()
        self.assertEqual(b"local edit", (self.source / "acquisition_tool/old.py").read_bytes())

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

        self.assertIn("acquisition_rel_path='acquisition_tool/old.py'", str(caught.exception))

        self.assertIn(
            f"actual_size={len(recorded_bytes) + 1} ≠ release_size={len(recorded_bytes)}",
            str(caught.exception)
        )

        modified_bytes = b"X" + recorded_bytes[1:]

        acquisition_file.write_bytes(modified_bytes)

        with self.assertRaises(ValueError) as caught:
            self.source_updates.verify(self.source)

        self.assertIn("acquisition_rel_path='acquisition_tool/old.py'", str(caught.exception))
        self.assertIn(f"actual_sha256='{hashlib.sha256(modified_bytes).hexdigest()}'", str(caught.exception))
        self.assertIn(f"release_sha256='{release_sha256}'", str(caught.exception))

    def test_verify_cli_preserves_payload_mismatch_evidence(self):
        acquisition_file = self.source / "acquisition_tool/old.py"

        acquisition_file.write_bytes(b"changed")

        command_result = subprocess.run(
            [
                sys.executable,  # Use the contained interpreter
                "-I",  # Exclude ambient Python paths
                "-S",  # Require only the standard library and explicit source
                "-B",  # Keep the checkout free of bytecode
                "-c",  # Supply the helper before executing unbundled authored source
                "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); runpy.run_path(sys.argv.pop(1), run_name='__main__')",  # Preserve the updater's original CLI arguments
                str(ROOT / "packages/type-requirements/src"),  # A released bundle supplies this helper at its root
                str(ROOT / "packages/acquisition/acquisition_tool/source_update.py"),  # Exercise the authored updater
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

    def test_checksum_failure_precedes_tar_parsing_and_preserves_source(self):
        self.archive.write_bytes(b"not an authenticated archive")

        with (
            patch.object(self.source_updates.tarfile, "open") as parse,
            self.assertRaisesRegex(ValueError, "checksum mismatch"),
        ):
            self.source_updates.import_archive(self.source, self.pin, self.archive)

        parse.assert_not_called()
        self.assert_old_source()

    def test_reviewed_digest_authenticates_archive_without_a_version_comparison(self) -> None:
        release_pin = json.loads(self.pin.read_text())
        release_pin["version"] = "9.0.0"

        self.pin.write_text(json.dumps(release_pin))
        manifest = self.source_updates.import_archive(source_dir=self.source, pin_file=self.pin, archive=self.archive)

        self.assertEqual(first="2.0.0", second=manifest["release_version"])
        self.assertEqual(first="2.0.0", second=self.source_updates.verify(self.source)["release_version"])

    def test_crossed_manifest_pin_refuses_before_parsing_or_publication(self) -> None:
        """A trusted download cannot supply a different, even malformed, inventory."""
        expected_manifest = json.dumps(self.manifest('2.0.0', self.new)).encode()

        self.write_archive(extra=(), manifest_bytes=b'{')
        release_pin = json.loads(self.pin.read_text())
        release_pin['manifest_sha256'] = hashlib.sha256(expected_manifest).hexdigest()

        self.pin.write_text(json.dumps(release_pin))

        with self.assertRaisesRegex(ValueError, 'Cannot admit tooling manifest.*pinned'):
            self.source_updates.import_archive(self.source, self.pin, self.archive)

        self.assert_old_source()
        self.assertEqual([], list(self.root.glob('.acquisition-next-*')))

    def test_pinned_verification_rejects_changed_manifest_offline(self) -> None:
        """Rewriting an installed inventory cannot redefine the selected source."""
        self.source_updates.import_archive(self.source, self.pin, self.archive)
        expected_sha256 = json.loads(self.pin.read_text())['manifest_sha256']

        self.source_updates.verify(self.source, expected_manifest_sha256=expected_sha256)
        manifest_path = self.source / 'acquisition-manifest.json'
        installed_manifest = json.loads(manifest_path.read_text())
        installed_manifest['source_revision'] = 'b' * 40

        manifest_path.write_text(json.dumps(installed_manifest))

        with self.assertRaisesRegex(ValueError, 'Cannot admit tooling manifest.*pinned'):
            self.source_updates.verify(self.source, expected_manifest_sha256=expected_sha256)

    def test_pinned_verification_checks_payload_under_authentic_manifest(self) -> None:
        """An authentic inventory still requires the installed files to match it."""
        self.source_updates.import_archive(self.source, self.pin, self.archive)
        expected_sha256 = json.loads(self.pin.read_text())['manifest_sha256']
        installed_member = self.source / 'acquisition_tool/new.py'

        installed_member.write_bytes(installed_member.read_bytes().replace(b'new', b'bad'))

        with self.assertRaisesRegex(ValueError, 'actual_sha256'):
            self.source_updates.verify(self.source, expected_manifest_sha256=expected_sha256)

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

    def test_nonregular_archive_is_rejected_without_waiting_for_input(self):
        fifo = self.root / "archive-fifo"

        os.mkfifo(fifo)

        with self.assertRaisesRegex(ValueError, "regular file"):
            self.source_updates.import_archive(self.source, self.pin, fifo)

        self.assert_old_source()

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
                    self.source_updates.import_archive(self.source, self.pin, self.archive)

                diagnostic = str(caught.exception)

                self.assertIn(f"member.{mismatch}=", diagnostic)

                if mismatch == "mode":
                    self.assertIn("(octal)", diagnostic)

                other_field = {"size": "member.mode=", "mode": "member.size="}[mismatch]

                self.assertNotIn(other_field, diagnostic)
                self.assert_old_source()
                self.assertEqual([], list(self.root.glob(".acquisition-next-*")))

    def test_archive_manifest_mode_is_reported_before_manifest_parsing(self):
        with tarfile.open(self.archive, "w:gz") as archive:
            archive_member = tarfile.TarInfo("acquisition-manifest.json")
            (archive_member.mode, archive_member.size) = (0o755, 1)

            archive.addfile(archive_member, io.BytesIO(b"{"))

        pin = json.loads(self.pin.read_text())
        pin["archive_sha256"] = hashlib.sha256(self.archive.read_bytes()).hexdigest()

        self.pin.write_text(json.dumps(pin))

        with self.assertRaisesRegex(ValueError, "manifest_member.mode=0755 ≠ 0644"):
            self.source_updates.import_archive(self.source, self.pin, self.archive)

        self.assert_old_source()
        self.assertEqual([], list(self.root.glob(".acquisition-next-*")))

    def test_archive_reports_missing_and_unrecorded_members(self):
        self.write_archive(extra=(("unexpected", tarfile.REGTYPE),))

        with self.assertRaisesRegex(ValueError, r"unrecorded_members=\['unexpected'\]"):
            self.source_updates.import_archive(self.source, self.pin, self.archive)

        self.assert_old_source()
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
            self.source_updates.import_archive(self.source, self.pin, self.archive)

        self.assert_old_source()
        self.assertEqual([], list(self.root.glob(".acquisition-next-*")))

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
                    self.source_updates.import_archive(self.source, self.pin, self.archive)

                self.assert_old_source()

    def test_duplicate_archive_member_reports_extra_occurrences(self):
        self.write_archive(extra=(("acquisition_tool/new.py", tarfile.REGTYPE),))

        with self.assertRaises(ValueError) as caught:
            self.source_updates.import_archive(self.source, self.pin, self.archive)

        self.assertIn("extra_member_occurrences=Counter({'acquisition_tool/new.py': 1})", str(caught.exception))
        self.assert_old_source()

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

    def test_missing_exchange_candidate_reports_both_paths_and_keeps_old_source(self):
        missing_candidate = self.root / "missing-candidate"

        with self.assertRaises(FileNotFoundError) as caught:
            self.source_updates._exchange_directories(self.source, missing_candidate)

        self.assertEqual(str(self.source), caught.exception.filename)
        self.assertEqual(str(missing_candidate), caught.exception.filename2)
        self.assert_old_source()
        self.assertFalse(missing_candidate.exists())

    def test_exchange_failure_keeps_old_source_and_retains_candidate_evidence(self):
        failure = PermissionError("exchange denied")

        with (
            patch.object(self.source_updates, "_exchange_directories", side_effect=failure),
            self.assertRaises(PermissionError) as caught,
        ):
            self.source_updates.import_archive(self.source, self.pin, self.archive)

        self.assertIs(failure, caught.exception)
        self.assert_old_source()
        stages = list(self.root.glob(".acquisition-next-*"))

        self.assertEqual(1, len(stages))
        self.assertEqual("2.0.0", self.source_updates.verify(stages[0])["release_version"])
        self.assertIn(str(stages[0]), " ".join(failure.__notes__))

    def test_cleanup_failure_reports_published_source_and_original_error(self):
        failure = PermissionError("previous snapshot cleanup denied")

        with (
            patch.object(self.source_updates.shutil, "rmtree", side_effect=failure),
            self.assertRaises(PermissionError) as caught,
        ):
            self.source_updates.import_archive(self.source, self.pin, self.archive)

        self.assertIs(failure, caught.exception)
        self.assertEqual("2.0.0", self.source_updates.verify(self.source)["release_version"])
        self.assertIn("published", " ".join(failure.__notes__))
        stages = list(self.root.glob(".acquisition-next-*"))

        self.assertEqual("1.0.0", self.source_updates.verify(stages[0])["release_version"])

    def test_staging_and_cleanup_failures_both_remain_available(self):
        (primary, cleanup) = (ValueError("candidate stage failed"), PermissionError("stage cleanup failed"))
        verify = self.source_updates.verify

        def reject_stage(source_path, *, expected_manifest_sha256=None):
            if pathlib.Path(source_path).name.startswith(".acquisition-next-"):
                raise primary

            return verify(source_path, expected_manifest_sha256=expected_manifest_sha256)

        with (
            patch.object(self.source_updates, "verify", side_effect=reject_stage),
            patch.object(self.source_updates.shutil, "rmtree", side_effect=cleanup),
            self.assertRaises(BaseExceptionGroup) as caught,
        ):
            self.source_updates.import_archive(self.source, self.pin, self.archive)

        self.assertEqual((primary, cleanup), caught.exception.exceptions)
        self.assert_old_source()

    def install_reviewed_updater(self):
        self.old["acquisition_tool/source_update.py"] = (
            ROOT / "bootstrap/acquisition/acquisition_tool/source_update.py"
        ).read_bytes()

        self.write_snapshot(self.source, "1.0.0", self.old)

    def download(self, asset_request: public_release.urllib.request.Request, *, timeout: float) -> io.BytesIO:
        self.assertEqual(
            "https://github.com/numpde/nmr-provider-tools/releases/download/v2.0.0/acquisition-owner-2.0.0.tar.gz",
            asset_request.full_url,
        )

        self.assertEqual(60, timeout)
        proxy_endpoint = self.public_release.urllib.parse.urlsplit("http://" + asset_request.host)

        self.assertEqual("127.0.0.1", proxy_endpoint.hostname)
        self.assertGreater(proxy_endpoint.port, 0)

        return io.BytesIO(self.archive.read_bytes())

    def test_remote_update_downloads_one_asset_through_the_common_admission_path(self):
        self.install_reviewed_updater()

        with (
            patch.object(self.public_release.urllib.request, "build_opener") as opener,
            patch.object(self.downloader, "download_asset", wraps=self.downloader.download_asset) as download,
            patch.object(
                subprocess,
                "run",
                side_effect=AssertionError("Bootstrap downloading must not invoke external commands")
            ),
        ):
            opener.return_value.open.side_effect = self.download

            self.downloader.update(source_directory=self.source, pin_file=self.pin, interface="lo")

        self.assertEqual(1, download.call_count)
        self.assertEqual("2.0.0", self.source_updates.verify(self.source)["release_version"])
        self.assertFalse(download.call_args.args[3].parent.exists())

    def test_route_capture_failure_refuses_before_transfer_or_publication(self) -> None:
        """A missing selected DNS route never delegates to the host default."""
        resolver_failure = OSError("selected interface DNS capture failed")

        with (
            patch.object(self.downloader, "capture_dns_servers", side_effect=resolver_failure),
            patch.object(self.downloader, "download_asset") as source_transfer,
            self.assertRaises(OSError) as rejected,
        ):
            self.downloader.update(source_directory=self.source, pin_file=self.pin, interface="lo")

        self.assertIs(resolver_failure, rejected.exception)
        source_transfer.assert_not_called()
        self.assert_old_source()

    def test_source_import_waits_for_the_last_actual_route_handler(self) -> None:
        """A downloaded archive cannot publish while its route still has work."""
        from provider_core import bound_http_proxy

        request_admitted = threading.Event()
        release_request = threading.Event()
        transfer_returned = threading.Event()
        handler_finished = threading.Event()
        closing_route = threading.Event()
        update_finished = threading.Event()
        update_failures: list[BaseException] = []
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
        ) -> None:
            proxy_connections.append(socket.create_connection(("127.0.0.1", proxy_port), timeout=2))

            if not request_admitted.wait(timeout=3):
                raise AssertionError("The actual proxy did not admit its request")

            archive_path.write_bytes(self.archive.read_bytes())
            transfer_returned.set()

        def update_source() -> None:
            try:
                self.downloader.update(source_directory=self.source, pin_file=self.pin, interface="lo")
            except BaseException as update_failure:
                update_failures.append(update_failure)
            finally:
                update_finished.set()

        with (
            patch.object(bound_http_proxy, "ProxyServer", HeldRouteServer),
            patch.object(self.downloader, "download_asset", side_effect=capture_archive),
        ):
            updater_thread = threading.Thread(target=update_source, daemon=True)

            updater_thread.start()

            try:
                self.assertTrue(transfer_returned.wait(timeout=3))
                self.assertTrue(closing_route.wait(timeout=3))
                self.assertFalse(update_finished.wait(timeout=0.15))
                self.assertFalse(handler_finished.is_set())
                self.assert_old_source()
            finally:
                release_request.set()

                for connection in proxy_connections:
                    connection.close()

                updater_thread.join(timeout=5)
                self.assertFalse(updater_thread.is_alive())

        self.assertEqual([], update_failures)
        self.assertTrue(handler_finished.is_set())
        self.assertEqual("2.0.0", self.source_updates.verify(self.source)["release_version"])

    def test_downloaded_bytes_must_match_the_pin_before_source_replacement(self):
        self.install_reviewed_updater()

        with (
            patch.object(self.public_release.urllib.request, "build_opener") as opener,
            self.assertRaises(ValueError),
        ):
            opener.return_value.open.return_value = io.BytesIO(b"untrusted response bytes")

            self.downloader.update(source_directory=self.source, pin_file=self.pin, interface="lo")

        self.assert_old_source()
        self.assertEqual([], list(self.root.glob(".acquisition-next-*")))

    def test_target_updater_is_data_and_is_never_executed(self):
        self.old["acquisition_tool/source_update.py"] = b"raise AssertionError('Target code must not execute')\n"

        self.write_snapshot(self.source, "1.0.0", self.old)

        with patch.object(self.public_release.urllib.request, "build_opener") as opener:
            opener.return_value.open.side_effect = self.download
            manifest = self.downloader.update(source_directory=self.source, pin_file=self.pin, interface="lo")

        self.assertEqual("2.0.0", manifest["release_version"])

    def test_pin_edit_during_download_does_not_retarget_the_selected_archive(self):
        self.install_reviewed_updater()
        changed_pin = {"version": "3.0.0", "archive_sha256": "0" * 64, "manifest_sha256": "f" * 64}

        def download_and_change_pin(url, *, timeout):
            response = self.download(url, timeout=timeout)

            self.pin.write_text(json.dumps(changed_pin))

            return response

        with patch.object(self.public_release.urllib.request, "build_opener") as opener:
            opener.return_value.open.side_effect = download_and_change_pin
            manifest = self.downloader.update(source_directory=self.source, pin_file=self.pin, interface="lo")

        self.assertEqual("2.0.0", manifest["release_version"])
        self.assertEqual(changed_pin, json.loads(self.pin.read_text()))

    def test_download_cleanup_failure_reports_published_source(self):
        self.install_reviewed_updater()
        download_directory = self.root / "download"

        download_directory.mkdir()
        cleanup_failure = PermissionError("download cleanup failed")

        class DownloadDirectory:
            def __enter__(self):
                return str(download_directory)

            def __exit__(self, exception_type, exception, traceback):
                raise cleanup_failure

        with (
            patch.object(self.downloader.tempfile, "TemporaryDirectory", return_value=DownloadDirectory()),
            patch.object(self.public_release.urllib.request, "build_opener") as opener,
            self.assertRaises(PermissionError) as caught,
        ):
            opener.return_value.open.side_effect = self.download

            self.downloader.update(source_directory=self.source, pin_file=self.pin, interface="lo")

        self.assertIs(cleanup_failure, caught.exception)
        self.assertIn("published", " ".join(cleanup_failure.__notes__))
        self.assertIn(str(self.source), " ".join(cleanup_failure.__notes__))
        self.assertEqual("2.0.0", self.source_updates.verify(self.source)["release_version"])

    def test_edit_during_download_is_not_overwritten(self):
        self.install_reviewed_updater()

        def download_and_edit(url, *, timeout):
            response = self.download(url, timeout=timeout)

            (self.source / "acquisition_tool/old.py").write_bytes(b"edit during download")

            return response

        with (
            patch.object(self.public_release.urllib.request, "build_opener") as opener,
            patch.object(self.downloader, "download_asset", wraps=self.downloader.download_asset) as download,
            self.assertRaises(ValueError),
        ):
            opener.return_value.open.side_effect = download_and_edit

            self.downloader.update(source_directory=self.source, pin_file=self.pin, interface="lo")

        self.assertEqual(b"edit during download", (self.source / "acquisition_tool/old.py").read_bytes())
        self.assertFalse(download.call_args.args[3].parent.exists())
        self.assertEqual([], list(self.root.glob(".acquisition-next-*")))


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

            with self.assertRaisesRegex(ValueError, "8 MiB"):
                self.fetch()

        self.assertEqual([], list(self.pool.iterdir()))
        destination = self.pool / self.name

        destination.write_bytes(oversized)

        with self.assertRaisesRegex(ValueError, "8 MiB"):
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

    def test_cached_fifo_refuses_with_a_bounded_subprocess(self):
        os.mkfifo(self.pool / self.name)
        program = "import pathlib,runpy,sys; module=runpy.run_path(sys.argv[1]); module['fetch_verified_artifact'](pathlib.Path(sys.argv[2]),sys.argv[3],sys.argv[4],sys.argv[5])"

        result = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                program,
                public_release.__file__,
                str(self.pool),
                self.url,
                self.name,
                self.digest,
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )

        self.assertNotEqual(0, result.returncode)
        self.assertIn("not a regular file", result.stderr)

    def test_cli_selects_exact_declaration_and_pool(self):
        declaration = self.pool / "artifact.json"

        declaration.write_text(json.dumps({"url": self.url, "name": self.name, "sha256": self.digest}))

        with (
            patch.object(
                sys,
                "argv",
                ["public_release.py", "--declaration", str(declaration), "--pool", str(self.pool)]
            ),
            patch.object(public_release, "fetch_verified_artifact") as fetch,
        ):
            public_release.main()

        fetch.assert_called_once_with(self.pool, self.url, self.name, self.digest)
