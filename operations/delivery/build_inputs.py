"""Admit the issued SDK artifact within Wheelhouse's checked environment.

Wheelhouse owns dependency selection, hashes, installation and graph validation.
Delivery owns only the exact public SDK release it is publishing as a service.
"""

import argparse
import json
from pathlib import Path


def check_release(*, release_pin: Path, checked_selection: Path) -> dict[str, str]:
    """Require the issued wheel identity in the already checked selection."""
    release_identity = json.loads(release_pin.read_bytes())
    wheel_name = f"provider_core-{release_identity['version']}-py3-none-any.whl"

    selected_wheels = [
        artifact_entry
        for artifact_entry in json.loads(checked_selection.read_bytes())["artifact_entries"]
        if artifact_entry["filename"] == wheel_name
    ]

    if not ((len(selected_wheels) == 1) and (selected_wheels[0]["sha256"] == release_identity["wheel_sha256"])):
        raise ValueError(f"Cannot build delivery: checked artifacts do not contain issued SDK wheel {wheel_name} with its release SHA-256")

    return {"version": release_identity["version"], "wheel_sha256": release_identity["wheel_sha256"]}


def main() -> None:
    """Report the admitted release identity to the fixed delivery build recipe."""
    parser = argparse.ArgumentParser(description=__doc__)

    parser.add_argument("--pin", required=True, type=Path)
    parser.add_argument("--checked", required=True, type=Path)
    arguments = parser.parse_args()

    print(json.dumps(check_release(release_pin=arguments.pin, checked_selection=arguments.checked), sort_keys=True))


if __name__ == "__main__":
    main()
