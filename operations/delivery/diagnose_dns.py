"""Coordinate the explicit live DNS experiment; never change a production service."""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
import re
import signal
import socket
import ssl
import subprocess
import threading
import time
import tomllib
import uuid
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit
from typing import TextIO
from collections.abc import Callable

from operations.delivery.dns_evidence import Evidence, pcap_records


def write_json(path: Path, value: dict) -> None:
    with path.open("w") as output:
        json.dump(value, output, sort_keys=True)
        output.write("\n")


def command(argv: list[str], *, timeout: float = 15) -> str:
    completed = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)

    if completed.returncode:
        raise RuntimeError(f"Diagnostic command did not complete: {argv[0]=}, {completed.returncode=}")

    return completed.stdout


def inspect(engine: list[str], identifier: str) -> dict:
    # Select fields at the engine boundary; Config.Env never enters this reader.
    projection = '{"Id":{{json .Id}},"Image":{{json .Image}},"State":{"Running":{{json .State.Running}},"StartedAt":{{json .State.StartedAt}}},"Config":{"User":{{json .Config.User}},"Cmd":{{json .Config.Cmd}},"Labels":{"com.docker.compose.project":{{json (index .Config.Labels "com.docker.compose.project")}},"com.docker.compose.service":{{json (index .Config.Labels "com.docker.compose.service")}},"org.nmr-provider-tools.delivery":{{json (index .Config.Labels "org.nmr-provider-tools.delivery")}}}},"HostConfig":{"GroupAdd":{{json .HostConfig.GroupAdd}},"NetworkMode":{{json .HostConfig.NetworkMode}},"Dns":{{json .HostConfig.Dns}}},"Mounts":{{json .Mounts}}}'

    return json.loads(command(engine + ["inspect", "--type", "container", "--format", projection, identifier]))


def origin_authority(origin: str) -> tuple[str, int]:
    parsed = urlsplit(origin)

    if (
        (parsed.scheme != "https") or
        (not parsed.hostname) or
        parsed.username or
        parsed.password or
        (parsed.path not in ("", "/")) or
        parsed.query or
        parsed.fragment
    ):
        raise ValueError("Cannot diagnose DNS: API_ORIGIN must be an HTTPS origin without credentials or a request path")

    return (parsed.hostname.encode("idna").decode("ascii").lower(), parsed.port or 443)


def public_policy(settings: Path, host: str, port: int) -> dict:
    content = bounded_file(settings, 65536)
    document = tomllib.loads(content.decode())
    proxy = document["proxy"]
    destination = proxy["destinations"][f"{host}:{port}"]

    if destination.get("connect_address") is not None:
        raise ValueError("Cannot diagnose resolver timeouts for a destination mapped to a literal address")

    interface = proxy.get("interface", "system")

    if interface == "system":
        raise ValueError("Cannot capture an interface-bound DNS experiment with the system route")

    socket.if_nametoindex(interface)

    return {
        "configuration_sha256": hashlib.sha256(content).hexdigest(),
        "project": document["deployment"]["project"],
        "gid": document["deployment"]["gid"],
        "interface": interface,
        "ca_file": destination.get("ca_file"),
        "max_connections": proxy["max_connections"],
        "admission_order": proxy.get("admission_order", "ready"),
        "max_admission_delay_seconds": proxy.get("max_admission_delay_seconds", 7),
    }


def participant_identity(record: dict) -> dict:
    """Keep only participant identity and grants, never application environment."""

    return {
        "id": record["Id"],
        "image": record["Image"],
        "running": record["State"]["Running"],
        "started_at": record["State"]["StartedAt"],
        "user": record["Config"]["User"],
        "groups": record["HostConfig"].get("GroupAdd") or [],
        "network": record["HostConfig"]["NetworkMode"],
        "dns": record["HostConfig"].get("Dns") or [],
        "mounts": [
            {
                key: mount.get(key)
                for key in ("Type", "Name", "Source", "Destination", "RW")
            }
            for mount in record["Mounts"]
        ],
        "labels": {
            key: value
            for (key, value) in record["Config"].get("Labels", {}).items()
            if key in ("com.docker.compose.project", "com.docker.compose.service", "org.nmr-provider-tools.delivery")
        },
    }


