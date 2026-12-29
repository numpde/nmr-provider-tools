"""Private process observations for container health checks and Hello receipts.

The caller already owns its directory exclusively. This snapshot neither admits
scientific operations nor proves their completion; those owners keep their own
protocols. Linux process start ticks prevent a recycled PID accepting stale state.
"""

from __future__ import annotations

from provider_core.container_guard import require_container

require_container()

import argparse
from datetime import UTC, datetime
import json
import logging
import os
import pathlib
import reprlib
import stat
import time
from typing import TYPE_CHECKING

from provider_core.tools import require_nonnegative_number
from provider_core.type_requirements import require_type
from provider_core.diagnostics import failure_evidence, failure_evidence_json


if TYPE_CHECKING:
    from provider_core.validation.upstream.nmr.v1.hello import HelloAccepted


def _start_ticks(pid):
    proc_stat_path = f"/proc/{pid}/stat"  # machine-string: the Linux procfs reader opens this exact /proc/<pid>/stat path.
    proc_stat_text = pathlib.Path(proc_stat_path).read_text()
    proc_stat_fields = proc_stat_text[proc_stat_text.rfind(")") + 2:].split()
    process_state = proc_stat_fields[0]

    if not (process_state not in ("Z", "X")):
        raise ValueError(f"{pid=} has exited with {process_state=}")

    return int(proc_stat_fields[19])


def _private_file(status_fd: int) -> None:
    status_stat = os.fstat(status_fd)

    if not stat.S_ISREG(file_mode := status_stat.st_mode):
        raise PermissionError(f"{status_fd=} has bad {file_mode=}")

    # A reader can still hold a replaced inode with zero links. Multiple
    # names would let truncating the pending file modify a published one.
    if not (status_stat.st_nlink <= 1):
        raise PermissionError(f"{status_fd=} has {status_stat.st_nlink=} hard links, expected at most one")

    effective_uid = os.geteuid()

    if not (status_stat.st_uid == effective_uid):
        raise PermissionError(f"{status_fd=}; {status_stat.st_uid=} ≠ {effective_uid=}")

    file_permissions = stat.S_IMODE(file_mode)

    if not (file_permissions == (required_permissions := 0o600)):
        raise PermissionError(f"{status_fd=}; {file_permissions=:#o} ≠ {required_permissions=:#o}")


class ProcessStatus:
    def __init__(self, directory, role):
        self.directory = directory
        self.role = role
        self.pid = os.getpid()
        self.start_ticks = _start_ticks(self.pid)
        self.phase = None
        self.details = None
        self.updated = float("-inf")

    def refresh(self, phase, *, details=None):
        now = time.monotonic()

        if (
            (phase == self.phase) and
            ((now - self.updated) < 5) and
            ((details == self.details) or ((details is not None) and (self.details is not None)))
        ):
            return

        status_record = dict(role=self.role, pid=self.pid, start_ticks=self.start_ticks, updated_monotonic=now, phase=phase)

        if details is not None:
            status_record["details"] = details

        _write_record(self.directory, status_record)
        (self.phase, self.details, self.updated) = (phase, details, now)


def _write_record(directory: pathlib.Path, status_record: dict) -> None:
    content = json.dumps(status_record, allow_nan=False, separators=(",", ":")).encode()
    pending = directory / ".status.pending"
    descriptor = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, 0o600)

    try:
        _private_file(descriptor)
        os.ftruncate(descriptor, 0)

        with os.fdopen(descriptor, "wb", closefd=False) as output:
            output.write(content)
    finally:
        os.close(descriptor)

    os.replace(pending, directory / "status.json")


def _read_record(path: pathlib.Path) -> dict:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)

    try:
        _private_file(descriptor)

        with os.fdopen(descriptor, "rb", closefd=False) as source:
            max_status_bytes = 4096
            status_bytes = source.read(max_status_bytes + 1)

        if not (len(status_bytes) <= max_status_bytes):
            raise ValueError(f"{len(status_bytes)=} should not exceed {max_status_bytes=}")

        return json.loads(status_bytes)
    finally:
        os.close(descriptor)


def _require_live_owner(status_record: dict) -> None:
    status_pid = status_record['pid']

    require_type(status_pid, int)

    if not (0 < status_pid):
        raise ValueError(f"{status_pid=} should be positive")

    status_start_ticks = status_record['start_ticks']

    require_type(status_start_ticks, int)

    if not (0 < status_start_ticks):
        raise ValueError(f"{status_start_ticks=} should be positive")

    observed_start_ticks = _start_ticks(status_pid)

    if not (observed_start_ticks == status_start_ticks):
        raise ValueError(f"{status_pid=}; {observed_start_ticks=} ≠ {status_start_ticks=}")


def read_status(path: pathlib.Path, role: str) -> dict:
    """Validate a process observation before any worker-specific freshness test."""
    status_record = _read_record(path)
    required_status_fields = { "role", "pid", "start_ticks", "updated_monotonic", "phase" }

    require_type(status_record, dict)

    if not (set(status_record) in (required_status_fields, required_status_fields | { "details" })):
        raise ValueError(f"{reprlib.repr(set(status_record))=} should contain only {required_status_fields=} and optional 'details'")

    if "details" in status_record:
        require_type(status_record["details"], dict)

    if not (status_record["role"] == role):
        raise ValueError(f"{reprlib.repr(status_record['role'])=} ≠ {reprlib.repr(role)=}")

    _require_live_owner(status_record)
    require_nonnegative_number(status_record["updated_monotonic"])

    if not (status_record["phase"] in (phases := ("ready", "working", "starting", "stopping", "held", "api-unconfirmed"))):
        raise ValueError(f"{status_record['phase']=} ∉ {phases=}")

    return status_record


