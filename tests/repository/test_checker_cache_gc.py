"""Native GC JSON owns both deferred daemon policy and periodic prune limits."""

from tools.container_guard import require_container

require_container()

import json
import os
import pathlib
import shlex
import shutil
import socket
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from operations.docker.engine_cache_gc import collection_policy, configured, install, limits, native_config, unit_files
from tests.repository.fixtures.hub import issued_hub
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
        updated["builder"]["gc"]["defaultMinFreeSpace"] = "70GB"

        self.assertEqual(limits(updated), limits(configured(updated)))
        partial = {"builder": {"gc": {"defaultMinFreeSpace": "70GB"}}}

        self.assertEqual(["10GB", "32GB", "70GB"], limits(configured(partial)))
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
                with self.assertRaisesRegex(RuntimeError, "settings were saved.*activation could not be confirmed") as rejected:
                    install(root, "science", "unix:///tmp/engine.sock", config)

            self.assertIs(failure, rejected.exception.__cause__)
            self.assertIn("daemon-reload", str(rejected.exception))
            self.assertEqual(["10GB", "32GB", "20GB"], limits(json.loads(config.read_text())))

    def test_malformed_socket_parent_is_not_an_offline_engine(self):
        with tempfile.TemporaryDirectory() as directory:
            config = pathlib.Path(directory) / "daemon.json"
            config.write_text(json.dumps(configured({})))
            with self.assertRaises(NotADirectoryError):
                collection_policy(config, config / "docker.sock", scheduled=True)

    def test_manual_and_periodic_runs_share_engine_selection_and_native_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            hub_environment = issued_hub(self, root)

            binary = root / "bin"

            binary.mkdir()
            git = binary / "git"

            git.symlink_to(ROOT / "tests/repository/fixtures/deployment_engine.py")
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

            socket_path = root / "engine.sock"
            endpoint = f"unix://{socket_path}"
            with patch.dict(os.environ, {"XDG_DATA_HOME": hub_environment["XDG_DATA_HOME"]}):
                (_, service_document, _) = unit_files(root, "science", endpoint, config)

            command_line = next(
                unit_directive.removeprefix("ExecStart=:")
                for unit_directive in service_document.splitlines()
                if unit_directive.startswith("ExecStart=:")
            )

            command_environment = os.environ | {
                "PATH": str(binary)
                + os.pathsep
                + str(ROOT / "tests/repository/fixtures/cache-gc")
                + os.pathsep
                + os.environ["PATH"],
                "GC_PROBE": str(probe),
                "TEST_ROOT": str(root),
                "DOCKER_HOST": "unix:///tmp/wrong.sock",
                "HTTP_PROXY": "http://unselected.invalid",
            }

            for inherited_name in (
                "HUB_RELEASE_ROOT",
                "HUB_RELEASE_PIN",
                "HUB_CHECKOUT_ROOT",
                "PYTHONPATH",
                "XDG_DATA_HOME",
            ):
                command_environment.pop(inherited_name, None)

            periodic_command = shlex.split(command_line)

            manual_environment = command_environment | {
                "DOCKER_CONTEXT_INPUT_ORIGIN": "command line",
                "DOCKER_CONTEXT_INPUT": "science",
                "ENGINE_CONFIG_INPUT_ORIGIN": "command line",
                "ENGINE_CONFIG_INPUT": str(config),
                "NMR_SELECTED_DOCKER_ENDPOINT": "unix:///tmp/unselected.sock",
            }

            for command, environment, expected_status in (
                (periodic_command, command_environment, 0),
                (periodic_command[:-3], manual_environment, 2),
            ):
                offline = subprocess.run(command, capture_output=True, text=True, env=environment, timeout=15, check=False)
                self.assertEqual(expected_status, offline.returncode, msg=offline.stderr)
                self.assertIn(str(socket_path), offline.stderr)
                self.assertFalse(probe.exists())
                self.assertFalse(list(root.glob("tmp/*_cache-gc*")))

            engine_socket = self.enterContext(socket.socket(socket.AF_UNIX))
            engine_socket.bind(str(socket_path))
            unreachable = subprocess.run(
                periodic_command, capture_output=True, text=True,
                env=command_environment | {"GC_ENGINE_DOWN": "1"}, timeout=15, check=False,
            )
            self.assertNotEqual(0, unreachable.returncode)
            self.assertIn("Cannot connect to the Docker daemon", unreachable.stderr)
            self.assertFalse(probe.exists())
            self.assertFalse(list(root.glob("tmp/*_cache-gc.in-progress")))
            (failure,) = root.glob("tmp/*_cache-gc.failed/result.json")
            self.assertEqual("failure", json.loads(failure.read_bytes())["outcome"])

            for (mode, command, environment) in (
                ("periodic", periodic_command, command_environment),
                ("manual", periodic_command[:-3], manual_environment),
            ):
                with self.subTest(mode=mode):
                    probe.unlink(missing_ok=True)

                    completed_process = subprocess.run(
                        command,
                        capture_output=True,
                        text=True,
                        env=environment,
                        timeout=15,
                        check=False,
                    )

                    self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr)
                    observed = json.loads(probe.read_text())
                    argv = observed["argv"]

                    self.assertEqual(endpoint, argv[argv.index("--host") + 1])
                    self.assertEqual("default", argv[argv.index("--builder") + 1])
                    self.assertEqual("10GB", argv[argv.index("--reserved-space") + 1])
                    self.assertEqual("24GB", argv[argv.index("--max-used-space") + 1])
                    self.assertEqual("20GB", argv[argv.index("--min-free-space") + 1])
                    self.assertNotIn("DOCKER_HOST", observed["env"])
                    self.assertNotIn("HTTP_PROXY", observed["env"])
                    self.assertFalse(pathlib.Path(argv[argv.index("--config") + 1]).exists())

            probe.unlink()
            rebound_command = periodic_command.copy()
            rebound_command[-2] = "unix:///tmp/previous-engine.sock"

            refused = subprocess.run(
                rebound_command,
                capture_output=True,
                text=True,
                env=command_environment,
                timeout=15,
                check=False,
            )

            self.assertEqual(2, refused.returncode, msg=refused.stderr)
            self.assertIn("selects another engine", refused.stderr)
            self.assertFalse(probe.exists(), "A timer must not prune after its context changes engine")
