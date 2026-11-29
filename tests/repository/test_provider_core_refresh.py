"""SDK lock updates follow direct intent and stage complete environments."""

from tools.container_guard import require_container

require_container()

import pathlib
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from sdk_build import refresh_locks
from tools.wheelhouse import digest
from tools.adapters.pip_install import hashed_requirement


class ProviderCoreRefreshTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()

        self.addCleanup(temporary.cleanup)
        self.root = pathlib.Path(temporary.name)
        self.package = self.root / "packages/provider-core"
        self.requirements = self.root / "requirements"
        self.output = self.root / "locks"
        self.pool = self.root / "pool"

        (self.package / "tests").mkdir(parents=True)
        self.requirements.mkdir()
        self.output.mkdir()
        self.pool.mkdir()

        (self.package / "pyproject.toml").write_text(
            '[build-system]\n'
            'requires = ["backend==2"]\n'
            '[project]\n'
            'requires-python = ">=3.12"\n'
            'dependencies = ["model==4"]\n'
            '[project.optional-dependencies]\n'
            'api = ["transport==5"]\n',
        )

        (self.package / "tests/requirements.in").write_text("# direct tests\n" "hypothesis==6.150.0\n")

    def test_verified_first_party_source_binds_the_graph_and_generates_a_portable_hash_pin(self):
        project = self.package / "pyproject.toml"
        wheel = self.pool / "model-4-py3-none-any.whl"
        wheel.write_bytes(b"verified source fixture")
        project.write_text(project.read_text() + '\n[[tool.provider-core.dependency-artifacts]]\n'
            'distribution="model"\nversion="4"\nurl="https://publisher.example/model-4-py3-none-any.whl"\nsha256="' + digest(wheel) + '"\n')
        bound_sources = []
        def resolve(command, **options):
            if "--constraint" in command:
                bound_sources.append(pathlib.Path(command[command.index("--constraint") + 1]).read_text())
            pathlib.Path(command[command.index("--output-file") + 1]).write_text(hashed_requirement("transport", "5", "1" * 64))
        with patch.object(refresh_locks.subprocess, "run", side_effect=resolve) as resolver:
            refresh_locks.refresh(self.root, self.output, self.pool)
        commands = [invocation.args[0] for invocation in resolver.call_args_list]
        self.assertIn("--no-emit-package", commands[0])
        self.assertNotIn("--constraint", commands[1])
        self.assertNotIn("--constraint", commands[2])
        self.assertIn("model @ file:", bound_sources[0])
        generated = (self.output / "provider-core-runtime.lock").read_text()
        self.assertIn(hashed_requirement("model", "4", digest(wheel)), generated)
        self.assertNotIn("file:", generated)
        wheel.write_bytes(b"untrusted cache replacement")
        with self.assertRaises(ValueError), patch.object(refresh_locks.subprocess, "run") as resolver:
            refresh_locks.refresh(self.root, self.output, self.pool)
        resolver.assert_not_called()

    def test_unhashed_resolver_output_is_rejected_before_publication(self):
        def resolve(command, **options):
            pathlib.Path(command[command.index("--output-file") + 1]).write_text("unhashed==1\n")
        with patch.object(refresh_locks.subprocess, "run", side_effect=resolve), self.assertRaises(ValueError):
            refresh_locks.refresh(self.root, self.output)

    def test_refresh_derives_distinct_role_outputs_from_current_declarations(self):
        for lock in (self.requirements / "provider-core.lock", self.package / "tests/requirements.lock"):
            lock.write_text("obsolete-or-invalid-pins")

        def resolve(command, **options):
            project = pathlib.Path(command[5])
            destination = pathlib.Path(command[command.index("--output-file") + 1])
            destination.write_text("".join(
                hashed_requirement(*pin.split("=="), "1" * 64)
                for pin in project.read_text().splitlines()
            ))

        for current_model, current_backend, current_hypothesis in (("4", "2", "6.150.0"), ("8", "3", "6.151.0")):
            with self.subTest(current_model=current_model):
                project = self.package / "pyproject.toml"
                project.write_text(project.read_text().replace("model==4", "model==" + current_model).replace("backend==2", "backend==" + current_backend))
                (self.package / "tests/requirements.in").write_text("hypothesis==" + current_hypothesis + "\n")
                with patch.object(refresh_locks.subprocess, "run", side_effect=resolve):
                    refresh_locks.refresh(self.root, self.output)
                expected = {
                    "runtime": (("model", current_model), ("transport", "5")),
                    "build": (("backend", current_backend),),
                    "test": (("hypothesis", current_hypothesis),),
                }
                for role, pins in expected.items():
                    self.assertEqual(
                        "".join(hashed_requirement(name, version, "1" * 64) for name, version in pins),
                        (self.output / ("provider-core-" + role + ".lock")).read_text(),
                    )

    def test_resolution_failure_stops_before_later_roles(self):
        with patch.object(refresh_locks.subprocess, "run", side_effect=subprocess.CalledProcessError(1, ["uv", "pip", "compile"])) as resolver:
            with self.assertRaises(subprocess.CalledProcessError):
                refresh_locks.refresh(self.root, self.output)

        self.assertEqual(1, resolver.call_count)
        self.assertEqual([], list(self.output.iterdir()))

    def test_selected_private_wheel_pool_reaches_every_resolver_role(self):
        def resolve(command, **options):
            pathlib.Path(command[command.index("--output-file") + 1]).write_text(hashed_requirement("fixture", "1", "1" * 64))
        with patch.object(refresh_locks.subprocess, "run", side_effect=resolve) as resolver:
            refresh_locks.refresh(self.root, self.output, self.pool)

        self.assertEqual(3, resolver.call_count)

        for invocation in resolver.call_args_list:
            command = invocation.args[0]
            self.assertEqual(str(self.pool), command[command.index("--find-links") + 1])


class CheckerResolverSourceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()

        self.addCleanup(temporary.cleanup)
        self.root = pathlib.Path(temporary.name)
        self.recipe = self.root / "Dockerfile"
        self.base = pathlib.Path(__file__).resolve().parents[2] / "operations/docker/base_image.sh"

    def source_image(self):
        return subprocess.run(
            ["bash", "-c", 'source "$1"; checker_resolver_image "$2"', "bash", str(self.base), str(self.recipe)],
            capture_output=True,
            text=True,
        )

    def test_preload_follows_the_current_dockerfile_pin(self):
        for digest in ("a" * 64, "b" * 64):
            with self.subTest(digest=digest):
                image = "ghcr.io/astral-sh/uv:0.10.0@sha256:" + digest

                self.recipe.write_text("COPY --from=" + image + " /uv /usr/local/bin/uv\n")
                resolver_source_process = self.source_image()

                self.assertEqual(0, resolver_source_process.returncode, msg=resolver_source_process.stderr)
                self.assertEqual(image + "\n", resolver_source_process.stdout)

    def test_missing_ambiguous_or_unpinned_resolver_source_fails(self):
        pinned = "COPY --from=ghcr.io/astral-sh/uv:0.10.0@sha256:" + "a" * 64 + " /uv /usr/local/bin/uv\n"

        for recipe in ("", pinned + pinned, "COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv\n"):
            with self.subTest(recipe=recipe):
                self.recipe.write_text(recipe)
                resolver_source_process = self.source_image()

                self.assertEqual(2, resolver_source_process.returncode)
                self.assertIn("one pinned uv image", resolver_source_process.stderr)
                self.assertFalse(resolver_source_process.stdout)
