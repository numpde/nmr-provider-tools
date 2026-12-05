"""SDK environment intent follows authored metadata, never previous lock pins."""

from tools.container_guard import require_container

require_container()

import json
import pathlib
import tempfile
import tomllib
import unittest

from sdk_build import refresh_locks


class ProviderCoreRefreshTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()

        self.addCleanup(temporary.cleanup)
        self.root = pathlib.Path(temporary.name)
        self.package = self.root / "packages/provider-core"
        self.requirements = self.root / "requirements"

        (self.package / "tests").mkdir(parents=True)
        self.requirements.mkdir()
        (self.root / "packages/nmr-diagnostics").mkdir(parents=True)

        (self.package / "pyproject.toml").write_text(
            '[build-system]\n'
            'requires=["backend==2"]\n'
            '[project]\n'
            'requires-python=">=3.14"\n'
            'dependencies=["model==4"]\n'
            '[project.optional-dependencies]\n'
            'api=["transport==5"]\n'
            '[tool.provider-core]\n'
            'dependency-artifacts=[]\n'
        )

        (self.root / "packages/nmr-diagnostics/pyproject.toml").write_text(
            '[build-system]\n'
            'requires=["diagnostics-backend==3"]\n'
        )

        (self.requirements / "installer-release.json").write_text(
            json.dumps(
                {
                    "name": "pip-26.0-py3-none-any.whl",
                    "url": "https://publisher.example/pip.whl",
                    "sha256": "a" * 64,
                }
            )
        )

        (self.requirements / "delivery-release.json").write_text(
            json.dumps(
                {
                    "version": "1.0",
                    "wheel_sha256": "b" * 64,
                    "sources": {},
                }
            )
        )

    def test_refresh_derives_distinct_role_outputs_from_current_declarations(self):
        for lock in (self.requirements / "provider-core.lock", self.package / "tests/requirements.lock"):
            lock.write_text("obsolete-or-invalid-pins")

        for (model, backend, hypothesis) in (("4", "2", "6.150.0"), ("8", "3", "6.151.0")):
            with self.subTest(model=model):
                project = self.package / "pyproject.toml"

                project.write_text(
                    project
                    .read_text()
                    .replace("model==4", "model==" + model)
                    .replace("backend==2", "backend==" + backend)
                )

                (self.package / "tests/requirements.in").write_text("hypothesis==" + hypothesis + "\n")
                views = refresh_locks.project_views(self.root)
                core = tomllib.loads(views["provider-core.pyproject.toml"])
                backends = tomllib.loads(views["backend.pyproject.toml"])

                self.assertEqual(["model==" + model], core["project"]["dependencies"])
                self.assertEqual(["transport==5"], core["dependency-groups"]["api"])
                self.assertIn("hypothesis==" + hypothesis, core["dependency-groups"]["qualification"])
                self.assertNotIn("hypothesis==" + hypothesis, core["project"]["dependencies"])
                self.assertEqual(["backend==" + backend], backends["dependency-groups"]["provider-core"])
                self.assertEqual(["diagnostics-backend==3"], backends["dependency-groups"]["nmr-diagnostics"])
                self.assertTrue(all(("obsolete-or-invalid-pins" not in text) for text in views.values()))
