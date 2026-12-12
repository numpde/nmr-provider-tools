"""Common startup settings preserve explicit selection and session custody."""

from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch, sentinel

from provider_core.execution_setup import ExecutionSettings, parse_resource_requirements
from provider_core.process_wire import MAX_PAYLOAD_BYTES
from provider_core.runner_session import RunnerSession
from provider_core.scientific import Contribution


def _construct_contribution(*, startup) -> Contribution:
    return Contribution()


_MODULE_CONSTRUCTORS = (
    (Contribution, True),
    (_construct_contribution, True),
    (lambda *, startup: Contribution(), False),
)


def _configuration():
    return {
        "backend": "thread",
        "host": dict(
            input_bytes=4096,
            result_bytes=4096,
            state_values=2,
            progress_records=1,
            initialization_seconds=2,
            retirement_seconds=2,
        ),
        "operation_policy": dict(
            queue_stop_request_seconds=2,
            execution_stop_request_seconds=2,
            cleanup_overdue_flag_seconds=2,
            reject_encoded_input_over_bytes=1024,
            reject_encoded_result_over_bytes=1024,
        ),
        "resource_requirement": [dict(kind="cpu", amount=1, unit="thread", selector="generic", exclusive=False)],
    }


class ExecutionSetupTests(unittest.IsolatedAsyncioTestCase):
    async def test_process_class_and_factory_resolution_precedes_native_acquisition(self):
        configuration = _configuration()
        configuration['backend'] = 'process'
        settings = ExecutionSettings(configuration)

        def local_factory(*, startup):
            return Contribution()

        with tempfile.TemporaryDirectory() as root:
            session = RunnerSession(
                Path(root) / 'unused.sock',
                role='science',
                expected_lock_identity=(0, 0),
                startup_seconds=2,
                retirement_seconds=2,
            )

            async with settings.create_host(process_session=session) as host:
                for (constructor, importable) in (*_MODULE_CONSTRUCTORS, (local_factory, False)):
                    with self.subTest(constructor=constructor.__qualname__):
                        with patch.object(host, 'start', new=AsyncMock(return_value=sentinel.contribution)) as start:
                            arguments = dict(
                                host=host,
                                contribution_type=Contribution,
                                constructor=constructor,
                                startup={},
                            )

                            if not importable:
                                with self.assertRaises(ValueError):
                                    await settings.start_contribution(**arguments)

                                start.assert_not_awaited()
                            else:
                                result = await settings.start_contribution(**arguments)

                                self.assertIs(sentinel.contribution, result)

                                self.assertEqual(
                                    f'{constructor.__module__}:{constructor.__qualname__}',
                                    start.await_args.kwargs['constructor'],
                                )

                            self.assertFalse(session._connect_started)

    def test_settings_snapshot_is_independent_of_the_source_document(self):
        configuration = _configuration()
        before = deepcopy(configuration)
        settings = ExecutionSettings(configuration)
        configuration["host"]["input_bytes"] = 1

        configuration["resource_requirement"].clear()
        self.assertEqual(settings.host, before["host"])
        self.assertEqual(settings.resource_requirements, parse_resource_requirements(before["resource_requirement"]))

        with self.assertRaises(TypeError):
            settings.host["input_bytes"] = 1

    def test_backend_is_explicit_and_supported(self):
        configuration = _configuration()

        del configuration["backend"]

        with self.assertRaises(KeyError):
            ExecutionSettings(configuration)

        for (backend, error) in (("automatic", ValueError), (True, TypeError)):
            configuration["backend"] = backend

            with self.subTest(backend=backend), self.assertRaises(error):
                ExecutionSettings(configuration)

    def test_process_operation_policy_cannot_exceed_the_fixed_wire_envelope(self):
        configuration = _configuration()
        configuration["backend"] = "process"
        configuration["operation_policy"]["reject_encoded_result_over_bytes"] = MAX_PAYLOAD_BYTES + 1

        with self.assertRaisesRegex(ValueError, "reject_encoded_result_over_bytes"):
            ExecutionSettings(configuration)

    async def test_process_host_exchange_allowance_is_owned_by_the_host_not_worker_options(self):
        configuration = _configuration()
        configuration["backend"] = "process"
        configuration["host"]["control_exchange_seconds"] = 0.375
        settings = ExecutionSettings(configuration)

        with tempfile.TemporaryDirectory() as root:
            session = RunnerSession(
                Path(root) / "unused.sock",
                role="science",
                expected_lock_identity=(0, 0),
                startup_seconds=2,
                retirement_seconds=2,
            )

            self.addCleanup(session.close)

            host = settings.create_host(process_session=session)

            self.addCleanup(host.exchange_executor.shutdown, wait=True)

            self.assertEqual(host.control_exchange_seconds, 0.375)
            self.assertNotIn("control_exchange_seconds", host.host_options)
            self.assertFalse(session.control_connected)

    async def test_process_host_exchange_allowance_rejects_a_timeout_overflow(self):
        configuration = _configuration()
        configuration["backend"] = "process"
        configuration["host"]["control_exchange_seconds"] = 10**400
        settings = ExecutionSettings(configuration)

        with tempfile.TemporaryDirectory() as root:
            session = RunnerSession(
                Path(root) / "unused.sock",
                role="science",
                expected_lock_identity=(0, 0),
                startup_seconds=2,
                retirement_seconds=2,
            )

            self.addCleanup(session.close)

            with self.assertRaises(ValueError):
                settings.create_host(process_session=session)

            self.assertFalse(session.control_connected)

    async def test_result_reservation_must_fit_the_selected_host_allowance(self):
        configuration = _configuration()
        configuration["host"]["result_bytes"] = 1023
        configuration["operation_policy"]["reject_encoded_result_over_bytes"] = 1024

        with self.assertRaisesRegex(ValueError, "reject_encoded_result_over_bytes"):
            ExecutionSettings(configuration)

        configuration = _configuration()
        settings = ExecutionSettings(configuration)

        with self.assertRaisesRegex(ValueError, "reject_encoded_result_over_bytes"):
            settings.create_host(host=dict(settings.host, result_bytes=1023))

    async def test_refusals_leave_native_session_with_caller_and_success_does_not_connect(self):
        with tempfile.TemporaryDirectory() as root:
            session = RunnerSession(
                Path(root) / "unused.sock",
                role="science",
                expected_lock_identity=(0, 0),
                startup_seconds=2,
                retirement_seconds=2,
            )

            self.addCleanup(session.close)
            descriptor = session.control.fileno()
            configuration = _configuration()

            with self.assertRaises(ValueError):
                ExecutionSettings(configuration).create_host(process_session=session)

            configuration["backend"] = "process"
            settings = ExecutionSettings(configuration)

            with self.assertRaises(ValueError):
                settings.create_host()

            invalid = dict(settings.host, state_values=0)

            with self.assertRaises(ValueError):
                settings.create_host(process_session=session, host=invalid)

            self.assertEqual(descriptor, session.control.fileno())
            self.assertFalse(session.control_connected)

            async with settings.create_host(process_session=session):
                self.assertFalse(session.control_connected)

            self.assertEqual(-1, session.control.fileno())

    async def test_thread_host_accepts_provider_capacity_override_without_changing_settings(self):
        settings = ExecutionSettings(_configuration())

        async with settings.create_host(host=dict(settings.host, state_values=1)) as host:
            self.assertEqual(1, host.state_values)
            self.assertEqual(2, settings.host["state_values"])

    def test_thread_inventory_requires_no_sessions_including_an_empty_mapping(self):
        settings = ExecutionSettings(_configuration())

        settings.require_sessions(process_sessions=None, expected_keys={"baseline", "peaks"})

        for sessions in ({}, {"baseline": object()}):
            with self.subTest(sessions=sessions), self.assertRaises(ValueError):
                settings.require_sessions(process_sessions=sessions, expected_keys={"baseline", "peaks"})

    def test_process_inventory_refusal_preserves_every_callers_session(self):
        configuration = _configuration()
        configuration["backend"] = "process"
        settings = ExecutionSettings(configuration)

        with tempfile.TemporaryDirectory() as root:
            sessions = [
                RunnerSession(
                    Path(root) / f"unused-{index}.sock",
                    role="science",
                    expected_lock_identity=(0, 0),
                    startup_seconds=2,
                    retirement_seconds=2,
                )
                for index in range(2)
            ]

            for session in sessions:
                self.addCleanup(session.close)

            (first, second) = sessions
            descriptors = [session.control.fileno() for session in sessions]

            for supplied in (
                None,
                {},
                {"baseline": first},
                {"baseline": first, "peaks": second, "extra": first},
                {"baseline": first, "peaks": first},
            ):
                with self.subTest(keys=None if supplied is None else tuple(supplied)):
                    with self.assertRaises(ValueError):
                        settings.require_sessions(process_sessions=supplied, expected_keys={"baseline", "peaks"})

                    self.assertEqual(descriptors, [session.control.fileno() for session in sessions])
                    self.assertTrue(all((not session.control_connected) for session in sessions))
                    self.assertTrue(all((session.retirement is None) for session in sessions))

            # Keys express provider topology, including model-family/index pairs.
            for keys in (("baseline", "peaks"), (("hf", 0), ("chf", 0))):
                inventory = dict(zip(keys, sessions, strict=True))

                settings.require_sessions(process_sessions=inventory, expected_keys=keys)
                self.assertEqual(descriptors, [session.control.fileno() for session in sessions])
                self.assertTrue(all((not session.control_connected) for session in sessions))
                self.assertTrue(all((session.retirement is None) for session in sessions))
