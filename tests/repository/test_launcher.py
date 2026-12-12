"""Exercise actual checker launch admission without an engine or host effects."""

from tools.container_guard import require_container

require_container()

import os
import pty
import select
import signal
import time
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
import pathlib

from tests.repository.fixtures.hub import issued_hub
from tests.repository.quality.sources import ROOT


class LauncherTests(unittest.TestCase):
    def test_make_shells_skip_unrequested_startup_files(self) -> None:
        """Ordinary and maintenance recipes ignore automatic Bash startup hooks."""
        (checkout_root, hub_environment) = self._checkout_fixture()
        home_directory = checkout_root / "fixture-home"

        home_directory.mkdir(mode=0o700)
        startup_sentinel = home_directory / "startup-executed"
        startup_file = home_directory / ".bashrc"

        startup_file.write_text('printf unexpected > "$STARTUP_SENTINEL"\n')

        shutil.copyfile(
            ROOT / "tests/repository/fixtures/shell-startup/Makefile",
            checkout_root / "Makefile",
        )

        environment = (
            os.environ
            | hub_environment
            | {
                "HOME": str(home_directory),
                "SSH_CLIENT": "192.0.2.1 40000 22",
                "SHLVL": "0",
                "STARTUP_SENTINEL": str(startup_sentinel),
            }
        )

        for startup_variable in ("BASH_ENV", "ENV", "SHELLOPTS"):
            environment.pop(startup_variable, None)

        for startup_source in ("ssh_rc", "environment_rc"):
            selected_environment = environment.copy()

            if startup_source == "environment_rc":
                selected_environment["BASH_ENV"] = str(startup_file)

            for goal in ("show-discovery", "hub/verify"):
                with self.subTest(startup_source=startup_source, goal=goal):
                    startup_sentinel.unlink(missing_ok=True)

                    result = subprocess.run(
                        ["make", "--no-print-directory", goal],
                        cwd=checkout_root,
                        env=selected_environment,
                        capture_output=True,
                        text=True,
                        check=False,
                        timeout=20,
                    )

                    self.assertEqual(0, result.returncode, msg=result.stderr)
                    self.assertEqual("", result.stderr)
                    self.assertFalse(startup_sentinel.exists())

                    if goal == "show-discovery":
                        self.assertEqual("discovery-ran\n", result.stdout)

    def _checkout_fixture(self) -> tuple[pathlib.Path, dict[str, str]]:
        """Give each Make query a private checkout and an installed issued release."""
        fixture_parent = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        checkout_root = fixture_parent / "checkout"

        checkout_root.mkdir()

        shutil.copyfile(ROOT / "Makefile", checkout_root / "Makefile")
        shutil.copytree(ROOT / "operations/checker", checkout_root / "operations/checker")
        shutil.copytree(ROOT / "operations/testing", checkout_root / "operations/testing")

        shutil.copytree(
            ROOT / 'packages/acquisition/acquisition_tool',
            checkout_root / 'packages/acquisition/acquisition_tool'
        )

        shutil.copytree(ROOT / "tests/repository", checkout_root / "tests/repository")
        (checkout_root / ".work").mkdir()
        (checkout_root / "future-source").mkdir()
        (checkout_root / ".aws").mkdir()
        (checkout_root / "release-artifacts").mkdir()

        return (checkout_root, issued_hub(self, checkout_root))

    def test_quality_filter_selects_a_test_and_rejects_invalid_selection(self):
        (checkout_root, hub_environment) = self._checkout_fixture()
        environment = os.environ | hub_environment | {"NMR_SELECTED_DOCKER_ENDPOINT": "unix:///tmp/test.sock"}
        command = ["bash", "tests/repository/run.sh", "--print", "tests/repository/quality"]

        for (origin, pattern, expected) in (
            ("undefined", "test_source_inventory.py", "test*.py"),
            ("command line", "test_source_inventory.py", "test_source_inventory.py"),
            ("command line", "test_docker_context_posture.py", "test_docker_context_posture.py"),
        ):
            with self.subTest(origin=origin, pattern=pattern):
                environment.update(TEST_PATTERN_INPUT_ORIGIN=origin, TEST_PATTERN_INPUT=pattern)

                completed_process = subprocess.run(
                    command,
                    cwd=checkout_root,
                    env=environment,
                    capture_output=True,
                    text=True,
                    check=False
                )

                self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr)
                arguments = shlex.split(completed_process.stdout)

                self.assertEqual(expected, arguments[arguments.index("--pattern") + 1])

        for pattern in ("test_missing_quality_file.py", "../test_escape.py", "test_*.py", ""):
            with self.subTest(pattern=pattern):
                environment.update(TEST_PATTERN_INPUT_ORIGIN="command line", TEST_PATTERN_INPUT=pattern)

                completed_process = subprocess.run(
                    command,
                    cwd=checkout_root,
                    env=environment,
                    capture_output=True,
                    text=True,
                    check=False
                )

                self.assertNotEqual(0, completed_process.returncode)
                self.assertIn("Cannot select repository test", completed_process.stderr)
                self.assertEqual("", completed_process.stdout)

        environment.update(TEST_PATTERN_INPUT_ORIGIN="command line", TEST_PATTERN_INPUT="test_makefile.py")
        command[-1] = "tests/repository/runtime"

        completed_process = subprocess.run(
            command,
            cwd=checkout_root,
            env=environment,
            capture_output=True,
            text=True,
            check=False
        )

        self.assertNotEqual(0, completed_process.returncode)
        self.assertIn("requires tests/repository or tests/repository/quality", completed_process.stderr)

    def test_preview_ignores_ambient_engine_and_make_overrides(self):
        (checkout_root, hub_environment) = self._checkout_fixture()

        environment = (
            os.environ
            | hub_environment
            | {
                "DOCKER_HOST": "tcp://unreviewed.invalid:2375",
                "DOCKER_CONTEXT": "default",
                "DOCKER_CONFIG": "/unreviewed",
                "COMPOSE_FILE": "unreviewed.yml",
                "MAKEFLAGS": "SHELL=malicious .DEFAULT_GOAL=unreviewed",
                "PATH": f"{ROOT / 'tests/repository/fixtures/docker-context'}:{os.environ['PATH']}",
            }
        )

        completed_process = subprocess.run(
            ["make", "--no-print-directory", "tests/repository/command", "DOCKER_CONTEXT=default"],
            cwd=checkout_root,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr)
        arguments = shlex.split(completed_process.stdout.splitlines()[-1])

        self.assertNotIn("unreviewed", " ".join(arguments))
        self.assertEqual("env", arguments[0])
        self.assertIn("DOCKER_HOST", arguments)
        self.assertIn("unix:///tmp/selected-default.sock", arguments)
        self.assertIn("--pull=never", arguments)
        self.assertIn("--network=none", arguments)
        self.assertNotIn("--privileged", arguments)

    def test_missing_context_without_terminal_refuses_before_engine_use(self):
        (checkout_root, hub_environment) = self._checkout_fixture()

        environment = (
            os.environ
            | hub_environment
            | {
                "DOCKER_CONTEXT": "unreviewed",
                "NMR_SELECTED_DOCKER_ENDPOINT": "unix:///tmp/poison.sock",
                "DOCKER_CONTEXT_INPUT_ORIGIN": "command line",
                "DOCKER_CONTEXT_INPUT": "local-test",
                "MAKELEVEL": "1",
            }
        )

        completed_process = subprocess.run(
            ["make", "--no-print-directory", "tests/repository/command"],
            cwd=checkout_root,
            env=environment,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertNotEqual(0, completed_process.returncode)
        self.assertIn("DOCKER_CONTEXT", completed_process.stderr)
        self.assertNotIn("docker --config", completed_process.stdout)

    def test_selected_context_is_resolved_to_local_socket_and_remote_is_refused(self):
        (checkout_root, hub_environment) = self._checkout_fixture()
        directory = ROOT / "tests/repository/fixtures/docker-context"

        env = (
            os.environ
            | hub_environment
            | {
                "PATH": f"{directory}:{os.environ['PATH']}",
                "DOCKER_CONTEXT": "local-test",
                "NMR_SELECTED_DOCKER_ENDPOINT": "unix:///tmp/poison.sock",
                "MAKELEVEL": "1",
            }
        )

        command = ["make", "--no-print-directory", "tests/repository/command", "DOCKER_CONTEXT=local-test"]

        completed_process = subprocess.run(
            command,
            cwd=checkout_root,
            env=env,
            capture_output=True,
            text=True,
            check=False
        )

        self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr)
        self.assertIn("unix:///run/user/1000/docker.sock", completed_process.stdout)
        self.assertNotIn("unix:///tmp/poison.sock", completed_process.stdout)
        command[-1] = "DOCKER_CONTEXT=remote-test"

        completed_process = subprocess.run(
            command,
            cwd=checkout_root,
            env=env,
            capture_output=True,
            text=True,
            check=False
        )

        self.assertNotEqual(0, completed_process.returncode)
        self.assertNotIn("ssh://example.invalid", completed_process.stdout)

    def test_interactive_menu_offers_only_local_contexts(self):
        (checkout_root, hub_environment) = self._checkout_fixture()
        fixture = ROOT / "tests/repository/fixtures/docker-context"

        environment = {
            key: environment_value
            for (key, environment_value) in os.environ.items()
            if key
            not in {
                "DOCKER_CONTEXT_INPUT_ORIGIN",
                "DOCKER_CONTEXT_INPUT",
                "NMR_SELECTED_DOCKER_CONTEXT",
                "NMR_SELECTED_DOCKER_ENDPOINT",
            }
        }

        environment["PATH"] = f"{fixture}:{os.environ['PATH']}"

        environment.update(hub_environment)
        (pid, terminal) = pty.fork()

        if pid == 0:
            os.chdir(checkout_root)
            os.execvpe("make", ["make", "--no-print-directory", "tests/repository/command"], environment)

        output = b""
        sent = False
        deadline = time.monotonic() + 10

        try:
            while time.monotonic() < deadline:
                (readable, _, _) = select.select([terminal], [], [], 0.2)

                if readable:
                    try:
                        part = os.read(terminal, 4096)
                    except OSError:
                        break

                    output += part

                    if (not sent) and (b"Choice [" in output):
                        os.write(terminal, b"1\n")
                        sent = True

            if not sent:
                os.kill(pid, signal.SIGKILL)

            (_, status) = os.waitpid(pid, 0)
        finally:
            os.close(terminal)

        self.assertTrue(sent, msg=output.decode(errors="replace"))
        self.assertTrue(os.WIFEXITED(status) and (os.WEXITSTATUS(status) == 0), msg=output.decode(errors="replace"))
        self.assertIn(b"local-test", output)
        self.assertNotIn(b"remote-test", output)
        self.assertIn(b"--host unix:///run/user/1000/docker.sock", output)

    def test_multiple_make_goals_resolve_the_context_once(self):
        (checkout_root, hub_environment) = self._checkout_fixture()

        with tempfile.TemporaryDirectory() as directory:
            log = pathlib.Path(directory) / "context-inspections"
            fixture = ROOT / "tests/repository/fixtures/docker-context"

            environment = (
                os.environ
                | hub_environment
                | {
                    "PATH": f"{fixture}:{os.environ['PATH']}",
                    "FAKE_CONTEXT_LOG": str(log),
                }
            )

            completed_process = subprocess.run(
                ["make", "--no-print-directory", "tests/repository/command", "help", "DOCKER_CONTEXT=local-test"],
                cwd=checkout_root,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr)
            self.assertEqual(["inspect"], log.read_text().splitlines())

    def test_make_queries_do_not_select_resources_with_a_terminal(self):
        (checkout_root, hub_environment) = self._checkout_fixture()
        fixture = ROOT / "tests/repository/fixtures/docker-context"

        with tempfile.TemporaryDirectory() as directory:
            log = pathlib.Path(directory) / "context-inspections"

            environment = {
                key: environment_value
                for (key, environment_value) in os.environ.items()
                if key not in {"MAKEFLAGS", "MFLAGS", "MAKEOVERRIDES", "GNUMAKEFLAGS", "MAKELEVEL"}
            }

            environment.update(hub_environment, PATH=f"{fixture}:{os.environ['PATH']}", FAKE_CONTEXT_LOG=str(log))

            for options in (("-rR", "-qp"), ("--question",), ("--dry-run",)):
                with self.subTest(options=options):
                    (pid, terminal) = pty.fork()

                    if pid == 0:
                        os.chdir(checkout_root)
                        os.execvpe("make", ["make", "--no-print-directory", *options, "checks/prepare"], environment)

                    output = b""
                    status = None
                    deadline = time.monotonic() + 10
                    terminal_closed = False

                    try:
                        while time.monotonic() < deadline:
                            if (not terminal_closed) and (select.select([terminal], [], [], 0.1)[0]):
                                try:
                                    output += os.read(terminal, 65536)
                                except OSError:
                                    terminal_closed = True

                            (finished, wait_status) = os.waitpid(pid, os.WNOHANG)

                            if finished:
                                status = wait_status

                                break

                        if status is None:
                            os.killpg(pid, signal.SIGKILL)
                            os.waitpid(pid, 0)
                    finally:
                        os.close(terminal)

                    self.assertIsNotNone(status, msg="Make query blocked on operator input")
                    self.assertTrue(os.WIFEXITED(status), msg=output[-2000:].decode(errors="replace"))
                    self.assertIn(os.WEXITSTATUS(status), (0, 1), msg=output[-2000:].decode(errors="replace"))
                    self.assertNotIn(b"Select a local Docker context", output)
                    self.assertNotIn(b"WHEELHOUSE (", output)
                    self.assertNotIn(b"Select NETWORK_INTERFACE", output)
                    self.assertFalse(log.exists(), msg="Make query inspected Docker")

    def test_preview_discovers_new_public_roots_and_rejects_hidden_links(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)

            for name in ("tools", "requirements", "operations"):
                shutil.copytree(ROOT / name, root / name)

            shutil.copytree(ROOT / "hub/bootstrap", root / "hub/bootstrap")
            hub_environment = issued_hub(self, root)

            shutil.copytree(ROOT / "packages/type-requirements", root / "packages/type-requirements")

            shutil.copytree(
                ROOT / 'packages/acquisition/acquisition_tool',
                root / 'packages/acquisition/acquisition_tool'
            )

            (root / "future-source").mkdir()
            (root / ".work").mkdir()
            (root / ".aws").mkdir()
            (root / "release-artifacts").mkdir()
            launcher = root / "tests/repository/run.sh"

            launcher.parent.mkdir(parents=True)

            launcher.write_bytes((ROOT / "tests/repository/run.sh").read_bytes())

            environment = os.environ | hub_environment | {"NMR_SELECTED_DOCKER_ENDPOINT": "unix:///var/run/docker.sock"}
            command = ["bash", str(launcher), "--print", "tests/repository"]
            completed_process = subprocess.run(command, env=environment, capture_output=True, text=True, check=False)

            self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr)
            arguments = shlex.split(completed_process.stdout)

            self.assertIn(f"type=bind,src={root}/future-source,dst=/workspace/future-source,readonly", arguments)
            self.assertNotIn(f"type=bind,src={root}/.aws,dst=/workspace/.aws,readonly", arguments)

            self.assertNotIn(
                f"type=bind,src={root}/release-artifacts,dst=/workspace/release-artifacts,readonly",
                arguments
            )

            self.assertIn(f"type=bind,src={root}/.work,dst=/workspace/.work,readonly", arguments)
            (root / "linked").symlink_to(root / "future-source", target_is_directory=True)
            completed_process = subprocess.run(command, env=environment, capture_output=True, text=True, check=False)

            self.assertNotEqual(0, completed_process.returncode)
            self.assertEqual("", completed_process.stdout)
            self.assertIn("Cannot grant repository source", completed_process.stderr)

    def test_missing_inputs_and_unknown_target_fail_before_engine_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)

            shutil.copytree(ROOT / "hub/bootstrap", root / "hub/bootstrap")
            hub_environment = issued_hub(self, root)

            launcher = root / "tests/repository/run.sh"

            launcher.parent.mkdir(parents=True)

            launcher.write_bytes((ROOT / "tests/repository/run.sh").read_bytes())

            privacy_switch = root / "operations/testing/privacy.sh"

            privacy_switch.parent.mkdir(parents=True)
            privacy_switch.write_bytes((ROOT / "operations/testing/privacy.sh").read_bytes())

            for (target, message) in (
                ("tests/repository", "operations/checker/image_identity.sh"),
                ("unreviewed", "unknown target"),
            ):
                completed_process = subprocess.run(
                    ["bash", str(launcher), "--print", target],
                    env=os.environ | hub_environment,
                    capture_output=True,
                    text=True,
                    check=False,
                )

                self.assertNotEqual(0, completed_process.returncode)
                self.assertEqual("", completed_process.stdout)
                self.assertIn(message, completed_process.stderr)

    def test_empty_unittest_discovery_is_not_success(self):
        with tempfile.TemporaryDirectory() as directory:
            hub_environment = issued_hub(self, pathlib.Path(directory))
            test_suite = pathlib.Path(hub_environment["HUB_RELEASE_ROOT"]) / "hub/test_suite.py"

            completed_process = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(test_suite),
                    directory,
                    "--top-level",
                    directory,
                    "--pattern",
                    "test*.py",
                    "--workers",
                    "1",
                ],
                env=os.environ | hub_environment,
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertNotEqual(0, completed_process.returncode)
            self.assertIn("Selected pattern contains no tests", completed_process.stderr)
