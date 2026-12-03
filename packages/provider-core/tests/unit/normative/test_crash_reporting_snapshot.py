"""An observed native crash publishes under its operation's original policy."""

import unittest
from unittest.mock import patch

from nmr_diagnostics import Sensitivity, render

from provider_core.analysis import ObservedWorkerCrash
from provider_core.attempt_record import acknowledge_start
from provider_core.diagnostic_reporting import ReportingSettings
from tests.fakes.attempt_store import admission, record
from tests.fakes.crashing_analysis import CrashingSession
from tests.fakes.runner import RunningSupervisor


class CrashReportingSnapshotTests(unittest.IsolatedAsyncioTestCase):
    async def observed_crash(self, *, reporting, secrets):
        supervisor = RunningSupervisor()
        self.addCleanup(supervisor.close)
        runner = supervisor.session(startup_seconds=2, retirement_seconds=2)
        self.addCleanup(runner.close)
        runner.connect()
        session = CrashingSession(runner, "running")
        session.acknowledged = acknowledge_start(record(), admission())
        session.reporting = reporting
        session.diagnostic_secrets = secrets
        with self.assertRaises(ObservedWorkerCrash) as failed:
            await session._crash()
        return failed.exception

    async def test_public_failure_keeps_snapshot_and_captured_secrets_without_source_read(self):
        reporting = ReportingSettings.from_config({
            "logging": {"level": "DEBUG"},
            "diagnostics": {"operator": ["public", "external"], "job": ["public"], "model": []},
        })
        secrets = ["PRIVATE_SCIENTIFIC_CONTEXT"]
        crash = await self.observed_crash(reporting=reporting, secrets=secrets)
        secrets.clear()

        with patch.object(ReportingSettings, "load", side_effect=OSError("source changed after operation")) as load:
            outcome = crash.public_failure()

        load.assert_not_called()
        self.assertIs(reporting, crash.reporting)
        self.assertIs(reporting, outcome.reporting)
        self.assertIs(crash.evidence, outcome.evidence)
        self.assertEqual(("PRIVATE_SCIENTIFIC_CONTEXT",), crash.diagnostic_secrets)
        self.assertNotIn("PRIVATE_SCIENTIFIC_CONTEXT", render(outcome.error, allowed=frozenset(Sensitivity)))
        self.assertEqual("worker_crashed", outcome.code.value)

    async def test_public_failure_retains_original_restrictive_category_policy(self):
        reporting = ReportingSettings.from_config({
            "logging": {"level": "WARNING"},
            "diagnostics": {"operator": ["public"], "job": ["public"], "model": []},
        })
        crash = await self.observed_crash(reporting=reporting, secrets=())
        with patch.object(ReportingSettings, "load", side_effect=AssertionError("unexpected default policy")):
            outcome = crash.public_failure()
        self.assertIs(reporting, outcome.reporting)
        self.assertNotIn("PRIVATE_SCIENTIFIC_CONTEXT", render(outcome.error, allowed=frozenset(Sensitivity)))

    async def test_crash_creation_rejects_non_settings_reporting(self):
        crash = await self.observed_crash(reporting=ReportingSettings(), secrets=())
        with self.assertRaises(TypeError):
            ObservedWorkerCrash.from_session(
                crash.acknowledged,
                phase=crash.phase,
                owner=crash.owner,
                runner=crash.runner,
                evidence=crash.evidence,
                cause=crash.cause,
                reporting=object(),
                diagnostic_secrets=(),
            )
