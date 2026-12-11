"""Consume admitted startup bytes without later pathname reads.

Ports nmrnet-repro 29fb2f45d5a987b43767f782f88748dbeddc30c5,
nmrnet_provider/config.py::read_startup_file/_read_contents. Parent mounts remain
host-granted; the final descriptor owns regular-file, mode, size and close proof.
"""

from provider_core.container_guard import require_container

require_container()

from dataclasses import dataclass, field
import os
import stat
from pathlib import Path
from string.templatelib import Template
from typing import LiteralString

from nmr_diagnostics import Sensitive, Sensitivity

from .tools import require_absolute_path
from .validation.errors import ValueRejected


class StartupFileRejected(ValueRejected):
    """Safe file-admission context; original read/close causes stay protected."""

    # silent-defaults: allow-contract -- Metadata refusal can precede a native error; independent close failures can follow either refusal or interruption.
    def __init__(self, message: Template | LiteralString, *, cause=None, cleanup_failures=()):
        super().__init__(message)
        (self.cause, self.cleanup_failures) = (cause, tuple(cleanup_failures))


@dataclass(frozen=True, slots=True)
class StartupFileSnapshot:
    """One admitted byte capture and its same-descriptor local generation."""

    content: bytes = field(repr=False)
    generation: tuple[int, int, int, int]


def file_generation(metadata: os.stat_result) -> tuple[int, int, int, int]:
    """Distinguish replacement and rollback without coupling identity to atime."""

    return (metadata.st_dev, metadata.st_ino, metadata.st_mtime_ns, metadata.st_ctime_ns)


def read_startup_file(path: Path | str, *, maximum_bytes: int, secret: bool = False) -> bytes:
    """Keep the public bytes API on the same descriptor capture owner."""

    return capture_startup_file(path, maximum_bytes=maximum_bytes, secret=secret).content


def _admit_startup_metadata(file_stat: os.stat_result, *, path: Path, maximum_bytes: int, secret: bool) -> None:
    """Keep public/private metadata admission separate from descriptor retirement."""
    file_mode = file_stat.st_mode
    permissions = stat.S_IMODE(file_mode)
    startup_path = Sensitive(str(path), Sensitivity.OPERATOR)

    if not stat.S_ISREG(file_mode):
        observed_file_mode = Sensitive(oct(file_mode), Sensitivity.PUBLIC)

        raise StartupFileRejected(t"{startup_path=} should be a regular file; {observed_file_mode=}")

    # Negating > preserves the existing handling of unordered bounds such as NaN
    if not (not (file_stat.st_size > maximum_bytes)):
        file_bytes = Sensitive(file_stat.st_size, Sensitivity.OPERATOR)
        allowed_file_bytes = Sensitive(maximum_bytes, Sensitivity.PUBLIC)

        raise StartupFileRejected(t"{startup_path=}: {file_bytes=} exceeds {allowed_file_bytes=}")

    if secret:
        expected_owner_id = os.geteuid()

        if not (file_stat.st_uid == expected_owner_id):
            observed_owner_id = Sensitive(file_stat.st_uid, Sensitivity.OPERATOR)
            expected_owner_id = Sensitive(expected_owner_id, Sensitivity.OPERATOR)

            raise StartupFileRejected(t"{startup_path=}: {observed_owner_id=} should match {expected_owner_id=}")

        allowed_permissions = (0o400, 0o600)

        if not (permissions in allowed_permissions):
            allowed_permission_modes = Sensitive(
                tuple(
                    oct(permission)
                    for permission in allowed_permissions
                ),
                Sensitivity.PUBLIC
            )

            observed_permissions = Sensitive(oct(permissions), Sensitivity.PUBLIC)

            raise StartupFileRejected(t"{startup_path=}: {observed_permissions=} ∉ {allowed_permission_modes=}")
    else:
        allowed_owner_ids = (0, os.geteuid())

        if not (file_stat.st_uid in allowed_owner_ids):
            observed_owner_id = Sensitive(file_stat.st_uid, Sensitivity.OPERATOR)
            allowed_owner_ids = Sensitive(allowed_owner_ids, Sensitivity.OPERATOR)

            raise StartupFileRejected(t"{startup_path=}: {observed_owner_id=} ∉ {allowed_owner_ids=}")

        if not ((permissions & 0o022) == 0):
            observed_permissions = Sensitive(oct(permissions), Sensitivity.PUBLIC)

            raise StartupFileRejected(t"{startup_path=}: {observed_permissions=} should forbid group and other writes")