def configuration_source(record: dict, option: str) -> Path:
    """Resolve the service's selected configuration through its read-only grant."""
    arguments = record["Config"]["Cmd"] or []

    if (arguments.count(option) != 1) or ((arguments.index(option) + 1) >= len(arguments)):
        raise ValueError(f"Cannot identify the participant configuration: {option=}")

    selected = Path(arguments[arguments.index(option) + 1])

    return readonly_source(record, selected)


def readonly_source(record: dict, selected: Path) -> Path:
    """Locate one selected file without granting the diagnostic its parent tree."""
    candidates = []

    for mount in record["Mounts"]:
        destination = Path(mount["Destination"])

        if (mount["Type"] == "bind") and (mount["RW"] is False) and selected.is_relative_to(destination):
            candidates.append((len(destination.parts), Path(mount["Source"]) / selected.relative_to(destination)))

    if not candidates:
        raise ValueError("Cannot resolve the selected file through a participant's read-only bind grant")

    return max(candidates)[1]


def bounded_file(path: Path, limit: int) -> bytes:
    with path.open("rb") as stream:
        content = stream.read(limit + 1)

    if len(content) > limit:
        raise ValueError(f"Cannot capture configuration identity: {limit=} exceeded")

    return content


def file_digest(path: Path, limit: int = 65536) -> str:
    return hashlib.sha256(bounded_file(path, limit)).hexdigest()


def proxy_route(engine: list[str], identifier: str, user: str) -> dict:
    metadata = "import json,os;from pathlib import Path;print(json.dumps({'netns':os.stat('/proc/self/ns/net').st_ino,'resolvers':[line.split()[1] for line in Path('/etc/resolv.conf').read_text().splitlines() if line.split()[:1]==['nameserver']]}))"

    return json.loads(
        command(engine + ["exec", "--user", user, identifier, "/usr/local/bin/python", "-I", "-B", "-c", metadata])
    )


def select_proxy(engine: list[str], project: str) -> dict:
    """Select the shared proxy under its independently rendered project owner."""

    identifiers = command(
        engine
        + [
            "ps",
            "--no-trunc",
            "--quiet",
            "--filter",
            f"label=com.docker.compose.project={project}-proxy",
            "--filter",
            "label=com.docker.compose.service=proxy",
        ]
    ).splitlines()

    if len(identifiers) != 1:
        raise ValueError(f"Cannot diagnose one running proxy: {project=}, {identifiers=}")

    proxy = inspect(engine, identifiers[0])

    if not re.fullmatch(r"[1-9][0-9]*:[1-9][0-9]*", proxy["Config"]["User"]):
        raise ValueError("Cannot sample the proxy through a root or nonnumeric execution identity")

    if proxy["Config"]["Labels"].get("org.nmr-provider-tools.delivery") != (project + "-proxy"):
        raise ValueError("Cannot borrow a proxy belonging to a different delivery owner")

    if (not proxy["State"]["Running"]) or (proxy["HostConfig"]["NetworkMode"] != "host"):
        raise ValueError("Cannot use host capture for a stopped or non-host-network proxy")

    return proxy


