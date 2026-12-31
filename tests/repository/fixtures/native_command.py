#!/usr/bin/env python3
"""Corrupt readiness only for the selected acquisition removal client."""

from tools.container_guard import require_container

require_container()

import json
import os
import pathlib
import sys


def corrupt_removal_ready(source: pathlib.Path) -> None:
    """Record the selected client before making its readiness receipt invalid."""
    anchor = int(source.read_text())
    anchor_directory = pathlib.Path("/proc", str(anchor))
    command = anchor_directory.joinpath("cmdline").read_bytes().split(b"\0")[:-1]

    if not (command[-4:-1] == [b"rm", b"--force", b"--volumes"]):
        return

    role = pathlib.Path(os.environ["ENGINE_STATE"], "role-" + os.fsdecode(command[-1]))

    if not (role.is_file() and (role.read_text().strip() == os.environ["NATIVE_CORRUPT_REMOVAL_ROLE"])):
        return

    assert anchor == os.getppid()

    identity = {
        "anchor": anchor,
        "directory": str(source.parent),
        "command": [
            os.fsdecode(part)
            for part in command
        ],
        "start": anchor_directory.joinpath("stat").read_text().rsplit(")", 1)[1].split()[19],
        "group": os.getpgid(anchor),
        "session": os.getsid(anchor),
    }

    control = pathlib.Path(os.environ["NATIVE_CONTROL"])
    pending = control.with_name(control.name + ".pending")

    pending.write_text(json.dumps(identity))
    pending.replace(control)
    source.write_bytes(b"not-the-anchor\n")


if __name__ == "__main__":
    if pathlib.Path(sys.argv[-1]).name == "status.ready":
        corrupt_removal_ready(pathlib.Path(sys.argv[-2]))

    os.execv("/bin/mv", ["mv", *sys.argv[1:]])
