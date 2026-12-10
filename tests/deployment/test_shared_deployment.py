"""The two shared services have independent ownership and lifecycle."""

from provider_core.container_guard import require_container

require_container()

import importlib.util
from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import replace
import io
import json
import os
import tempfile
import unittest
import pathlib
from unittest.mock import patch
from provider_core.shared_grants import shared_grants
from nmr_diagnostics import DiagnosticError, Sensitivity, sensitivity, snapshot
from provider_core.adapters.nmr.v1.attempt_request import fail_body
from provider_core.attempt_record import TerminalOperation, acknowledge_start
from provider_core.delivery_store import DeliveryOutcome, DeliveryQueue, QueueLimits
from provider_core.diagnostic_reporting import AttemptDiagnostic, ReportingSettings
from provider_core.response_json import ResponseRejected
from provider_core.provider_proxy import ServiceRefused
from tests.fakes.attempt_store import admission, record

specification = importlib.util.spec_from_file_location(
    "shared_deployment",
    "/opt/provider-tools/delivery_deployment.py"
)

deployment = importlib.util.module_from_spec(specification)

specification.loader.exec_module(deployment)


class InstalledDiagnosticDeliveryTests(unittest.TestCase):
    """The installed receiver checks source-tree consistency before durable admission."""

    def test_source_diagnostic_roundtrips_durably_and_rejects_sibling_origin(self) -> None:
        acknowledged = acknowledge_start(record(), admission())

        with sensitivity(Sensitivity.INPUT, independent=True):
            selected_points = 128
            diagnostic = snapshot(DiagnosticError(t"Cannot read the selected spectrum: {selected_points=}."))

        bound = AttemptDiagnostic(acknowledged, diagnostic, reporting=ReportingSettings())
        graph = bound.job_diagnostic(acknowledged)
        source = graph["nodes"][0]
        public = deepcopy(source)

        public.update(
            origin="a" * 32,
            occurrence="b" * 32,
            message=["Cannot prepare the selected inputs."],
            children=[1, 2]
        )

        sibling = deepcopy(source)

        sibling.update(origin="c" * 32, occurrence="d" * 32, message=["A separate source was inspected."])
        graph["nodes"] = [public, source, sibling]

        self.assertIsNotNone(source["origin"])
        self.assertNotEqual(public["origin"], source["origin"])
        part = next(part for part in source["message"] if isinstance(part, dict) and (part["category"] == "input"))

        self.assertEqual(source["origin"], part["origin"])
        self.assertEqual(128, part["value"])

        body = fail_body(
            acknowledged.admission.execution_attempt_ref,
            "input_rejected",
            "Cannot read the selected spectrum: selected_points=128.",
            failure_diagnostic=graph,
        )

        outcome = DeliveryOutcome(
            acknowledged.start.scope.api_origin,
            acknowledged.start.scope.provider_ref,
            acknowledged.start.input.job_ref,
            acknowledged.admission.execution_attempt_ref,
            TerminalOperation.FAIL,
            body,
        )

        limits = QueueLimits(2, 16384, 4, 32768)

        with tempfile.TemporaryDirectory() as directory:
            queue = DeliveryQueue(pathlib.Path(directory), limits=limits)

            try:
                queue.enqueue(outcome)
                self.assertEqual(body, queue.next_pending(outcome.api_origin, outcome.provider_ref).body)
                invalid = json.loads(body)
                invalid["failure_diagnostic"]["nodes"][1]["message"] = deepcopy(source["message"])

                source_part = next(
                    part
                    for part in invalid["failure_diagnostic"]["nodes"][1]["message"]
                    if isinstance(part, dict) and (part["category"] == "input")
                )

                source_part["origin"] = sibling["origin"]

                with self.assertRaises(ResponseRejected):
                    replace(outcome, body=json.dumps(invalid).encode())

                self.assertEqual(1, len(queue.inventory(outcome.api_origin, outcome.provider_ref)))
            finally:
                queue.close()

            reopened = DeliveryQueue(pathlib.Path(directory), limits=limits)

            try:
                self.assertEqual(body, reopened.next_pending(outcome.api_origin, outcome.provider_ref).body)
            finally:
                reopened.close()