# silent-defaults: allow-contract -- Public configuration and CA inputs forbid group/other writes; credentials additionally require private caller-owned 0400/0600 files.
def capture_startup_file(path: Path | str, *, maximum_bytes: int, secret: bool = False) -> StartupFileSnapshot:
    """Publish bytes and generation only after a stable read and successful close."""

    try:
        path = require_absolute_path(path)
    except (TypeError, ValueError) as cause:
        raise StartupFileRejected("Cannot admit a startup file path", cause=cause) from None

    try:
        startup_file_fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as cause:
        startup_path = Sensitive(str(path), Sensitivity.OPERATOR)

        raise StartupFileRejected(
            t"{startup_path=} could not be opened as a regular file without a final symlink.",
            cause=cause
        ) from None

    (startup_bytes, read_failure, close_failure) = (None, None, None)

    try:
        file_stat = os.fstat(startup_file_fd)

        _admit_startup_metadata(file_stat, path=path, maximum_bytes=maximum_bytes, secret=secret)
        startup_path = Sensitive(str(path), Sensitivity.OPERATOR)

        startup_bytes = bytearray()

        while len(startup_bytes) <= maximum_bytes:
            part = os.read(startup_file_fd, maximum_bytes + 1 - len(startup_bytes))

            if not part:
                break

            startup_bytes.extend(part)

        if not ((len(startup_bytes) == file_stat.st_size) and (not (len(startup_bytes) > maximum_bytes))):
            read_bytes = Sensitive(len(startup_bytes), Sensitivity.OPERATOR)
            file_bytes = Sensitive(file_stat.st_size, Sensitivity.OPERATOR)
            allowed_file_bytes = Sensitive(maximum_bytes, Sensitivity.PUBLIC)

            raise StartupFileRejected(t"{startup_path=}: {read_bytes=} should match {file_bytes=} within {allowed_file_bytes=}")

        if file_generation(file_stat) != file_generation(os.fstat(startup_file_fd)):
            raise StartupFileRejected(t"{startup_path=} changed during startup acquisition; retry using stable inputs.")

        startup_bytes = bytes(startup_bytes)
    except BaseException as cause:  # ruffer: ignore[ruff-BLE001] -- Descriptor close must also join after interruption.
        read_failure = cause

    try:
        os.close(startup_file_fd)
    except OSError as cause:
        close_failure = cause

    if not ((read_failure is None) or isinstance(read_failure, Exception)):
        if not (close_failure is None):
            raise read_failure from StartupFileRejected(
                "Startup file close also failed during interruption.",
                cause=read_failure.__cause__,
                cleanup_failures=(close_failure,),
            )

        raise read_failure

    if not ((read_failure is None) and (close_failure is None)):
        if not ((not isinstance(read_failure, StartupFileRejected)) or (close_failure is not None)):
            raise read_failure

        # silent-defaults: allow-contract -- A successful close contributes no cleanup failure; the original read failure remains primary.
        cleanup_failures = () if close_failure is None else (close_failure,)

        raise StartupFileRejected(
            "Startup file could not be read and closed; no runtime resources were acquired.",
            cause=read_failure,
            cleanup_failures=cleanup_failures,
        ) from None

    return StartupFileSnapshot(startup_bytes, file_generation(file_stat))
