"""Download pinned bootstrap source using the reviewed maintenance package.

Release publication has its own owner under operations/release. This maintenance
command needs only Python's standard library and a public HTTPS download.
"""

import argparse
import json
import pathlib
import tempfile

from acquisition_tool import source_update
from acquisition_tool.adapters.public_release import download_asset
from acquisition_tool.dns import capture_dns_servers
from provider_core.bound_http_proxy import bound_proxy


def update(*, source_directory: pathlib.Path, pin_file: pathlib.Path, interface: str) -> dict:
    """Replace clean checked-in source through the maintenance package's importer."""

    source_directory = pathlib.Path(source_directory).absolute()

    source_update.verify(source_directory)
    release_pin = source_update.read_pin(pin_file)

    asset_name = (
        f"acquisition-owner-{release_pin['version']}.tar.gz"  # machine-string: acquisition source asset filename
    )

    source_published = False

    try:
        with tempfile.TemporaryDirectory(prefix="provider-tools-release-") as download_directory:
            archive_path = pathlib.Path(download_directory) / asset_name
            captured_pin = pathlib.Path(download_directory) / "release-pin.json"

            # The offline importer must use the pin selected before the transfer
            captured_pin.write_text(json.dumps(release_pin), encoding="ascii")

            release_tag = f"v{release_pin['version']}"  # machine-string: selected release tag

            with bound_proxy(interface, dns_servers=capture_dns_servers(interface)) as proxy_port:
                download_asset(
                    "numpde/nmr-provider-tools",
                    release_tag,
                    asset_name,
                    archive_path,
                    timeout_seconds=60,
                    proxy_port=proxy_port,
                )

            # The source is published only after the last route handler joins.
            release_manifest = source_update.import_archive(source_directory, captured_pin, archive_path)

            source_published = True
    except BaseException as download_failure:
        if source_published:
            download_failure.add_note(
                f"Acquisition source was published at {source_directory=}; release-download cleanup failed."
            )

        raise

    return release_manifest


def main() -> None:
    """Download and authenticate the selected bootstrap update explicitly."""

    arguments_parser = argparse.ArgumentParser(description=__doc__)

    arguments_parser.add_argument("--source-dir", type=pathlib.Path, required=True)
    arguments_parser.add_argument("--pin-file", type=pathlib.Path, required=True)

    arguments_parser.add_argument(
        "--interface",
        required=True,
        help="Named host interface for DNS and source transfer."
    )

    arguments = arguments_parser.parse_args()

    update(source_directory=arguments.source_dir, pin_file=arguments.pin_file, interface=arguments.interface)


if __name__ == "__main__":
    main()
