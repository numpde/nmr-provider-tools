"""Docker-backed stream logging is independent of terminal result delivery."""

import errno
import io
import json
import logging
import unittest
import os
from unittest.mock import patch

from provider_core.api_errors import ApiFailure
from provider_core.delivery_logging import DeliveryNotices
from provider_core.diagnostic_reporting import ReportingSettings
from provider_core.delivery_worker import DeliveryWorkerFailed
from provider_core.transport import HttpResponse


class DeliveryLoggingTests(unittest.TestCase):
    def test_namespace_thresholds_apply_to_the_isolated_delivery_logger(self):
        cases = (
            ("WARNING", (("provider_core", "INFO"),), logging.INFO, True),
            ("INFO", (("provider_core.delivery", "WARNING"),), logging.INFO, False),
            ("WARNING", (("provider_core", "INFO"), ("provider_core.delivery", "ERROR")), logging.INFO, False),
            ("WARNING", (("provider_core", "ERROR"), ("provider_core.delivery", "INFO")), logging.INFO, True),
            ("WARNING", (("provider_core.delivery", "INFO"), ("provider_core", "ERROR")), logging.INFO, True),
            ("WARNING", (("provider_core.delivery_extra", "INFO"),), logging.INFO, False),
            ("WARNING", (("application", "INFO"),), logging.INFO, False),
            ("ERROR", (("provider_core.delivery", "NOTSET"),), logging.DEBUG, True),
        )

        for (level, namespaces, severity, emitted) in cases:
            with self.subTest(level=level, namespaces=namespaces):
                settings = ReportingSettings.from_config(
                    {
                        "logging": {"level": level, "namespaces": dict(namespaces)},
                        "diagnostics": {"operator": ["public"]},
                    }
                )

                output = io.StringIO()
                notices = DeliveryNotices(output, secrets=(), reporting=settings)

                self.addCleanup(notices.close)
                notices(None, {"event": "namespace_notice"}, severity=severity)
                self.assertEqual(emitted, bool(output.getvalue()))
                self.assertEqual(0, notices.status()["output_failures"])
                self.assertIs(settings, notices.reporting)

    def test_namespace_reconfiguration_does_not_mutate_global_logging(self):
        root = logging.getLogger()
        registered_delivery = logging.getLogger("provider_core.delivery")
        before = (root.level, tuple(root.handlers), registered_delivery.level, tuple(registered_delivery.handlers))
        output = io.StringIO()

        initial = ReportingSettings.from_config(
            {
                "logging": {"level": "ERROR", "namespaces": {"provider_core.delivery": "INFO"}},
                "diagnostics": {"operator": ["public"]},
            }
        )

        notices = DeliveryNotices(output, secrets=(), reporting=initial)

        self.addCleanup(notices.close)
        notices(None, {"event": "first"})

        restricted = ReportingSettings.from_config(
            {
                "logging": {"level": "INFO", "namespaces": {"provider_core.delivery": "ERROR"}},
                "diagnostics": {"operator": ["public"]},
            }
        )

        notices.configure_reporting(restricted)
        notices(None, {"event": "hidden"})
        notices.configure_reporting(initial)
        notices(None, {"event": "restored"})
        self.assertEqual(["first", "restored"], [json.loads(line)["event"] for line in output.getvalue().splitlines()])
        self.assertIsNot(registered_delivery, notices.logger)

        self.assertEqual(
            before,
            (root.level, tuple(root.handlers), registered_delivery.level, tuple(registered_delivery.handlers))
        )

    def policy(self, *categories, level="INFO"):
        return ReportingSettings.from_config(
            {"logging": {"level": level}, "diagnostics": {"operator": list(categories)}}
        )

    def test_notice_fields_and_failure_details_use_the_service_snapshot(self):
        output = io.StringIO()
        settings = self.policy("public")
        notices = DeliveryNotices(output, secrets=(), reporting=settings)

        self.addCleanup(notices.close)
        failure = RuntimeError("EXTERNAL_MESSAGE")

        failure.add_note("EXTERNAL_NOTE")

        with patch.object(ReportingSettings, "load", side_effect=AssertionError("Notice reread settings")):
            notices(
                failure,
                {
                    "event": "delivery_retry",
                    "job_ref": "job:PRIVATE_INPUT",
                    "retry_seconds": 3,
                    "unreviewed_extension": "EXTERNAL_FACT",
                    "operation": "fail",
                },
            )

        document = json.loads(output.getvalue())

        self.assertEqual("delivery_retry", document["event"])
        self.assertEqual("fail", document["operation"])
        self.assertEqual("RuntimeError", document["failure"]["exception_type"])
        self.assertNotIn("job_ref", document)
        self.assertNotIn("retry_seconds", document)
        self.assertNotIn("EXTERNAL", output.getvalue())
        self.assertIs(settings, notices.reporting)

    def test_input_operator_and_external_permissions_are_independent(self):
        for (category, expected) in (
            ("input", {"job_ref", "body_sha256"}),
            ("operator", {"provider_ref", "retry_seconds"}),
            ("external", {"extension"}),
        ):
            with self.subTest(category=category):
                output = io.StringIO()
                notices = DeliveryNotices(output, secrets=(), reporting=self.policy(category))

                self.addCleanup(notices.close)

                notices(
                    None,
                    {
                        "event": "delivery_retry",
                        "job_ref": "job:input",
                        "body_sha256": "sha256:input",
                        "provider_ref": "provider:example",
                        "retry_seconds": 1,
                        "extension": "external",
                    },
                )

                self.assertEqual(expected, set(json.loads(output.getvalue())))

    def test_reconfiguration_changes_disclosure_and_severity_together(self):
        output = io.StringIO()
        notices = DeliveryNotices(output, secrets=(), reporting=self.policy("public", "input"))

        self.addCleanup(notices.close)
        notices(None, {"event": "before", "job_ref": "job:first"})
        notices.configure_reporting(self.policy("public", level="WARNING"))
        (admitted_logger, admitted_policy) = (notices.logger, notices.reporting)

        with self.assertRaises(TypeError):
            notices.configure_reporting({"logging_level_name": "INFO"})

        self.assertIs(admitted_logger, notices.logger)
        self.assertIs(admitted_policy, notices.reporting)
        notices(None, {"event": "suppressed_success"})
        notices(RuntimeError("PRIVATE"), {"event": "after", "job_ref": "job:second"})
        notices.configure_reporting(self.policy("public", "input"))
        notices(None, {"event": "restored_success", "job_ref": "job:third"})
        (before, after, restored) = map(json.loads, output.getvalue().splitlines())

        self.assertEqual("job:first", before["job_ref"])
        self.assertEqual("after", after["event"])
        self.assertNotIn("job_ref", after)
        self.assertEqual("restored_success", restored["event"])
        self.assertEqual("job:third", restored["job_ref"])
        self.assertNotIn("suppressed_success", output.getvalue())

    def test_external_disclosure_still_redacts_each_sink_secrets_before_bounding(self):
        output = io.StringIO()

        notices = DeliveryNotices(
            output,
            secrets=("PROVIDER_ONE_KEY", "PROVIDER_TWO_KEY"),
            reporting=self.policy("public", "external")
        )

        self.addCleanup(notices.close)
        failure = RuntimeError("PROVIDER_ONE_KEY")

        failure.add_note("PROVIDER_TWO_KEY token=PRIVATE_TOKEN")
        notices(failure, {"event": "delivery_failed", "extension": "PROVIDER_TWO_KEY"})
        self.assertIn("[redacted]", output.getvalue())

        for secret in ("PROVIDER_ONE_KEY", "PROVIDER_TWO_KEY", "PRIVATE_TOKEN"):
            self.assertNotIn(secret, output.getvalue())

        self.assertLessEqual(len(output.getvalue().encode()), 65537)

    def test_oversized_unreviewed_fact_refuses_output_without_affecting_delivery(self):
        output = io.StringIO()
        notices = DeliveryNotices(output, secrets=(), reporting=self.policy("public", "external"))

        self.addCleanup(notices.close)
        notices(None, {"event": "delivery_published", "extension": "x" * 131072})
        self.assertEqual("", output.getvalue())
        self.assertEqual(1, notices.status()["output_failures"])

    def test_non_scalar_unreviewed_fact_is_retained_as_output_failure(self):
        output = io.StringIO()
        notices = DeliveryNotices(output, secrets=(), reporting=self.policy("public", "external"))

        self.addCleanup(notices.close)
        notices(None, {"event": "delivery_published", "extension": {"secret": "PRIVATE"}})
        self.assertEqual("", output.getvalue())
        self.assertEqual(1, notices.status()["output_failures"])
        self.assertIn("delivery notice", str(notices.latest_failure[2]))
        self.assertNotIn("PRIVATE", str(notices.latest_failure[2]))

    def _large_log_record(self):
        output = io.StringIO()
        notices = DeliveryNotices(output, secrets=(), reporting=ReportingSettings())

        self.addCleanup(notices.close)
        failures = []

        for _ in range(4):
            api = ApiFailure(
                "publish Attempt failure",
                "owned diagnostic " * 500,
                response=HttpResponse(503, ((b"x-request-id", b"request:delivery"),), b"PRIVATE_BODY"),
            )

            failures.append(
                DeliveryWorkerFailed(
                    cause=api,
                    api_failure=api,
                    cleanup_failures=(OSError(errno.EIO, "PRIVATE_NATIVE"),),
                    api_receipt_received=False,
                )
            )

        notices(ExceptionGroup("Independent binding failures", failures), {"event": "delivery_failed"})

        return (output.getvalue(), notices)

    def test_record_larger_than_pipe_atomic_limit_still_reaches_the_owned_stream(self):
        (rendered, notices) = self._large_log_record()

        self.assertGreater(len(rendered.encode()), 4096)
        report = json.loads(rendered)

        self.assertEqual(report["event"], "delivery_failed")
        self.assertIn("owned diagnostic", rendered)
        self.assertIn("[truncated]", rendered)
        self.assertIn('"status":503', rendered)
        self.assertIn('"errno":5', rendered)
        self.assertEqual(notices.status()["output_failures"], 0)

    @unittest.skipIf(os.environ.get("PRIVACY_TESTS", "1") == "0", "Privacy tests disabled")
    def test_large_log_record_omits_response_and_native_text(self):
        (rendered, _notices) = self._large_log_record()

        self.assertNotIn("PRIVATE", rendered)

    def _failed_output_status(self):
        class BrokenStream:
            def write(self, content):
                raise BrokenPipeError(errno.EPIPE, "PRIVATE_SINK_DETAIL")

            def flush(self):
                pass

        notices = DeliveryNotices(BrokenStream(), secrets=("PRIVATE_SECRET",), reporting=ReportingSettings())

        self.addCleanup(notices.close)
        notices(None, {"event": "delivery_published", "provider_ref": "provider:example"})

        return notices.status()

    def test_failed_output_retains_safe_health_and_never_raises_into_publication(self):
        status = self._failed_output_status()

        self.assertEqual(status["output_failures"], 1)
        self.assertEqual(status["last_failure_type"], "BrokenPipeError")
        self.assertEqual(status["last_failure_errno"], errno.EPIPE)
        self.assertEqual(status["last_failed_event"], "delivery_published")

    @unittest.skipIf(os.environ.get("PRIVACY_TESTS", "1") == "0", "Privacy tests disabled")
    def test_output_health_omits_sink_details(self):
        self.assertNotIn("PRIVATE", json.dumps(self._failed_output_status()))

    @unittest.skipIf(os.environ.get("PRIVACY_TESTS", "1") == "0", "Privacy tests disabled")
    def test_known_credentials_and_credential_fields_are_redacted_before_stream_output(self):
        output = io.StringIO()
        notices = DeliveryNotices(output, secrets=("PRIVATE_SECRET",), reporting=ReportingSettings())

        self.addCleanup(notices.close)

        notices(
            ApiFailure("publish Attempt failure", 'token="PRIVATE_TOKEN"'),
            {
                "event": "delivery_retry",
                "safe_detail": "PRIVATE_SECRET",
            },
        )

        self.assertNotIn("PRIVATE", output.getvalue())
