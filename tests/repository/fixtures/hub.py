"""Issue the actual host dependency for operation-owner fixtures."""

import hashlib
import json
import os
import tarfile
import tempfile
import unittest
from pathlib import Path
import subprocess

from acquisition_tool.source_update import verify
from hub.work import directory_lease
from tests.repository.test_acquisition_bundle import AcquisitionBundleTests


def issued_hub(test_case: unittest.TestCase, checkout_root: Path) -> dict[str, str]:
    """Install and lease one authenticated issued release for a private checkout."""
    fixture_root = Path(test_case.enterContext(tempfile.TemporaryDirectory()))
    builder = AcquisitionBundleTests()
    (release_source, wheel, _identity, bootstrap_pin) = builder.fixture(fixture_root)
    archive_path = fixture_root / "release.tar.gz"
    release_record = builder.build(fixture_root, archive_path, release_source, wheel, bootstrap_pin)
    release_root = fixture_root / "release"

    release_root.mkdir()

    with tarfile.open(archive_path) as release_archive:
        release_archive.extractall(release_root, filter="data")

    manifest_sha256 = release_record["source_files"]["acquisition-manifest.json"]["sha256"]
    manifest = verify(release_root, expected_manifest_sha256=manifest_sha256)

    release_pin = {
        "version": manifest["release_version"],
        "archive_sha256": hashlib.sha256(archive_path.read_bytes()).hexdigest(),
        "manifest_sha256": manifest_sha256,
    }

    pin_path = checkout_root / "hub/release.json"

    pin_path.parent.mkdir(parents=True, exist_ok=True)
    pin_path.write_text(json.dumps(release_pin, sort_keys=True) + "\n")
    xdg_data_home = fixture_root / "xdg"
    setup_environment = os.environ | {"XDG_DATA_HOME": str(xdg_data_home)}
    maintenance_script = release_root / "acquisition_tool/maintain_source.sh"

    subprocess.run(
        [
            "bash",
            str(maintenance_script),
            "setup-import",
            "--root",
            str(checkout_root),
            "--archive",
            str(archive_path),
        ],
        env=setup_environment,
        check=True,
        timeout=60,
    )

    subprocess.run(
        ["bash", str(maintenance_script), "bootstrap-update", "--root", str(checkout_root)],
        env=setup_environment,
        check=True,
        timeout=30,
    )

    installed_release = xdg_data_home / "hub/releases" / release_pin["archive_sha256"]

    test_case.enterContext(directory_lease(installed_release, exclusive=False))

    return {
        "HUB_RELEASE_ROOT": str(installed_release),
        "HUB_RELEASE_PIN": json.dumps(release_pin, sort_keys=True),
        "HUB_CHECKOUT_ROOT": str(checkout_root),
        "PYTHONPATH": os.pathsep.join((str(checkout_root), str(installed_release))),
        "XDG_DATA_HOME": str(xdg_data_home),
    }