def plan_run(engine: list[str], settings: Path, provider_id: str, origin: str, endpoint: str, output: Path) -> dict:
    (host, port) = origin_authority(origin)
    policy = public_policy(settings, host, port)
    project = policy["project"]

    proxy = select_proxy(engine, project)
    provider = inspect(engine, provider_id)

    if (
        (not provider["State"]["Running"]) or
        (provider["HostConfig"]["NetworkMode"] != "none") or
        (provider["Config"]["Labels"].get("com.docker.compose.service") != "provider")
    ):
        raise ValueError("Cannot select the primary probe image: choose a running networkless provider")

    if configuration_source(proxy, "--live-config").resolve() != settings.resolve():
        raise ValueError("Cannot use settings that are not the running proxy's selected configuration")

    provider_config = configuration_source(provider, "--config")
    provider_content = bounded_file(provider_config, 65536)
    provider_digest = hashlib.sha256(provider_content).hexdigest()
    configuration = tomllib.loads(provider_content.decode())

    if (
        (origin_authority(configuration["api"]["origin"]) != (host, port)) or
        (configuration["shared"]["project"] != project) or
        (configuration["shared"]["gid"] != policy["gid"])
    ):
        raise ValueError("Cannot probe a destination or shared route different from the selected provider's configuration")

    user = provider["Config"]["User"]

    if not re.fullmatch(r"[1-9][0-9]*:[1-9][0-9]*", user):
        raise ValueError(f"Cannot use the provider's nonnumeric or root diagnostic identity: {user=}")

    gid = str(policy["gid"])

    if gid not in [user.split(":")[1], *(provider["HostConfig"].get("GroupAdd") or [])]:
        raise ValueError("The selected provider does not hold the shared proxy socket group")

    volume = project + "-proxy-socket"

    provider_mounts = [
        mount
        for mount in provider["Mounts"]
        if (mount.get("Name") == volume) and (mount["Type"] == "volume") and (mount["RW"] is False)
    ]

    proxy_mounts = [
        mount
        for mount in proxy["Mounts"]
        if (mount.get("Name") == volume) and (mount["Destination"] == "/route") and (mount["RW"] is True)
    ]

    if (len(provider_mounts) != 1) or (len(proxy_mounts) != 1):
        raise ValueError("Cannot borrow the same explicitly read-only provider route volume")

    route = proxy_route(engine, proxy["Id"], proxy["Config"]["User"])

    if route["netns"] != os.stat("/proc/self/ns/net").st_ino:
        raise ValueError("Host and proxy network namespaces differ; this host capture cannot represent that proxy")

    resolvers = [str(ipaddress.IPv4Address(value)) for value in route["resolvers"]]

    if (not resolvers) or (resolvers != proxy["HostConfig"].get("Dns")):
        raise ValueError("Cannot establish the proxy's explicit current IPv4 resolver set")

    ca_file = policy.pop("ca_file")
    provider_ca = configuration["api"].get("ca_file")

    if bool(provider_ca) != bool(ca_file):
        raise ValueError("Cannot represent the provider's TLS trust with a different proxy diagnostic trust selection")

    provider_ca_source = readonly_source(provider, Path(provider_ca)) if provider_ca else None
    proxy_ca_content = bounded_file(Path(ca_file), 1024 * 1024) if ca_file else None
    provider_ca_content = bounded_file(provider_ca_source, 1024 * 1024) if provider_ca_source else None

    if provider_ca_content != proxy_ca_content:
        raise ValueError("Cannot represent the provider's TLS trust: its public CA bytes differ from the proxy's selection")

    if ca_file:
        ca_path = Path(ca_file)

        if not any(
            (
                (mount["Type"] == "bind") and
                (mount["Source"] == str(ca_path)) and
                (mount["Destination"] == str(ca_path)) and
                (mount["RW"] is False)
            )
            for mount in proxy["Mounts"]
        ):
            raise ValueError("Cannot capture public trust outside the proxy's exact read-only CA grant")

        content = proxy_ca_content.decode("ascii")
        certificates = re.findall(r"-----BEGIN CERTIFICATE-----\s+[A-Za-z0-9+/=\s]+?-----END CERTIFICATE-----", content)

        if (not certificates) or ("PRIVATE KEY" in content):
            raise ValueError("Cannot capture public trust: select certificate-only CA material")

        pem = "\n".join(certificates) + "\n"

        ssl.create_default_context(cadata=pem)
        (output.parent / "public-ca.pem").write_text(pem)
        (output.parent / "public-ca.pem").chmod(0o444)

    source = provider_mounts[0]["Destination"]

    if source != "/run/nmr-api-proxy":
        raise ValueError("Cannot represent the SDK provider route outside its /run/nmr-api-proxy socket composition")

    files = {str(settings): policy["configuration_sha256"], str(provider_config): provider_digest}

    if ca_file:
        files[ca_file] = hashlib.sha256(proxy_ca_content).hexdigest()
        files[str(provider_ca_source)] = hashlib.sha256(provider_ca_content).hexdigest()

    result = {
        "endpoint": endpoint,
        "host": host,
        "port": port,
        "provider_id": provider["Id"],
        "proxy_id": proxy["Id"],
        "provider_image": provider["Image"],
        "provider_user": user,
        "proxy_user": proxy["Config"]["User"],
        "proxy_groups": [] if user.split(":")[1] == gid else [gid],
        "socket_volume": volume,
        "socket_parent": source,
        "socket_path": source + "/proxy.sock",
        "resolvers": resolvers,
        "policy": policy,
        "provider": participant_identity(provider),
        "proxy": participant_identity(proxy),
        "configuration_digests": files,
        "route_snapshot": route_snapshot(policy["interface"], resolvers),
    }

    write_json(output, result)
    output.chmod(0o444)

    return result


