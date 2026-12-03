"""One analysis keeps its reporting snapshot across real scientific calls."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

from nmr_diagnostics import DiagnosticError, Sensitivity, render

from provider_core.analysis_calls import AnalysisCalls
from provider_core.diagnostic_reporting import ReportingSettings
from provider_core.embedded_host import InProcessExecutionHost
from provider_core.hosting import Invocation, NotAdmitted, OperationPolicy, Outcome, observe_completion, settle_cleanup
from provider_core.process_host import ProcessExecutionHost
from provider_core.process_wire import decoded_error_evidence
from provider_core.scientific import Analysis, Contribution, operation
from tests.fakes.runner import RunningSupervisor


@dataclass(frozen=True, slots=True, kw_only=True)
class ProbeInput:
    value: int


@dataclass(frozen=True, slots=True, kw_only=True)
class ProbeResult:
    value: int
    process_id: int
    root_level: int
    namespace_level: int


class ReportingProbeRejected(DiagnosticError, ValueError):
    pass


class ReportingProbeAnalysis(Analysis):
    def initialize(self) -> None:
        (self.contribution.root / "analysis-initialized").touch()


class ReportingProbe(Contribution):
    analysis_type = ReportingProbeAnalysis

    def __init__(self, *, startup):
        super().__init__()
        self.root = Path(startup["root"])
        self.calls = 0

    @operation()
    def inspect_policy(self, *, value: ProbeInput) -> ProbeResult:
        self.calls += 1

        return ProbeResult(
            value=value.value + self.calls,
            process_id=os.getpid(),
            root_level=logging.getLogger().getEffectiveLevel(),
            namespace_level=logging.getLogger("reporting_probe.child").getEffectiveLevel(),
        )

    @operation()
    def reject(self, *, value: ProbeInput) -> ProbeResult:
        try:
            raise OSError("REPORTING-EXTERNAL-SNAPSHOT-CANARY")
        except OSError as cause:
            raise ReportingProbeRejected(t"Reporting probe rejected") from cause


def construct_reporting_probe(*, startup):
    return ReportingProbe(startup=startup)


def reporting_policy(*, external, level, namespace_level):
    return ReportingSettings.from_config(
        {
            "logging": {"level": level, "namespaces": {"reporting_probe": namespace_level}},
            "diagnostics": {
                "operator": ["public", "external"] if external else ["public"],
                "job": ["public"],
                "model": [],
            },
        }
    )


class ReportingHostCases:
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(prefix="analysis-reporting-")))
        self.first = reporting_policy(external=True, level="ERROR", namespace_level="DEBUG")
        self.second = reporting_policy(external=False, level="WARNING", namespace_level="CRITICAL")
        self.loader = Mock(return_value=self.second)
        self.policy = OperationPolicy(5, 5, 5, 4096, 4096)

        await self.start_host()
        self.loader.reset_mock()

    def open_analysis(self, **options):
        return self.host.open_analysis(
            allocations=frozenset({self.hosted.allocation}),
            retain_results=False,
            **options,
        )

    async def invoke(self, analysis, method, value):
        binding = self.hosted.call(method=method)

        operation_handle = analysis.submit(
            Invocation(
                target=self.hosted.reference(method=method),
                payload=binding.encode_input(value=ProbeInput(value=value)),
                states={},
                reservation=analysis.reservation(allocation=self.hosted.allocation),
                policy=self.policy,
            )
        )

        self.assertNotIsInstance(operation_handle, NotAdmitted)

        async with asyncio.timeout(10):
            observation = await observe_completion(operation_handle)

        return (operation_handle, observation, binding)

    async def inspect(self, analysis, value):
        (operation_handle, observation, binding) = await self.invoke(analysis, ReportingProbe.inspect_policy, value)

        self.assertIs(Outcome.SUCCEEDED, observation.outcome)
        encoded = await operation_handle.read_result(observation.result)
        result = binding.result_codec.decode(encoded)

        await settle_cleanup(operation_handle.release_result(observation.result))

        return result

    async def test_explicit_snapshot_bypasses_loader_and_survives_loader_changes(self):
        self.loader.side_effect = AssertionError("An explicit snapshot must not reload host settings")
        original_loader = self.host.load_reporting
        analysis = self.open_analysis(reporting=self.first)

        self.assertIs(self.first, analysis.reporting)
        self.assertIs(original_loader, self.host.load_reporting)
        self.loader.assert_not_called()

        self.host.load_reporting = Mock(return_value=self.second)
        first_result = await self.inspect(analysis, 10)
        second_result = await self.inspect(analysis, 20)

        self.assertEqual((11, 22), (first_result.value, second_result.value))
        self.assertEqual(first_result.process_id, second_result.process_id)
        self.assertIs(self.first, analysis.reporting)
        self.assertEqual("ERROR", analysis.reporting.logging_level_name)
        self.assertEqual((("reporting_probe", "DEBUG"),), analysis.reporting.logging_namespaces)
        self.host.load_reporting.assert_not_called()
        await settle_cleanup(analysis.close())

    async def test_omitted_snapshot_loads_once_for_each_analysis(self):
        self.loader.return_value = self.first
        analysis = self.open_analysis()

        self.loader.assert_called_once_with()
        self.loader.return_value = self.second

        await self.inspect(analysis, 1)
        await self.inspect(analysis, 2)
        self.assertIs(self.first, analysis.reporting)
        self.loader.assert_called_once_with()
        await settle_cleanup(analysis.close())

        replacement = self.open_analysis()

        self.assertIs(self.second, replacement.reporting)
        self.assertEqual(2, self.loader.call_count)
        await settle_cleanup(replacement.close())

    async def test_invalid_explicit_snapshot_refuses_without_allocating_or_running_science(self):
        for invalid in (object(), {}, False):
            with self.subTest(invalid_type=type(invalid).__name__):
                with self.assertRaises(TypeError):
                    self.open_analysis(reporting=invalid)

                self.loader.assert_not_called()
                self.assertFalse((self.root / "analysis-initialized").exists())

        analysis = self.open_analysis(reporting=self.first)
        result = await self.inspect(analysis, 0)

        self.assertEqual(1, result.value)
        await settle_cleanup(analysis.close())

    async def test_invalid_loader_result_does_not_occupy_allocation(self):
        self.loader.return_value = object()

        with self.assertRaises(TypeError):
            self.open_analysis()

        self.loader.assert_called_once_with()
        self.assertFalse((self.root / "analysis-initialized").exists())
        analysis = self.open_analysis(reporting=self.first)

        await self.inspect(analysis, 0)
        await settle_cleanup(analysis.close())


class EmbeddedReportingTests(ReportingHostCases, unittest.IsolatedAsyncioTestCase):
    async def start_host(self):
        self.host = await self.enterAsyncContext(
            InProcessExecutionHost(
                input_bytes=8192,
                result_bytes=8192,
                state_values=1,
                progress_records=1,
                initialization_seconds=5,
                retirement_seconds=5,
                load_reporting=self.loader,
            )
        )

        self.hosted = self.host.adopt(
            contribution=ReportingProbe(startup={"root": str(self.root)}),
            requirements=frozenset(),
        )


class ProcessReportingTests(ReportingHostCases, unittest.IsolatedAsyncioTestCase):
    async def start_host(self):
        worker = Path(__file__).parents[1] / "fakes/scientific_process_worker.py"

        runner = RunningSupervisor(
            operation_seconds=None,
            role="analysis-reporting",
            worker_argv=(sys.executable, "-I", "-B", str(worker)),
            environment={"PROVIDER_CORE_IN_CONTAINER": os.environ["PROVIDER_CORE_IN_CONTAINER"]},
        )

        self.addCleanup(runner.close)
        session = runner.session(startup_seconds=5, retirement_seconds=5)

        self.addCleanup(session.close)

        self.host = await self.enterAsyncContext(
            ProcessExecutionHost(
                session=session,
                input_bytes=8192,
                result_bytes=8192,
                state_values=1,
                progress_records=1,
                initialization_seconds=5,
                retirement_seconds=5,
                load_reporting=self.loader,
            )
        )

        self.hosted = await self.host.start(
            contribution_type=ReportingProbe,
            constructor="tests.native.test_analysis_reporting:construct_reporting_probe",
            startup={"root": str(self.root), "witness_directory": str(self.root), "scenario": "reporting"},
            requirements=frozenset(),
        )

    async def test_reused_worker_receives_each_complete_snapshot_without_reloading_parent(self):
        self.loader.side_effect = AssertionError("Explicit analyses do not reload deployment settings")
        process_ids = []

        for snapshot in (self.first, self.second, self.first):
            analysis = self.open_analysis(reporting=snapshot)
            result = await self.inspect(analysis, 0)

            process_ids.append(result.process_id)
            self.assertEqual(logging.getLevelNamesMapping()[snapshot.logging_level_name], result.root_level)

            self.assertEqual(
                logging.getLevelNamesMapping()[dict(snapshot.logging_namespaces)["reporting_probe"]],
                result.namespace_level,
            )

            (_, observation, _) = await self.invoke(analysis, ReportingProbe.reject, 0)

            self.assertIs(Outcome.FAILED, observation.outcome)
            diagnostic = decoded_error_evidence(observation.failures[0].cause).diagnostic
            diagnostic_text = render(diagnostic, allowed=frozenset({Sensitivity.PUBLIC, Sensitivity.EXTERNAL}))
            external_allowed = (Sensitivity.EXTERNAL in snapshot.diagnostic_categories.operator_categories)

            self.assertEqual(external_allowed, "REPORTING-EXTERNAL-SNAPSHOT-CANARY" in diagnostic_text)
            self.assertIs(snapshot, analysis.reporting)
            await settle_cleanup(analysis.close())

        self.assertEqual(1, len(set(process_ids)))
        self.loader.assert_not_called()

    async def test_analysis_calls_forwards_exact_snapshot_without_replacing_host_loader(self):
        self.loader.side_effect = AssertionError("AnalysisCalls must forward its operation snapshot")
        original_loader = self.host.load_reporting

        with patch.object(self.host, "open_analysis", wraps=self.host.open_analysis) as opened:
            calls = AnalysisCalls(
                host=self.host,
                contribution=self.hosted,
                operation_policy=self.policy,
                reporting=self.first,
            )

        self.assertIs(self.first, opened.call_args.kwargs["reporting"])
        self.assertIs(self.first, calls._analysis.reporting)
        self.assertIs(original_loader, self.host.load_reporting)
        self.loader.assert_not_called()
        result = await calls.invoke(method=ReportingProbe.inspect_policy, scientific_input=ProbeInput(value=7))

        self.assertEqual(8, result.value)
        self.assertEqual(logging.DEBUG, result.namespace_level)
        await calls.close(deadline=time.monotonic() + self.host.reader_retirement_seconds)

    async def test_analysis_calls_omission_loads_once_and_invalid_explicit_has_no_effect(self):
        with self.assertRaises(TypeError):
            AnalysisCalls(host=self.host, contribution=self.hosted, operation_policy=self.policy, reporting={})

        self.loader.assert_not_called()
        self.assertFalse((self.root / "analysis-initialized").exists())
        calls = AnalysisCalls(host=self.host, contribution=self.hosted, operation_policy=self.policy)

        self.loader.assert_called_once_with()
        self.assertIs(self.second, calls._analysis.reporting)
        await calls.invoke(method=ReportingProbe.inspect_policy, scientific_input=ProbeInput(value=7))
        self.loader.assert_called_once_with()
        await calls.close(deadline=time.monotonic() + self.host.reader_retirement_seconds)