# Each provider container has one aggregate Hello publisher and a private /tmp.
# repo-check: allow-module-constant
HELLO_DIRECTORY = pathlib.Path("/tmp/.provider-core-hello")


def _hello_directory() -> pathlib.Path:
    directory = HELLO_DIRECTORY
    metadata = directory.lstat()

    if not ((metadata.st_uid == os.geteuid()) and (metadata.st_mode == (stat.S_IFDIR | 0o700))):
        raise PermissionError(f"Cannot observe Hello: {directory} must be a private directory owned by the provider")

    return directory


def record_accepted_hello(accepted: HelloAccepted, offering_count: int) -> None:
    """Persist one verified receipt immediately, including rapid replacements and withdrawal."""

    try:
        HELLO_DIRECTORY.mkdir(mode=0o700, exist_ok=True)
        pid = os.getpid()

        _write_record(
            _hello_directory(),
            {
                "pid": pid,
                "start_ticks": _start_ticks(pid),
                "provider_ref": accepted.provider_ref,
                "accepted_at": accepted.accepted_at.isoformat(),
                "offering_count": offering_count,
            },
        )
    except (OSError, ValueError, IndexError) as cause:
        # A local observation failure cannot undo remote acceptance or prevent withdrawal.
        logging.getLogger(__name__).warning("Cannot record accepted Hello: %s (errno=%s)", type(cause).__name__, getattr(cause, "errno", None))


def last_accepted_hello(provider_ref: str) -> dict | None:
    """Read a live publisher's historical receipt independently of worker readiness."""

    try:
        record = _read_record(_hello_directory() / "status.json")

        if not (isinstance(record, dict) and (record.keys() == {"pid", "start_ticks", "provider_ref", "accepted_at", "offering_count"})):
            raise ValueError("Unexpected fields in the private Hello observation")

        _require_live_owner(record)

        if record["provider_ref"] == provider_ref:
            accepted_at = datetime.fromisoformat(record["accepted_at"])
            offering_count = record["offering_count"]
            max_offerings = 64

            if not (
                (accepted_at.tzinfo is UTC) and
                (accepted_at.isoformat() == record["accepted_at"]) and
                (type(offering_count) is int) and
                (0 <= offering_count <= max_offerings)
            ):
                raise ValueError("Cannot confirm a UTC Hello receipt with a valid offering count")

            return {"accepted_at": accepted_at.isoformat(), "offering_count": offering_count}
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError) as cause:
        logging.getLogger(__name__).warning("Cannot verify accepted Hello: %s (errno=%s)", type(cause).__name__, getattr(cause, "errno", None))

    return None


def check_status(path, role):
    status_record = read_status(path, role)

    observation_age_seconds = time.monotonic() - status_record["updated_monotonic"]
    max_observation_age_seconds = 30

    if not (0 <= observation_age_seconds <= max_observation_age_seconds):
        raise ValueError(f"{observation_age_seconds=} should be nonnegative and not exceed {max_observation_age_seconds=}")

    if not (status_record["phase"] in (ready_phases := ("ready", "working"))):
        raise ValueError(f"{status_record['phase']=} ∉ {ready_phases=}")

    return status_record


def main():
    parser = argparse.ArgumentParser(
        description="Check current private process readiness without opening an operation socket.",
    )

    parser.add_argument("path", type=pathlib.Path)
    parser.add_argument("role")
    display = parser.add_mutually_exclusive_group()

    display.add_argument("--describe", action="store_true")
    display.add_argument("--details", action="store_true")
    options = parser.parse_args()

    try:
        if options.describe:
            status_record = read_status(options.path, options.role)
            observation_age_seconds = time.monotonic() - status_record["updated_monotonic"]

            if not (0 <= observation_age_seconds):
                raise ValueError(f"{observation_age_seconds=} should be nonnegative")

            process_phase = status_record["phase"]
            age_milliseconds = int(observation_age_seconds * 1000)
            process_id = status_record["pid"]
            start_ticks = status_record["start_ticks"]

            print(
                f"{process_phase}|{age_milliseconds}|{process_id}|{start_ticks}",  # machine-string: shell callers parse this four-field pipe-delimited readiness record.
            )
        else:
            status_record = check_status(options.path, options.role)

            if options.details:
                if not ("details" in status_record):
                    raise ValueError(f"{status_record.keys()=} should include 'details'")

                age = time.monotonic() - status_record["updated_monotonic"]
                details = dict(status_record["details"])

                if "queue_observation_age_seconds" in details:
                    details["queue_observation_age_seconds"] += age

                if (details.get("queue") is not None) and (details["queue"].get("oldest_pending_age_seconds") is not None):
                    details["queue"]["oldest_pending_age_seconds"] += age

                print(json.dumps({ "observation_age_seconds": age, **details }, sort_keys=True, allow_nan=False))
    except (OSError, TypeError, ValueError, KeyError) as cause:
        evidence = failure_evidence(cause, secrets=())
        content = failure_evidence_json(evidence, secrets=(), maximum_bytes=16384)
        parser.exit(1, "Process readiness not confirmed: " + content.decode("utf-8") + "\n")


if __name__ == "__main__":
    main()
