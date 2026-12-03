"""Provider exclusion survives service, resource and cancellation failures."""

import asyncio
import json
import logging
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from provider_core.job_service import serve_provider
from provider_core.diagnostic_reporting import ReportingSettings
from provider_core.lifetime import ProviderLifetime


class ProviderServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_exclusion_covers_startup_service_and_cleanup(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            lifetime = ProviderLifetime(root)
            phases = []

            def observe(phase):
                phases.append(phase)

                with self.assertRaises(BlockingIOError):
                    ProviderLifetime(root).open()

            @asynccontextmanager
            async def resources():
                observe("start")
                yield "ready"
                observe("retire")

            async def serve():
                observe("serve")

            def new_service(started, *, stopping):
                self.assertEqual(started, "ready")
                self.assertFalse(stopping.is_set())

                return SimpleNamespace(serve=serve)

            await serve_provider(lifetime=lifetime, resources=resources(), new_service=new_service, diagnostic_secrets=())
            self.assertEqual(phases, ["start", "serve", "retire"])
            ProviderLifetime(root).open().close()

    async def test_failures_keep_exclusion_and_original_failure(self):
        for phase in ("startup", "construction", "service", "retirement", "cancellation"):
            with self.subTest(phase=phase), TemporaryDirectory() as directory:
                root = Path(directory)
                lifetime = ProviderLifetime(root)
                failure = asyncio.CancelledError() if phase == "cancellation" else RuntimeError(phase)
                retired = []

                @asynccontextmanager
                async def resources():
                    try:
                        if phase == "startup":
                            raise failure

                        yield "ready"
                    finally:
                        retired.append(True)

                        if phase == "retirement":
                            raise failure

                async def serve():
                    if phase in ("service", "cancellation"):
                        raise failure

                def new_service(started, *, stopping):
                    if phase == "construction":
                        raise failure

                    return SimpleNamespace(serve=serve)

                self.addCleanup(lifetime.close)

                with self.assertRaises(type(failure)) as caught:
                    await serve_provider(lifetime=lifetime, resources=resources(), new_service=new_service, diagnostic_secrets=())

                self.assertIs(caught.exception, failure)
                self.assertEqual(retired, [True])

                with self.assertRaises(BlockingIOError):
                    ProviderLifetime(root).open()

                lifetime.close()

    async def test_stop_signal_reaches_service_without_cancelling_resource_entry(self):
        with TemporaryDirectory() as directory:
            phases = []
            signal = []

            @contextmanager
            def signals(request_stop):
                signal.append(request_stop)
                yield

            @asynccontextmanager
            async def resources():
                signal[0]()
                phases.append("started")
                yield None
                phases.append("retired")

            def new_service(started, *, stopping):
                async def serve():
                    self.assertTrue(stopping.is_set())
                    phases.append("served")

                return SimpleNamespace(serve=serve)

            with patch("provider_core.job_service.termination_signals", signals):
                await serve_provider(lifetime=ProviderLifetime(Path(directory)), resources=resources(), new_service=new_service, diagnostic_secrets=())

            self.assertEqual(phases, ["started", "served", "retired"])

    async def test_startup_operator_report_honors_restricted_categories_and_redacts_credentials(self):
        from nmr_diagnostics import DiagnosticError, Sensitive, Sensitivity, sensitivity, snapshot
        from provider_core.process_wire import frame, decode_frame

        with sensitivity(Sensitivity.OPERATOR, independent=True):
            configured_workers = 0
            artifact_uri = Sensitive("UNLABELLED-STARTUP-CREDENTIAL", Sensitivity.OPERATOR)
            sample = Sensitive("PRIVATE-JOB-MATERIAL", Sensitivity.INPUT)
            original = DiagnosticError(t"{configured_workers=}; {artifact_uri=}; {sample=}")

        occurrence = snapshot(original).occurrence

        try:
            raise original
        except DiagnosticError as raised:
            received = decode_frame(frame(raised)[4:])

        retired = []

        @asynccontextmanager
        async def resources():
            try:
                raise received
                yield
            finally:
                retired.append(True)

        def new_service(started, *, stopping):
            raise AssertionError("Failed startup reached service construction")

        with TemporaryDirectory() as directory:
            lifetime = ProviderLifetime(Path(directory))

            self.addCleanup(lifetime.close)

            with self.assertLogs("provider_core.job_service", level="ERROR") as output, self.assertRaises(type(received)) as caught:
                await serve_provider(lifetime=lifetime, resources=resources(), new_service=new_service,
                    diagnostic_secrets=("UNLABELLED-STARTUP-CREDENTIAL",),
                    load_reporting=lambda: ReportingSettings.from_config({
                        "logging": {"level": "INFO"},
                        "diagnostics": {"operator": ["public", "operator"]},
                    }))

            self.assertIs(received, caught.exception)
            self.assertEqual([True], retired)
            report = json.loads(output.records[0].getMessage().split("diagnostic=", 1)[1])

            self.assertEqual(occurrence, report["diagnostic_ref"])
            self.assertIn("configured_workers=0", report["message"])
            self.assertNotIn("UNLABELLED-STARTUP-CREDENTIAL", output.output[0])
            self.assertNotIn("PRIVATE-JOB-MATERIAL", output.output[0])
            self.assertIn(Path(__file__).name, report["message"])
            self.assertIsNone(output.records[0].exc_info)

            with self.assertRaises(BlockingIOError):
                ProviderLifetime(Path(directory)).open()

    async def test_failed_startup_reporting_preserves_original_failure_and_exclusion(self):
        original = RuntimeError("startup failed")
        reporting = OSError("operator output unavailable")

        class FailedOutput(logging.Handler):
            def emit(self, record):
                raise reporting

        handler = FailedOutput()
        logger = logging.getLogger("provider_core.job_service")

        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)

        @asynccontextmanager
        async def resources():
            raise original
            yield

        with TemporaryDirectory() as directory:
            lifetime = ProviderLifetime(Path(directory))

            self.addCleanup(lifetime.close)

            with self.assertRaises(BaseExceptionGroup) as failure:
                await serve_provider(lifetime=lifetime, resources=resources(), new_service=lambda *args, **kwargs: None, diagnostic_secrets=())

            self.assertEqual((original, reporting), failure.exception.exceptions)

            with self.assertRaises(BlockingIOError):
                ProviderLifetime(Path(directory)).open()
