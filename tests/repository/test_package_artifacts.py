"""Release qualification refuses omitted source and unsafe archive membership."""

from tools.container_guard import require_container

require_container()

import ast
import hashlib
import io
import json
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
import pathlib
from contextlib import redirect_stdout
from html.parser import HTMLParser
from unittest.mock import call, patch

from operations.release.qualify import (
    artifact_names,
    timed_phase,
    artifacts_phase,
    qualify_acquisition_bundle,
    check_package_listing,
    source_payload,
    unpack_source,
    wheel_payload,
)

from sdk_build.core_environment import (
    build_source_wheel,
    normalize_sdist,
    package_listing,
    release,
)

from sdk_build.diagnostics_release import artifacts as qualify_diagnostics_artifacts
from sdk_build.core_environment import source_inventory
from sdk_build.core_environment import digest
from tools.artifact_metadata import metadata_mismatch
from tests.repository.quality.sources import ROOT, source_files


class PackageArtifactTests(unittest.TestCase):
    def test_common_qualification_rejects_changed_source_assets_and_extra_files_before_execution(self):
        for damage in ("source", "artifact", "extra"):
            with self.subTest(damage=damage), tempfile.TemporaryDirectory() as temporary:
                root = pathlib.Path(temporary)
                source = root / "source"

                source.mkdir()

                (source / "pyproject.toml").write_text(
                    '[project]\n'
                    'name="nmr-diagnostics"\n'
                    'version="0.1.0"\n'
                    'dependencies=[]\n'
                )

                output = root / "artifacts"

                output.mkdir()
                prefix = "nmr_diagnostics-0.1.0"
                wheel = output / (prefix + "-py3-none-any.whl")

                with zipfile.ZipFile(wheel, "w") as archive:
                    archive.writestr(prefix + ".dist-info/METADATA",
                        b"Name: nmr-diagnostics\n"
                        b"Version: 0.1.0\n")

                (metadata, listing) = package_listing(
                    wheel,
                    "0.1.0",
                    distribution="nmr_diagnostics",
                    tag="nmr-diagnostics-v0.1.0"
                )

                (output / (wheel.name + ".metadata")).write_bytes(metadata)
                (output / (prefix + "-simple.html")).write_bytes(listing)
                (output / (prefix + ".tar.gz")).write_bytes(b"must not be extracted")
                record = output / (prefix + "-release.json")
                build_lock = root / "build.lock"

                build_lock.write_text("qualified build lock")
                environment_evidence = root / "environment-evidence.json"

                environment_evidence.write_text(
                    json.dumps({"diagnostics-backend": {"lock_sha256": digest(build_lock), "artifact_entries": []}})
                )

                record.write_text(
                    json.dumps(
                        {
                            "source_revision": "1" * 40,
                            "build_lock_sha256": digest(build_lock),
                            "source_files": source_inventory(source),
                            "files": {
                                path.name: digest(path)
                                for path in output.iterdir()
                            },
                        }
                    )
                )

                manifest = {path.name: digest(path) for path in output.iterdir()}

                (output / (prefix + "-sha256.json")).write_text(json.dumps(manifest))

                if damage == "source":
                    (source / "changed.py").write_text("private = True\n")
                elif damage == "artifact":
                    wheel.write_bytes(b"substituted wheel")
                else:
                    (output / "unqualified.txt").write_text("extra asset")

                output_text = io.StringIO()

                with (
                    redirect_stdout(output_text),
                    patch(
                        "sdk_build.diagnostics_release.subprocess.run",
                        side_effect=AssertionError("Unqualified artifacts started an external tool"),
                    ),
                    self.assertRaises(ValueError),
                ):
                    qualify_diagnostics_artifacts(
                        source=source,
                        output=output,
                        revision="1" * 40,
                        builder_python=pathlib.Path(sys.executable),
                        environment_evidence=environment_evidence,
                        proof=root / "proof",
                    )

                self.assertNotIn("QUALIFIED_SHA256", output_text.getvalue())

    def test_common_listing_uses_the_namespaced_release_and_its_own_metadata(self):
        wheel = self.root / "nmr_diagnostics-0.1.0-py3-none-any.whl"

        metadata = (
            b"Metadata-Version: 2.3\n"
            b"Name: nmr-diagnostics\n"
            b"Version: 0.1.0\n"
        )

        with zipfile.ZipFile(wheel, "w") as archive:
            archive.writestr("nmr_diagnostics-0.1.0.dist-info/METADATA", metadata)

        (sidecar, listing) = package_listing(
            wheel,
            "0.1.0",
            distribution="nmr_diagnostics",
            tag="nmr-diagnostics-v0.1.0"
        )

        self.assertEqual(metadata, sidecar)
        self.assertIn(b"/download/nmr-diagnostics-v0.1.0/", listing)
        self.assertIn(digest(wheel).encode(), listing)
        self.assertIn(hashlib.sha256(metadata).hexdigest().encode(), listing)
        self.assertNotIn(b"provider_core", listing)

    def test_prerelease_candidate_cannot_prepare_a_stable_release(self):
        with tempfile.TemporaryDirectory() as temporary:
            source = pathlib.Path(temporary)

            (source / "pyproject.toml").write_text('[project]\n'
                'version="0.8.0a6"\n')

            with patch("sdk_build.core_environment.build_candidate") as build:
                with self.assertRaisesRegex(ValueError, "stable version"):
                    release(
                        source=source,
                        output=source,
                        revision="a" * 40,
                        builder_python=pathlib.Path(sys.executable),
                        environment_evidence=source / "environment-evidence.json",
                        bootstrap_selection=source / "bootstrap-selection.json",
                        bootstrap_wheels=source / "bootstrap-wheels",
                    )

            build.assert_not_called()

    def test_phase_timer_reports_failure_without_replacing_it(self):
        failure = RuntimeError("phase failed")
        output = io.StringIO()

        with redirect_stdout(output), patch("operations.release.qualify.time.monotonic", side_effect=[10.0, 12.5]):
            with self.assertRaises(RuntimeError) as caught:
                with timed_phase("fixture"):
                    raise failure

        self.assertIs(caught.exception, failure)
        self.assertIn("PHASE_TIME fixture status=failed seconds=2.500", output.getvalue())

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()

        self.addCleanup(temporary.cleanup)
        self.root = pathlib.Path(temporary.name)

    def test_sdk_release_inventory_excludes_independently_published_tool(self):
        self.assertEqual(
            {
                "provider_core-0.2.0-py3-none-any.whl",
                "provider_core-0.2.0-py3-none-any.whl.metadata",
                "provider_core-0.2.0-simple.html",
                "provider_core-0.2.0.tar.gz",
                "provider_core-0.2.0-install.lock",
                "provider_core-0.2.0-native-install.lock",
                "provider_core-0.2.0-release.json",
                "provider_core-0.2.0-sha256.json",
                "acquisition-owner-0.2.0.tar.gz",
            },
            artifact_names("0.2.0"),
        )

    def test_package_listing_describes_exact_wheel_and_sidecar(self):
        wheel = self.root / "provider_core-0.2.0-py3-none-any.whl"

        metadata = (
            b"Metadata-Version: 2.3\n"
            b"Name: provider-core\n"
            b"Version: 0.2.0\n"
        )

        with zipfile.ZipFile(wheel, "w") as archive:
            archive.writestr("provider_core-0.2.0.dist-info/METADATA", metadata)

        (sidecar_bytes, listing_bytes) = package_listing(wheel, "0.2.0")
        elements = []
        parser = HTMLParser()
        parser.handle_starttag = lambda tag, attributes: elements.append((tag, dict(attributes)))

        parser.feed(listing_bytes.decode())
        links = [attributes for (tag, attributes) in elements if tag == "a"]

        self.assertEqual(metadata, sidecar_bytes)
        self.assertEqual(1, len(links))

        self.assertEqual(
            "https://github.com/numpde/nmr-provider-tools/releases/download/v0.2.0/"
            + wheel.name
            + "#sha256="
            + digest(wheel),
            links[0]["href"],
        )

        self.assertEqual("sha256=" + hashlib.sha256(metadata).hexdigest(), links[0]["data-core-metadata"])

        sidecar = wheel.with_name(wheel.name + ".metadata")
        page = self.root / "provider_core-0.2.0-simple.html"

        for damaged in (None, sidecar, page):
            with self.subTest(damaged=damaged):
                sidecar.write_bytes(sidecar_bytes)
                page.write_bytes(listing_bytes)

                if damaged is None:
                    check_package_listing(wheel, "0.2.0")
                else:
                    damaged.write_bytes(b"changed after build")

                    with self.assertRaisesRegex(ValueError, "exact released"):
                        check_package_listing(wheel, "0.2.0")

    def _acquisition_archive(self, archive_path, members):
        with tarfile.open(archive_path, "w:gz") as archive:
            for (name, payload, kind, mode) in members:
                member = tarfile.TarInfo(name)
                member.type = kind
                member.mode = mode

                if member.isfile():
                    member.size = len(payload)

                    archive.addfile(member, io.BytesIO(payload))
                else:
                    archive.addfile(member)

    def test_source_normalization_cleans_scratch_and_preserves_failed_input(self):
        for kind in (tarfile.REGTYPE, tarfile.SYMTYPE):
            with self.subTest(kind=kind):
                source_archive_path = self.root / "source.tar.gz"

                with tarfile.open(source_archive_path, "w:gz") as archive:
                    member = tarfile.TarInfo("package/member")
                    member.type = kind
                    member.uid = 123

                    archive.addfile(member, io.BytesIO())

                original = source_archive_path.read_bytes()

                if kind == tarfile.SYMTYPE:
                    with self.assertRaises(ValueError):
                        normalize_sdist(source_archive_path)

                    self.assertEqual(original, source_archive_path.read_bytes())
                else:
                    normalize_sdist(source_archive_path)

                    with tarfile.open(source_archive_path, "r:gz") as archive:
                        self.assertEqual(0, archive.getmembers()[0].uid)

                self.assertEqual([source_archive_path], list(self.root.iterdir()))

    def test_acquisition_sources_are_admitted_before_extraction(self):
        cases = (
            ("../escaped", b"x", tarfile.REGTYPE, 0o644),
            ("/absolute", b"x", tarfile.REGTYPE, 0o644),
            ("linked", b"", tarfile.SYMTYPE, 0o644),
            ("writable", b"x", tarfile.REGTYPE, 0o666),
        )

        for (index, (name, payload, kind, mode)) in enumerate(cases):
            with self.subTest(name=name):
                scratch = self.root / f"scratch-{index}"

                scratch.mkdir()
                archive_path = scratch / "sources.tar.gz"

                self._acquisition_archive(archive_path, ((name, payload, kind, mode),))

                expected = {
                    name: {
                        "sha256": hashlib.sha256(payload).hexdigest(),
                        "size": len(payload),
                        "mode": 0o644,
                    },
                }

                with patch("operations.release.qualify.subprocess.run") as commands:
                    with self.assertRaises(ValueError):
                        qualify_acquisition_bundle(archive_path, scratch, expected)

                commands.assert_not_called()
                self.assertFalse((scratch / "acquisition-source").exists())
                self.assertFalse((scratch / "escaped").exists())

    def test_acquisition_sources_reject_duplicate_and_conflicting_paths(self):
        cases = (
            (("acquisition_tool/owner.sh", "acquisition_tool/owner.sh"), (b"a", b"b")),
            (("acquisition_tool", "acquisition_tool/owner.sh"), (b"a", b"b")),
        )

        for (index, (names, payloads)) in enumerate(cases):
            with self.subTest(names=names):
                scratch = self.root / f"conflict-{index}"

                scratch.mkdir()
                archive_path = scratch / "sources.tar.gz"

                members = [
                    (name, payload, tarfile.REGTYPE, 0o644)
                    for (name, payload) in zip(names, payloads, strict=True)
                ]

                self._acquisition_archive(archive_path, members)

                expected = {
                    name: {
                        "sha256": hashlib.sha256(payload).hexdigest(),
                        "size": len(payload),
                        "mode": 0o644,
                    }
                    for (name, payload) in zip(names, payloads, strict=True)
                }

                with patch("operations.release.qualify.subprocess.run") as commands:
                    with self.assertRaises(ValueError):
                        qualify_acquisition_bundle(archive_path, scratch, expected)

                commands.assert_not_called()
                self.assertFalse((scratch / "acquisition-source").exists())

    def test_acquisition_sources_extract_verified_members(self):
        scratch = self.root / "scratch"

        scratch.mkdir()
        archive_path = scratch / "sources.tar.gz"

        members = (
            (
                "acquisition_tool/owner.sh",
                (b"#!/bin/sh\n"
                    b"exit 0\n"),
                tarfile.REGTYPE,
                0o644,
            ),
            ("provider_core/bound_http_proxy.py", b"PROXY = 1\n", tarfile.REGTYPE, 0o644),
        )

        self._acquisition_archive(archive_path, members)

        expected = {
            name: {
                "sha256": hashlib.sha256(payload).hexdigest(),
                "size": len(payload),
                "mode": mode,
            }
            for (name, payload, _, mode) in members
        }

        with patch("operations.release.qualify.subprocess.run") as commands:
            qualify_acquisition_bundle(archive_path, scratch, expected)

        extracted = scratch / "acquisition-source"

        self.assertEqual(
            [
                call(["bash", "-n", str(extracted / "acquisition_tool/owner.sh")], check=True),
                call(
                    [
                        "python3",
                        "-I",
                        "-S",
                        "-B",
                        str(extracted / "acquisition_tool/source_update.py"),
                        "verify",
                        "--source-dir",
                        str(extracted),
                    ],
                    check=True,
                ),
                call(
                    [
                        "python3",  # Use the qualification interpreter
                        "-I",  # Ignore ambient Python configuration
                        "-S",  # Load dependencies only from the extracted bundle
                        "-B",  # Leave the extracted source unchanged
                        "-c",  # Run the acquisition proxy tests against those bytes
                        "import sys, unittest; sys.path[:0] = sys.argv[1:]; unittest.main(module='test_upstream_proxy', argv=['unittest'])",
                        str(extracted),  # Select the extracted acquisition package and dependencies
                        str(ROOT / "tests/acquisition_network"),  # Use the committed qualification tests
                    ],
                    check=True,
                ),
                call(
                    [
                        "python3",
                        "-I",
                        "-S",
                        "-B",
                        str(ROOT / "packages/acquisition/build/acquisition_import_check.py"),
                        str(extracted),
                    ],
                    check=True,
                ),
                call(
                    ["python3", "-I", "-S", "-B", str(extracted / "acquisition_tool/identity_main.py"), "--help"],
                    check=True,
                    stdout=subprocess.DEVNULL,
                ),
            ],
            commands.call_args_list,
        )

        for (name, payload, _, _) in members:
            self.assertEqual(payload, (scratch / "acquisition-source" / name).read_bytes())

    def test_acquisition_sources_reject_changed_bytes_before_writing(self):
        scratch = self.root / "changed"

        scratch.mkdir()
        archive_path = scratch / "sources.tar.gz"
        name = "acquisition_tool/owner.sh"
        changed_bytes = b"after!"
        expected_bytes = b"before"

        self._acquisition_archive(
            archive_path,
            ((name, changed_bytes, tarfile.REGTYPE, 0o644),),
        )

        expected = {
            name: {
                "sha256": hashlib.sha256(expected_bytes).hexdigest(),
                "size": len(expected_bytes),
                "mode": 0o644,
            },
        }

        with patch("operations.release.qualify.subprocess.run") as commands:
            with self.assertRaises(ValueError):
                qualify_acquisition_bundle(archive_path, scratch, expected)

        commands.assert_not_called()
        self.assertFalse((scratch / "acquisition-source").exists())

    def test_cold_import_check_uses_the_extracted_source_tree(self):
        source = self.root / "cold-import"

        for name in ("linux_idmap/probe.py", "provider_core/bound_http_proxy.py", "acquisition_tool/gateway.py"):
            source_file_path = source / name

            source_file_path.parent.mkdir(parents=True, exist_ok=True)
            source_file_path.write_text("QUALIFIED = True")

        check_script = ROOT / "packages/acquisition/build/acquisition_import_check.py"

        command = [
            sys.executable,
            "-I",
            "-S",
            "-B",
            str(check_script),
            str(source),
        ]

        valid_imports = subprocess.run(command, capture_output=True, text=True, check=False)

        self.assertEqual(0, valid_imports.returncode, msg=valid_imports.stderr)

        (source / "linux_idmap/probe.py").unlink()
        missing_import = subprocess.run(command, capture_output=True, text=True, check=False)

        self.assertNotEqual(0, missing_import.returncode)

    def test_source_archive_refuses_traversal_links_duplicate_and_special_members_before_extraction(self):
        for (name, kind) in (
            (".", tarfile.REGTYPE),
            ("provider_core-0.2.0/../../outside", tarfile.REGTYPE),
            ("/absolute", tarfile.REGTYPE),
            ("provider_core-0.2.0/link", tarfile.SYMTYPE),
            ("provider_core-0.2.0/device", tarfile.CHRTYPE),
            ("provider_core-0.2.0/duplicate", "duplicate"),
        ):
            with self.subTest(name=name, kind=kind):
                source_archive_path = self.root / "source.tar.gz"

                with tarfile.open(source_archive_path, "w:gz") as archive:
                    member = tarfile.TarInfo(name)
                    member.mode = 0o644

                    if kind == "duplicate":
                        archive.addfile(member, io.BytesIO())
                    else:
                        member.type = kind

                    archive.addfile(member, io.BytesIO())

                destination = self.root / "extracted"

                with self.assertRaises(ValueError):
                    unpack_source(source_archive_path, destination, "0.2.0")

                self.assertFalse(destination.exists())

    def test_source_inventory_detects_changed_bytes_and_omitted_test_files(self):
        source = self.root / "source"

        (source / "src/provider_core").mkdir(parents=True)
        (source / "tests").mkdir()

        for name in (
            "README.md",
            "MANIFEST.in",
            "pyproject.toml",
            "src/provider_core/__init__.py",
            "tests/test_contract.py",
        ):
            (source / name).write_text("authored\n")

        inventory = {
            source_file_path.relative_to(source).as_posix(): {
                "sha256": digest(source_file_path),
                "size": source_file_path.stat().st_size,
                "mode": source_file_path.stat().st_mode & 0o777,
            }
            for source_file_path in source.rglob("*")
            if source_file_path.is_file()
        }

        metadata = source / "src/provider_core.egg-info"

        metadata.mkdir()

        for name in ("PKG-INFO", "SOURCES.txt", "dependency_links.txt", "requires.txt", "top_level.txt"):
            (metadata / name).write_text("")

        for name in ("PKG-INFO", "setup.cfg"):
            (source / name).write_text("")

        self.assertEqual({"provider_core/__init__.py": b"authored\n"}, source_payload(source, inventory))

        source_member = "tests/test_contract.py"
        source_file = source / source_member

        source_file.write_text("changed\n")

        with self.assertRaises(ValueError) as captured:
            source_payload(source, inventory)

        source_sha256 = digest(source_file)
        expected_sha256 = inventory[source_member]["sha256"]

        self.assertIn(source_member, str(captured.exception))
        self.assertIn(f"{source_sha256=}", str(captured.exception))
        self.assertIn(f"{expected_sha256=}", str(captured.exception))

        source_file.unlink()

        with self.assertRaises(ValueError) as captured:
            source_payload(source, inventory)

        self.assertIn(source_member, str(captured.exception))
        self.assertIn("regular file", str(captured.exception))

    def test_wheel_payload_detects_missing_extra_or_changed_runtime_files(self):
        wheel_path = self.root / "core.whl"
        expected = {"provider_core/__init__.py": b"owned\n", "provider_core/delivery_client.py": b"client\n"}

        for (payload, affected_member) in (
            ({"provider_core/__init__.py": b"owned\n"}, "provider_core/delivery_client.py"),
            (expected | {"tools/helper.py": b"leak"}, "tools/helper.py"),
            (expected | {"provider_core/delivery_client.py": b"changed"}, "provider_core/delivery_client.py"),
        ):
            with self.subTest(payload=payload):
                with zipfile.ZipFile(wheel_path, "w") as archive:
                    for (name, payload_bytes) in payload.items():
                        archive.writestr(name, payload_bytes)

                with self.assertRaises(ValueError) as rejected:
                    wheel_payload(wheel_path, expected, "0.2.0")

                self.assertIn(affected_member, str(rejected.exception))

    def test_runtime_payload_errors_identify_complete_owned_paths_without_source_bytes(self):
        wheel_path = self.root / "core.whl"
        member_name = "provider_core/contributions/analysis/a_long_but_ordinary_runtime_module_name.py"
        source_bytes = b"private captured source contents"
        expected = {member_name: source_bytes}

        for payload in ({}, {member_name: b"changed"}):
            with self.subTest(payload=bool(payload)):
                with zipfile.ZipFile(wheel_path, "w") as archive:
                    for (name, payload_bytes) in payload.items():
                        archive.writestr(name, payload_bytes)

                with self.assertRaises(ValueError) as rejected:
                    wheel_payload(wheel_path, expected, "0.2.0")

                diagnostic = str(rejected.exception)

                self.assertIn(member_name, diagnostic)
                self.assertNotIn(source_bytes.decode(), diagnostic)

                if payload:
                    self.assertIn(hashlib.sha256(source_bytes).hexdigest(), diagnostic)
                else:
                    self.assertIn("missing_wheel_member_count=1", diagnostic)

    def test_corrupt_release_manifest_refuses_before_rebuild_and_emits_no_qualification_receipt(self):
        artifacts = self.root / "artifacts"

        artifacts.mkdir()
        environment_evidence = self.root / "environment-evidence.json"

        environment_evidence.write_text(json.dumps({"backend": {"artifact_entries": []}}))

        for name in artifact_names("0.2.0"):
            (artifacts / name).write_text("{}\n")

        checksum_manifest_path = artifacts / "provider_core-0.2.0-sha256.json"

        captured_hashes = {
            artifact.name: digest(artifact)
            for artifact in artifacts.iterdir()
            if artifact != checksum_manifest_path
        }

        last_artifact_name = max(captured_hashes)

        for (case_index, (recorded_hashes, expected_evidence)) in enumerate(
            (
                ({}, checksum_manifest_path.name),
                ([], checksum_manifest_path.name),
                (captured_hashes | {last_artifact_name: "0" * 64}, last_artifact_name),
            )
        ):
            with self.subTest(recorded_hashes=recorded_hashes):
                checksum_manifest_path.write_text(json.dumps(recorded_hashes))
                qualification_output = io.StringIO()

                with redirect_stdout(qualification_output), self.assertRaises(ValueError) as rejected:
                    artifacts_phase(
                        artifacts=artifacts,
                        revision="0" * 40,
                        builder_python=pathlib.Path(sys.executable),
                        environment_evidence=environment_evidence,
                        bootstrap_selection=self.root / "bootstrap-selection.json",
                        bootstrap_wheels=self.root / "bootstrap-wheels",
                        output=self.root / ("proof-" + str(case_index)),
                    )

                self.assertIn(expected_evidence, str(rejected.exception))
                self.assertEqual("", qualification_output.getvalue())

    def test_metadata_evidence_reveals_changed_bytes_and_unshared_hashes(self):
        recorded_bytes = b"prefix" * 100 + b"recorded" + b"suffix" * 100
        captured_bytes = b"prefix" * 100 + b"captured" + b"suffix" * 100
        common_hashes = {(str(index) * 64) for index in range(10)}

        for (recorded_metadata, captured_metadata, expected_evidence) in (
            (
                {"METADATA": recorded_bytes},
                {"METADATA": captured_bytes},
                {hashlib.sha256(recorded_bytes).hexdigest(), hashlib.sha256(captured_bytes).hexdigest()},
            ),
            (
                {("package", "1.0"): common_hashes | {"a" * 64}},
                {("package", "1.0"): common_hashes | {"b" * 64}},
                {"a" * 64, "b" * 64},
            ),
        ):
            with self.subTest(expected_evidence=expected_evidence):
                diagnostic = metadata_mismatch(recorded_metadata, captured_metadata)

                for evidence in expected_evidence:
                    self.assertIn(evidence, diagnostic)

    def test_wheel_build_uses_writable_stage_not_read_only_example_mount(self):
        source = ROOT / "examples/dummy-provider"
        staged_source = self.root / "staged"
        output = self.root / "wheels"

        output.mkdir()

        original = {
            source_file_path.relative_to(source): digest(source_file_path)
            for source_file_path in source.rglob("*")
            if source_file_path.is_file()
        }

        def simulate_backend(command, *, check, env):
            self.assertTrue(check)
            self.assertIn("wheel", command)
            self.assertEqual(str(staged_source), command[-1])
            self.assertEqual(str(output), command[command.index("--wheel-dir") + 1])
            self.assertEqual("315532800", env["SOURCE_DATE_EPOCH"])
            (staged_source / "build/lib/dummy_provider").mkdir(parents=True)

        with (
            patch("tools.adapters.pip_install.pip_command", return_value=["python", "-m", "pip"]),
            patch("sdk_build.core_environment.subprocess.run", side_effect=simulate_backend) as runner,
        ):
            actual = build_source_wheel(
                source=source,
                staged_source=staged_source,
                python=pathlib.Path("/runtime/example-builder/environment/bin/python"),
                output=output,
            )

        runner.assert_called_once()
        self.assertEqual(staged_source, actual)

        self.assertEqual(
            original,
            {
                source_file_path.relative_to(source): digest(source_file_path)
                for source_file_path in source.rglob("*")
                if source_file_path.is_file()
            },
        )

        self.assertFalse((source / "build").exists())
        self.assertTrue((staged_source / "build/lib/dummy_provider").is_dir())

    def test_wheel_staging_makes_read_only_source_directories_writable(self):
        source = self.root / "source"
        package = source / "src/science"

        package.mkdir(parents=True)

        (source / "pyproject.toml").write_text('[project]\n'
            'name="science"\n')

        (package / "__init__.py").write_text("value = 1\\n")
        directories = (source, source / "src", package)

        for directory in directories:
            directory.chmod(0o555)
            self.addCleanup(directory.chmod, 0o755)

        staged_source = self.root / "staged"

        with (
            patch("tools.adapters.pip_install.pip_command", return_value=["python", "-m", "pip"]),
            patch("sdk_build.core_environment.subprocess.run"),
        ):
            build_source_wheel(
                source=source,
                staged_source=staged_source,
                python=pathlib.Path("/runtime/builder/bin/python"),
                output=self.root,
            )

        for directory in directories:
            with self.subTest(directory=directory.relative_to(source)):
                staged_directory = staged_source / directory.relative_to(source)

                self.assertNotEqual(0, staged_directory.stat().st_mode & 0o200)
                self.assertEqual(0o555, directory.stat().st_mode & 0o777)

    def test_wheel_builder_rejects_source_symlinks_and_in_tree_staging(self):
        source = self.root / "source"

        source.mkdir()

        (source / "pyproject.toml").write_text("[project]\n"
            "name='fixture'\n")

        with patch("sdk_build.core_environment.subprocess.run") as runner:
            with self.assertRaises(ValueError):
                build_source_wheel(
                    source=source,
                    staged_source=source / "build",
                    python=pathlib.Path("/runtime/builder/bin/python"),
                    output=self.root,
                )

            (source / "linked").symlink_to("pyproject.toml")

            with self.assertRaises(ValueError):
                build_source_wheel(
                    source=source,
                    staged_source=self.root / "staged",
                    python=pathlib.Path("/runtime/builder/bin/python"),
                    output=self.root,
                )

        runner.assert_not_called()
        self.assertFalse((source / "build").exists())

    def test_package_staging_and_provenance_share_product_membership(self):
        for project_name in ('provider-core', 'nmr-diagnostics'):
            with self.subTest(project_name=project_name):
                source = self.root / project_name

                members = {
                    'pyproject.toml': f'[project]\n'
                        f'name="{project_name}"\n',
                    'sdk_build/release.py': 'TOOL = True\n',
                    'src/sdk_build/helper.py': 'INCLUDED = True\n',
                }

                for (relative_name, contents) in members.items():
                    source_path = source / relative_name

                    source_path.parent.mkdir(parents=True, exist_ok=True)
                    source_path.write_text(contents)

                staged_source = self.root / (project_name + '-staged')

                with (
                    patch('tools.adapters.pip_install.pip_command', return_value=['python', '-m', 'pip']),
                    patch('sdk_build.core_environment.subprocess.run'),
                ):
                    build_source_wheel(
                        source=source,
                        staged_source=staged_source,
                        python=pathlib.Path('/builder/python'),
                        output=self.root,
                    )

                expected_members = set(members)

                if project_name == 'provider-core':
                    expected_members.remove('sdk_build/release.py')

                self.assertEqual(expected_members, set(source_inventory(source)))

                self.assertEqual(
                    expected_members,
                    {
                        path.relative_to(staged_source).as_posix()
                        for path in staged_source.rglob('*')
                        if path.is_file()
                    },
                )

        self.assertFalse((self.root / "staged").exists())

    def test_all_python_wheel_builds_use_one_staged_entrypoint(self):
        wheel_calls = []

        source_paths = source_files(root=ROOT, patterns=("tools/*.py", "packages/provider-core/sdk_build/*.py"))

        for source_path in source_paths:
            module = ast.parse(source_path.read_text(), filename=str(source_path))

            for function in (node for node in ast.walk(module) if isinstance(node, ast.FunctionDef)):
                for wheel_call in (node for node in ast.walk(function) if isinstance(node, ast.Call)):
                    if (
                        isinstance(wheel_call.func, ast.Attribute) and
                        (wheel_call.func.attr == "run") and
                        any(
                            (
                                (isinstance(ast_node, ast.Constant) and (ast_node.value == "wheel")) or
                                (
                                    isinstance(ast_node, ast.Call) and
                                    isinstance(ast_node.func, ast.Name) and
                                    (ast_node.func.id == "build_wheel_command")
                                )
                            )
                            for ast_node in ast.walk(wheel_call)
                        )
                    ):
                        wheel_calls.append((source_path.name, function.name))

        self.assertEqual([("core_environment.py", "build_source_wheel")], wheel_calls)
