"""The cold source bundle is reproducible and uses only qualified dependency bytes."""

import hashlib
import http.client
import http.server
from itertools import combinations
import json
import os
import pathlib
import socket
import socketserver
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import zipfile

from tools.container_guard import require_container

require_container()

from acquisition_tool.source_update import verify  # ruffer: ignore[ruff-E402] -- After admission.

from build_acquisition_bundle import (  # ruffer: ignore[ruff-E402] -- After admission.
    INSTALLER_SOURCES,
    PROXY_FILES,
    SOURCE_FILES,
    build,
)

from tests.repository.quality.sources import ROOT  # ruffer: ignore[ruff-E402] -- After admission.


class _HTTPOrigin(http.server.BaseHTTPRequestHandler):
    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(3)

    def do_GET(self) -> None:
        response_body = self.path.encode("ascii")

        self.send_response(200)
        self.send_header("Content-Length", str(len(response_body)))
        self.end_headers()
        self.wfile.write(response_body)

    def log_message(self, _log_format: str, *_log_fields: object) -> None:
        """Keep observations in the test rather than an HTTP access-log sink."""


class _EchoOrigin(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        self.request.settimeout(3)

        with self.request.makefile("rb") as echo_request:
            self.request.sendall(echo_request.read(4))


class AcquisitionBundleTests(unittest.TestCase):
    """Exercise issued bootstrap and checkpoint-transfer contracts."""

    def test_all_shipped_host_modules_import_without_checkout_or_installed_sdk(self) -> None:
        """Discover release modules so moving an owner cannot strand a caller."""
        extracted = self._extracted_bundle()

        imported = subprocess.run(
            [
                sys.executable,
                '-I',
                '-S',
                '-B',
                '-c',
                '''import importlib
import pathlib
import pkgutil
import sys

root = pathlib.Path(sys.argv[1])
sys.path.insert(0, str(root))
for module in pkgutil.walk_packages([str(root / 'hub')], prefix='hub.'):
    imported = importlib.import_module(module.name)
    assert pathlib.Path(imported.__file__).is_relative_to(root), imported.__file__
    print(module.name)
from hub.image_build import copy_input, digest, export_wheels, wheel_destinations
selection = [{'source_path': '/pool/backend.whl', 'filename': 'backend.whl', 'sha256': 'a' * 64}]
mapped = wheel_destinations(selection, '/stage/wheels')
assert mapped['artifacts'][0]['destination'] == '/stage/wheels/backend.whl', mapped
''',
                str(extracted),
            ],
            cwd=extracted,
            env={},
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )

        self.assertEqual(0, imported.returncode, imported.stdout + imported.stderr)
        self.assertTrue(imported.stdout.splitlines(), 'The extracted release must supply host modules to qualify')

    def _extracted_bundle(self) -> pathlib.Path:
        fixture_root = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        (source_tree, core_wheel, _identity, bootstrap_pin) = self.fixture(fixture_root)
        archive_path = fixture_root / "bundle.tar.gz"

        self.build(fixture_root, archive_path, source_tree, core_wheel, bootstrap_pin)
        extracted = fixture_root / "extracted"

        extracted.mkdir()

        with tarfile.open(archive_path) as source_archive:
            source_archive.extractall(extracted, filter="data")

        return extracted

    def _proxy_command(
        self,
        extracted: pathlib.Path,
        *proxy_arguments: str,
        target_module: str = "provider_core.bound_http_proxy",
    ) -> list[str]:
        return [
            sys.executable,
            "-I",
            "-S",
            "-B",
            "-c",
            "import importlib,os,pathlib,sys; root=pathlib.Path(sys.argv.pop(1)); "
            "assert 'PROVIDER_CORE_IN_CONTAINER' not in os.environ; "
            "sys.path.insert(0,str(root)); entry=importlib.import_module(sys.argv.pop(1)); "
            "assert all(pathlib.Path(module.__file__).is_relative_to(root) "
            "for name,module in sys.modules.items() if name.startswith('provider_core')); entry.main()",
            str(extracted),
            target_module,
            *proxy_arguments,
        ]

    def _serve_origin(self, origin_server: socketserver.BaseServer) -> None:
        serving_thread = threading.Thread(target=origin_server.serve_forever, kwargs={"poll_interval": 0.01})

        serving_thread.start()
        self.addCleanup(self._stop_origin, origin_server, serving_thread)

    def _stop_origin(self, origin_server: socketserver.BaseServer, serving_thread: threading.Thread) -> None:
        origin_server.shutdown()
        serving_thread.join(timeout=3)
        origin_server.server_close()
        self.assertFalse(serving_thread.is_alive())

    def _get_via_proxy(self, *, proxy_port: int, destination_url: str) -> tuple[int, bytes]:
        proxy_client = http.client.HTTPConnection("127.0.0.1", proxy_port, timeout=3)

        try:
            proxy_client.request("GET", destination_url)
            proxy_response = proxy_client.getresponse()

            return (proxy_response.status, proxy_response.read())
        finally:
            proxy_client.close()

    def test_transfer_republishes_verified_sealed_partial_without_curl_after_interruption(self) -> None:
        """A complete verified partial remains publishable after cancellation before rename."""
        extracted = self._extracted_bundle()
        fixture_root = extracted.parent
        checkpoint_directory = fixture_root / "checkpoint volume"

        checkpoint_directory.mkdir()
        checkpoint_bytes = b"verified checkpoint fixture\n"
        payload_path = fixture_root / "payload.bin"

        payload_path.write_bytes(checkpoint_bytes)
        digest = hashlib.sha256(checkpoint_bytes).hexdigest()
        checksum_path = fixture_root / "checksums.sha256"

        checksum_path.write_text(f"{digest} 1048576 model.bin\n")
        receipt = checkpoint_directory / "bundle.receipt"

        receipt.write_text("old receipt\n")
        curl_calls = fixture_root / "curl.calls"
        sync_calls = fixture_root / "sync.calls"

        fixture_program = r"""
curl() {
    printf 'call\n' >> "$CURL_CALLS"
    if test "${CURL_MUST_NOT_RUN-false}" = true; then return 97; fi
    output=
    while test $# -gt 0; do
        if test "$1" = --output; then output=$2; shift 2; else shift; fi
    done
    test -n "$output" || return 98
    cat -- "$CURL_PAYLOAD" > "$output"
}
sync() {
    count=0
    if test -f "$SYNC_CALLS"; then read -r count < "$SYNC_CALLS"; fi
    count=$((count + 1))
    printf '%s\n' "$count" > "$SYNC_CALLS"
    if test "$count" = 1; then kill -TERM "$$"; fi
    return 0
}
transfer_script=$1
shift
. "$transfer_script"
"""

        transfer_environment = os.environ | {
            "HTTPS_PROXY": "http://127.0.0.1:9",
            "CHECKPOINT_RELEASE_URL": "https://fixture.invalid/release",
            "CHECKPOINT_RECEIPT_FILE": receipt.name,
            "CURL_PAYLOAD": str(payload_path),
            "CURL_CALLS": str(curl_calls),
            "SYNC_CALLS": str(sync_calls),
        }

        transfer_argv = [
            "/bin/sh",
            "-c",
            fixture_program,
            "checkpoint-transfer",
            str(extracted / "tools/weights.sh"),
            "--transfer",
            str(checksum_path),
        ]

        try:
            interrupted = subprocess.run(  # ruffer: ignore[ruff-S603] -- Owned fixture argv.
                transfer_argv,
                cwd=checkpoint_directory,
                env=transfer_environment,
                capture_output=True,
                timeout=10,
                check=False,
            )

            partial_checkpoint = checkpoint_directory / "model.bin.part"

            self.assertNotEqual(0, interrupted.returncode)
            self.assertEqual(1, len(curl_calls.read_text().splitlines()))
            self.assertTrue(partial_checkpoint.is_file())
            self.assertEqual(0o444, partial_checkpoint.stat().st_mode & 0o777)
            self.assertFalse((checkpoint_directory / "model.bin").exists())
            self.assertFalse(receipt.exists())

            retry_environment = transfer_environment | {"CURL_MUST_NOT_RUN": "true"}

            retried = subprocess.run(  # ruffer: ignore[ruff-S603] -- Owned fixture argv.
                transfer_argv,
                cwd=checkpoint_directory,
                env=retry_environment,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )

            self.assertEqual(0, retried.returncode, retried.stderr)
            self.assertEqual(1, len(curl_calls.read_text().splitlines()))
            self.assertEqual(checkpoint_bytes, (checkpoint_directory / "model.bin").read_bytes())
            self.assertEqual(0o444, (checkpoint_directory / "model.bin").stat().st_mode & 0o777)
            self.assertFalse(partial_checkpoint.exists())
            self.assertFalse(receipt.exists())
        finally:
            checkpoint_directory.chmod(0o700)

    def test_transfer_restores_writability_before_resuming_read_only_incomplete_partial(self) -> None:
        """An incomplete partial sealed by an interrupted publisher can still resume."""
        extracted = self._extracted_bundle()
        fixture_root = extracted.parent
        checkpoint_directory = fixture_root / "checkpoint volume"

        checkpoint_directory.mkdir()
        checkpoint_bytes = b"pinned checkpoint payload for resume\n"
        remainder_path = fixture_root / "payload.remainder"
        prefix_length = 12

        remainder_path.write_bytes(checkpoint_bytes[prefix_length:])
        digest = hashlib.sha256(checkpoint_bytes).hexdigest()
        checksum_path = fixture_root / "checksums.sha256"

        checksum_path.write_text(f"{digest} 1048576 model.bin\n")
        partial_checkpoint = checkpoint_directory / "model.bin.part"

        partial_checkpoint.write_bytes(checkpoint_bytes[:prefix_length])
        partial_checkpoint.chmod(0o444)
        curl_calls = fixture_root / "curl.calls"

        fixture_program = r"""
curl() {
    printf 'call\n' >> "$CURL_CALLS"
    output=
    while test $# -gt 0; do
        if test "$1" = --output; then output=$2; shift 2; else shift; fi
    done
    test -n "$output" || return 98
    mode=$(stat -c %a -- "$output") || return 99
    owner_mode=${mode%??}
    case $owner_mode in 2|3|6|7) ;; *) return 97 ;; esac
    cat -- "$CURL_REMAINDER" >> "$output"
}
sync() { return 0; }
transfer_script=$1
shift
. "$transfer_script"
"""

        transfer_environment = os.environ | {
            "HTTPS_PROXY": "http://127.0.0.1:9",
            "CHECKPOINT_RELEASE_URL": "https://fixture.invalid/release",
            "CHECKPOINT_RECEIPT_FILE": "bundle.receipt",
            "CURL_CALLS": str(curl_calls),
            "CURL_REMAINDER": str(remainder_path),
        }

        transfer_argv = [
            "/bin/sh",
            "-c",
            fixture_program,
            "checkpoint-transfer",
            str(extracted / "tools/weights.sh"),
            "--transfer",
            str(checksum_path),
        ]

        try:
            resumed = subprocess.run(  # ruffer: ignore[ruff-S603] -- Owned fixture argv.
                transfer_argv,
                cwd=checkpoint_directory,
                env=transfer_environment,
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )

            self.assertEqual(0, resumed.returncode, resumed.stderr)
            self.assertEqual(1, len(curl_calls.read_text().splitlines()))
            published_checkpoint = checkpoint_directory / "model.bin"

            self.assertEqual(checkpoint_bytes, published_checkpoint.read_bytes())
            self.assertEqual(0o444, published_checkpoint.stat().st_mode & 0o777)
            self.assertFalse(partial_checkpoint.exists())
        finally:
            checkpoint_directory.chmod(0o700)

    def test_extracted_host_proxy_routes_http_and_connect_without_container_or_site_packages(self) -> None:
        """The cold closure serves real loopback traffic and refuses a closed destination."""
        extracted = self._extracted_bundle()
        ready_file = extracted.parent / "proxy.ready"
        resolvers = extracted.parent / "resolvers"

        resolvers.write_text("nameserver 203.0.113.53\n")
        origin_server = http.server.HTTPServer(("127.0.0.1", 0), _HTTPOrigin)
        echo = socketserver.TCPServer(("127.0.0.1", 0), _EchoOrigin)

        self._serve_origin(origin_server)
        self._serve_origin(echo)

        with subprocess.Popen(
            self._proxy_command(
                extracted,
                "--interface",
                "lo",
                "--port",
                "0",
                "--ready-file",
                str(ready_file),
                "--resolver-file",
                str(resolvers),
            ),
            cwd=extracted,
            env={},
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as proxy_process:
            try:
                readiness_deadline = time.monotonic() + 5

                while not ready_file.exists():
                    if proxy_process.poll() is not None:
                        (_stdout, startup_error) = proxy_process.communicate(timeout=3)

                        self.fail(startup_error.decode("utf-8", errors="replace"))

                    self.assertLess(time.monotonic(), readiness_deadline)
                    time.sleep(0.01)

                self.assertEqual(0o600, ready_file.stat().st_mode & 0o777)
                proxy_port = int(ready_file.read_text())

                self.assertEqual(
                    (200, b"/cold-download"),
                    self._get_via_proxy(
                        proxy_port=proxy_port,
                        destination_url=f"http://127.0.0.1:{origin_server.server_port}/cold-download",
                    ),
                )

                tunnel = http.client.HTTPConnection("127.0.0.1", proxy_port, timeout=3)

                try:
                    tunnel.set_tunnel("127.0.0.1", echo.server_address[1])
                    tunnel.connect()
                    tunnel.sock.sendall(b"ping")
                    tunnel.sock.shutdown(socket.SHUT_WR)

                    with tunnel.sock.makefile("rb") as incoming:
                        self.assertEqual(b"ping", incoming.read())
                finally:
                    tunnel.close()

                with socket.socket() as closed_destination:
                    closed_destination.bind(("127.0.0.1", 0))

                    (refusal_status, refusal_body) = self._get_via_proxy(
                        proxy_port=proxy_port,
                        destination_url=f"http://127.0.0.1:{closed_destination.getsockname()[1]}/private-token-canary",
                    )

                    self.assertEqual(502, refusal_status)
                    self.assertNotIn(b"private-token-canary", refusal_body)
            finally:
                if proxy_process.poll() is None:
                    proxy_process.terminate()

                try:
                    (proxy_stdout, proxy_stderr) = proxy_process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    proxy_process.kill()
                    proxy_process.communicate(timeout=5)
                    raise

            self.assertEqual(b"", proxy_stdout)
            self.assertNotIn(b"private-token-canary", proxy_stderr)

    def test_extracted_host_proxy_refuses_missing_interface_and_occupied_readiness(self) -> None:
        """Admission cannot choose another route or replace another operation's receipt."""
        extracted = self._extracted_bundle()
        ready_file = extracted.parent / "proxy.ready"
        unavailable_interface = "absent-proxy"

        self.assertNotIn(unavailable_interface, {interface_name for (_index, interface_name) in socket.if_nameindex()})

        refused_proxy = subprocess.run(
            self._proxy_command(
                extracted,
                "--interface",
                unavailable_interface,
                "--port",
                "0",
                "--ready-file",
                str(ready_file)
            ),
            cwd=extracted,
            env={},
            capture_output=True,
            timeout=5,
            check=False,
        )

        self.assertNotEqual(0, refused_proxy.returncode)
        self.assertFalse(ready_file.exists())
        self.assertIn(b"network interface does not exist", refused_proxy.stderr)
        ready_file.write_text("another operation\n")

        refused_proxy = subprocess.run(
            self._proxy_command(extracted, "--interface", "lo", "--port", "0", "--ready-file", str(ready_file)),
            cwd=extracted,
            env={},
            capture_output=True,
            timeout=5,
            check=False,
        )

        self.assertNotEqual(0, refused_proxy.returncode)
        self.assertIn(b"readiness publication failed", refused_proxy.stderr)
        self.assertEqual("another operation\n", ready_file.read_text())
        self.assertEqual([], list(extracted.parent.glob(".proxy-ready.*")))

    def test_extracted_worker_gateway_and_relay_still_require_container_admission(self) -> None:
        """Host routing does not admit the contained worker's gateway or relay mode."""
        extracted = self._extracted_bundle()

        for (target_module, proxy_arguments) in (
            ("acquisition_tool.gateway", ("--help",)),
            (
                "provider_core.bound_http_proxy",
                (
                    "--relay-socket",
                    str(extracted / "missing.sock"),
                    "--port",
                    "0",
                    "--ready-file",
                    str(extracted / "relay.ready"),
                ),
            ),
        ):
            with self.subTest(target_module=target_module):
                refused_proxy = subprocess.run(
                    self._proxy_command(extracted, *proxy_arguments, target_module=target_module),
                    cwd=extracted,
                    env={},
                    capture_output=True,
                    timeout=5,
                    check=False,
                )

                self.assertNotEqual(0, refused_proxy.returncode)
                self.assertIn(b"contained launcher", refused_proxy.stderr)

        self.assertFalse((extracted / "relay.ready").exists())

    def test_bundled_host_workflow_uses_the_explicit_consumer_root_without_the_sdk(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            (source, wheel, _identity, pin) = self.fixture(root)
            archive_path = root / "bundle.tar.gz"

            self.build(root, archive_path, source, wheel, pin)
            extracted = root / "extracted"

            extracted.mkdir()

            with tarfile.open(archive_path) as archive:
                archive.extractall(extracted, filter="data")

            checkpoint_run = root / "checkpoint capture"
            python_image = "sha256:" + "a" * 64
            download_image = "sha256:" + "b" * 64

            (checkpoint_run / "inputs").mkdir(parents=True)

            (checkpoint_run / "inputs/compose.json").write_text(
                json.dumps(
                    {
                        "services": {
                            "download": {
                                "image": download_image,
                                "network_mode": "none",
                                "depends_on": {},
                                "entrypoint": ["/bin/sh", "/tools/weights.sh"],
                                "command": ["--transfer", "/checksums.sha256"],
                                "volumes": [{"type": "volume", "source": "checkpoints", "target": "/fixture weights"}],
                            },
                            "volume-init": {
                                "image": python_image,
                                "network_mode": "none",
                                "entrypoint": ["/bin/sh", "-c"],
                                "command": ["chmod 0700 '/fixture weights'"],
                                "volumes": [{"type": "volume", "source": "checkpoints", "target": "/fixture weights"}],
                            },
                        },
                        "volumes": {"checkpoints": {"name": "fixture-checkpoints"}},
                    }
                )
            )

            # The extracted phase consumes current declarations and selected
            # immutable images, without importing an installed SDK or a builder.
            (checkpoint_run / "inputs/images.json").write_text(
                json.dumps(
                    {
                        "x-build-targets": {"provider": {"x-package": {"base": python_image}}},
                    }
                )
            )

            (checkpoint_run / "inputs/request.json").write_text(json.dumps({"engine": "unix:///fixture.sock"}))
            (checkpoint_run / "weights.json").write_text("{}")

            subprocess.run(
                [
                    sys.executable,
                    "-S",
                    "-B",
                    str(extracted / "hub/weights.py"),
                    "prepare",
                    str(checkpoint_run),
                    "download",
                ],
                cwd=extracted,
                capture_output=True,
                text=True,
                check=True,
                timeout=3,
            )

            self.assertEqual(python_image + "\n", (checkpoint_run / "inputs/base.txt").read_text())
            worker = json.loads((checkpoint_run / "inputs/worker.json").read_text())

            transfer_worker = worker["services"]["worker-online"]

            self.assertEqual(download_image, transfer_worker["image"])
            self.assertEqual(["--transfer", "/checksums.sha256"], transfer_worker["command"])
            self.assertEqual(["/fixture weights", "/bin/sh", "/tools/weights.sh"], transfer_worker["entrypoint"][-3:])
            self.assertEqual("/fixture weights", transfer_worker["volumes"][0]["target"])
            self.assertNotIn("network_mode", transfer_worker)
            self.assertNotIn("depends_on", transfer_worker)
            self.assertEqual({"external": True, "name": "fixture-checkpoints"}, worker["volumes"]["checkpoints"])
            initialization = json.loads((checkpoint_run / "inputs/initialize.json").read_text())

            initialization_worker = initialization["services"]["worker-offline"]

            self.assertEqual(python_image, initialization_worker["image"])
            self.assertEqual(["chmod 0700 '/fixture weights'"], initialization_worker["command"])
            self.assertEqual(["/fixture weights", "/bin/sh", "-c"], initialization_worker["entrypoint"][-3:])
            self.assertNotIn("network_mode", initialization_worker)
            self.assertEqual(worker["volumes"], initialization["volumes"])

            for shell in (extracted / "tools").glob("*.sh"):
                subprocess.run(["bash", "-n", str(shell)], check=True, timeout=3)

            consumer = root / "consumer with spaces"

            consumer.mkdir()
            (consumer / "hub").mkdir()
            manifest_bytes = (extracted / "acquisition-manifest.json").read_bytes()

            release_pin = {
                "version": json.loads(manifest_bytes)["release_version"],
                "archive_sha256": hashlib.sha256(archive_path.read_bytes()).hexdigest(),
                "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            }

            (consumer / "hub/release.json").write_text(json.dumps(release_pin))
            engine_fixture = root / "engine.sh"

            engine_fixture.write_text(
                r'''set -eu
identifier=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
case "$1" in
    create)
        shift
        while [[ $1 != --cidfile ]]; do
            if [[ $1 == --label ]]; then printf '%s\n' "${2#*=}" > "$PROBE_STATE.owner"; fi
            shift
        done
        printf '%s' "$identifier" > "$2"
        touch "$PROBE_STATE"
        printf '%s\n' "$identifier" ;;
    start|logs) printf 'worker output\n'; printf 'worker detail\n' >&2 ;;
    inspect)
        if [[ $3 == *org.nmr-provider-tools.operation* ]]; then cat "$PROBE_STATE.owner";
        else printf 'false 0\n'; fi ;;
    ps) if [[ -e $PROBE_STATE ]]; then printf '%s\n' "$identifier"; fi ;;
    rm) rm -- "$PROBE_STATE" ;;
    *) exit 99 ;;
esac
'''
            )

            probe_environment = os.environ | {
                "XDG_DATA_HOME": str(root / "data"),
                "NMR_SELECTED_DOCKER_ENDPOINT": "unix:///tmp/bundle-fixture.sock",
                "PROBE_STATE": str(root / "worker-state"),
                "GIT_DIR": "/untrusted-git-directory",
            }

            maintenance = extracted / "acquisition_tool/maintain_source.sh"

            offline_setup = subprocess.run(
                ["bash", str(maintenance), "setup-import", "--root", str(consumer), "--archive", str(archive_path)],
                env=probe_environment,
                capture_output=True,
                text=True,
                check=False,
                timeout=20,
            )

            self.assertEqual(0, offline_setup.returncode, offline_setup.stderr)
            self.assertIn("Setup record: ", offline_setup.stdout)

            operation_probe = subprocess.run(
                [
                    "bash",
                    str(maintenance),
                    "exec",
                    "--root",
                    str(consumer),
                    "--",
                    "bash",
                    "-c",
                    r'''set -euo pipefail
project=$1 worker=$2
bundle=${HUB_RELEASE_ROOT:?Run through the cold entrypoint}
root=/not-an-sdk-checkout
git() {
    [[ $# == 5 && $1 == -C && $2 == "$project" && $3 == rev-parse && $4 == --verify && $5 == HEAD ]]
    [[ ! -v GIT_DIR ]]
    printf 'a%.0s' {1..40}; printf '\n'
}
source "$bundle/tools/container_operation.sh"
operation_begin "$project" test extracted-bundle
engine=(bash "$worker")
operation_run untimed --network none fixture-image
''',
                    "bash",
                    str(consumer),
                    str(engine_fixture),
                ],
                env=probe_environment,
                cwd=consumer,
                capture_output=True,
                text=True,
                check=False,
                timeout=20,
            )

            self.assertEqual(0, operation_probe.returncode, msg=operation_probe.stderr)
            operation_runs = list((consumer / "tmp").glob("*_test"))

            self.assertEqual(1, len(operation_runs), msg=operation_probe.stderr)
            self.assertEqual("worker output\n", (operation_runs[0] / "logs/worker-1/stdout.log").read_text())
            self.assertEqual("worker detail\n", (operation_runs[0] / "logs/worker-1/stderr.log").read_text())
            self.assertEqual("success", json.loads((operation_runs[0] / "result.json").read_text())["outcome"])
            self.assertFalse((extracted / "tmp").exists())
            self.assertFalse((source / "tmp").exists())
            self.assertFalse((root / "worker-state").exists())
            provider_id = "a" * 64
            deployment = consumer / "deployment"

            (deployment / "inputs").mkdir(parents=True)
            (deployment / "logs").mkdir()
            (deployment / "inputs/rendered.json").write_text(json.dumps({"name": "selected-project", "services": {"provider": {}}}))
            (deployment / "logs/containers.before.ids").write_text(provider_id + "\n")

            (deployment / "logs/containers.before.jsonl.partial").write_text(
                json.dumps(
                    {
                        "id": provider_id,
                        "project": "selected-project",
                        "working_dir": str(consumer),
                        "service": "provider",
                        "running": True,
                    }
                )
                + "\n"
            )

            subprocess.run(
                [
                    sys.executable,
                    "-E",
                    "-S",
                    "-B",
                    "-m",
                    "hub.deployment_intent",
                    "down",
                    str(deployment),
                    "--root",
                    str(consumer),
                ],
                cwd=extracted,
                check=True,
                timeout=3,
            )

            self.assertEqual(f"stop\0{provider_id}\0".encode(), (deployment / "inputs/retirement.argv").read_bytes())
            command = [sys.executable, "-I", "-S", "-B", str(extracted / "hub/work.py"), "--root", str(consumer)]

            result = subprocess.run(
                [
                    *command,
                    "begin",
                    "--operation",
                    "build",
                    "--profile",
                    "provider",
                    "--engine",
                    "unix:///fixture.sock",
                    "--output",
                    "images.json",
                    "--revision",
                    "a" * 40,
                ],
                cwd=extracted,
                capture_output=True,
                text=True,
                check=True,
                timeout=3,
            )

            run = pathlib.Path(result.stdout.strip())

            self.assertEqual(consumer / "tmp", run.parent)
            self.assertFalse((extracted / "tmp").exists())

            probe = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    "-B",
                    "-c",
                    "import runpy,sys; owner=runpy.run_path(sys.argv[1]); "
                    "assert not any(name.startswith('provider_core') for name in sys.modules); "
                    "owner['require_settled_engine_runs'](owner['Path'](sys.argv[2]), sys.argv[3])",
                    str(extracted / "hub/work.py"),
                    str(consumer),
                    "unix:///fixture.sock",
                ],
                cwd=extracted,
                capture_output=True,
                text=True,
                check=False,
                timeout=3,
            )

            self.assertNotEqual(0, probe.returncode)
            self.assertIn(str(run), probe.stderr)
            self.assertIn("is unfinished", probe.stderr)

            engine_bin = root / "recovery-bin"

            engine_bin.mkdir()
            command_fixture = ROOT / "tests/repository/fixtures/recovery-command"

            for command_name in ("git", "docker"):
                (engine_bin / command_name).symlink_to(command_fixture)

            recovered = subprocess.run(
                [
                    "bash",
                    str(maintenance),
                    "exec",
                    "--root",
                    str(consumer),
                    "--",
                    "bash",
                    "-eu",
                    str(extracted / "tools/run_recovery.sh"),
                    str(consumer),
                    "unix:///fixture.sock",
                    run.name,
                ],
                env=probe_environment | {"PATH": str(engine_bin) + os.pathsep + os.environ["PATH"]},
                cwd=consumer,
                capture_output=True,
                text=True,
                check=False,
                timeout=20,
            )

            self.assertEqual(0, recovered.returncode, msg=recovered.stderr)
            abandoned_run = pathlib.Path(recovered.stdout.splitlines()[0])
            abandoned_result = json.loads((abandoned_run / "images.json").read_text())

            self.assertEqual("abandoned", abandoned_result["wrapper_state"])
            self.assertIsNone(abandoned_result["original_exit_status"])
            self.assertEqual("unknown", abandoned_result["original_effect_outcome"])

    def fixture(self, root):
        source = root / "source"

        for name in SOURCE_FILES:
            staged_source_path = source / "host" / name

            if name.startswith("acquisition_tool/"):
                staged_source_path = source / "packages/acquisition" / name

            staged_source_path.parent.mkdir(parents=True, exist_ok=True)
            staged_source_path.write_bytes((ROOT / staged_source_path.relative_to(source)).read_bytes())

        (source / "packages/acquisition/compose").mkdir(parents=True)

        (source / "packages/acquisition/compose/acquisition.yml").write_bytes(
            (ROOT / "packages/acquisition/compose/acquisition.yml").read_bytes()
        )

        for (source_name, _issued_name) in INSTALLER_SOURCES:
            staged_source_path = source / source_name

            staged_source_path.parent.mkdir(parents=True, exist_ok=True)
            staged_source_path.write_bytes((ROOT / source_name).read_bytes())

        (source / "requirements/container-tools.json").write_bytes((ROOT / "requirements/container-tools.json").read_bytes())
        installer = json.loads((source / "requirements/installer-release.json").read_text())
        payload = b"qualified installer fixture"

        (root / installer["name"]).write_bytes(payload)
        installer.update(size=len(payload), sha256=hashlib.sha256(payload).hexdigest())
        (source / "requirements/installer-release.json").write_text(json.dumps(installer))
        wheel = root / "provider_core-0.6.0-py3-none-any.whl"

        with zipfile.ZipFile(wheel, "w") as archive:
            for name in (*PROXY_FILES, "policy_defaults.py", "defaults.toml", "time_limits.py"):
                archive.writestr(
                    "provider_core/" + name,
                    (ROOT / "packages/provider-core/src/provider_core" / name).read_bytes()
                )

            archive.writestr(
                "provider_core/type_requirements.py",
                (ROOT / "packages/provider-core/src/provider_core/type_requirements.py").read_bytes(),
            )

            archive.writestr(
                "provider_core/_type_requirements.py",
                (ROOT / "packages/type-requirements/src/type_requirements.py").read_bytes(),
            )

        identity = root / "linux_idmap-0.3.0-py3-none-any.whl"

        with zipfile.ZipFile(identity, "w") as archive:
            archive.writestr("linux_idmap/__init__.py", "# qualified identity\n")

        pin = root / "bootstrap-checked.json"

        pin.write_text(
            json.dumps(
                {
                    "artifact_entries": [
                        {
                            "filename": identity.name,
                            "sha256": hashlib.sha256(identity.read_bytes()).hexdigest(),
                        }
                    ]
                }
            )
        )

        return (source, wheel, identity, pin)

    def build(self, root, output, source, wheel, pin):
        return build(
            wheel_pool=root,
            archive_path=output,
            repository_root=source,
            core_wheel=wheel,
            bootstrap_selection=pin,
            source_revision="a" * 40,
        )

    def test_changed_container_tool_never_reaches_a_bundle(self) -> None:
        """Reject local drift before it can become a trusted host release."""

        for member_name in ("host/tools/inference_native.sh", "host/tools/docker_client.sh"):
            with self.subTest(member_name=member_name), tempfile.TemporaryDirectory() as fixture_directory:
                fixture_root = pathlib.Path(fixture_directory)
                (source_tree, core_wheel, _identity, bootstrap_pin) = self.fixture(fixture_root)
                archive_path = fixture_root / "bundle.tar.gz"
                container_tool = source_tree / member_name
                expected_sha256 = hashlib.sha256(container_tool.read_bytes()).hexdigest()
                changed_script = b"exit 0\n"

                container_tool.write_bytes(changed_script)

                with self.assertRaises(ValueError) as mismatch:
                    self.build(fixture_root, archive_path, source_tree, core_wheel, bootstrap_pin)

                self.assertIn(member_name, str(mismatch.exception))
                self.assertIn(expected_sha256, str(mismatch.exception))
                self.assertIn(hashlib.sha256(changed_script).hexdigest(), str(mismatch.exception))
                self.assertFalse(archive_path.exists())

    def test_rebuild_has_identical_bytes_and_normalized_source_provenance(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            (source, wheel, identity, pin) = self.fixture(root)
            (first, second) = (root / "first.tar.gz", root / "second.tar.gz")
            record = self.build(root, first, source, wheel, pin)

            self.assertEqual(record, self.build(root, second, source, wheel, pin))
            self.assertEqual(first.read_bytes(), second.read_bytes())

            expected = (
                {"compose/acquisition.yml", "acquisition-manifest.json", "bootstrap-files.json"}
                | set(SOURCE_FILES)
                | {
                    ("provider_core/" + name)
                    for name in PROXY_FILES
                }
                | {"linux_idmap/__init__.py"}
            )

            expected.update({"provider_core/type_requirements.py", "provider_core/_type_requirements.py"})
            expected.update({"provider_core/policy_defaults.py", "provider_core/defaults.toml"})
            expected.add("provider_core/time_limits.py")
            installer = json.loads((source / "requirements/installer-release.json").read_text())

            expected.update(issued_name for (_source_name, issued_name) in INSTALLER_SOURCES)
            expected.add("acquisition_tool/installer/wheels/" + installer["name"])

            with tarfile.open(first, "r:gz") as archive:
                self.assertEqual(expected, set(archive.getnames()))

                self.assertEqual(
                    (ROOT / "host/tools/container_operation.sh").read_bytes(),
                    archive.extractfile("tools/container_operation.sh").read(),
                )

                self.assertNotIn("operations/docker/sdk_operation.sh", archive.getnames())
                self.assertNotIn("acquisition_tool/validation/upstream/container_ids.sh", archive.getnames())
                manifest = json.load(archive.extractfile("acquisition-manifest.json"))

                self.assertEqual("0.6.0", manifest["release_version"])
                self.assertEqual("a" * 40, manifest["source_revision"])
                self.assertEqual(expected - {"acquisition-manifest.json"}, set(manifest["payload_files"]))
                self.assertEqual(record["dependency_inputs"], manifest["dependency_inputs"])

                for member in archive.getmembers():
                    self.assertTrue(member.isfile())

                    self.assertEqual(
                        (0, 0, "", "", 0o644, 315532800),
                        (member.uid, member.gid, member.uname, member.gname, member.mode, member.mtime),
                    )

                    archive_member_bytes = archive.extractfile(member).read()

                    self.assertEqual(
                        {
                            "sha256": hashlib.sha256(archive_member_bytes).hexdigest(),
                            "size": len(archive_member_bytes),
                            "mode": 0o644,
                        },
                        record["source_files"][member.name],
                    )

            self.assertEqual(
                {
                    identity.name: hashlib.sha256(identity.read_bytes()).hexdigest(),
                    installer["name"]: installer["sha256"],
                },
                record["dependency_inputs"],
            )

    def test_bundled_entrypoints_run_without_the_installed_sdk(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            (source, wheel, _identity, pin) = self.fixture(root)
            archive_path = root / "bundle.tar.gz"

            self.build(root, archive_path, source, wheel, pin)
            extracted = root / "extracted"

            extracted.mkdir()

            with tarfile.open(archive_path) as archive:
                archive.extractall(extracted, filter="data")

            completed_process = subprocess.run(
                [
                    sys.executable,  # Use this contained interpreter
                    "-I",  # Ignore host Python configuration
                    "-S",  # Exclude installed SDK and dependency packages
                    "-B",  # Leave extracted sources unchanged
                    "-c",  # Launch the extracted package with no checkout path
                    "import os, pathlib, sys; root=pathlib.Path(sys.argv.pop(1)); "
                    "assert 'PROVIDER_CORE_IN_CONTAINER' not in os.environ; "
                    "sys.path.insert(0, str(root)); from provider_core import bound_http_proxy; "
                    "assert all(pathlib.Path(module.__file__).is_relative_to(root) "
                    "for name,module in sys.modules.items() if name.startswith('provider_core')); "
                    "bound_http_proxy.main()",
                    str(extracted),  # Select the cold bundle's regular package
                    "--help",  # Import the CLI without opening sockets
                ],
                cwd=extracted,
                env={},
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )

            self.assertEqual(0, completed_process.returncode, msg=completed_process.stderr)
            self.assertIn("--relay-socket", completed_process.stdout)

            resolver_help = subprocess.run(
                [
                    sys.executable,  # Use this contained interpreter
                    "-I",  # Ignore host Python configuration
                    "-S",  # Exclude installed site packages
                    "-B",  # Leave extracted sources unchanged
                    str(extracted / "acquisition_tool/dns.py"),  # Use the issued resolver entrypoint
                    "--help",  # Load the resolver code without capturing host settings
                ],
                cwd=extracted,
                capture_output=True,
                text=True,
                check=True,
                timeout=10,
            )

            self.assertIn("--interface", resolver_help.stdout)

            setup_help = subprocess.run(
                [
                    "bash",  # Run the issued maintenance launcher
                    str(extracted / "acquisition_tool/maintain_source.sh"),  # Use the extracted source package
                    "setup",  # Select cold setup
                    "--help",  # Import the downloader without starting a transfer
                ],
                cwd=extracted,
                capture_output=True,
                text=True,
                check=True,
                timeout=10,
            )

            self.assertIn("--root", setup_help.stdout)

    def test_legacy_proxy_without_type_helpers_keeps_its_wheel_bytes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            (source, wheel, _identity, pin) = self.fixture(root)
            legacy_wheel = root / "legacy" / wheel.name
            legacy_proxy = b'"""Legacy proxy fixture without type helper imports."""\n'
            helper_members = {"provider_core/type_requirements.py", "provider_core/_type_requirements.py"}

            legacy_wheel.parent.mkdir()

            with zipfile.ZipFile(wheel) as current, zipfile.ZipFile(legacy_wheel, "w") as legacy:
                for member in current.namelist():
                    if member in helper_members:
                        continue

                    payload = legacy_proxy if member == "provider_core/bound_http_proxy.py" else current.read(member)

                    legacy.writestr(member, payload)

            output = root / "legacy.tar.gz"

            self.build(root, output, source, legacy_wheel, pin)

            with tarfile.open(output) as archive:
                self.assertEqual(legacy_proxy, archive.extractfile("provider_core/bound_http_proxy.py").read())
                self.assertTrue(helper_members.isdisjoint(archive.getnames()))

    def test_missing_proxy_dependencies_never_publish_bundle(self):
        dependency_groups = (
            ("type_requirements.py", "_type_requirements.py"),
            ("policy_defaults.py", "defaults.toml"),
            ("time_limits.py",),
        )

        missing_selections = (
            {
                ("provider_core/" + member)
                for member in missing
            }
            for group in dependency_groups
            for missing_count in range(1, len(group) + 1)
            for missing in combinations(group, missing_count)
        )

        for missing_helpers in missing_selections:
            with self.subTest(missing_helpers=missing_helpers), tempfile.TemporaryDirectory() as temporary:
                root = pathlib.Path(temporary)
                (source, wheel, _identity, pin) = self.fixture(root)
                incomplete_wheel = root / "incomplete" / wheel.name

                incomplete_wheel.parent.mkdir()

                with zipfile.ZipFile(wheel) as current, zipfile.ZipFile(incomplete_wheel, "w") as incomplete:
                    for member in current.namelist():
                        if member not in missing_helpers:
                            incomplete.writestr(member, current.read(member))

                output = root / "incomplete.tar.gz"

                with self.assertRaises(ValueError):
                    self.build(root, output, source, incomplete_wheel, pin)

                self.assertFalse(output.exists())

    def test_missing_owner_source_or_changed_identity_wheel_never_publishes_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            (source, wheel, identity, pin) = self.fixture(root)
            output = root / "bundle.tar.gz"

            (source / "packages/acquisition" / "acquisition_tool/owner.sh").unlink()

            with self.assertRaises(FileNotFoundError):
                self.build(root, output, source, wheel, pin)

            self.assertFalse(output.exists())
            (source / "packages/acquisition" / "acquisition_tool/owner.sh").write_text("# restored\n")
            identity.write_bytes(b"changed dependency")

            with self.assertRaisesRegex(ValueError, r"captured SHA-256 .* differs from locked acquisition SHA-256"):
                self.build(root, output, source, wheel, pin)

            self.assertFalse(output.exists())
            self.assertEqual([], list(root.glob("*.part")))

    def test_missing_bootstrap_wheel_never_publishes_archive(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            (source, wheel, _identity, pin) = self.fixture(root)

            (root / "linux_idmap-0.3.0-py3-none-any.whl").unlink()
            output = root / "bundle.tar.gz"

            with self.assertRaises(FileNotFoundError):
                self.build(root, output, source, wheel, pin)

            self.assertFalse(output.exists())
            self.assertEqual([], list(root.glob("*.part")))

    def test_dependency_payload_addition_needs_no_consumer_inventory_edit(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            (source, wheel, identity, pin) = self.fixture(root)

            with zipfile.ZipFile(identity, "a") as dependency:
                dependency.writestr("linux_idmap/ordinary_new_module.py", b"VALUE = 1\n")

            bootstrap_selection = json.loads(pin.read_text())
            (identity_artifact,) = bootstrap_selection["artifact_entries"]

            self.assertEqual(identity.name, identity_artifact["filename"])
            identity_artifact["sha256"] = hashlib.sha256(identity.read_bytes()).hexdigest()

            pin.write_text(json.dumps(bootstrap_selection))

            archive_path = root / "bundle.tar.gz"

            self.build(root, archive_path, source, wheel, pin)
            extracted = root / "extracted"

            extracted.mkdir()

            with tarfile.open(archive_path) as archive:
                archive.extractall(extracted, filter="data")

            manifest = verify(extracted)

            self.assertIn("linux_idmap/ordinary_new_module.py", manifest["payload_files"])
