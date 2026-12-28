"""Install an engine-scoped user timer backed only by native daemon GC policy."""

import hashlib
import os
import pathlib
import reprlib
import stat
import subprocess
import sys
import tempfile

if __name__ == "__main__":
    # Load the maintained checkout and its pure type helper under isolated Python
    repository_root = pathlib.Path(__file__).resolve().parents[2]

    sys.path.insert(0, str(repository_root / "packages/type-requirements/src"))
    sys.path.insert(0, str(repository_root))

from operations.docker.adapters.cache_gc import configure_gc, validate_daemon_config_command, write_daemon_config

from operations.docker.validation.upstream.cache_gc import (
    builder_gc,
    decode_daemon_config,
    gc_enabled,
    gc_has_custom_policy,
    gc_thresholds,
)


def native_config(daemon_config_path):
    if not daemon_config_path.is_absolute():
        raise ValueError(f"{reprlib.repr(daemon_config_path)=} should be absolute")

    canonical_daemon_config_path = daemon_config_path.resolve()

    if not (canonical_daemon_config_path == daemon_config_path):
        raise ValueError(f"{reprlib.repr(daemon_config_path)=} should match {reprlib.repr(canonical_daemon_config_path)=}")

    if daemon_config_path.is_symlink():
        raise ValueError(f"{reprlib.repr(daemon_config_path)=} should not be a symlink")

    if not daemon_config_path.is_file():
        raise ValueError(f"{reprlib.repr(daemon_config_path)=} should reference a regular file")

    daemon_config_uid = daemon_config_path.stat().st_uid
    caller_uid = os.getuid()

    if not (daemon_config_uid == caller_uid):
        raise ValueError(f"{daemon_config_uid=} should match {caller_uid=} for {reprlib.repr(daemon_config_path)=}")

    configuration_bytes = daemon_config_path.read_bytes()

    return (configuration_bytes, decode_daemon_config(configuration_bytes))


def configured(document):
    # Installer profile only; live collection reads the operator's native file
    proposed_configuration = configure_gc(
        document,
        enabled=True,
        reserved_space="10GB",
        max_used_space="32GB",
        min_free_space="20GB",
    )

    limits(proposed_configuration)

    return proposed_configuration


def limits(document):
    gc_settings = builder_gc(document)

    if not gc_enabled(gc_settings):
        return None

    has_custom_gc_policy = gc_has_custom_policy(gc_settings)

    if has_custom_gc_policy:
        raise ValueError(f"{has_custom_gc_policy=} should be False for a threshold-based prune timer")

    return gc_thresholds(gc_settings)


def argument(command_argument):
    if (not command_argument) or (any(((ord(c) < 32) or (ord(c) == 127)) for c in command_argument)):
        raise ValueError(f"{reprlib.repr(command_argument)=} should be nonempty and contain no control characters")

    # Systemd specifiers remain literal. ExecStart's ':' prefix below disables
    # environment substitution; no shell interprets these captured arguments.
    return '"' + command_argument.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%') + '"'


def unit_files(root, context, endpoint, config):
    expected_endpoint_prefix = "unix:///"

    if not endpoint.startswith(expected_endpoint_prefix):
        raise ValueError(f"{reprlib.repr(endpoint)=} should start with {expected_endpoint_prefix=}")

    name = "engine-cache-gc-" + hashlib.sha256(endpoint.encode()).hexdigest()[:16]

    command = " ".join(
        argument(command_argument)
        for command_argument in (
            "/usr/bin/env",
            "XDG_DATA_HOME=" + (os.environ.get("XDG_DATA_HOME") or str(pathlib.Path.home() / ".local/share")),
            "/bin/bash",
            str(root / "hub/bootstrap/acquisition_tool/maintain_source.sh"),
            "exec",
            "--root",
            str(root),
            "--",
            "/bin/bash",
            str(root / "operations/docker/engine_cache_gc.sh"),
            "run",
            context,
            endpoint,
            str(config),
        )
    )

    service = (
        "[Unit]\n"
        "Description=Unused BuildKit cache collection for one local engine\n"
        "\n"
        "[Service]\n"
        "Type=oneshot\n"
        "TimeoutStartSec=360\n"
        "ExecStart=:" + command + "\n"
    )

    timer = (
        f"[Unit]\n"
        f"Description=Periodic unused BuildKit cache collection\n"
        f"\n"
        f"[Timer]\n"
        f"OnCalendar=hourly\n"
        f"RandomizedDelaySec=15min\n"
        f"Persistent=true\n"
        f"Unit={name}.service\n"
        f"\n"
        f"[Install]\n"
        f"WantedBy=timers.target\n"  # machine-string: systemd parses this timer unit, including its Unit= service reference
    )

    return (name, service, timer)


