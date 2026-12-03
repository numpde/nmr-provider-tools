"""Operation reporting snapshots survive failures in their source and sink."""

import asyncio
from contextlib import asynccontextmanager
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from nmr_diagnostics import DiagnosticError, Sensitive, Sensitivity, sensitivity

from provider_core.api_errors import ApiFailure
from provider_core.attempt_record import MAX_EVIDENCE_BYTES
from provider_core.attempt_shutdown import drain_attempts
from provider_core.diagnostic_reporting import ReportingSettings, admit_diagnostic
from provider_core.diagnostic_text import CredentialRedactingFormatter, OperatorNote
from provider_core.diagnostics import failure_evidence_json

from provider_core.job_service import (
    HostFailurePolicy,
    JobOffering,
    JobService,
    JobServicePolicy,
    serve_provider,
)

from provider_core.lifetime import ProviderLifetime
from provider_core.ownership import LiveAttemptLimits
from provider_core.validation.upstream.nmr.v1.hello import AnalysisOffering
from tests.fakes.job_service import JobApi, no_hello_retries


def operator_settings(*categories):
    return ReportingSettings.from_config(
        {
            "logging": {"level": "INFO"},
            "diagnostics": {"operator": list(categories)},
        }
    )


def private_failure():
    with sensitivity(Sensitivity.OPERATOR, independent=True):
        operator_fact = Sensitive("OPERATOR-DETAIL", Sensitivity.OPERATOR)
        external_fact = Sensitive("EXTERNAL-DETAIL", Sensitivity.EXTERNAL)
        public_fact = Sensitive("unlabelled-credential", Sensitivity.PUBLIC)

        return DiagnosticError(t"{operator_fact=}; {external_fact=}; {public_fact=}")