def route_snapshot(interface: str, resolvers: list[str]) -> dict:
    addresses = json.loads(command(["ip", "-j", "-4", "address", "show", "dev", interface]))

    routes = [
        json.loads(command(["ip", "-j", "-4", "route", "get", resolver, "oif", interface]))
        for resolver in resolvers
    ]

    return {
        "interface_index": socket.if_nametoindex(interface),
        "addresses": [
            [
                {
                    key: item.get(key)
                    for key in ("local", "prefixlen", "scope")
                }
                for item in row.get("addr_info", [])
            ]
            for row in addresses
        ],
        "routes": [
            [
                {
                    key: item.get(key)
                    for key in ("dev", "gateway", "prefsrc", "table", "type")
                }
                for item in rows
            ]
            for rows in routes
        ],
    }


def ownership_covers(flow: tuple, timestamp_ns: int, samples: list[dict]) -> bool:
    previous = None

    for current in samples:
        if current.get("kind") != "ownership":
            continue

        if (
            (previous) and
            not previous.get("raced") and
            not current.get("raced") and
            (previous["utc_ns"] <= timestamp_ns <= current["sample_started_ns"]) and
            ((current["utc_ns"] - previous["sample_started_ns"]) <= 500_000_000)
        ):
            if (previous["pid"] == current["pid"]) and (previous["start_ticks"] == current["start_ticks"]):
                before = {(item["inode"], tuple(item["flow"])) for item in previous["sockets"]}
                after = {(item["inode"], tuple(item["flow"])) for item in current["sockets"]}

                if any((key[1] == tuple(flow)) for key in before & after):
                    return True

        previous = current

    return False


def capture_statistics(text: str, returncode: int) -> dict:
    captured = re.search(r"(?m)^(\d+) packets? captured$", text)
    dropped = re.search(r"(?m)^(\d+) packets? dropped by kernel$", text)

    return {
        "complete": (returncode == 0) and (captured is not None) and (dropped is not None) and (int(dropped[1]) == 0),
        "captured": int(captured[1]) if captured else None,
        "dropped": int(dropped[1]) if dropped else None,
        "exit_status": returncode,
    }


