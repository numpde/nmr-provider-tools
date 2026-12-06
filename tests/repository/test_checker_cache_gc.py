"""Native GC JSON owns both deferred daemon policy and periodic prune limits."""

from tools.container_guard import require_container

require_container()

import json
import os
import pathlib
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from operations.docker.engine_cache_gc import configured, install, limits, native_config, unit_files
from tests.repository.quality.sources import ROOT


class EngineCacheGCTests(unittest.TestCase):
    def test_native_policy_rejects_wrong_types_separately_from_threshold_values(self):
        with tempfile.TemporaryDirectory() as directory:
            daemon_config_path = pathlib.Path(directory) / "daemon.json"

            for invalid_config_value in ([], None, True):
                daemon_config_path.write_text(json.dumps(invalid_config_value))

                with self.subTest(document=invalid_config_value), self.assertRaises(TypeError):
                    native_config(daemon_config_path)

        for builder in ([], None, True):
            with self.subTest(builder=builder), self.assertRaises(TypeError):
                configured({"builder": builder})

        with self.assertRaises(TypeError):
            limits({"builder": {"gc": {"enabled": "true"}}})

        daemon_policy = configured({})
        daemon_policy["builder"]["gc"]["defaultReservedSpace"] = ""

        with self.assertRaises(ValueError):
            limits(daemon_policy)

    def test_native_policy_merge_preserves_unrelated_fields_and_runtime_reads_it(self):
        original = {"data-root": "/owned/engine", "log-driver": "local", "builder": {"other": {"retained": True}}}

        updated = configured(original)

        self.assertEqual(original["data-root"], updated["data-root"])
        self.assertEqual(original["builder"]["other"], updated["builder"]["other"])
        self.assertNotIn("gc", original["builder"])
        self.assertEqual(["10GB", "32GB", "20GB"], limits(updated))
        updated["builder"]["gc"]["defaultMaxUsedSpace"] = "24GB"

        self.assertEqual(["10GB", "24GB", "20GB"], limits(updated))
        updated["builder"]["gc"]["enabled"] = False

        self.assertIsNone(limits(updated))

    def test_timer_identity_is_per_endpoint_and_arguments_remain_literal(self):
        one = unit_files(
            pathlib.Path('/checkout with space%/'),
            "science",
            "unix:///tmp/science.sock",
            pathlib.Path('/config/$literal/daemon.json'),
        )

        other_context = unit_files(
            pathlib.Path('/other/checkout'),
            "alias",
            "unix:///tmp/science.sock",
            pathlib.Path('/other/daemon.json')
        )

        other_engine = unit_files(
            pathlib.Path('/checkout'),
            "other",
            "unix:///tmp/other.sock",
            pathlib.Path('/config/daemon.json')
        )

        self.assertEqual(one[0], other_context[0])
        self.assertNotEqual(one[0], other_engine[0])
        self.assertIn('ExecStart=:', one[1])
        self.assertIn('space%%', one[1])
        self.assertIn('$literal', one[1])
        self.assertIn('OnCalendar=hourly', one[2])

    def test_invalid_dockerd_candidate_never_replaces_native_json_or_installs_timer(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            config = root / "daemon.json"

            config.write_text('{"data-root":"/keep"}\n')
            before = config.read_bytes()

            rejected_validation = subprocess.CompletedProcess(
                ["dockerd", "--validate"],
                returncode=1,
                stderr=b"unknown GC field"
            )

            with patch("operations.docker.engine_cache_gc.subprocess.run", return_value=rejected_validation) as command:
                with self.assertRaises(ValueError) as rejected:
                    install(root, "science", "unix:///tmp/engine.sock", config)

            self.assertIn("unknown GC field", str(rejected.exception))
            self.assertEqual(config.read_bytes(), before)
            self.assertEqual(["dockerd", "--validate"], command.call_args.args[0][:2])
            self.assertEqual([config], list(root.iterdir()))

    def test_timer_failure_reports_saved_native_policy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            config = root / "daemon.json"

            config.write_text("{}\n")
            failure = subprocess.CalledProcessError(1, ["systemctl", "--user", "daemon-reload"])

            with patch(
                "operations.docker.engine_cache_gc.subprocess.run",
                side_effect=[
                    SimpleNamespace(returncode=0),
                    SimpleNamespace(stdout=str(root / "config") + "\n"),
                    failure,
                ],
            ):
                with self.assertRaisesRegex(RuntimeError, "settings were saved.*activation could not be confirmed"):
                    install(root, "science", "unix:///tmp/engine.sock", config)

            self.assertEqual(["10GB", "32GB", "20GB"], limits(json.loads(config.read_text())))

    def test_periodic_command_uses_native_limits_and_isolated_selected_engine(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)

            common = root / "bootstrap/acquisition/tools"

            common.mkdir(parents=True)

            for name in (
                "docker_context.sh",
                "docker_client.sh",
                "container_operation.sh",
                "inference_native.sh",
                "image_lifecycle.sh",
                "work.py",
                "__init__.py",
            ):
                captured_directory = "hub" if name.endswith(".py") else "tools"
                captured_destination = common.parent / captured_directory / name

                captured_destination.parent.mkdir(exist_ok=True)
                shutil.copyfile(ROOT / "host" / captured_directory / name, captured_destination)

            binary = root / "bin"

            binary.mkdir()
            git = binary / "git"

            git.write_text("#!/bin/sh\n"
                "printf '%040d\\n' 0\n")

            git.chmod(0o755)
            (root / "operations/docker").mkdir(parents=True)

            for name in ("engine_cache_gc.sh", "engine_cache_gc.py"):
                shutil.copyfile(ROOT / "operations/docker" / name, root / "operations/docker" / name)

            for source_relative_path in (
                "operations/docker/adapters/cache_gc.py",
                "operations/docker/adapters/cache_gc.sh",
                "operations/docker/validation/upstream/cache_gc.py",
                "packages/type-requirements/src/type_requirements.py",
            ):
                target = root / source_relative_path

                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / source_relative_path, target)

            config = root / "daemon.json"
            daemon_policy = configured({})
            daemon_policy["builder"]["gc"]["defaultMaxUsedSpace"] = "24GB"

            config.write_text(json.dumps(daemon_policy))
            probe = root / "probe.json"

            completed_process = subprocess.run(
                [
                    "bash",
                    str(root / "operations/docker/engine_cache_gc.sh"),
                    "run",
                    "science",
                    "unix:///tmp/selected-engine.sock",
                    str(config),
                ],
                capture_output=True,
                text=True,
                env=os.environ
                | {
                    "PATH": str(binary)
                    + os.pathsep
                    + str(ROOT / "tests/repository/fixtures/cache-gc")
                    + os.pathsep
                    + os.environ["PATH"],
                    "GC_PROBE": str(probe),
                    "DOCKER_HOST": "unix:///tmp/wrong.sock",
                    "HTTP_PROXY": "http://unselected.invalid",
                },
                timeout=15,
                check=False,
            )

            self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr)
            observed = json.loads(probe.read_text())
            argv = observed["argv"]

            self.assertEqual("unix:///tmp/selected-engine.sock", argv[argv.index("--host") + 1])
            self.assertEqual("default", argv[argv.index("--builder") + 1])
            self.assertEqual("10GB", argv[argv.index("--reserved-space") + 1])
            self.assertEqual("24GB", argv[argv.index("--max-used-space") + 1])
            self.assertEqual("20GB", argv[argv.index("--min-free-space") + 1])
            self.assertNotIn("DOCKER_HOST", observed["env"])
            self.assertNotIn("HTTP_PROXY", observed["env"])
            self.assertFalse(pathlib.Path(argv[argv.index("--config") + 1]).exists())
