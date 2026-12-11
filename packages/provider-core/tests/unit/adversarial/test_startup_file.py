"""Preserve read failure and close evidence without swallowing interruption."""

import os
import pathlib
import tempfile
import unittest
from unittest.mock import patch

from provider_core.startup_file import StartupFileRejected, read_startup_file


class StartupFileOwnershipTests(unittest.TestCase):
    def test_same_size_write_during_read_does_not_publish_a_generation(self) -> None:
        """The descriptor owner refuses mixed bytes even when file size is stable."""
        native_read = os.read

        with tempfile.TemporaryDirectory() as directory:
            startup_path = pathlib.Path(directory) / 'configuration'

            startup_path.write_bytes(b'original')
            changed = False

            def read_then_replace_contents(descriptor: int, size: int) -> bytes:
                nonlocal changed
                content = native_read(descriptor, size)

                if not changed:
                    changed = True

                    startup_path.write_bytes(b'modified')

                return content

            with (
                patch('provider_core.startup_file.os.read', side_effect=read_then_replace_contents),
                self.assertRaises(StartupFileRejected) as rejected,
            ):
                read_startup_file(startup_path, maximum_bytes=1024)

            self.assertIn('changed during startup acquisition', str(rejected.exception))

    def test_read_and_close_failures_keep_the_original_read_outcome(self):
        native_close = os.close

        with tempfile.TemporaryDirectory() as directory:
            startup_path = pathlib.Path(directory) / "configuration"

            startup_path.write_bytes(b"configuration")

            for (read_failure, expected_type) in [
                (OSError("Read failed"), StartupFileRejected),
                (KeyboardInterrupt("Read interrupted"), KeyboardInterrupt),
            ]:
                with self.subTest(expected_type=expected_type):
                    close_failure = OSError("Close failed")

                    def fail_after_close(descriptor):
                        # Release the real test descriptor before simulating a close error
                        native_close(descriptor)

                        raise close_failure

                    with (
                        patch("provider_core.startup_file.os.read", side_effect=read_failure),
                        patch("provider_core.startup_file.os.close", side_effect=fail_after_close),
                        self.assertRaises(expected_type) as rejected,
                    ):
                        read_startup_file(startup_path, maximum_bytes=1024)

                    if isinstance(read_failure, KeyboardInterrupt):
                        self.assertIs(read_failure, rejected.exception)
                        self.assertIsInstance(rejected.exception.__cause__, StartupFileRejected)
                        self.assertEqual((close_failure,), rejected.exception.__cause__.cleanup_failures)
                    else:
                        self.assertIs(read_failure, rejected.exception.cause)
                        self.assertEqual((close_failure,), rejected.exception.cleanup_failures)


class StartupFileAdmissionTests(unittest.TestCase):
    def test_size_boundary_and_public_write_permissions(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = pathlib.Path(temporary) / 'definition.toml'

            path.write_bytes(b'abcd')
            path.chmod(0o644)
            self.assertEqual(b'abcd', read_startup_file(path, maximum_bytes=4))

            with self.assertRaises(StartupFileRejected):
                read_startup_file(path, maximum_bytes=3)

            for mode in (0o664, 0o646):
                path.chmod(mode)

                with self.subTest(mode=mode), self.assertRaises(StartupFileRejected):
                    read_startup_file(path, maximum_bytes=4)

    def test_private_material_requires_private_mode(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = pathlib.Path(temporary) / 'key'

            path.write_bytes(b'key')

            for mode in (0o400, 0o600):
                path.chmod(mode)
                self.assertEqual(b'key', read_startup_file(path, maximum_bytes=3, secret=True))

            path.chmod(0o644)

            with self.assertRaises(StartupFileRejected):
                read_startup_file(path, maximum_bytes=3, secret=True)

    def test_symlink_and_directory_are_not_startup_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = pathlib.Path(temporary)
            target = directory / 'target'

            target.write_bytes(b'input')
            link = directory / 'link'

            link.symlink_to(target)

            for path in (link, directory):
                with self.subTest(path=path.name), self.assertRaises(StartupFileRejected):
                    read_startup_file(path, maximum_bytes=64)

    def test_fifo_refuses_without_waiting_for_a_writer(self):
        import subprocess
        import sys

        with tempfile.TemporaryDirectory() as temporary:
            path = pathlib.Path(temporary) / 'fifo'

            os.mkfifo(path)

            result = subprocess.run(
                [
                    sys.executable,
                    '-B',
                    '-c',
                    'import sys\n'
                    'from provider_core.startup_file import read_startup_file, StartupFileRejected\n'
                    'try:\n'
                    ' read_startup_file(sys.argv[1], maximum_bytes=64)\n'
                    'except StartupFileRejected:\n'
                    ' raise SystemExit(0)\n'
                    'raise SystemExit(1)\n',
                    str(path),
                ],
                capture_output=True,
                timeout=5,
            )

            self.assertEqual(0, result.returncode, result.stderr)
