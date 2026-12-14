"""Exercise issued source admission under an independent allocation ceiling."""

import importlib
from pathlib import Path
import resource
import sys


def main() -> None:
    (owner_path, action, target, fault_path) = sys.argv[1:]

    sys.path.insert(0, str(Path(owner_path).resolve().parents[1]))
    owner = importlib.import_module('acquisition_tool.source_update')

    # Sparse fault files exceed this process ceiling without occupying real RAM.
    allocation_bytes = 256 * 1024 * 1024

    resource.setrlimit(resource.RLIMIT_AS, (allocation_bytes, allocation_bytes))

    if action == 'growing':
        fault_path = Path(fault_path)
        fault_identity = fault_path.stat()
        native_fstat = owner.os.fstat

        def observe_then_grow(descriptor):
            observed = native_fstat(descriptor)

            if (observed.st_dev, observed.st_ino) == (fault_identity.st_dev, fault_identity.st_ino):
                with fault_path.open('r+b') as growing_file:
                    growing_file.truncate(512 * 1024 * 1024)

            return observed

        owner.os.fstat = observe_then_grow

    try:
        if action in {'verify', 'growing'}:
            owner.verify(Path(target))
        elif action == 'pin':
            owner.read_pin(Path(target))
        elif action == 'capture':
            owner.begin_setup(Path(target), archive=Path(fault_path))
        elif action == 'install':
            owner.install_setup(Path(target))
        elif action == 'admit':
            pin = owner.read_pin(Path(target) / 'inputs/release.json')

            owner._admit_archive(
                archive_bytes=Path(fault_path).read_bytes(),
                expected_archive_sha256=pin['archive_sha256'],
                expected_manifest_sha256=pin['manifest_sha256'],
            )
        else:
            raise AssertionError(f'{action=} is not a source-read scenario')
    except ValueError as refusal:
        print(refusal)
    else:
        raise AssertionError(f'{action=} must refuse the oversized input')


if __name__ == '__main__':
    main()