class SharedDeploymentTests(unittest.TestCase):
    def _shared_inputs(
        self,
        *,
        temporary_root: str | pathlib.Path,
        interface_name: str,
        resolver_contents: str,
    ) -> tuple[pathlib.Path, pathlib.Path, int, int, int]:
        settings_path = pathlib.Path(temporary_root) / "settings.toml"
        resolver_path = pathlib.Path(temporary_root) / "captured-resolv.conf"
        (uid, gid) = (os.geteuid(), os.getegid())
        proxy_uid = uid + 1

        settings_path.write_text(
            f'[deployment]\n'
            f'project = "joint"\n'
            f'uid = {uid}\n'
            f'proxy_uid = {proxy_uid}\n'
            f'gid = {gid}\n'
            f'request_seconds = 10\n'
            f'[proxy]\n'
            f'interface = "{interface_name}"\n'
            f'max_connections = 32\n'
            f'log_level = "INFO"\n'
            f'health_timeout_seconds = 8\n'
            f'health_interval_seconds = 17\n'
            f'[proxy.destinations."api.example:443"]\n'
            f'connect_address = "127.0.0.1"\n'
            f'ca_file = "/synthetic/shared-ca.pem"\n'
            f'[proxy.destinations."models.example:443"]\n'
            f'[proxy.destinations."second-api.example:443"]\n'
            f'ca_file = "/synthetic/shared-ca.pem"\n'
            f'[outbox]\n'
            f'provider_items = 8\n'
            f'provider_bytes = 8192\n'
            f'total_items = 32\n'
            f'total_bytes = 32768\n'
            f'retry_initial_seconds = 1\n'
            f'retry_max_seconds = 30\n'
            f'log_level = "INFO"\n'
        )

        settings_path.chmod(0o600)
        resolver_path.write_text(resolver_contents)

        return (settings_path, resolver_path, uid, gid, proxy_uid)

    def test_render_separates_proxy_owner_and_stable_socket_from_outbox(self) -> None:
        """Resolver policy stays on the host-networked proxy and existing grants remain intact."""

        with tempfile.TemporaryDirectory() as directory:
            (settings_path, resolver_path, uid, gid, proxy_uid) = self._shared_inputs(
                temporary_root=directory,
                interface_name="system",
                resolver_contents=("nameserver 192.0.2.53\n"
                    "nameserver 127.0.0.53\n"
                    "nameserver 192.0.2.53\n"),
            )

            plan = deployment.render_shared(
                definition_path=settings_path,
                settings_source=settings_path,
                image="sha256:" + "a" * 64,
                resolver_file=resolver_path,
            )

            grants = shared_grants(settings_path)
            (proxy, outbox) = (plan["proxy"]["services"]["proxy"], plan["outbox"]["services"]["delivery"])

            self.assertEqual(proxy["user"], f"{proxy_uid}:{gid}")
            self.assertEqual(outbox["user"], f"{uid}:{gid}")
            self.assertEqual("host", proxy["network_mode"])
            self.assertEqual(["192.0.2.53", "127.0.0.53"], proxy["dns"])
            self.assertNotIn("networks", plan["proxy"])
            self.assertNotIn("cap_add", proxy)
            self.assertEqual(128, proxy["pids_limit"])
            self.assertEqual("512m", proxy["mem_limit"])
            self.assertNotIn("--mode", proxy["command"])
            self.assertNotIn("--interface", proxy["command"])

            self.assertEqual(
                {(directory, "/settings"), ("/synthetic/shared-ca.pem", "/synthetic/shared-ca.pem")},
                {
                    (mount["source"], mount["target"])
                    for mount in proxy["volumes"]
                    if mount["type"] == "bind"
                },
            )

            self.assertTrue(all(mount["read_only"] for mount in proxy["volumes"] if mount["type"] == "bind"))
            self.assertEqual(3, len(proxy["volumes"]))
            self.assertNotIn(str(resolver_path), {mount.get("source") for mount in proxy["volumes"]})
            self.assertNotIn("dns", outbox)

            self.assertNotIn(
                str(resolver_path),
                {
                    mount.get("source")
                    for mount in outbox.get("volumes", [])
                },
            )

            health = proxy["healthcheck"]

            self.assertEqual(
                [
                    "CMD",
                    deployment.CORE_PYTHON,
                    "-I",
                    "-B",
                    "-m",
                    "provider_core.provider_proxy",
                    "health",
                    "--socket",
                    "/route/proxy.sock",
                    "--live-config",
                    "/settings/settings.toml",
                    "--status-directory",
                    "/run",
                ],
                health["test"],
            )

            self.assertEqual("17s", health["interval"])
            self.assertEqual("13s", health["timeout"])
            self.assertNotIn("--timeout", health["test"])
            self.assertNotIn("--authority", health["test"])

            self.assertEqual(
                {"external": True, "name": "joint-proxy-socket"},
                plan["outbox"]["volumes"]["joint-proxy-socket"]
            )

            self.assertEqual({"name": "joint-proxy-socket"}, plan["proxy"]["volumes"]["joint-proxy-socket"])
            self.assertTrue(next(volume for volume in proxy["volumes"] if volume["target"] == "/settings")["read_only"])

            self.assertEqual(
                next(
                    volume["source"]
                    for volume in outbox["volumes"]
                    if volume["target"] == "/settings"
                ),
                directory
            )

            self.assertEqual(proxy["command"][proxy["command"].index("--socket-group-id") + 1], str(gid))
            self.assertNotIn("proxy", outbox["depends_on"])
            self.assertEqual("joint-proxy-socket", grants.proxy_volume)
            self.assertEqual("joint-outbox-socket", grants.outbox_volume)
            self.assertEqual("/run/nmr-api-proxy/proxy.sock", str(grants.proxy_socket))

            self.assertEqual(
                "/run/nmr-api-outbox/http.sock",
                str(grants.endpoint("https://api.example", "provider:test").socket_path),
            )

            self.assertEqual([str(gid)], grants.compose()["group_add"])

            self.assertTrue(
                all(
                    (mount["read_only"] and mount["volume"]["nocopy"])
                    for mount in grants.compose()["mounts"]
                )
            )

            settings_path.write_text(
                settings_path.read_text().replace(f"proxy_uid = {proxy_uid}", f"proxy_uid = {uid}")
            )

            with self.assertRaises(deployment.DeliveryDeploymentRejected) as rejected:
                deployment.render_shared(
                    definition_path=settings_path,
                    settings_source=settings_path,
                    image="sha256:" + "a" * 64,
                    resolver_file=resolver_path,
                )

            self.assertIs(type(rejected.exception.__cause__), ValueError)

    def test_render_shared_refuses_resolver_without_usable_ipv4_for_interface(self) -> None:
        """Only system routing may use loopback DNS, and every route needs IPv4."""

        for (interface, resolver_contents) in (
            ("system", ""),
            ("system", "nameserver invalid\n"),
            ("system", "nameserver 2001:db8::53\n"),
            ("wlp10s0", "nameserver 127.0.0.53\n"),
        ):
            with (
                self.subTest(interface=interface, resolver=resolver_contents),
                tempfile.TemporaryDirectory() as directory,
            ):
                (settings_path, resolver_path, _uid, _gid, _proxy_uid) = self._shared_inputs(
                    temporary_root=directory,
                    interface_name=interface,
                    resolver_contents=resolver_contents,
                )

                with self.assertRaises(deployment.DeliveryDeploymentRejected):
                    deployment.render_shared(
                        definition_path=settings_path,
                        settings_source=settings_path,
                        image="sha256:" + "a" * 64,
                        resolver_file=resolver_path,
                    )

    def test_render_shared_cli_requires_a_captured_resolver_file(self) -> None:
        """The shared renderer never falls back to Docker's injected resolver."""
        original_argv = deployment.sys.argv

        deployment.sys.argv = [
            "delivery_deployment.py",
            "render-shared",
            "--definition",
            "/synthetic/settings.toml",
            "--source",
            "/synthetic/settings.toml",
            "--image",
            "sha256:" + "a" * 64,
        ]

        try:
            with self.assertRaises(SystemExit) as refusal:
                deployment.main()
        finally:
            deployment.sys.argv = original_argv

        self.assertEqual(2, refusal.exception.code)

    def test_shared_interface_cli_admits_route_without_dns_or_rendering(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            (settings_path, resolver_path, *_) = self._shared_inputs(
                temporary_root=directory,
                interface_name="system",
                resolver_contents="nameserver 192.0.2.53\n",
            )

            resolver_path.unlink()
            settings = settings_path.read_text()

            arguments = [
                "delivery_deployment.py",
                "shared-interface",
                "--definition",
                str(settings_path),
            ]

            output = io.StringIO()

            with (
                patch.object(deployment.sys, "argv", arguments),
                redirect_stdout(output),
            ):
                deployment.main()

                self.assertEqual("system\n", output.getvalue())

                for interface_field in ("", "interface = 4\n", 'interface = "bad interface"\n'):
                    with self.subTest(interface_field=interface_field):
                        settings_path.write_text(settings.replace('interface = "system"\n', interface_field))
                        output.seek(0)
                        output.truncate()

                        with self.assertRaisesRegex(ServiceRefused, "proxy.interface"):
                            deployment.main()

                        self.assertEqual("", output.getvalue())

    def test_shared_project_cli_reads_project_identity_without_proxy_or_dns_policy(self) -> None:
        """Held-queue inspection needs only the project identity from operator settings."""

        with tempfile.TemporaryDirectory() as directory:
            definition_path = pathlib.Path(directory) / "settings.toml"

            definition_path.write_text('[deployment]\n'
                'project = "joint"\n')

            original_argv = deployment.sys.argv
            original_print = getattr(deployment, "print", None)

            deployment.sys.argv = [
                "delivery_deployment.py",
                "shared-project",
                "--definition",
                str(definition_path),
            ]

            output = []
            deployment.print = output.append

            try:
                deployment.main()
            finally:
                deployment.sys.argv = original_argv

                if original_print is None:
                    del deployment.print
                else:
                    deployment.print = original_print

        self.assertEqual(["joint"], output)
