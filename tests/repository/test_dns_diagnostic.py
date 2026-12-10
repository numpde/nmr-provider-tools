"""DNS diagnosis preserves wire facts, privacy and uncertainty across failure classes."""

from __future__ import annotations

import base64
import io
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from textwrap import dedent
from contextlib import redirect_stdout
from unittest.mock import patch

from tools.container_guard import require_container

from operations.delivery.diagnose_dns import capture_statistics, origin_authority, ownership_covers, summarize
from operations.delivery.dns_evidence import Evidence, ipv4_datagram, pcap_records
from operations.delivery.dns_probe import socket_rows, start_ticks, stop_observer
from operations.delivery import diagnose_dns


require_container()

TARGET = "api.example.invalid"
RESOLVER = "192.0.2.53"
CLIENT = "192.0.2.10"
FLOW = (CLIENT, 40000, RESOLVER, 53)


def encode_dns_name(name: str) -> bytes:
    return b"".join((bytes([len(label)]) + label.encode()) for label in name.split(".")) + b"\0"


def ipv4_query(name: str, transaction: int) -> bytes:
    return struct.pack("!HHHHHH", transaction, 0x100, 1, 0, 0, 0) + encode_dns_name(name) + struct.pack("!HH", 1, 1)


def ip_packet(payload: bytes, source: str, destination: str, protocol: int = 17, flags: int = 0) -> bytes:
    return (
        struct.pack(
            "!BBHHHBBH4s4s",
            0x45,
            0,
            20 + len(payload),
            1,
            flags,
            64,
            protocol,
            0,
            socket.inet_aton(source),
            socket.inet_aton(destination),
        )
        + payload
    )


def udp(payload: bytes, *, reply: bool = False, port: int = 40000, flags: int = 0) -> bytes:
    (source, destination) = (RESOLVER, CLIENT) if reply else (CLIENT, RESOLVER)
    ports = (53, port) if reply else (port, 53)

    return ip_packet(struct.pack("!HHHH", *ports, len(payload) + 8, 0) + payload, source, destination, flags=flags)


def response(query: bytes, *, alias: str | None = None) -> bytes:
    data = encode_dns_name(alias) if alias else socket.inet_aton("203.0.113.10")

    return (
        query[:2]
        + struct.pack("!HHHHH", 0x8180, 1, 1, 0, 0)
        + query[12:]
        + b"\xc0\x0c"
        + struct.pack("!HHIH", 5 if alias else 1, 1, 30, len(data))
        + data
    )


def capture(packet: bytes, *, linktype: int = 1, original_extra: int = 0) -> bytes:
    frame = bytes(12) + b"\x08\x00" + packet

    return (
        struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, linktype)
        + struct.pack("<IIII", 1, 0, len(frame), len(frame) + original_extra)
        + frame
    )


def owned(when: int, *, inode: str = "123", ticks: int = 10, raced: bool = False) -> dict:
    return {
        "kind": "ownership",
        "utc_ns": when,
        "sample_started_ns": when - 1,
        "pid": 7,
        "start_ticks": ticks,
        "raced": raced,
        "sockets": [{"inode": inode, "flow": list(FLOW)}],
    }


class DnsEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # The live controller imports this decoder from its authenticated host
        # bundle. The offline repository checker admits the same source owner.
        source = Path(__file__).resolve().parents[2] / "packages/provider-core/src"

        cls.enterClassContext(patch.object(sys, "path", [str(source), *sys.path]))

    def setUp(self) -> None:
        self.output = io.StringIO()
        self.evidence = Evidence(TARGET, {RESOLVER}, self.output)
        self.query = ipv4_query(TARGET, 1)

    def records(self) -> list[dict]:
        return [json.loads(line) for line in self.output.getvalue().splitlines()]

    def test_retransmission_and_late_reply_preserve_one_exchange(self) -> None:
        self.evidence.packet(1_000_000_000, udp(self.query))
        self.evidence.packet(2_500_000_000, udp(self.query))
        self.evidence.packet(4_500_000_000, udp(response(self.query), reply=True))
        self.assertEqual(1, len(self.evidence.exchanges))
        self.assertEqual([1_000_000_000, 2_500_000_000], self.evidence.exchanges[0].sends)
        self.assertEqual(30, self.records()[-1]["answers"][0]["ttl"])
        self.assertTrue(self.records()[-1]["valid"])

    def test_unrelated_port_reuse_cannot_disclose_another_question(self) -> None:
        self.evidence.packet(1, udp(self.query))
        other = ipv4_query("private-name.invalid", 2)

        self.evidence.packet(2, udp(other))
        self.evidence.packet(3, udp(response(other), reply=True))
        self.assertEqual(2, len(self.records()))
        self.assertFalse(self.records()[-1]["valid"])
        self.assertNotIn("private-name", self.output.getvalue())
        self.assertNotIn(base64.b64encode(other).decode(), self.output.getvalue())
        self.assertNotIn(base64.b64encode(response(other)).decode(), self.output.getvalue())

    def test_reused_port_reply_cannot_reclassify_an_earlier_success(self) -> None:
        self.evidence.packet(1_000_000_000, udp(self.query))
        self.evidence.packet(1_001_000_000, udp(response(self.query), reply=True))
        other = ipv4_query("private-name.invalid", 2)

        self.evidence.packet(180_000_000_000, udp(other))
        self.evidence.packet(180_001_000_000, udp(response(other), reply=True))
        self.assertEqual([1_001_000_000], self.evidence.exchanges[0].replies)

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "dns.jsonl"

            path.write_text(self.output.getvalue())
            report = summarize(path, [], capture_complete=True, gaps=set(), observed_until_ns=190_000_000_000)

        observations = report["dns_observations"]

        self.assertEqual(1, observations["reply_observed"])
        self.assertEqual(0, observations["invalid_reply"])
        self.assertEqual(0, observations["late_reply"])
        self.assertEqual(1, observations["unmatched_reply_candidates"])

    def test_malformed_response_is_retained_by_target_flow(self) -> None:
        for payload in (b"", b"\x00\x09bad", response(self.query)[:-1]):
            with self.subTest(payload=payload):
                self.evidence.packet(1, udp(self.query))
                self.evidence.packet(2, udp(payload, reply=True))
                self.assertFalse(self.records()[-1]["valid"])
                self.assertEqual(hashlib.sha256(payload).hexdigest(), self.records()[-1]["wire_sha256"])
                self.assertEqual(len(payload), self.records()[-1]["wire_bytes"])

    def test_reply_after_the_old_retention_limit_is_late_not_absent(self) -> None:
        self.evidence.packet(1_000_000_000, udp(self.query))
        self.evidence.packet(65_000_000_000, udp(response(self.query), reply=True))

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "dns.jsonl"

            path.write_text(self.output.getvalue())
            report = summarize(path, [], capture_complete=True, gaps=set(), observed_until_ns=70_000_000_000)

            self.assertEqual(1, report["dns_observations"]["late_reply"])
            self.assertEqual(0, report["dns_observations"]["host_no_reply_unattributed"])

    def test_valid_target_reply_does_not_persist_unrelated_additional_names(self) -> None:
        payload = bytearray(response(self.query))
        payload[10:12] = struct.pack("!H", 1)

        payload.extend(
            encode_dns_name("private-name.invalid")
            + struct.pack("!HHIH", 1, 1, 30, 4)
            + socket.inet_aton("203.0.113.99")
        )

        self.evidence.packet(1, udp(self.query))
        self.evidence.packet(2, udp(bytes(payload), reply=True))
        self.assertTrue(self.records()[-1]["valid"])
        self.assertNotIn("private-name", self.output.getvalue())
        self.assertNotIn("203.0.113.99", self.output.getvalue())
        self.assertNotIn(base64.b64encode(payload).decode(), self.output.getvalue())

    def test_observer_samples_its_own_actual_udp_socket(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as channel:
            channel.connect(("127.0.0.1", 53))
            samples = socket_rows(os.getpid(), start_ticks(os.getpid()), {"127.0.0.1"})
            flow = [*channel.getsockname(), "127.0.0.1", 53]

            self.assertTrue(
                any(
                    (row["flow"] == flow)
                    for row in samples[0]["sockets"]
                ),
                f"{samples=} should include {flow=}"
            )

    def test_retirement_refuses_another_identity_and_joins_only_its_helper(self) -> None:
        token = "private-fixture-token"
        child = subprocess.Popen([sys.executable, "-I", "-B", "-c", "import time;time.sleep(30)", "observe", token])

        try:
            ticks = start_ticks(child.pid)

            stop_observer(child.pid, ticks + 1, token)
            self.assertIsNone(child.poll())

            with self.assertRaises(ValueError):
                stop_observer(child.pid, ticks, "another-invocation")

            self.assertIsNone(child.poll())
            stop_observer(child.pid, ticks, token)
            child.wait(timeout=2)
        finally:
            if child.poll() is None:
                child.kill()

            child.wait()

    def test_coordinator_interrupt_joins_children_before_confirming_retirement(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)

            (root / "logs").mkdir()
            engine = root / "engine.py"

            # A private exec-port fixture forwards only the Python role used by
            # finish(); no engine, production namespace or route is contacted.
            engine.write_text(
                dedent("""
                import os
                import sys

                arguments = sys.argv[1:]
                python_position = arguments.index("/usr/local/bin/python")
                os.execv(sys.executable, [sys.executable, *arguments[python_position + 1:]])
                """)
            )

            experiment = diagnose_dns.Experiment(
                [sys.executable, "-I", "-B", str(engine)],
                root,
                {"proxy_user": "1000:1000", "proxy_id": "private-fixture"},
                root / "unused.toml",
            )

            receipt = root / "logs/probe-0.retired"

            primary_code = dedent(r"""
                import pathlib
                import signal
                import sys
                import time

                def stop(*_):
                    pathlib.Path(sys.argv[1]).write_text("retired\n")
                    sys.exit(0)

                signal.signal(signal.SIGTERM, stop)
                print("ready", flush=True)
                time.sleep(30)
                """)

            capture_code = dedent(r"""
                import signal
                import sys
                import time

                def stop(*_):
                    print("0 packets captured\n0 packets dropped by kernel", file=sys.stderr, flush=True)
                    sys.exit(0)

                signal.signal(signal.SIGINT, stop)
                print("ready", flush=True)
                time.sleep(30)
                """)

            children = []

            try:
                primary = subprocess.Popen(
                    [sys.executable, "-I", "-B", "-c", primary_code, str(receipt)],
                    stdout=subprocess.PIPE,
                    text=True,
                    start_new_session=True,
                )

                children.append(primary)
                self.assertEqual("ready\n", primary.stdout.readline())

                observer = subprocess.Popen(
                    [
                        sys.executable,
                        "-I",
                        "-B",
                        "-c",
                        "import time;print('ready',flush=True);time.sleep(30)",
                        "observe",
                        "fixture-token",
                    ],
                    stdout=subprocess.PIPE,
                    text=True,
                )

                children.append(observer)
                self.assertEqual("ready\n", observer.stdout.readline())

                capture_process = subprocess.Popen(
                    [sys.executable, "-I", "-B", "-c", capture_code],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE
                )

                children.append(capture_process)
                self.assertEqual(b"ready\n", capture_process.stdout.readline())
                experiment.primary = primary
                experiment.primary_receipts = [receipt]
                experiment.observer = observer

                experiment.observer_ready = {
                    "pid": observer.pid,
                    "start_ticks": start_ticks(observer.pid),
                    "token": "fixture-token",
                }

                experiment.capture = capture_process

                experiment.launch_thread(experiment.stderr_records)
                experiment.stopping.set()
                experiment.finish()
                self.assertTrue(experiment.retired, f"{experiment.errors=} should permit confirmed child retirement")
                self.assertTrue(all((child.poll() is not None) for child in children))
                self.assertEqual(b"retired\n", receipt.read_bytes())
                self.assertTrue(json.loads((root / "logs/capture.json").read_text())["complete"])
            finally:
                for child in children:
                    if child.poll() is None:
                        child.kill()

                    child.wait()

                    if child.stdout:
                        child.stdout.close()

                    if child.stderr:
                        child.stderr.close()

    def test_cname_followup_is_target_related_without_another_inventory(self) -> None:
        self.evidence.packet(1, udp(self.query))
        self.evidence.packet(2, udp(response(self.query, alias="canonical.example.invalid"), reply=True))
        alias_query = ipv4_query("canonical.example.invalid", 2)

        self.evidence.packet(3, udp(alias_query, port=40001))
        self.assertEqual("canonical.example.invalid", self.records()[-1]["question"])

    def test_fragments_and_truncation_are_coverage_gaps(self) -> None:
        self.evidence.packet(1, udp(self.query, flags=0x2000))
        self.assertTrue(self.evidence.gaps)

        with self.assertRaises(ValueError):
            ipv4_datagram(udp(self.query)[:-1])

    def test_full_window_traffic_retains_every_exchange_within_the_byte_budget(self) -> None:
        # Four queries per second gives the six-provider window headroom over
        # the observed live rate, without injecting load into production.
        exchanges = 4 * 15 * 60

        for transaction in range(exchanges):
            question = ipv4_query(TARGET, transaction)
            sent = transaction * 250_000_000

            self.evidence.packet(sent, udp(question))
            self.evidence.packet(sent + 1_000_000, udp(response(question), reply=True))

        self.assertEqual(exchanges, len(self.evidence.exchanges))
        self.assertEqual(exchanges * 2, len(self.records()))
        self.assertEqual(set(), self.evidence.gaps)
        self.assertLess(self.evidence.bytes_written, self.evidence.byte_limit)

    def test_icmp_only_retains_a_tracked_target_quote(self) -> None:
        self.evidence.packet(1, udp(self.query))
        quote = udp(self.query)[:28]
        packet = ip_packet(b"\x03\x03" + bytes(6) + quote, RESOLVER, CLIENT, protocol=1)

        self.evidence.packet(2, packet)
        self.assertEqual("icmp", self.records()[-1]["kind"])
        self.assertEqual(3, self.records()[-1]["code"])

    def test_pcap_rejects_omitted_bytes_and_unsupported_link_formats(self) -> None:
        records = list(pcap_records(io.BytesIO(capture(udp(self.query)))))

        self.assertEqual(1_000_000_000, records[0][0])
        self.assertEqual(udp(self.query), records[0][1])

        for value in (
            capture(udp(self.query), original_extra=1),
            capture(udp(self.query), linktype=999),
            capture(udp(self.query))[:-1],
        ):
            with self.subTest(value=value[-8:]), self.assertRaises(ValueError):
                list(pcap_records(io.BytesIO(value)))

    def test_evidence_cap_stops_retention(self) -> None:
        bounded = Evidence(TARGET, {RESOLVER}, self.output, byte_limit=10)

        with self.assertRaisesRegex(ValueError, "byte_limit="):
            bounded.packet(1, udp(self.query))

        self.assertEqual("", self.output.getvalue())

    def test_socket_ownership_requires_brackets_and_same_process_and_inode(self) -> None:
        samples = [owned(1_000_000_000), owned(1_250_000_000)]

        self.assertTrue(ownership_covers(FLOW, 1_100_000_000, samples))

        for replacement in (
            owned(1_250_000_000, inode="other"),
            owned(1_250_000_000, ticks=20),
            owned(1_250_000_000, raced=True),
            owned(2_000_000_000),
        ):
            self.assertFalse(ownership_covers(FLOW, 1_100_000_000, [samples[0], replacement]))

        self.assertFalse(ownership_covers(FLOW, 900_000_000, samples))

    def test_no_reply_requires_clean_capture_and_observed_ownership(self) -> None:
        self.evidence.packet(1_100_000_000, udp(self.query))
        samples = [owned(1_000_000_000), owned(1_250_000_000)]

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "dns.jsonl"

            path.write_text(self.output.getvalue())
            report = summarize(path, samples, capture_complete=True, gaps=set(), observed_until_ns=5_000_000_000)

            self.assertEqual("proxy_dns_nonresponse_observed", report["diagnosis"])
            self.assertEqual("unconfirmed", report["per_connect_dns_causality"])

            for (complete, gaps) in ((False, set()), (True, {"missing-packet"})):
                report = summarize(path, samples, capture_complete=complete, gaps=gaps, observed_until_ns=5_000_000_000)

                self.assertEqual("inconclusive", report["diagnosis"])

    def test_capture_exit_and_final_drop_counters_are_required(self) -> None:
        text = (
            "2 packets captured\n"
            "3 packets received by filter\n"
            "0 packets dropped by kernel\n"
        )

        self.assertTrue(capture_statistics(text, 0)["complete"])
        self.assertFalse(capture_statistics(text.replace("0 packets dropped", "1 packets dropped"), 0)["complete"])
        self.assertFalse(capture_statistics("", 0)["complete"])
        self.assertFalse(capture_statistics(text, 1)["complete"])

    def test_origin_refusal_does_not_disclose_credentials(self) -> None:
        with self.assertRaises(ValueError) as raised:
            origin_authority("https://person:private-secret@example.invalid")

        self.assertNotIn("private-secret", str(raised.exception))

    def test_plan_only_never_constructs_the_live_experiment(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            run = Path(temporary)

            (run / "logs").mkdir()
            engine = run / "engine.argv"

            engine.write_bytes(b"unused-client\0")

            arguments = [
                "diagnose-dns",
                "--run",
                str(run),
                "--engine-argv",
                str(engine),
                "--settings",
                str(run / "unused.toml"),
                "--provider",
                "0" * 64,
                "--origin",
                "https://example.invalid",
                "--endpoint",
                "unix:///unused",
                "--plan-only",
            ]

            with (
                patch.object(sys, "argv", arguments),
                patch.object(diagnose_dns, "plan_run", return_value={"fixture": True}),
                patch.object(
                    diagnose_dns,
                    "Experiment",
                    side_effect=AssertionError("Plan-only must not start live observation")
                ),
                redirect_stdout(io.StringIO()),
                self.assertRaises(SystemExit) as raised,
            ):
                diagnose_dns.main()

            self.assertEqual(0, raised.exception.code)
            self.assertEqual("plan_only", json.loads((run / "diagnostic.json").read_text())["diagnosis"])
            self.assertEqual(b"retired\n", (run / "logs/diagnostic.retired").read_bytes())

    def test_setup_refusal_closes_its_record_without_launching_helpers(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            run = Path(temporary)

            (run / "logs").mkdir()
            engine = run / "engine.argv"

            engine.write_bytes(b"unused-client\0")

            arguments = [
                "diagnose-dns",
                "--run",
                str(run),
                "--engine-argv",
                str(engine),
                "--settings",
                str(run / "unused.toml"),
                "--provider",
                "0" * 64,
                "--origin",
                "https://person:private-secret@example.invalid",
                "--endpoint",
                "unix:///unused",
            ]

            with (
                patch.object(sys, "argv", arguments),
                redirect_stdout(io.StringIO()),
                self.assertRaises(SystemExit) as raised,
            ):
                diagnose_dns.main()

            self.assertEqual(2, raised.exception.code)
            report = (run / "diagnostic.json").read_text()

            self.assertNotIn("private-secret", report)
            self.assertTrue(json.loads(report)["retirement_confirmed"])
            self.assertEqual(b"retired\n", (run / "logs/diagnostic.retired").read_bytes())

    def test_primary_worker_borrows_only_its_existing_route_and_public_trust(self) -> None:
        script = Path(__file__).resolve().parents[2] / "operations/delivery/dns_primary.sh"

        for public_trust in (False, True):
            with self.subTest(public_trust=public_trust), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                tools = root / "tools"

                tools.mkdir()

                (tools / "container_operation.sh").write_text(
                    'operation_begin_scope() { fixture_receipt=$2; }\n'
                    'operation_run() { printf "%s\\0" "$@" > "$FIXTURE_ARGV"; printf "retired\\n" > "$fixture_receipt"; }\n'
                )

                plan = root / "plan.json"

                plan.write_text(
                    json.dumps(
                        {
                            "endpoint": "unix:///fixture",
                            "provider_image": "sha256:fixture",
                            "provider_user": "65532:65532",
                            "socket_volume": "fixture-route",
                            "socket_parent": "/run/nmr-api-proxy",
                            "socket_path": "/run/nmr-api-proxy/proxy.sock",
                            "host": TARGET,
                            "port": 443,
                            "proxy_groups": ["1000"],
                        }
                    )
                )

                if public_trust:
                    (root / "public-ca.pem").write_text("fixture public trust")

                output = root / "arguments"
                receipt = root / "retired"

                completed = subprocess.run(
                    ["bash", str(script), str(plan), str(root / "probe.py"), str(receipt)],
                    env=os.environ | {"HUB_RELEASE_ROOT": str(root), "FIXTURE_ARGV": str(output)},
                    capture_output=True,
                    text=True,
                    check=False,
                )

                self.assertEqual(
                    0,
                    completed.returncode,
                    f"{completed.returncode=} should allow worker projection: {completed.stderr=}",
                )

                arguments = output.read_bytes().decode().rstrip("\0").split("\0")

                for (option, expected) in (
                    ("--network", "none"),
                    ("--user", "65532:65532"),
                    ("--cap-drop", "ALL"),
                    ("--group-add", "1000"),
                    ("--entrypoint", "/usr/local/bin/python"),
                ):
                    self.assertEqual(
                        expected,
                        arguments[arguments.index(option) + 1],
                        f"{arguments=} should grant {option=} as {expected=}",
                    )

                mounts = [arguments[index + 1] for (index, value) in enumerate(arguments) if value == "--mount"]

                self.assertEqual(
                    3 if public_trust else 2,
                    len(mounts),
                    f"{mounts=} should grant only the program, route and optional public trust",
                )

                self.assertTrue(all(("readonly" in mount) for mount in mounts), f"{mounts=} should all be read-only")
                environments = [arguments[index + 1] for (index, value) in enumerate(arguments) if value == "--env"]

                self.assertEqual(
                    ["PROVIDER_CORE_IN_CONTAINER=1"],
                    environments,
                    f"{environments=} should admit only the contained-launcher marker",
                )

                self.assertEqual(b"retired\n", receipt.read_bytes())
