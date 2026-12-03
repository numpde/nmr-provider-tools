"""Project checked container membership and retirement into deployment decisions."""

import argparse
import json
import os
from pathlib import Path


def write_argv(path, arguments):
    """Write literal argv as NUL-separated bytes; the caller never evaluates text."""
    destination = Path(path)

    if not all((isinstance(value, str) and ("\0" not in value)) for value in arguments):
        raise ValueError("Deployment plan contains a non-text argument")

    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)

    with os.fdopen(descriptor, "wb") as stream:
        for value in arguments:
            stream.write(os.fsencode(value) + b"\0")


def inventory(root, project, inspect_path, output):
    root = str(Path(root).resolve(strict=True))

    # Docker emits one narrowly formatted JSON object per container. This file
    # intentionally excludes Config.Env and all other application secrets.
    containers = [json.loads(line) for line in Path(inspect_path).read_text().splitlines() if line]

    providers = []

    for container in containers:
        if (container["working_dir"] != root) or (container["project"] != project):
            raise ValueError(f"Cannot change deployment: container {container['id']} belongs to another checkout or project")

        if container["service"] == "provider":
            providers.append(container["id"])

    if len(providers) > 1:
        raise ValueError("Cannot change deployment: more than one provider is present")

    if containers and (not providers):
        raise RuntimeError("Cannot change deployment: workers remain but the provider is absent, so SDK retirement is unconfirmed; inspect the retained services")

    write_argv(output, providers)


def require_stopped(path):
    state = json.loads(Path(path).read_text())

    if (state["Running"] is not False) or (state["ExitCode"] != 0):
        raise RuntimeError(f"Provider retirement is unconfirmed: {state['Running']=}, {state['ExitCode']=}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    members = commands.add_parser("inventory")

    members.add_argument("root")
    members.add_argument("rendered")
    members.add_argument("inspect")
    members.add_argument("output")
    stopped = commands.add_parser("require-stopped")

    stopped.add_argument("state")
    args = parser.parse_args()

    if args.action == "inventory":
        inventory(args.root, json.loads(Path(args.rendered).read_text())["name"], args.inspect, args.output)
    else:
        require_stopped(args.state)


if __name__ == "__main__":
    main()