def install(root, context, endpoint, daemon_config_path):
    (original_bytes, daemon_configuration) = native_config(daemon_config_path)
    proposed_configuration = configured(daemon_configuration)
    (unit_name, service_document, timer_document) = unit_files(root, context, endpoint, daemon_config_path)

    (temporary_fd, temporary_name) = tempfile.mkstemp(
        prefix=".daemon-gc-",
        suffix=".json",
        dir=daemon_config_path.parent,
    )

    temporary_path = pathlib.Path(temporary_name)

    try:
        with os.fdopen(temporary_fd, "w", encoding="utf-8") as output:
            os.fchmod(output.fileno(), stat.S_IMODE(daemon_config_path.stat().st_mode))
            write_daemon_config(proposed_configuration, output)
            output.flush()
            os.fsync(output.fileno())

        # Validation never starts or restarts the selected daemon. Reject the
        # candidate before changing the operator's native policy file.
        validation = subprocess.run(
            validate_daemon_config_command(temporary_path),
            capture_output=True,
            timeout=30,
            check=False,
        )

        if validation.returncode:
            raise ValueError(
                f"{validation.returncode=} should be zero; {reprlib.repr(validation.stderr)=}; "
                f"{reprlib.repr(daemon_config_path)=} is unchanged"
            )

        current_configuration_bytes = daemon_config_path.read_bytes()

        if current_configuration_bytes != original_bytes:
            configuration_sha256 = hashlib.sha256(current_configuration_bytes).hexdigest()
            expected_configuration_sha256 = hashlib.sha256(original_bytes).hexdigest()

            raise ValueError(
                f"{configuration_sha256=} should match {expected_configuration_sha256=} "
                f"before replacing {reprlib.repr(daemon_config_path)=}"
            )

        temporary_path.replace(daemon_config_path)
    finally:
        temporary_path.unlink(missing_ok=True)

    try:
        configuration_directory = subprocess.run(
            ["systemd-path", "user-configuration"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()

        unit_directory = pathlib.Path(configuration_directory) / "systemd/user"

        unit_directory.mkdir(parents=True, exist_ok=True)

        timer_unit = (
            f"{unit_name}.timer"  # machine-string: systemctl selects the installed timer by its exact unit filename
        )

        (unit_directory / (unit_name + ".service")).write_text(service_document)
        (unit_directory / timer_unit).write_text(timer_document)
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True, timeout=30)

        subprocess.run(
            ["systemctl", "--user", "enable", "--now", timer_unit],
            check=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as activation_failure:
        raise RuntimeError(
            "Native GC settings were saved, but timer installation or activation "
            f"could not be confirmed ({activation_failure!s}). Inspect the user timer and retry installation. "
            "No engine was restarted."
        ) from activation_failure

    print(
        f"Installed {timer_unit=}. Native GC thresholds are read each run. "
        f"Native daemon policy applies at its next planned restart; no engine was restarted."
    )


def collection_policy(daemon_config_path, socket_path, *, scheduled):
    """Check the socket before recording a prune whose outcome could remain unknown."""
    (_, daemon_configuration) = native_config(daemon_config_path)
    thresholds = limits(daemon_configuration)
    if thresholds is None:
        return "disabled"

    try:
        socket_mode = socket_path.stat().st_mode
    except FileNotFoundError:
        if scheduled and not socket_path.is_symlink():
            print(f"Skipping scheduled cache collection. Engine socket {socket_path!s} is absent.", file=sys.stderr)
            return "offline"
        raise

    if not stat.S_ISSOCK(socket_mode):
        raise ValueError(f"Expected a local engine socket at {socket_path!s}")
    return "\n".join(thresholds)


def main():
    try:
        if (len(sys.argv) == 4) and sys.argv[1] in ("manual", "scheduled"):
            print(collection_policy(pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3]), scheduled=sys.argv[1] == "scheduled"))
        elif (sys.argv[1:2] == ["install"]) and (len(sys.argv) == 6):
            (root, context, endpoint, config) = sys.argv[2:]

            install(pathlib.Path(root), context, endpoint, pathlib.Path(config))
        else:
            raise ValueError(
                f"{reprlib.repr(sys.argv[1:])=} should select 'manual|scheduled <daemon.json> <socket>' or "
                f"'install <root> <context> <endpoint> <daemon.json>'; use the maintained cache-GC target"
            )

        return 0
    # silent-defaults: allow-exception-outcome -- Failed installation exits with failure; proof=tests/repository/test_checker_cache_gc.py::EngineCacheGCTests.test_timer_failure_reports_saved_native_policy
    except (OSError, subprocess.SubprocessError, TypeError, ValueError, RuntimeError) as failure:
        # diagnostic-flow: allow-exception-text-flattening -- Final local operator stderr retains native configuration and timer context, without an API/model recipient; proof=tests/repository/test_checker_cache_gc.py::EngineCacheGCTests.test_timer_failure_reports_saved_native_policy
        print(f"Engine cache GC failed. {failure!s}", file=sys.stderr)

        return 2


if __name__ == "__main__":
    raise SystemExit(main())
