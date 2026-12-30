"""Publication preserves authored notes, inspected routing and qualified bytes.

Ports the release-only cases from pay-to-play-wire 4c92a3b test_publish.py.
Fixture Git/GitHub tools and domain SDK phases model remote/build effects.
The real shared operation owner encloses publication; installed-artifact proof
belongs to tests/package, which qualified the issued release independently.
"""

from tools.container_guard import require_container

require_container()

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import pathlib

from tests.repository.fixtures.hub import issued_hub


class PublicationTests(unittest.TestCase):
    def prepare_assets(self, prefix: str, contents: dict[str, bytes]) -> None:
        """Create the nested release inventories and a qualification log for these exact bytes."""
        artifacts = self.inputs / 'artifacts'
        hashes = {name: hashlib.sha256(content).hexdigest() for (name, content) in contents.items()}
        record = artifacts / f'{prefix}-release.json'
        manifest = artifacts / f'{prefix}-sha256.json'

        for (name, content) in contents.items():
            (artifacts / name).write_bytes(content)

        record.write_text(json.dumps({'source_revision': '0' * 39 + '1', 'files': hashes}))
        hashes[record.name] = hashlib.sha256(record.read_bytes()).hexdigest()

        manifest.write_text(json.dumps(hashes))
        self.write_qualification_log()

    def write_qualification_log(self) -> None:
        """Have the fixture qualify the files actually present, including both inventories."""

        self.receipts = ''.join(
            f'QUALIFIED_SHA256 {hashlib.sha256(path.read_bytes()).hexdigest()} {path.name}\n'
            for path in (self.inputs / 'artifacts').iterdir()
        )

        (self.inputs / 'release-test.log').write_text(self.receipts)

    def test_diagnostics_release_uses_its_namespaced_tag_and_exact_closed_assets(self) -> None:
        self.note.unlink()
        self.note = self.root / "notes/006_release_nmr-diagnostics-v0.1.0.md"

        self.note.write_text("# Shared diagnostics\n"
            "\n"
            "First stable producer contract.\n")

        shutil.copyfile(self.note, self.inputs / "release-notes.md")
        artifacts = self.inputs / "artifacts"

        for path in artifacts.iterdir():
            path.unlink()

        contents = {
            "nmr_diagnostics-0.1.0-py3-none-any.whl": b"common wheel",
            "nmr_diagnostics-0.1.0-py3-none-any.whl.metadata": b"common metadata",
            "nmr_diagnostics-0.1.0-simple.html": b"common index",
            "nmr_diagnostics-0.1.0.tar.gz": b"common source",
        }

        self.prepare_assets('nmr_diagnostics-0.1.0', contents)

        result = self.run_publisher(
            "publish",
            "release",
            environment={
                "PACKAGE_INPUT_ORIGIN": "command line",
                "PACKAGE_INPUT": "nmr-diagnostics",
                "TAG_INPUT": "nmr-diagnostics-v0.1.0",
            },
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(b"common index", (self.root / "simple/nmr-diagnostics.html").read_bytes())
        self.assertFalse((self.root / "simple/provider-core.html").exists())
        calls = self.trace.read_text()

        self.assertIn("nmr-diagnostics-v0.1.0", calls)
        self.assertIn("--draft", calls)
        self.assertNotIn("provider_core-", calls)

    def test_diagnostics_cannot_publish_with_an_sdk_tag_or_ambient_package_selection(self) -> None:
        for selection in (
            {"PACKAGE_INPUT_ORIGIN": "command line", "PACKAGE_INPUT": "nmr-diagnostics"},
            {"PACKAGE_INPUT_ORIGIN": "environment", "PACKAGE_INPUT": "nmr-diagnostics"},
        ):
            with self.subTest(selection=selection):
                result = self.run_publisher("publish", "release", environment=selection)

                self.assertEqual(2, result.returncode)
                self.assertFalse(self.trace.exists())

    def test_diagnostics_recovery_keeps_the_package_and_tag(self) -> None:
        """A retry with only the diagnostics tag would select the SDK and refuse the tag."""
        tag = 'nmr-diagnostics-v0.1.0'
        selection = {'PACKAGE_INPUT_ORIGIN': 'command line', 'PACKAGE_INPUT': 'nmr-diagnostics', 'TAG_INPUT': tag}

        self.note.rename(self.root / f'notes/006_release_{tag}.md')

        for (action, setting) in [('prepare', 'OUTPUT'), ('release', 'ARTIFACTS')]:
            with self.subTest(action=action):
                refused = self.run_publisher('publish', action, environment=selection | {f'{setting}_INPUT_ORIGIN': 'undefined'})

                self.assertEqual(2, refused.returncode, refused.stderr)
                self.assertIn(f'make publish/{action} PACKAGE=nmr-diagnostics TAG={tag}', refused.stderr)

        (self.root / 'prepared').mkdir(mode=0o700)
        (self.root / 'pool').mkdir()
        failed = self.run_publisher('failed-build', 'prepare', environment=selection)

        self.assertEqual(1, failed.returncode, failed.stderr)
        self.assertIn('nmr-diagnostics 0.1.0 build failed', failed.stderr)
        self.assertIn('release build failed in the synthetic package fixture', failed.stderr)
        self.assertNotIn('gh ', self.trace.read_text())

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()

        self.addCleanup(temporary.cleanup)
        self.root = pathlib.Path(temporary.name)
        self.hub_environment = issued_hub(self, self.root)

        for name in (
            "operations/release/publish.sh",
            "operations/release/capture.py",
            "packages/provider-core/sdk_build/provider_core.sh",
            "host/adapters/github_publication.sh",
            "operations/release/github_release.source",
            "tests/fixtures/github_release.response",
        ):
            target = self.root / name

            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(name, target)

        # Only the unknown-retirement case replaces the native control function.
        # Dependency capture always uses the separate authenticated issued tree.
        control_root = self.root / "bootstrap/acquisition"

        shutil.copytree("host/tools", control_root / "tools")
        shutil.copytree("host/hub", control_root / "hub")

        sdk_recipe = self.root / "packages/provider-core/sdk_build/provider_core.sh"

        self.sdk_project = sdk_recipe.parents[1] / "pyproject.toml"
        self.sdk_project.write_text('[project]\nversion = "0.2.0"\n')

        with sdk_recipe.open("a") as recipe:
            recipe.write(
                """
# Replace only domain environment capture/build/qualification.
sdk_begin() {
  source "$sdk_tools/container_operation.sh"
  operation_begin --exclusive --host "$sdk_root" "$1" "$2" result.json
  sdk_source=$sdk_root
  sdk_revision=$operation_source_revision
}
sdk_build_artifacts() {
  make --no-print-directory package/build "WHEELHOUSE=$WHEELHOUSE_INPUT" "OUTPUT=$sdk_artifacts"
}
sdk_qualify_artifacts() {
  make --no-print-directory tests/package "WHEELHOUSE=$WHEELHOUSE_INPUT" "ARTIFACTS=$sdk_artifacts"
}
"""
            )

        self.note = self.root / "notes/005_release_v0.2.0.md"

        self.note.parent.mkdir()

        self.note.write_text("# Authored fixture release\n"
            "\n"
            "The reader-facing change.\n")

        self.inputs = self.root / "inputs"

        self.inputs.mkdir(mode=0o700)
        artifacts = self.inputs / "artifacts"

        artifacts.mkdir()

        contents = {
            "provider_core-0.2.0-py3-none-any.whl": b"qualified wheel",
            "provider_core-0.2.0-py3-none-any.whl.metadata": b"wheel metadata",
            "provider_core-0.2.0-simple.html": b"package listing",
            "provider_core-0.2.0.tar.gz": b"qualified source",
            "provider_core-0.2.0-install.lock": b"qualified lock",
            "provider_core-0.2.0-native-install.lock": b"qualified native lock",
            "acquisition-owner-0.2.0.tar.gz": b"qualified acquisition source",
        }

        self.prepare_assets('provider_core-0.2.0', contents)
        (self.inputs / "release-build.log").write_text("qualified build\n")
        shutil.copyfile(self.note, self.inputs / "release-notes.md")
        self.trace = self.root / "calls"
        self.bin = self.root / "bin"

        self.bin.mkdir()

        for fixture_command in pathlib.Path("tests/fixtures/publish-tools").resolve().iterdir():
            (self.bin / fixture_command.name).symlink_to(fixture_command)

    def run_publisher(
        self,
        scenario: str,
        action: str,
        *,
        environment: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        selected_environment = {}

        if environment is not None:
            selected_environment.update(environment)

        return subprocess.run(
            ["bash", str(self.root / "operations/release/publish.sh"), action],
            cwd=self.root,
            env={
                **self.hub_environment,
                "PATH": os.pathsep.join((str(self.bin), str(pathlib.Path(sys.executable).parent), os.defpath)),
                "TMPDIR": str(self.root),
                "TAG_INPUT_ORIGIN": "command line",
                "TAG_INPUT": "v0.2.0",
                "ARTIFACTS_INPUT_ORIGIN": "command line",
                "ARTIFACTS_INPUT": str(self.inputs),
                "OUTPUT_INPUT_ORIGIN": "command line",
                "OUTPUT_INPUT": str(self.root / "prepared"),
                "WHEELHOUSE_INPUT_ORIGIN": "command line",
                "WHEELHOUSE_INPUT": str(self.root / "pool"),
                "PUBLISH_TEST_MODE": scenario,
                "PUBLISH_TEST_TRACE": str(self.trace),
                "PUBLISH_TEST_POLICY_PIN": str(self.root / "operations/release/github_release.source"),
                "PUBLISH_TEST_POLICY_RESPONSE": str(self.root / "tests/fixtures/github_release.response"),
                **selected_environment,
            },
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )

    def test_prepare_keeps_authored_note_and_qualified_files_without_github_access(self) -> None:
        self.note.write_text("# Authored release\n"
            "\n"
            "Wrapped paragraph\n"
            "continued unchanged.\n")

        (self.root / "prepared").mkdir(mode=0o700)
        (self.root / "pool").mkdir()
        publisher_process = self.run_publisher("publish", "prepare")

        self.assertEqual(0, publisher_process.returncode, msg=publisher_process.stderr)
        self.assertEqual(self.note.read_bytes(), (self.root / "prepared/release-notes.md").read_bytes())
        self.assertEqual(9, len(list((self.root / "prepared/artifacts").iterdir())))
        self.assertNotIn("gh ", self.trace.read_text())

    def host_release(self) -> tuple[pathlib.Path, set[str]]:
        """Prepare host-only inputs alongside a previous SDK listing."""

        self.sdk_project.write_text('[project]\n'
            'version = "0.1.9"\n')

        sdk_listing = self.root / 'simple/provider-core.html'

        sdk_listing.parent.mkdir()
        sdk_listing.write_bytes(b'previous SDK')
        artifact_directory = self.inputs / 'artifacts'

        archive = 'acquisition-owner-0.2.0.tar.gz'

        for artifact_path in artifact_directory.iterdir():
            if artifact_path.name != archive:
                artifact_path.unlink()

        self.prepare_assets('provider_core-0.2.0', {archive: (artifact_directory / archive).read_bytes()})

        expected_assets = {
            archive,
            'provider_core-0.2.0-release.json',
            'provider_core-0.2.0-sha256.json',
            'release-build.log',
            'release-test.log',
        }

        return (sdk_listing, expected_assets)

    def test_host_release_recovers_lost_upload_and_publication_acknowledgements(self) -> None:
        """A host retry must verify the draft and leave SDK discovery alone."""
        (sdk_listing, expected_assets) = self.host_release()
        uploaded = pathlib.Path(str(self.trace) + '.uploads')
        interrupted = self.run_publisher('partial-upload-ack-lost', 'release')

        self.assertNotEqual(0, interrupted.returncode)
        (first_asset,) = uploaded.iterdir()
        first_bytes = first_asset.read_bytes()

        self.assertEqual(b'previous SDK', sdk_listing.read_bytes())

        self.trace.write_text('')
        inconsistent = self.run_publisher('resume-wrong-bytes', 'release')

        self.assertNotEqual(0, inconsistent.returncode)
        self.assertIn('releases/assets/', self.trace.read_text())
        self.assertNotRegex(self.trace.read_text(), 'release create|--method (POST|PATCH|DELETE)')
        self.assertEqual(b'previous SDK', sdk_listing.read_bytes())

        self.trace.write_text('')
        unconfirmed = self.run_publisher('publish-ack-lost', 'release')

        self.assertNotEqual(0, unconfirmed.returncode)
        self.assertTrue(pathlib.Path(str(self.trace) + '.published').exists())
        self.assertEqual(len(expected_assets) - 1, self.trace.read_text().count('--method POST'))
        self.assertEqual(first_bytes, first_asset.read_bytes())
        self.assertEqual(expected_assets, {remote_asset.name for remote_asset in uploaded.iterdir()})
        self.assertEqual(b'previous SDK', sdk_listing.read_bytes())

        self.trace.write_text('')
        readback = self.run_publisher('publish', 'release')

        self.assertEqual(0, readback.returncode, readback.stderr)
        self.assertIn('releases/assets/', self.trace.read_text())
        self.assertNotRegex(self.trace.read_text(), 'release create|--method (POST|PATCH|DELETE)')
        self.assertEqual(b'previous SDK', sdk_listing.read_bytes())

    def test_host_publication_retains_the_existing_sdk_listing_and_uploads_no_package(self) -> None:
        """Exercise draft, readback and publication with only the host inventory."""
        (sdk_listing, _) = self.host_release()
        published = self.run_publisher('publish', 'release')

        self.assertEqual(0, published.returncode, published.stderr)
        self.assertEqual(b'previous SDK', sdk_listing.read_bytes())
        self.assertIn('hub/update VERSION=0.2.0', published.stdout)
        self.assertNotIn('.whl', self.trace.read_text())
        self.assertNotIn('commit and push', published.stdout.lower())

    def test_prepare_requires_nonempty_authored_release_notes(self) -> None:
        self.note.write_text("")
        publisher_process = self.run_publisher("publish", "prepare")

        self.assertNotEqual(0, publisher_process.returncode)
        self.assertIn("nonempty authored", publisher_process.stderr)
        self.assertNotIn("make ", self.trace.read_text())

    def test_prepare_missing_output_explains_how_to_create_a_private_destination(self) -> None:
        publisher_process = self.run_publisher(
            "publish",
            "prepare",
            environment={
                "OUTPUT_INPUT_ORIGIN": "undefined",
                "OUTPUT_INPUT": "",
            },
        )

        self.assertEqual(2, publisher_process.returncode, msg=publisher_process.stderr)
        self.assertIn("OUTPUT=", publisher_process.stderr)
        self.assertIn("mkdir -m 700", publisher_process.stderr)
        self.assertIn("release-artifacts/v0.2.0", publisher_process.stderr)
        self.assertNotIn("make ", self.trace.read_text())
        self.assertNotIn("gh ", self.trace.read_text())

    def test_prepare_refuses_nonempty_destination_without_erasing_evidence(self) -> None:
        destination = self.root / "prepared"

        destination.mkdir(mode=0o700)
        previous = destination / "release-build.log"

        previous.write_text("existing evidence must stay intact")
        publisher_process = self.run_publisher("publish", "prepare")

        self.assertEqual(2, publisher_process.returncode, msg=publisher_process.stderr)
        self.assertIn("OUTPUT", publisher_process.stderr)
        self.assertIn("empty", publisher_process.stderr)
        self.assertEqual("existing evidence must stay intact", previous.read_text())
        self.assertNotIn("make ", self.trace.read_text())
        self.assertNotIn("gh ", self.trace.read_text())

    def test_release_requires_the_reviewed_prepare_directory(self) -> None:
        publisher_process = self.run_publisher(
            "publish",
            "release",
            environment={
                "ARTIFACTS_INPUT_ORIGIN": "undefined",
                "ARTIFACTS_INPUT": "",
            },
        )

        self.assertEqual(2, publisher_process.returncode, msg=publisher_process.stderr)
        self.assertIn("ARTIFACTS=", publisher_process.stderr)
        self.assertIn("publish/prepare", publisher_process.stderr)
        self.assertNotIn("make ", self.trace.read_text())
        self.assertNotIn("gh ", self.trace.read_text())

    def test_release_rejects_artifacts_child_before_publication(self) -> None:
        selected = self.inputs / "artifacts"

        selected.chmod(0o700)

        publisher_process = self.run_publisher(
            "publish",
            "release",
            environment={
                "ARTIFACTS_INPUT": str(selected),
            },
        )

        self.assertEqual(2, publisher_process.returncode, msg=publisher_process.stderr)
        self.assertIn("whole reviewed publish/prepare OUTPUT root", publisher_process.stderr)
        self.assertIn("artifacts/ child", publisher_process.stderr)
        self.assertNotIn("gh ", self.trace.read_text())

    def test_failed_release_qualification_prints_a_short_summary_and_retains_evidence(self) -> None:
        (self.root / "prepared").mkdir(mode=0o700)
        (self.root / "pool").mkdir()
        publisher_process = self.run_publisher("failed-qualification", "prepare")

        self.assertEqual(1, publisher_process.returncode, msg=publisher_process.stderr)
        destination = self.root / "prepared"

        self.assertEqual(9, len(list((destination / "artifacts").iterdir())))
        self.assertIn("test_blocked", publisher_process.stderr)
        self.assertIn("AssertionError: Original Job was not published", publisher_process.stderr)
        self.assertIn("release-test.log", publisher_process.stderr)
        summary = destination / "release-failures.txt"

        self.assertTrue(summary.is_file(), msg=publisher_process.stderr)
        self.assertIn("=== END PROVIDER-CORE FAILURE SUMMARY ===", summary.read_text())
        self.assertNotIn("gh ", self.trace.read_text())

    def test_failed_release_build_prints_log_location_and_cause(self) -> None:
        (self.root / "prepared").mkdir(mode=0o700)
        (self.root / "pool").mkdir()
        publisher_process = self.run_publisher("failed-build", "prepare")

        self.assertEqual(1, publisher_process.returncode, msg=publisher_process.stderr)
        self.assertIn("release-build.log", publisher_process.stderr)
        self.assertIn("release build failed in the synthetic package fixture", publisher_process.stderr)
        self.assertTrue((self.root / "prepared/release-build.log").is_file())
        self.assertNotIn("gh ", self.trace.read_text())

    def test_matching_url_rewrite_or_unreadable_configuration_stops_before_github(self) -> None:
        for scenario in ("matching", "config-error"):
            with self.subTest(scenario=scenario):
                self.trace.unlink(missing_ok=True)
                publisher_process = self.run_publisher(scenario, "release")

                self.assertEqual(2, publisher_process.returncode, msg=publisher_process.stderr)
                calls = self.trace.read_text()

                self.assertRegex(publisher_process.stderr, "Git URL rewrite|Git URL routing")
                self.assertNotIn("gh ", calls)
                self.assertNotIn("git push", calls)
                self.assertEqual([], list(self.root.glob("tmp/*_release-publish.in-progress")))

    def test_unadmitted_publication_policy_never_executes_or_writes_a_release(self) -> None:
        for scenario in ("policy-unavailable", "policy-corrupt", "policy-empty", "policy-truncated", "policy-json"):
            with self.subTest(scenario=scenario):
                self.trace.unlink(missing_ok=True)
                result = self.run_publisher(scenario, "release")

                self.assertNotEqual(0, result.returncode)
                self.assertFalse(pathlib.Path(str(self.trace) + ".executed").exists())
                self.assertFalse((self.root / "simple/provider-core.html").exists())
                calls = self.trace.read_text()

                self.assertIn("repos/numpde/container-tools/contents/tools/github_release.py?ref=", calls)

                for forbidden in (
                    "graphql",
                    "git tag",
                    "refs/tags/",
                    "release create",
                    "--method POST",
                    "--method PATCH",
                    "--method DELETE",
                ):
                    self.assertNotIn(forbidden, calls)

                if scenario != "policy-unavailable":
                    self.assertIn("committed SHA-256 pin", result.stderr)

    def test_existing_release_and_uncertain_api_result_never_push(self) -> None:
        for scenario in ("existing", "api-error", "api-aborted", "malformed"):
            with self.subTest(scenario=scenario):
                self.trace.unlink(missing_ok=True)
                publisher_process = self.run_publisher(scenario, "release")

                self.assertEqual(2, publisher_process.returncode, msg=publisher_process.stderr)
                calls = self.trace.read_text()

                self.assertIn("gh api --hostname github.com graphql", calls)
                self.assertNotIn("git tag", calls)
                self.assertNotIn("refs/tags/v0.2.0:refs/tags/v0.2.0", calls)
                self.assertNotIn("gh release create", calls)

    def reset_remote_fixture(self) -> None:
        """Reset only the fake GitHub service between independent scenarios."""
        uploaded = pathlib.Path(str(self.trace) + ".uploads")

        if uploaded.exists():
            shutil.rmtree(uploaded)

        for suffix in (".metadata", ".published"):
            pathlib.Path(str(self.trace) + suffix).unlink(missing_ok=True)

        self.trace.unlink(missing_ok=True)

    def test_lost_draft_or_upload_acknowledgement_resumes_without_replacement(self) -> None:
        for interrupted_phase in ("create-ack-lost", "partial-upload-ack-lost", "all-upload-ack-lost"):
            with self.subTest(interrupted_phase=interrupted_phase):
                self.reset_remote_fixture()
                interrupted = self.run_publisher(interrupted_phase, "release")

                self.assertNotEqual(0, interrupted.returncode)
                uploaded = pathlib.Path(str(self.trace) + ".uploads")
                prior_assets = {path.name: path.read_bytes() for path in uploaded.iterdir()}

                self.trace.write_text("")
                resumed = self.run_publisher("publish", "release")

                self.assertEqual(0, resumed.returncode, msg=resumed.stderr)
                calls = self.trace.read_text()

                self.assertNotIn("gh release create", calls)
                self.assertNotIn("--method DELETE", calls)
                self.assertEqual(11 - len(prior_assets), calls.count("--method POST"))

                for (name, content) in prior_assets.items():
                    self.assertEqual(content, (uploaded / name).read_bytes())

                self.assertLess(calls.index("releases/assets/"), calls.index("--method PATCH"))

    def test_resume_refuses_changed_metadata_or_unqualified_assets_before_writes(self) -> None:
        for scenario in (
            "resume-wrong-title",
            "resume-wrong-notes",
            "resume-duplicate",
            "resume-not-uploaded",
            "resume-corrupt",
            "unexpected-asset",
            "resume-wrong-bytes",
            "wrong-draft-tag",
        ):
            with self.subTest(scenario=scenario):
                self.reset_remote_fixture()
                interrupted = self.run_publisher("partial-upload-ack-lost", "release")

                self.assertNotEqual(0, interrupted.returncode)
                self.trace.write_text("")
                resumed = self.run_publisher(scenario, "release")

                self.assertNotEqual(0, resumed.returncode)
                calls = self.trace.read_text()

                self.assertNotIn("refs/tags/v0.2.0:refs/tags/v0.2.0", calls)
                self.assertNotIn("--method POST", calls)
                self.assertNotIn("--method PATCH", calls)
                self.assertNotIn("--method DELETE", calls)

    def test_resume_retains_an_upload_with_lost_acknowledgement_for_the_next_retry(self) -> None:
        self.assertNotEqual(0, self.run_publisher("create-ack-lost", "release").returncode)
        self.assertNotEqual(0, self.run_publisher("resume-upload-ack-lost", "release").returncode)
        uploaded = pathlib.Path(str(self.trace) + ".uploads")

        self.assertEqual(1, len(list(uploaded.iterdir())))
        self.trace.write_text("")
        resumed = self.run_publisher("publish", "release")

        self.assertEqual(0, resumed.returncode, msg=resumed.stderr)
        self.assertEqual(10, self.trace.read_text().count("--method POST"))

    def test_publication_with_lost_acknowledgement_repairs_listing_without_remote_writes(self) -> None:
        listing = self.root / "simple/provider-core.html"

        listing.parent.mkdir()
        listing.write_bytes(b"previous release")
        interrupted = self.run_publisher("publish-ack-lost", "release")

        self.assertNotEqual(0, interrupted.returncode)
        self.assertTrue(pathlib.Path(str(self.trace) + ".published").exists())
        self.assertEqual(b"previous release", listing.read_bytes())
        uploaded = pathlib.Path(str(self.trace) + ".uploads")
        prior_assets = {path.name: path.read_bytes() for path in uploaded.iterdir()}

        self.trace.write_text("")
        resumed = self.run_publisher("publish", "release")

        self.assertEqual(0, resumed.returncode, msg=resumed.stderr)
        self.assertEqual((self.inputs / "artifacts/provider_core-0.2.0-simple.html").read_bytes(), listing.read_bytes())
        self.assertIn("Confirmed already published", resumed.stdout)
        calls = self.trace.read_text()

        self.assertIn("tagCommit { oid }", calls)
        self.assertIn("releases/assets/", calls)

        for forbidden in (
            "git tag",
            "refs/tags/",
            "release create",
            "--method POST",
            "--method PATCH",
            "--method DELETE",
        ):
            self.assertNotIn(forbidden, calls)

        self.assertEqual(prior_assets, {path.name: path.read_bytes() for path in uploaded.iterdir()})

    def test_public_release_mismatch_preserves_listing_without_remote_writes(self) -> None:
        listing = self.root / "simple/provider-core.html"

        listing.parent.mkdir()
        listing.write_bytes(b"previous release")

        for scenario in (
            "resume-wrong-title",
            "resume-wrong-notes",
            "resume-duplicate",
            "resume-not-uploaded",
            "unexpected-asset",
            "resume-wrong-bytes",
            "wrong-draft-tag",
            "wrong-remote-tag",
            "missing-asset",
        ):
            with self.subTest(scenario=scenario):
                self.reset_remote_fixture()
                self.assertNotEqual(0, self.run_publisher("publish-ack-lost", "release").returncode)

                if scenario == "missing-asset":
                    (pathlib.Path(str(self.trace) + ".uploads") / "release-test.log").unlink()

                self.trace.write_text("")
                resumed = self.run_publisher(scenario, "release")

                self.assertNotEqual(0, resumed.returncode)
                self.assertEqual(b"previous release", listing.read_bytes())
                calls = self.trace.read_text()

                for forbidden in (
                    "git tag",
                    "refs/tags/",
                    "release create",
                    "--method POST",
                    "--method PATCH",
                    "--method DELETE",
                ):
                    self.assertNotIn(forbidden, calls)

    def test_draft_metadata_changed_during_resume_is_not_published(self) -> None:
        self.assertNotEqual(0, self.run_publisher("create-ack-lost", "release").returncode)
        self.trace.write_text("")
        resumed = self.run_publisher("metadata-changed-during-upload", "release")

        self.assertNotEqual(0, resumed.returncode)
        calls = self.trace.read_text()

        self.assertIn("--method POST", calls)
        self.assertNotIn("--method PATCH", calls)

    def test_matching_qualification_log_cannot_admit_an_inconsistent_release_inventory(self) -> None:
        """A reissued log may match the bytes even though the release describes other files."""
        artifacts = self.inputs / 'artifacts'
        manifest = artifacts / 'provider_core-0.2.0-sha256.json'
        record = artifacts / 'provider_core-0.2.0-release.json'

        original_hashes = manifest.read_bytes()

        for mismatched in (manifest, record):
            with self.subTest(mismatched=mismatched.name):
                hashes = json.loads(original_hashes)
                release = json.loads(record.read_bytes())

                if mismatched == record:
                    release['files'].pop('provider_core-0.2.0.tar.gz')
                    record.write_text(json.dumps(release))
                    hashes[record.name] = hashlib.sha256(record.read_bytes()).hexdigest()
                else:
                    hashes.pop('provider_core-0.2.0.tar.gz')

                manifest.write_text(json.dumps(hashes))
                self.write_qualification_log()
                self.trace.unlink(missing_ok=True)
                result = self.run_publisher('publish', 'release')

                self.assertEqual(2, result.returncode, result.stderr)
                self.assertIn(mismatched.name, result.stderr)
                self.assertNotIn('gh ', self.trace.read_text())

    def test_unreadable_inventory_identifies_the_file_without_disclosing_its_contents(self) -> None:
        """A valid receipt cannot make malformed JSON safe to publish."""
        manifest = self.inputs / 'artifacts/provider_core-0.2.0-sha256.json'

        for depth in (1, 10_000):
            with self.subTest(depth=depth):
                manifest.write_text('[' * depth + '"PRIVATE-METADATA"')
                self.write_qualification_log()
                self.trace.unlink(missing_ok=True)
                result = self.run_publisher('publish', 'release')

                self.assertEqual(2, result.returncode, result.stderr)
                self.assertIn(manifest.name, result.stderr)
                self.assertNotIn('PRIVATE-METADATA', result.stderr)
                self.assertNotIn('Traceback', result.stderr)
                self.assertNotIn('gh ', self.trace.read_text())

    def test_qualified_bytes_cannot_be_borrowed_through_a_linked_artifact_directory(self) -> None:
        """A matching log does not authorize reading artifacts outside the reviewed bundle."""
        assets = self.inputs / 'artifacts'
        outside = self.root / 'other-build'

        assets.rename(outside)
        assets.symlink_to(outside, target_is_directory=True)
        result = self.run_publisher('publish', 'release')

        self.assertEqual(2, result.returncode, result.stderr)
        self.assertIn('artifacts', result.stderr)
        self.assertNotIn('gh ', self.trace.read_text())

    def test_duplicate_malformed_or_incomplete_receipts_never_reach_github(self) -> None:
        for receipts in (
            self.receipts + self.receipts.splitlines()[0] + "\n",
            self.receipts.replace("QUALIFIED_SHA256 ", "QUALIFIED_SHA256 broken ", 1),
            "",
        ):
            with self.subTest(receipts=receipts):
                (self.inputs / "release-test.log").write_text(receipts)
                self.trace.unlink(missing_ok=True)
                publisher_process = self.run_publisher("publish", "release")

                self.assertEqual(2, publisher_process.returncode, msg=publisher_process.stderr)
                self.assertRegex(publisher_process.stderr, "artifact receipt|artifact name|every artifact hash")
                self.assertNotIn("gh ", self.trace.read_text())

    def test_downloaded_artifact_change_leaves_the_release_draft(self) -> None:
        publisher_process = self.run_publisher("corrupt", "release")

        self.assertEqual(2, publisher_process.returncode, msg=publisher_process.stderr)
        calls = self.trace.read_text()

        self.assertIn("releases/assets/", calls)
        self.assertNotIn("--method PATCH", calls)
        self.assertFalse((self.root / "simple/provider-core.html").exists())
        self.assertEqual([], list(self.root.glob("tmp/*_release-publish.in-progress")))
        self.assertTrue((self.inputs / "artifacts").is_dir())

    def test_uncertain_publication_preserves_previous_listing(self) -> None:
        listing = self.root / "simple/provider-core.html"

        listing.parent.mkdir()
        listing.write_bytes(b"previous release")
        publisher_process = self.run_publisher("publish-error", "release")

        self.assertEqual(2, publisher_process.returncode, msg=publisher_process.stderr)
        self.assertIn("Cannot confirm release publication", publisher_process.stderr)
        self.assertEqual(b"previous release", listing.read_bytes())
        self.assertEqual([listing], list(listing.parent.iterdir()))

    def test_listing_write_failure_reports_already_public_release(self) -> None:
        listing = self.root / "simple/provider-core.html"

        listing.mkdir(parents=True)
        publisher_process = self.run_publisher("publish", "release")

        self.assertEqual(2, publisher_process.returncode, msg=publisher_process.stderr)
        self.assertIn("The release is public", publisher_process.stderr)
        self.assertIn(str(self.inputs / "artifacts/provider_core-0.2.0-simple.html"), publisher_process.stderr)
        self.assertTrue(listing.is_dir())
        self.assertEqual([listing], list(listing.parent.iterdir()))

        listing.rmdir()
        self.trace.write_text("")
        resumed = self.run_publisher("publish", "release")

        self.assertEqual(0, resumed.returncode, msg=resumed.stderr)
        self.assertEqual((self.inputs / "artifacts/provider_core-0.2.0-simple.html").read_bytes(), listing.read_bytes())
        self.assertNotIn("--method PATCH", self.trace.read_text())

    def test_only_byte_verified_assets_are_made_public(self) -> None:
        listing = self.root / "simple/provider-core.html"

        listing.parent.mkdir()
        listing.write_bytes(b"previous release")
        publisher_process = self.run_publisher("publish", "release")

        self.assertEqual(0, publisher_process.returncode, msg=publisher_process.stderr)
        calls = self.trace.read_text()
        policy_revision = (self.root / "operations/release/github_release.source").read_text().split()[0]

        self.assertIn(f"repos/numpde/container-tools/contents/tools/github_release.py?ref={policy_revision}", calls)

        self.assertLess(calls.index("releases/assets/"), calls.index("--method PATCH"))
        self.assertEqual(11, len(list(pathlib.Path(str(self.trace) + ".uploads").iterdir())))
        self.assertEqual(b"package listing", (self.root / "simple/provider-core.html").read_bytes())
        self.assertIn("--method PATCH repos/numpde/nmr-provider-tools/releases/1234 -F draft=false", calls)
        self.assertNotIn("releases/tags/", calls)
        self.assertNotIn("gh release download", calls)

        self.assertIn(
            "make hub/update VERSION=0.2.0 NETWORK_INTERFACE=<host-network-device>",
            publisher_process.stdout,
        )

        self.assertEqual([], list(self.root.glob("tmp/*_release-publish.in-progress")))
        self.assertTrue((self.inputs / "artifacts").is_dir())

    def test_unidentified_created_draft_stays_unpublished_without_another_create(self) -> None:
        publisher_process = self.run_publisher("draft-unknown", "release")

        self.assertEqual(2, publisher_process.returncode, msg=publisher_process.stderr)
        calls = self.trace.read_text()

        self.assertEqual(1, calls.count("gh release create"))
        self.assertNotIn("releases/assets/", calls)
        self.assertNotIn("--method PATCH", calls)
        self.assertFalse((self.root / "simple/provider-core.html").exists())

    def test_draft_with_changed_tag_stays_unpublished(self) -> None:
        publisher_process = self.run_publisher("wrong-draft-tag", "release")

        self.assertNotEqual(0, publisher_process.returncode, msg=publisher_process.stderr)
        self.assertNotIn("releases/assets/", self.trace.read_text())
        self.assertNotIn("--method PATCH", self.trace.read_text())
        self.assertFalse((self.root / "simple/provider-core.html").exists())

    def test_unexpected_uploaded_asset_stays_unpublished(self) -> None:
        publisher_process = self.run_publisher("unexpected-asset", "release")

        self.assertNotEqual(0, publisher_process.returncode, msg=publisher_process.stderr)
        self.assertNotIn("releases/assets/", self.trace.read_text())
        self.assertNotIn("--method PATCH", self.trace.read_text())
        self.assertFalse((self.root / "simple/provider-core.html").exists())

    def test_unknown_native_retirement_stops_before_any_tag_or_draft_effect(self) -> None:
        # This case substitutes the native boundary in the copied controller;
        # dependency capture still authenticates the independently issued hub.
        with (self.root / "packages/provider-core/sdk_build/provider_core.sh").open("a") as sdk_recipe:
            sdk_recipe.write("""
sdk_tools=$sdk_root/bootstrap/acquisition/tools
""")

        with (self.root / "bootstrap/acquisition/tools/inference_native.sh").open("a") as native_control:
            native_control.write(
                """
inference_native() {
    local operation=$1 status=0
    inference_dispatch_attempted=true
    inference_cancellation_status=0
    inference_diagnostic=
    shift 3
    if ! "$inference_retirement_confirmed"; then
        printf 'continued after unknown retirement\\n' >> "$PUBLISH_TEST_TRACE"
        return 97
    fi
    "$@" || status=$?
    if [[ $operation == 'existing GitHub release inspection' ]]; then
        inference_retirement_confirmed=false
        printf '%s\\n' "$operation_directory" > "$PUBLISH_TEST_TRACE.retained"
        return 1
    fi
    return "$status"
}
"""
            )

        publisher_process = self.run_publisher("publish", "release")

        calls = self.trace.read_text()

        operation_evidence = "\n".join(
            (
                str(record_directory)
                + "\n"
                + (record_directory / "inputs/request.json").read_text()
                + "\n"
                + (record_directory / "logs/hub-capture.log").read_text()
            )
            for record_directory in sorted(self.root.glob("tmp/*_release-publish*"))
        )

        self.assertEqual(
            2,
            publisher_process.returncode,
            msg=publisher_process.stderr + "\n" + calls + "\n" + operation_evidence,
        )

        self.assertIn("gh api --hostname github.com graphql", calls)
        self.assertNotIn("continued after unknown retirement", calls)
        self.assertNotIn("gh release create", calls)
        self.assertNotIn("refs/tags/v0.2.0:refs/tags/v0.2.0", calls)
        self.assertEqual(1, len(list(self.root.glob("tmp/*_release-publish.in-progress"))))
        retained_control = pathlib.Path(pathlib.Path(str(self.trace) + ".retained").read_text().strip())

        self.addCleanup(shutil.rmtree, retained_control)
        self.assertTrue(retained_control.is_dir())

    def test_failed_git_status_cannot_be_treated_as_clean_source(self) -> None:
        publisher_process = self.run_publisher("status-error", "release")

        self.assertEqual(2, publisher_process.returncode, msg=publisher_process.stderr)
        self.assertIn("Cannot inspect Git checkout status", publisher_process.stderr)
        calls = self.trace.read_text()

        self.assertNotIn("git rev-parse", calls)
        self.assertNotIn("gh ", calls)