def summarize(
    path: Path,
    samples: list[dict],
    *,
    capture_complete: bool,
    gaps: set[str],
    observed_until_ns: int
) -> dict:
    queries = {}

    counts = {
        "proxy_no_reply": 0,
        "host_no_reply_unattributed": 0,
        "late_reply": 0,
        "reply_observed": 0,
        "invalid_reply": 0,
        "unmatched_reply_candidates": 0,
    }

    for line in path.read_text().splitlines():
        event = json.loads(line)

        if event["kind"] == "query":
            key = (tuple(event["flow"]), event["transaction"], event["exchange_started_ns"])

            queries.setdefault(key, {"sends": [], "replies": [], "invalid": False})["sends"].append(event["utc_ns"])
        elif event["kind"] == "reply":
            if event["transaction"] != event["matched_transaction"]:
                counts["unmatched_reply_candidates"] += 1

                continue

            flow = event["flow"]
            key = ((flow[2], flow[3], flow[0], flow[1]), event["matched_transaction"], event["exchange_started_ns"])

            if key in queries:
                queries[key]["replies"].append(event["utc_ns"])
                queries[key]["invalid"] |= not event["valid"]

    for ((flow, _, _), item) in queries.items():
        if item["replies"]:
            counts["invalid_reply" if item["invalid"] else "reply_observed"] += 1

            if (item["replies"][0] - item["sends"][0]) > 3_000_000_000:
                counts["late_reply"] += 1
        elif capture_complete and (not gaps):
            if (observed_until_ns - item["sends"][0]) >= 3_000_000_000:
                owned = any(ownership_covers(flow, sent, samples) for sent in item["sends"])
                counts["proxy_no_reply" if owned else "host_no_reply_unattributed"] += 1

    return {
        "dns_observations": counts,
        "capture_complete": capture_complete and (not gaps),
        "coverage_gaps": sorted(gaps),
        "per_connect_dns_causality": "unconfirmed",
        "diagnosis": "proxy_dns_nonresponse_observed" if counts["proxy_no_reply"] else "inconclusive",
    }