class ServiceReportingTests(unittest.IsolatedAsyncioTestCase):
    def test_malformed_diagnostic_settings_are_rejected_at_configuration_boundary(self):
        for diagnostics in (None, [], "public", False):
            with self.subTest(diagnostics=diagnostics), self.assertRaises(TypeError):
                ReportingSettings.from_config({
                    "logging": {"level": "INFO"},
                    "diagnostics": diagnostics,
                })

    def service(self, *, load_reporting=None, reporting=None, new_api=None, stopping=None):
        if stopping is None:
            stopping = asyncio.Event()

        return JobService(
            provider_ref="provider:reporting-test",
            offerings=(
                JobOffering(
                    announcement=AnalysisOffering("nmr_predict", "Reporting test"),
                    host=object(),
                    consumer_id="reporting-test",
                    generation="one",
                    new_session=lambda: None,
                ),
            ),
            host_failure_policy=HostFailurePolicy.STOP,
            limits=LiveAttemptLimits(1, 262144, 131072),
            display_name="Reporting test",
            description="A service with in-memory API ports",
            policy=JobServicePolicy(0.01, 10, 0.01, 0.01, 1),
            new_api=JobApi().new_api if new_api is None else new_api,
            new_delivery=lambda: None,
            stopping=stopping,
            execution_stopping=stopping,
            allowed_job_states=frozenset({"open"}),
            delivery_retry_initial_seconds=0.01,
            delivery_retry_max_seconds=0.02,
            observation_recovery=None,
            condition_recovery=None,
            new_hello_retry_policy=no_hello_retries,
            on_hello_accepted=None,
            pre_start_delay_seconds=None,
            diagnostic_secrets=("unlabelled-credential",),
            load_reporting=load_reporting,
            reporting=reporting,
        )

    def test_emergency_policy_is_explicit_public_only_and_reads_no_source(self):
        with patch.object(ReportingSettings, "load", side_effect=AssertionError("No emergency source read")):
            emergency = ReportingSettings.emergency()

            rendered = failure_evidence_json(
                private_failure(),
                secrets=("unlabelled-credential",),
                reporting=emergency,
                maximum_bytes=MAX_EVIDENCE_BYTES,
            ).decode()

        self.assertEqual("ERROR", emergency.logging_level_name)
        self.assertEqual(frozenset({Sensitivity.PUBLIC}), emergency.diagnostic_categories.operator_categories)
        self.assertEqual(frozenset(), emergency.diagnostic_categories.job_categories)
        self.assertEqual(frozenset(), emergency.diagnostic_categories.model_categories)
        self.assertNotIn("OPERATOR-DETAIL", rendered)
        self.assertNotIn("EXTERNAL-DETAIL", rendered)
        self.assertNotIn("unlabelled-credential", rendered)
        self.assertIn("[redacted]", rendered)
        self.assertEqual(emergency, ReportingSettings.from_config(emergency.as_config()))

    def test_ordinary_exc_info_is_restricted_while_explicit_projection_uses_its_snapshot(self):
        failure = private_failure()

        record = logging.LogRecord(
            "provider.test",
            logging.ERROR,
            __file__,
            1,
            "Operation failed",
            (),
            (type(failure), failure, failure.__traceback__),
        )

        with patch.object(ReportingSettings, "load", side_effect=AssertionError("No formatter source read")):
            ordinary = CredentialRedactingFormatter("%(message)s").format(record)

            restricted = failure_evidence_json(
                failure,
                secrets=("unlabelled-credential",),
                reporting=operator_settings("public"),
                maximum_bytes=MAX_EVIDENCE_BYTES,
            ).decode()

            configured = failure_evidence_json(
                failure,
                secrets=("unlabelled-credential",),
                reporting=operator_settings("public", "operator", "external"),
                maximum_bytes=MAX_EVIDENCE_BYTES,
            ).decode()

        self.assertIn("DiagnosticError", ordinary)
        self.assertNotIn("OPERATOR-DETAIL", ordinary)
        self.assertNotIn("EXTERNAL-DETAIL", ordinary)
        self.assertNotIn("OPERATOR-DETAIL", restricted)
        self.assertNotIn("EXTERNAL-DETAIL", restricted)
        self.assertIn("OPERATOR-DETAIL", configured)
        self.assertIn("EXTERNAL-DETAIL", configured)
        self.assertNotIn("unlabelled-credential", ordinary + restricted + configured)
        self.assertIs(record.exc_info[1], failure)

    def test_formatter_shares_one_output_budget_across_group_members(self):
        failure = ExceptionGroup("Unreviewed group prose", [RuntimeError(OperatorNote("x" * 2048)) for _ in range(40)])
        rendered = CredentialRedactingFormatter().formatException((type(failure), failure, None))

        self.assertEqual(1, rendered.count("[diagnostic details omitted]"))
        self.assertLessEqual(len(rendered), 16416)
        self.assertNotIn("Unreviewed group prose", rendered)
        self.assertIn("ExceptionGroup", rendered)

    async def test_initial_settings_failure_is_reported_once_without_starting_resources(self):
        original = PermissionError(13, "PRIVATE-SETTINGS-CONTENT")
        load_reporting = Mock(side_effect=original)
        entered = []
        new_service = Mock()

        @asynccontextmanager
        async def resources():
            entered.append(True)
            yield None

        with TemporaryDirectory() as directory:
            lifetime = ProviderLifetime(Path(directory))

            self.addCleanup(lifetime.close)

            with (
                self.assertLogs("provider_core.job_service", level="ERROR") as output,
                self.assertRaises(PermissionError) as caught,
            ):
                await serve_provider(
                    lifetime=lifetime,
                    resources=resources(),
                    new_service=new_service,
                    diagnostic_secrets=(),
                    load_reporting=load_reporting,
                )

            self.assertIs(original, caught.exception)
            load_reporting.assert_called_once_with()
            new_service.assert_not_called()
            self.assertEqual([], entered)
            self.assertEqual(1, len(output.records))
            self.assertIn("restricted emergency", output.output[0])
            self.assertIn("PermissionError", output.output[0])
            self.assertNotIn("PRIVATE-SETTINGS-CONTENT", output.output[0])
            self.assertIsNone(output.records[0].exc_info)
            diagnostic = json.loads(output.records[0].getMessage().split("diagnostic=", 1)[1])

            self.assertEqual("PermissionError", diagnostic["exception_type"])
            self.assertNotIn("errno", diagnostic)

            with self.assertRaises(BlockingIOError):
                ProviderLifetime(Path(directory)).open()

    async def test_initial_settings_and_emergency_sink_failures_both_propagate(self):
        original = ValueError("Invalid settings")
        output_failure = OSError("Operator sink refused")
        load_reporting = Mock(side_effect=original)

        @asynccontextmanager
        async def resources():
            self.fail("Settings failure must precede resources")
            yield None

        with TemporaryDirectory() as directory:
            lifetime = ProviderLifetime(Path(directory))

            self.addCleanup(lifetime.close)

            with (
                patch("provider_core.job_service.log.error", side_effect=output_failure),
                self.assertRaises(ExceptionGroup) as caught,
            ):
                await serve_provider(
                    lifetime=lifetime,
                    resources=resources(),
                    new_service=Mock(),
                    diagnostic_secrets=(),
                    load_reporting=load_reporting,
                )

        self.assertEqual((original, output_failure), caught.exception.exceptions)
        load_reporting.assert_called_once_with()

    async def test_startup_failure_uses_captured_settings_after_source_becomes_invalid(self):
        original = private_failure()

        with TemporaryDirectory() as directory:
            source = Path(directory) / "reporting.toml"

            source.write_text('[logging]\n'
                'level="INFO"\n'
                '[diagnostics]\n'
                'operator=["public"]\n')

            load_reporting = Mock(side_effect=lambda: ReportingSettings.load(source))
            lifetime_root = Path(directory) / "lifetime"

            lifetime_root.mkdir(mode=0o700)
            lifetime = ProviderLifetime(lifetime_root)

            self.addCleanup(lifetime.close)

            @asynccontextmanager
            async def resources():
                source.write_text("This is no longer valid TOML")
                raise original
                yield None

            with (
                self.assertLogs("provider_core.job_service", level="ERROR") as output,
                self.assertRaises(DiagnosticError) as caught,
            ):
                await serve_provider(
                    lifetime=lifetime,
                    resources=resources(),
                    new_service=Mock(),
                    diagnostic_secrets=("unlabelled-credential",),
                    load_reporting=load_reporting,
                )

        self.assertIs(original, caught.exception)
        load_reporting.assert_called_once_with()
        self.assertNotIn("restricted emergency", output.output[0])
        self.assertNotIn("OPERATOR-DETAIL", output.output[0])
        self.assertNotIn("EXTERNAL-DETAIL", output.output[0])
        self.assertNotIn("unlabelled-credential", output.output[0])

    async def test_supplied_startup_snapshot_is_reused_without_loading(self):
        settings = operator_settings("public")
        load_reporting = Mock(side_effect=AssertionError("Supplied snapshot must win"))
        phases = []

        @asynccontextmanager
        async def resources():
            phases.append("resources")
            yield None
            phases.append("retire")

        async def serve():
            phases.append("serve")

        with TemporaryDirectory() as directory:
            await serve_provider(
                lifetime=ProviderLifetime(Path(directory)),
                resources=resources(),
                new_service=lambda _, *, stopping: SimpleNamespace(serve=serve),
                diagnostic_secrets=(),
                reporting=settings,
                load_reporting=load_reporting,
            )

        load_reporting.assert_not_called()
        self.assertEqual(["resources", "serve", "retire"], phases)

    def test_service_captures_once_before_clients_and_reuses_policy_during_shutdown(self):
        settings = operator_settings("public", "operator", "external")
        load_reporting = Mock(return_value=settings)
        fixture = JobApi()

        def new_api():
            load_reporting.assert_called_once_with()

            return fixture.new_api()

        service = self.service(load_reporting=load_reporting, new_api=new_api)
        load_reporting.side_effect = OSError("The source is now unavailable")

        with self.assertLogs("provider_core.job_service", level="ERROR") as output:
            service.report_failure(private_failure())

        self.assertIs(settings, service.reporting)
        load_reporting.assert_called_once_with()
        self.assertIn("OPERATOR-DETAIL", output.output[0])
        self.assertIn("EXTERNAL-DETAIL", output.output[0])
        self.assertNotIn("unlabelled-credential", output.output[0])

    def test_supplied_service_snapshot_is_reused_without_loading(self):
        settings = operator_settings("public")
        load_reporting = Mock(side_effect=AssertionError("Supplied snapshot must win"))
        service = self.service(reporting=settings, load_reporting=load_reporting)

        self.assertIs(settings, service.reporting)
        load_reporting.assert_not_called()

    def test_initial_service_settings_failure_precedes_clients(self):
        original = OSError("Settings source unavailable")
        load_reporting = Mock(side_effect=original)
        new_api = Mock()

        with (
            self.assertLogs("provider_core.job_service", level="ERROR") as output,
            self.assertRaises(OSError) as caught,
        ):
            self.service(load_reporting=load_reporting, new_api=new_api)

        self.assertIs(original, caught.exception)
        load_reporting.assert_called_once_with()
        new_api.assert_not_called()
        self.assertIn("service reporting settings unavailable; restricted emergency", output.output[0])

    async def test_shutdown_drain_retains_original_after_reporting_source_disappears(self):
        settings = operator_settings("public")
        load_reporting = Mock(return_value=settings)
        service = self.service(load_reporting=load_reporting)
        load_reporting.side_effect = OSError("Settings source unavailable")
        original = private_failure()

        class Controller:
            shutdown_ready = True

            def request_stop(self):
                pass

            async def join(self):
                raise original

        with (
            self.assertLogs("provider_core.job_service", level="ERROR") as output,
            self.assertRaises(DiagnosticError) as caught,
        ):
            await drain_attempts((Controller(),), retry_seconds=0.01, report_failure=service.report_failure)

        self.assertIs(original, caught.exception)
        load_reporting.assert_called_once_with()
        self.assertNotIn("OPERATOR-DETAIL", output.output[0])
        self.assertNotIn("unlabelled-credential", output.output[0])

    async def test_discovery_retry_uses_service_snapshot_without_rereading_source(self):
        settings = operator_settings("public")
        load_reporting = Mock(return_value=settings)
        stopping = asyncio.Event()
        service = self.service(load_reporting=load_reporting, stopping=stopping)
        load_reporting.side_effect = OSError("The source is now unavailable")
        original = ApiFailure("Jobs GET", "Discovery temporarily unavailable", cause=private_failure())
        service.api.jobs = AsyncMock(side_effect=original)
        service.api.can_retry_job_discovery = Mock(return_value=True)
        service.pause = AsyncMock(side_effect=lambda _: stopping.set())

        with (
            patch("provider_core.job_service.admit_diagnostic", wraps=admit_diagnostic) as capture,
            self.assertLogs("provider_core.job_service", level="WARNING") as output,
        ):
            await service._discover(None)

        load_reporting.assert_called_once_with()
        self.assertIs(settings, capture.call_args.kwargs["reporting"])
        self.assertNotIn("OPERATOR-DETAIL", output.output[0])
        self.assertNotIn("EXTERNAL-DETAIL", output.output[0])
        self.assertNotIn("unlabelled-credential", output.output[0])
