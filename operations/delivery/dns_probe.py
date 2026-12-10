"""Namespace-local roles for the operator DNS diagnostic, never API publications."""

from __future__ import annotations

import argparse
import json
import os
import select
import signal
import socket
import threading
import time
from pathlib import Path


def emit(record: dict) -> None:
    print(json.dumps(record, sort_keys=True), flush=True)


def start_ticks(pid: int) -> int:
    fields = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()

    if fields[0] in ("Z", "X"):
        raise ProcessLookupError(f"Diagnostic process has exited: {pid=}")

    return int(fields[19])


def socket_rows(pid: int, expected_start: int, resolvers: set[str]) -> list[dict]:
    """Bracket every sample with process and FD checks; races remain unknown."""
    before = time.time_ns()

    if start_ticks(pid) != expected_start:
        raise ProcessLookupError(f"Cannot sample a replaced proxy process: {pid=}")

    descriptors = {}
    raced = False

    for descriptor in (Path("/proc") / str(pid) / "fd").iterdir():
        try:
            target = os.readlink(descriptor)
        except FileNotFoundError:
            raced = True

            continue

        if target.startswith("socket:["):
            descriptors[target[8:-1]] = descriptor

    result = []

    for line in Path(f"/proc/{pid}/net/udp").read_text().splitlines()[1:]:
        fields = line.split()
        descriptor = descriptors.get(fields[9])

        if descriptor is None:
            continue

        (local, peer) = ([], [])

        for (value, destination) in ((fields[1], local), (fields[2], peer)):
            (address, port) = value.split(":")

            destination.extend((socket.inet_ntoa(bytes.fromhex(address)[::-1]), int(port, 16)))

        if (peer[0] not in resolvers) or (peer[1] != 53):
            continue

        try:
            if os.readlink(descriptor) != f"socket:[{fields[9]}]":
                raced = True

                continue
        except FileNotFoundError:
            raced = True

            continue

        result.append({"inode": fields[9], "fd": int(descriptor.name), "flow": local + peer})

    if start_ticks(pid) != expected_start:
        raise ProcessLookupError(f"Cannot publish a replaced proxy process sample: {pid=}")

    return [
        {
            "kind": "ownership",
            "pid": pid,
            "start_ticks": expected_start,
            "utc_ns": time.time_ns(),
            "sample_started_ns": before,
            "monotonic_ns": time.monotonic_ns(),
            "raced": raced,
            "sockets": result,
        }
    ]


def observe(resolvers: set[str], duration: float, token: str) -> None:
    from provider_core.process_status import read_status

    stopping = threading.Event()

    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stopping.set())

    emit({"kind": "observer_ready", "pid": os.getpid(), "start_ticks": start_ticks(os.getpid()), "token": token})
    status = read_status(Path("/run/status.json"), "proxy")
    (pid, expected) = (status["pid"], status["start_ticks"])

    emit({"kind": "proxy_identity", "pid": pid, "start_ticks": expected, "netns": os.stat("/proc/self/ns/net").st_ino})
    deadline = time.monotonic() + duration
    cpu_started = time.process_time()

    try:
        while not stopping.is_set() and (time.monotonic() < deadline):
            for record in socket_rows(pid, expected, resolvers):
                emit(record)

            stopping.wait(0.25)
    except (OSError, ValueError, IndexError) as error:
        emit({"kind": "ownership_gap", "error_type": type(error).__name__})
        raise
    finally:
        emit({"kind": "observer_end", "cpu_seconds": time.process_time() - cpu_started})


def stop_observer(pid: int, expected: int, token: str) -> None:
    """Signal only this diagnostic invocation, never the production proxy."""

    try:
        descriptor = os.pidfd_open(pid)
    except (FileNotFoundError, ProcessLookupError):
        return

    try:
        try:
            if start_ticks(pid) != expected:
                return

            arguments = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        except (FileNotFoundError, ProcessLookupError):
            return

        if (token.encode() not in arguments) or (b"observe" not in arguments):
            raise ValueError(f"Cannot stop an unrecognized diagnostic process: {pid=}, {expected=}")

        # A pidfd keeps signals bound to this process even if its PID is reused.
        for number in (signal.SIGTERM, signal.SIGKILL):
            try:
                signal.pidfd_send_signal(descriptor, number)
            except ProcessLookupError:
                return

            if select.select([descriptor], [], [], 5)[0]:
                if number == signal.SIGKILL:
                    emit({"kind": "observer_forced_retirement"})

                return

        raise TimeoutError(f"Diagnostic observer retirement is unconfirmed: {pid=}, {expected=}")
    finally:
        os.close(descriptor)


def probe(host: str, port: int, socket_path: str, timeout: float, ca_file: str | None) -> None:
    from provider_core.provider_proxy import ServiceDestination, _health_destination

    started = time.time_ns()
    monotonic_started = time.monotonic_ns()
    destination = ServiceDestination((host, port), ca_file=Path(ca_file) if ca_file else None)
    result = _health_destination(destination, socket_path, time.monotonic() + timeout)

    emit(
        {
            "kind": "probe",
            "utc_started_ns": started,
            "utc_ended_ns": time.time_ns(),
            "monotonic_started_ns": monotonic_started,
            "monotonic_ended_ns": time.monotonic_ns(),
            "timeout_seconds": timeout,
            "network_namespace": os.stat("/proc/self/ns/net").st_ino,
            "http_requests_sent": 0,
            **result,
        }
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="role", required=True)
    primary = commands.add_parser("probe")

    primary.add_argument("--host", required=True)
    primary.add_argument("--port", required=True, type=int)
    primary.add_argument("--socket", required=True)
    primary.add_argument("--timeout", type=float, default=10)
    primary.add_argument("--ca-file")
    observer = commands.add_parser("observe")

    observer.add_argument("--resolver", action="append", required=True)
    observer.add_argument("--duration", type=float, required=True)
    observer.add_argument("--token", required=True)
    stop = commands.add_parser("stop-observer")

    stop.add_argument("--pid", type=int, required=True)
    stop.add_argument("--start-ticks", type=int, required=True)
    stop.add_argument("--token", required=True)
    options = parser.parse_args()

    if options.role == "probe":
        probe(options.host, options.port, options.socket, options.timeout, options.ca_file)
    elif options.role == "observe":
        observe(set(options.resolver), options.duration, options.token)
    else:
        stop_observer(options.pid, options.start_ticks, options.token)


if __name__ == "__main__":
    main()