class Experiment:
    """Join diagnostic processes before publishing retirement to the parent owner."""

    def __init__(self, engine: list[str], run: Path, plan: dict, settings: Path) -> None:
        (self.engine, self.run, self.plan, self.settings) = (engine, run, plan, settings)
        self.source = Path(__file__).parent
        self.program = (self.source / "dns_probe.py").read_text()
        self.stopping = threading.Event()
        self.observer_ready = None
        self.samples = []
        self.capture = None
        self.observer = None
        self.primary = None
        self.threads = []
        self.errors = set()
        self.capture_errors = []
        self.primary_receipts = []
        self.retired = True
        self.capture_ended_ns = time.time_ns()
        self.started_utc = datetime.now(UTC).isoformat()

    def observer_records(self, stream: TextIO, output: Path) -> None:
        try:
            with output.open("w") as destination:
                size = 0

                for line in stream:
                    size += len(line.encode())

                    if (len(line) > 65536) or (size > (8 * 1024 * 1024)):
                        self.errors.add("observer-evidence-limit")
                        continue

                    event = json.loads(line)

                    if event["kind"] == "observer_ready":
                        self.observer_ready = event

                    self.samples.append(event)

                    if event["kind"] == "ownership_gap":
                        self.errors.add("ownership-reader-failed")

                    destination.write(line)
                    destination.flush()
        except (OSError, ValueError) as error:
            self.errors.add(type(error).__name__)

    def capture_records(self, evidence: Evidence, ready: threading.Event) -> None:
        try:
            for (timestamp, packet) in pcap_records(self.capture.stdout, ready=ready):
                evidence.packet(timestamp, packet)
        except (OSError, ValueError) as error:
            self.errors.add(type(error).__name__)
            evidence.gaps.add("capture-reader-failed")
            self.stopping.set()

    def stderr_records(self) -> None:
        size = 0

        for line in self.capture.stderr:
            size += len(line)

            if size <= 65536:
                self.capture_errors.append(line.decode("ascii", errors="replace"))
            else:
                self.errors.add("capture-stderr-limit")

    def launch_thread(self, function: Callable[..., None], *arguments: object) -> None:
        thread = threading.Thread(target=function, args=arguments, daemon=True)

        self.threads.append(thread)
        thread.start()

    def finish(self) -> None:
        if (self.primary is not None) and (self.primary.poll() is None):
            try:
                os.killpg(self.primary.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass

            self.primary.wait()

        if self.observer is not None:
            if self.observer_ready:
                ready = self.observer_ready

                try:
                    retirement = command(
                        self.engine
                        + [
                            "exec",
                            "--user",
                            self.plan["proxy_user"],
                            self.plan["proxy_id"],
                            "/usr/local/bin/python",
                            "-I",
                            "-B",
                            "-c",
                            self.program,
                            "stop-observer",
                            "--pid",
                            str(ready["pid"]),
                            "--start-ticks",
                            str(ready["start_ticks"]),
                            "--token",
                            ready["token"],
                        ]
                    )

                    if retirement.strip():
                        self.errors.add("observer-forced-retirement")
                except (OSError, ValueError, subprocess.SubprocessError, RuntimeError):
                    self.retired = False

                    self.errors.add("observer-retirement-unconfirmed")
            elif (self.observer.returncode is None) or (self.observer.returncode != 0):
                self.retired = False

            try:
                self.observer.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.retired = False

                # Retire the local client; the unconfirmed namespace-local helper
                # keeps the native receipt absent and its borrowed source retained.
                self.observer.kill()

                self.observer.wait()

            if self.observer.returncode != 0:
                self.errors.add("ownership-observer-failed")

        if self.capture is not None:
            self.capture_ended_ns = time.time_ns()

            if self.capture.poll() is None:
                try:
                    self.capture.send_signal(signal.SIGINT)
                except ProcessLookupError:
                    pass

            try:
                self.capture.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.capture.kill()
                self.capture.wait()
                self.errors.add("capture-forced-retirement")

        for thread in self.threads:
            thread.join(timeout=10)

            if thread.is_alive():
                self.retired = False

        write_json(
            self.run / "logs/capture.json",
            capture_statistics("".join(self.capture_errors), self.capture.returncode if self.capture else 1),
        )

        (self.run / "logs/capture.stderr").write_text("".join(self.capture_errors))

        for receipt in self.primary_receipts:
            if not receipt.is_file() or (receipt.read_bytes() != b"retired\n"):
                self.retired = False

    def proxy_logs(self) -> None:
        """Retain bounded existing proxy context without assigning it to a probe."""

        argv = self.engine + [
            "logs",
            "--timestamps",
            "--since",
            self.started_utc,
            "--until",
            datetime.now(UTC).isoformat(),
            "--tail",
            "200",
            self.plan["proxy_id"],
        ]

        try:
            completed = subprocess.run(argv, capture_output=True, text=True, timeout=15, check=False)

            if completed.returncode:
                raise RuntimeError(f"Cannot read diagnostic proxy context: {completed.returncode=}")

            text = completed.stdout + completed.stderr
        except (OSError, RuntimeError, subprocess.SubprocessError):
            self.errors.add("proxy-log-context-unavailable")

            return

        if len(text.encode()) > 65536:
            self.errors.add("proxy-log-context-limit")
            text = text.encode()[:65536].decode(errors="replace")

        from provider_core.diagnostic_text import redact_credential_fields

        selected = [
            redact_credential_fields(line)
            for line in text.splitlines()
            if (self.plan["host"] in line) or ("Cannot reload proxy settings" in line)
        ]

        (self.run / "logs/proxy-context.log").write_text("\n".join(selected) + "\n")

        if "Cannot reload proxy settings" in text:
            self.errors.add("proxy-policy-reload-uncertain")

    def execute(self) -> dict:
        logs = self.run / "logs"
        packet_path = logs / "dns.jsonl"
        capture_ready = threading.Event()
        started = time.monotonic()
        deadline = started + 900
        next_probe = started + 120
        observed_failure = None
        attempts = []
        clock_offset = time.time_ns() - time.monotonic_ns()
        next_drift = started

        with packet_path.open("w") as output:
            evidence = Evidence(self.plan["host"], set(self.plan["resolvers"]), output)

            try:
                interface = self.plan["policy"]["interface"]
                resolver_filter = " or ".join(("host " + value) for value in self.plan["resolvers"])

                self.capture = subprocess.Popen(
                    [
                        "tcpdump",
                        "-p",
                        "-nn",
                        "-i",
                        interface,
                        "-s",
                        "0",
                        "-U",
                        "-w",
                        "-",
                        f"(udp port 53 and ({resolver_filter})) or icmp",
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env={**os.environ, "LC_ALL": "C"},
                )

                self.launch_thread(self.capture_records, evidence, capture_ready)
                self.launch_thread(self.stderr_records)

                if not capture_ready.wait(5):
                    raise RuntimeError("Packet capture did not start; grant the host tcpdump capture permission before running this lane")

                token = str(uuid.uuid4())

                arguments = self.engine + [
                    "exec",
                    "--user",
                    self.plan["proxy_user"],
                    self.plan["proxy_id"],
                    "/usr/local/bin/python",
                    "-I",
                    "-B",
                    "-c",
                    self.program,
                    "observe",
                    "--duration",
                    "920",
                    "--token",
                    token,
                ]

                for resolver in self.plan["resolvers"]:
                    arguments.extend(("--resolver", resolver))

                self.observer = subprocess.Popen(
                    arguments,
                    stdout=subprocess.PIPE,
                    stderr=(logs / "observer.stderr").open("w"),
                    text=True
                )

                self.launch_thread(self.observer_records, self.observer.stdout, logs / "ownership.jsonl")

                while (time.monotonic() < deadline) and not self.stopping.is_set():
                    now = time.monotonic()
                    offset = time.time_ns() - time.monotonic_ns()

                    if abs(offset - clock_offset) > 100_000_000:
                        self.errors.add("clock-discontinuity")
                        break

                    clock_offset = offset

                    if now >= next_drift:
                        self.check_drift()
                        next_drift = time.monotonic() + 30

                    if self.capture.poll() is not None:
                        self.errors.add("capture-ended-early")
                        break

                    for item in list(evidence.exchanges):
                        if (
                            (not item.replies) and
                            ((time.time_ns() - item.first_ns) > 3_000_000_000) and
                            any(
                                ownership_covers(item.flow, sent, self.samples)
                                for sent in item.sends
                            )
                        ):
                            observed_failure = observed_failure or now

                    if (observed_failure is not None) and ((now - observed_failure) >= 60):
                        break

                    if now >= next_probe:
                        self.check_drift()
                        index = len(attempts)
                        primary_output = logs / f"probe-{index}.json"
                        receipt = logs / f"probe-{index}.retired"

                        self.primary_receipts.append(receipt)

                        with primary_output.open("w") as stdout, (logs / f"probe-{index}.stderr").open("w") as stderr:
                            self.primary = subprocess.Popen(
                                [
                                    "bash",
                                    str(self.source / "dns_primary.sh"),
                                    str(logs / "plan.json"),
                                    str(self.source / "dns_probe.py"),
                                    str(receipt),
                                ],
                                stdout=stdout,
                                stderr=stderr,
                                start_new_session=True,
                            )

                            while (self.primary.poll() is None) and not self.stopping.wait(0.1):
                                pass

                            if self.stopping.is_set() and (self.primary.poll() is None):
                                os.killpg(self.primary.pid, signal.SIGTERM)

                            status = self.primary.wait()

                        if status:
                            raise RuntimeError(f"Diagnostic worker did not complete: {index=}, {status=}")

                        if primary_output.stat().st_size > 32768:
                            raise ValueError("Diagnostic worker returned excessive evidence")

                        attempts.append(json.loads(primary_output.read_text()))
                        next_probe = time.monotonic() + 30

                    self.stopping.wait(0.1)

                if not self.stopping.is_set():
                    self.stopping.wait(10)

                self.check_drift()
            finally:
                self.finish()
                self.proxy_logs()

                if abs(time.time_ns() - time.monotonic_ns() - clock_offset) > 100_000_000:
                    self.errors.add("clock-discontinuity")

        stats = capture_statistics("".join(self.capture_errors), self.capture.returncode if self.capture else 1)

        write_json(logs / "capture.json", stats)

        report = summarize(
            packet_path,
            self.samples,
            capture_complete=stats["complete"],
            gaps=evidence.gaps | set(self.errors),
            observed_until_ns=self.capture_ended_ns,
        )

        if (not report["capture_complete"]) or self.stopping.is_set():
            report["diagnosis"] = "measurement_invalid"

        return {
            "plan": self.plan,
            "sampling_seconds": time.monotonic() - started,
            "probes": attempts,
            "interrupted": self.stopping.is_set(),
            "retirement_confirmed": self.retired,
            **report,
        }

    def check_drift(self) -> None:
        route = proxy_route(self.engine, self.plan["proxy_id"], self.plan["proxy_user"])

        if (route["netns"] != os.stat("/proc/self/ns/net").st_ino) or (route["resolvers"] != self.plan["resolvers"]):
            raise RuntimeError("Diagnostic proxy resolver or network namespace changed during observation")

        for (name, digest) in self.plan["configuration_digests"].items():
            if file_digest(Path(name), 1024 * 1024) != digest:
                raise RuntimeError("Diagnostic configuration or public trust changed during observation")

        for role in ("proxy", "provider"):
            if participant_identity(inspect(self.engine, self.plan[f"{role}_id"])) != self.plan[role]:
                raise RuntimeError(f"Diagnostic participant changed during observation: {role=}")

        (host, port) = (self.plan["host"], self.plan["port"])
        current = public_policy(self.settings, host, port)

        current.pop("ca_file")

        if (
            (current != self.plan["policy"]) or
            (
                route_snapshot(current["interface"], self.plan["resolvers"]) != self.plan["route_snapshot"]
            )
        ):
            raise RuntimeError("Diagnostic policy or selected route changed during observation")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--engine-argv", type=Path, required=True)
    parser.add_argument("--settings", type=Path, required=True)
    parser.add_argument("--provider", required=True)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--endpoint", required=True)

    parser.add_argument(
        "--plan-only",
        action="store_true",
        help="Inspect participant grants without capture, observers or network probes",
    )

    options = parser.parse_args()
    run = options.run
    engine = [os.fsdecode(value) for value in options.engine_argv.read_bytes().split(b"\0") if value]
    experiment = None
    report = {"diagnosis": "setup_failed", "retirement_confirmed": True}
    status = 0

    try:
        plan = plan_run(
            engine,
            options.settings,
            options.provider,
            options.origin,
            options.endpoint,
            run / "logs/plan.json"
        )

        if options.plan_only:
            report = {"diagnosis": "plan_only", "plan": plan, "retirement_confirmed": True}
        else:
            experiment = Experiment(engine, run, plan, options.settings)

            for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                signal.signal(number, lambda *_: experiment.stopping.set())

            report = experiment.execute()

        if (not report["retirement_confirmed"]) or (report["diagnosis"] == "measurement_invalid"):
            status = 2
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        report.update(diagnosis="measurement_invalid", error_type=type(error).__name__, error=str(error))
        status = 2
    finally:
        retired = experiment.retired if experiment else True
        report["retirement_confirmed"] = retired

        write_json(run / "diagnostic.json", report)

        if retired:
            with (run / "logs/diagnostic.retired").open("x") as receipt:
                receipt.write("retired\n")

    print(
        json.dumps(
            {
                "diagnosis": report["diagnosis"],
                "record": str(run),
                "retirement_confirmed": report["retirement_confirmed"],
            },
            sort_keys=True,
        )
    )

    raise SystemExit(status)


if __name__ == "__main__":
    main()
