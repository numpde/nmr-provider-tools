"""Deployment refuses storage contradictions before any engine mutation."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from nmr_diagnostics import Sensitivity, render, snapshot

from provider_core.deployment_capacity import require_source_capacity
from provider_core.deployment_errors import SourceCapacityRejected


MIB = 1024 * 1024


class SourceCapacityCommandTests(unittest.TestCase):
    def test_installed_reader_hook_controls_admission_and_preserves_unexpected_failures(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        request = directory / "request.json"

        request.write_text(
            json.dumps(
                {
                    "service": {"tmpfs": ["/tmp:size=576m"], "mem_limit": 1024 * MIB},
                    "scratch_path": "/tmp/native-scratch",
                    "retained_bytes": 256 * MIB,
                    "working_bytes": 64 * MIB,
                }
            )
        )

        for (hook_body, expected_status) in (
            (f"return {256 * MIB}", 0),
            (f"return {257 * MIB}", 2),
            ('raise RuntimeError("reader hook failed")', 1),
        ):
            with self.subTest(hook_body=hook_body):
                (directory / "reader.py").write_text("def source_staging_bytes():\n"
                    "    " + hook_body + "\n")

                result = subprocess.run(
                    [sys.executable, "-B", "-m", "provider_core.deployment_capacity", "reader", str(request)],
                    cwd=directory,
                    capture_output=True,
                    text=True,
                    check=False,
                )

                self.assertEqual(expected_status, result.returncode, msg=result.stderr)

                if expected_status == 0:
                    self.assertIs(True, json.loads(result.stdout))
                    self.assertEqual("", result.stderr)
                elif expected_status == 2:
                    self.assertEqual("", result.stdout)
                    self.assertEqual("check source deployment capacity", json.loads(result.stderr)["operation"])
                    self.assertIn("exceeding", result.stderr)
                else:
                    self.assertEqual("", result.stdout)
                    self.assertIn("RuntimeError: reader hook failed", result.stderr)


class SourceCapacityTests(unittest.TestCase):
    def require_capacity(self, service, **changes):
        allowances = dict(
            scratch_path="/tmp/native-scratch",
            retained_bytes=256 * MIB,
            staging_bytes=256 * MIB,
            working_bytes=64 * MIB,
        )

        allowances.update(changes)

        require_source_capacity(service, **allowances)

    def service(self):
        return {"tmpfs": ["/tmp:rw,nosuid,nodev,noexec,size=576m"], "mem_limit": "68719476736"}

    def test_declared_source_parser_and_work_allowances_fit_exactly(self):
        self.require_capacity(self.service())

    def test_increasing_upload_total_refuses_with_actual_operator_counts(self):
        with self.assertRaises(SourceCapacityRejected) as raised:
            self.require_capacity(self.service(), retained_bytes=257 * MIB)

        diagnostic = snapshot(raised.exception)
        operator = render(diagnostic, allowed=frozenset({Sensitivity.PUBLIC, Sensitivity.OPERATOR}))
        public = render(diagnostic, allowed=frozenset({Sensitivity.PUBLIC}))

        for count in (257 * MIB, 256 * MIB, 64 * MIB, 577 * MIB, 576 * MIB):
            self.assertIn(str(count), operator)
            self.assertNotIn(str(count), public)

        self.assertIn("Cannot deploy source reader", operator)

    def test_insufficient_container_memory_is_a_distinct_refusal(self):
        service = self.service()
        service["mem_limit"] = 575 * MIB

        with self.assertRaises(SourceCapacityRejected) as raised:
            self.require_capacity(service)

        self.assertIn("tmpfs usage is charged to container memory", str(raised.exception))

    def test_other_tmpfs_caps_do_not_pretend_to_be_memory_reservations(self):
        service = self.service()

        service["tmpfs"].append("/unrelated:size=128g")

        self.require_capacity(service)

    def test_larger_scratch_cap_is_not_an_allocation_of_container_memory(self):
        service = {"tmpfs": ["/tmp:size=2g"], "mem_limit": "1073741824"}

        self.require_capacity(service)

    def test_more_specific_persistent_mount_cannot_borrow_parent_tmpfs_capacity(self):
        for kind in ("bind", "volume"):
            with self.subTest(kind=kind):
                service = self.service()
                service["volumes"] = [{"type": kind, "source": "persistent", "target": "/tmp/native-scratch"}]

                with self.assertRaises(SourceCapacityRejected):
                    self.require_capacity(service)

    def test_operator_sees_offending_container_mount_without_public_disclosure(self):
        service = self.service()
        service["volumes"] = [{"type": "volume", "source": "PRIVATE_HOST_VOLUME", "target": "/tmp/native-scratch"}]

        with self.assertRaises(SourceCapacityRejected) as raised:
            self.require_capacity(service)

        diagnostic = snapshot(raised.exception)
        operator = render(diagnostic, allowed=frozenset({Sensitivity.PUBLIC, Sensitivity.OPERATOR}))
        public = render(diagnostic, allowed=frozenset({Sensitivity.PUBLIC}))

        self.assertIn("/tmp/native-scratch", operator)
        self.assertIn("mount_kind='volume'", operator)
        self.assertNotIn("/tmp/native-scratch", public)
        self.assertNotIn("PRIVATE_HOST_VOLUME", operator)

    def test_more_specific_tmpfs_owns_its_size(self):
        service = self.service()
        service["volumes"] = [{"type": "tmpfs", "target": "/tmp/native-scratch", "tmpfs": {"size": 575 * MIB}}]

        with self.assertRaises(SourceCapacityRejected):
            self.require_capacity(service)

        service["volumes"][0]["tmpfs"]["size"] = 576 * MIB

        self.require_capacity(service)

    def test_same_prefix_is_not_a_covering_mount(self):
        service = {"tmpfs": ["/tmp/native:size=576m"], "mem_limit": 1024 * MIB}

        with self.assertRaises(SourceCapacityRejected):
            self.require_capacity(service)

    def test_read_only_tmpfs_has_no_writable_source_capacity(self):
        short = {"tmpfs": ["/tmp:ro,size=576m"], "mem_limit": "1073741824"}

        long = {
            "volumes": [{"type": "tmpfs", "target": "/tmp", "tmpfs": {"size": 576 * MIB}, "read_only": True}],
            "mem_limit": "1073741824",
        }

        for service in (short, long):
            with self.subTest(service=service):
                with self.assertRaises(SourceCapacityRejected):
                    self.require_capacity(service)

    def test_duplicate_mounts_at_effective_target_are_ambiguous(self):
        service = self.service()
        service["volumes"] = [{"type": "tmpfs", "target": "/tmp", "tmpfs": {"size": 576 * MIB}}]

        with self.assertRaises(SourceCapacityRejected):
            self.require_capacity(service)

    def test_nested_mount_cannot_split_the_source_capacity(self):
        for kind in ("bind", "volume", "tmpfs"):
            with self.subTest(kind=kind):
                service = self.service()
                service["volumes"] = [{"type": kind, "target": "/tmp/native-scratch/subtree", "tmpfs": {"size": MIB}}]

                with self.assertRaises(SourceCapacityRejected):
                    self.require_capacity(service)

    def test_config_and_secret_file_mounts_cannot_shadow_scratch(self):
        for kind in ("configs", "secrets"):
            for target in ("/tmp/native-scratch", "/tmp/native-scratch/child"):
                with self.subTest(kind=kind, target=target):
                    service = self.service()
                    service[kind] = [{"source": "operator-input", "target": target}]

                    with self.assertRaises(SourceCapacityRejected):
                        self.require_capacity(service)

    def test_default_config_and_secret_mounts_outside_scratch_do_not_change_capacity(self):
        service = self.service()
        service["configs"] = [{"source": "runner-config"}]
        service["secrets"] = [{"source": "operator-input"}]

        self.require_capacity(service)

    def test_unknown_or_host_dependent_storage_limits_refuse(self):
        for declaration in ("/tmp", "/tmp:size=50%", "/tmp:size=0", "/tmp:size=576m,size=1g"):
            with self.subTest(declaration=declaration):
                with self.assertRaises(SourceCapacityRejected):
                    self.require_capacity({"tmpfs": [declaration], "mem_limit": 1024 * MIB})

        service = self.service()
        service["volumes_from"] = ["other"]

        with self.assertRaises(SourceCapacityRejected):
            self.require_capacity(service)

    def test_no_finite_memory_limit_refuses_capacity(self):
        for memory_limit in (None, 0, -1):
            with self.subTest(memory_limit=memory_limit):
                service = self.service()
                service["mem_limit"] = memory_limit

                with self.assertRaises(SourceCapacityRejected):
                    self.require_capacity(service)

    def test_unresolved_scratch_paths_are_not_container_mount_evidence(self):
        for scratch_path in ("tmp", "/tmp/../tmp/native", "/tmp/./native", "/tmp//native"):
            with self.subTest(scratch_path=scratch_path):
                with self.assertRaises(SourceCapacityRejected):
                    self.require_capacity(self.service(), scratch_path=scratch_path)

    def test_required_allowances_are_not_inferred_or_disabled(self):
        for field in ("retained_bytes", "staging_bytes", "working_bytes"):
            for count in (None, 0, -1, True):
                with self.subTest(field=field, count=count):
                    with self.assertRaises(SourceCapacityRejected):
                        self.require_capacity(self.service(), **{field: count})

    def test_supported_kernel_size_suffixes_match_numeric_byte_counts(self):
        for tmpfs_size in ("603979776", "589824K", "576M", "1G"):
            with self.subTest(tmpfs_size=tmpfs_size):
                self.require_capacity({"tmpfs": ["/tmp:size=" + tmpfs_size], "mem_limit": 1024 * MIB})
