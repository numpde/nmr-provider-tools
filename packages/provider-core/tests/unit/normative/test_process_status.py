"""Readiness identifies a fresh observation of the current process, not a Job outcome."""

import io
import json
import pathlib
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from provider_core.process_status import ProcessStatus, check_status, main


class ProcessStatusTests(unittest.TestCase):
    def test_cli_refusal_keeps_failure_location_without_echoing_private_status_values(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            ProcessStatus(root, "PRIVATE-STATUS-ROLE").refresh("ready")
            output = io.StringIO()
            with patch("sys.argv", ["status", str(root / "status.json"), "delivery"]), redirect_stderr(output), self.assertRaises(SystemExit) as raised:
                main()
            self.assertEqual(1, raised.exception.code)
            diagnostic = json.loads(output.getvalue()[output.getvalue().index("{"):])
            self.assertEqual("ValueError", diagnostic["exception_type"])
            self.assertTrue(diagnostic["frames"])
            for frame in diagnostic["frames"]:
                self.assertTrue(frame["file"])
                self.assertGreater(frame["line"], 0)
            self.assertNotIn("PRIVATE-STATUS-ROLE", output.getvalue())

    def test_operator_detail_ages_advance_and_writes_are_throttled(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            status = ProcessStatus(root, "delivery")
            details = {"queue": {"oldest_pending_age_seconds": 10}, "queue_observation_age_seconds": 2}

            status.refresh("ready", details=details)
            before = (root / "status.json").read_bytes()
            written = json.loads(before)["updated_monotonic"]

            with patch("provider_core.process_status.time.monotonic", return_value=written + 3):
                status.refresh("ready", details={"queue": None, "queue_observation_age_seconds": 0})
                self.assertEqual(before, (root / "status.json").read_bytes())
                output = io.StringIO()

                with patch("sys.argv", ["status", str(root / "status.json"), "delivery", "--details"]), redirect_stdout(output):
                    main()

                status_report = json.loads(output.getvalue())

                self.assertEqual(3, status_report["observation_age_seconds"])
                self.assertEqual(5, status_report["queue_observation_age_seconds"])
                self.assertEqual(13, status_report["queue"]["oldest_pending_age_seconds"])
                status.refresh("ready")
                self.assertNotIn("details", check_status(root / "status.json", "delivery"))

    def test_ready_working_and_retirement_have_distinct_meanings(self):
        with tempfile.TemporaryDirectory() as root:
            status = ProcessStatus(pathlib.Path(root), "reader")

            status.refresh("starting")

            with self.assertRaisesRegex(ValueError, "starting"):
                check_status(pathlib.Path(root) / "status.json", "reader")

            for phase in ("ready", "working"):
                status.refresh(phase)
                check_status(pathlib.Path(root) / "status.json", "reader")

            status.refresh("stopping")

            with self.assertRaisesRegex(ValueError, "stopping"):
                check_status(pathlib.Path(root) / "status.json", "reader")

            self.assertEqual(0o600, (pathlib.Path(root) / "status.json").stat().st_mode & 0o777)

    def test_stale_observation_and_reused_pid_are_not_ready(self):
        with tempfile.TemporaryDirectory() as root:
            status_path = pathlib.Path(root) / "status.json"
            status = ProcessStatus(pathlib.Path(root), "provider")

            status.refresh("ready")
            status_record = json.loads(status_path.read_bytes())

            with patch("provider_core.process_status.time.monotonic", return_value=status_record["updated_monotonic"] + 31):
                with self.assertRaises(ValueError):
                    check_status(status_path, "provider")

            status_record["start_ticks"] += 1

            status_path.write_text(json.dumps(status_record))

            with self.assertRaises(ValueError):
                check_status(status_path, "provider")

    def test_status_writer_does_not_follow_a_stale_temporary_symlink(self):
        with tempfile.TemporaryDirectory() as status_directory:
            root = pathlib.Path(status_directory)
            victim = root / "victim"

            victim.write_text("unchanged")
            (root / ".status.pending").symlink_to(victim)

            with self.assertRaises(OSError):
                ProcessStatus(root, "proxy").refresh("ready")

            self.assertEqual("unchanged", victim.read_text())

    def test_pending_hard_link_cannot_overwrite_the_published_observation(self) -> None:
        """Check the opened file before truncation, even when owner and mode match."""
        status_directory = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory()))
        reader_status = ProcessStatus(status_directory, "reader")

        reader_status.refresh("ready")
        published_status = status_directory / "status.json"
        ready_snapshot = published_status.read_bytes()

        (status_directory / ".status.pending").hardlink_to(published_status)

        with self.assertRaises(PermissionError):
            reader_status.refresh("stopping")

        self.assertEqual(ready_snapshot, published_status.read_bytes())

    def test_failed_replacement_leaves_previous_observation_only_until_expiry(self):
        with tempfile.TemporaryDirectory() as status_directory:
            root = pathlib.Path(status_directory)
            status = ProcessStatus(root, "reader")

            status.refresh("ready")
            before = (root / "status.json").read_bytes()

            with patch("provider_core.process_status.os.replace", side_effect=OSError("authored replacement failure")):
                with self.assertRaises(OSError):
                    status.refresh("stopping")

            self.assertEqual(before, (root / "status.json").read_bytes())
            check_status(root / "status.json", "reader")

            with patch("provider_core.process_status.time.monotonic", return_value=json.loads(before)["updated_monotonic"] + 31):
                with self.assertRaises(ValueError):
                    check_status(root / "status.json", "reader")
