"""SDK-issued source declarations bind metadata to public immutable bytes."""

from tools.container_guard import require_container

require_container()

import pathlib
import tempfile
import tomllib
import unittest

from sdk_build import refresh_locks


class ProviderCoreAcquisitionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()

        self.addCleanup(temporary.cleanup)
        self.root = pathlib.Path(temporary.name)
        self.package = self.root / "packages/provider-core"

        self.package.mkdir(parents=True)

    def test_first_party_artifacts_bind_direct_dependencies_to_public_bytes(self):
        project = self.package / "pyproject.toml"

        def declaration(url):
            return (
                '[build-system]\n'
                'requires=["backend==2"]\n'
                '[project]\n'
                'requires-python=">=3.14"\n'
                'dependencies=["sample==1.0"]\n'
                '[project.optional-dependencies]\n'
                'api=["transport==5"]\n'
                '[[tool.provider-core.dependency-artifacts]]\n'
                'distribution="sample"\n'
                'version="1.0"\n'
                'url="' + url + '"\n'
                'sha256="' + "a" * 64 + '"\n'
            )

        for rejected in (
            "file:///pool/private.whl",
            "http://index.example/sample-1.0-py3-none-any.whl",
            "https://user:password@index.example/sample-1.0-py3-none-any.whl",
            "https://index.example/sample-1.0-py3-none-any.whl?secret=opaque",
        ):
            with self.subTest(rejected=rejected):
                project.write_text(declaration(rejected))

                with self.assertRaises(ValueError):
                    refresh_locks.dependency_sources(tomllib.loads(project.read_text()))

        url = "https://index.example/sample-1.0-py3-none-any.whl"

        project.write_text(declaration(url))
        sources = refresh_locks.dependency_sources(tomllib.loads(project.read_text()))

        self.assertEqual(url, sources["sample"]["wheel"])
        self.assertEqual("a" * 64, sources["sample"]["sha256"])
        project.write_text(project.read_text().replace('dependencies=["sample==1.0"]', 'dependencies=["sample==2.0"]'))

        with self.assertRaises(ValueError):
            refresh_locks.dependency_sources(tomllib.loads(project.read_text()))
