"""Operational probes observe one owned boundary without entering science."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from provider_core.api import ApiFailure
from provider_core.operational_status import main, provider_status, worker_status
from provider_core.process_status import ProcessStatus
from tests.fakes.api import Transport, api, reply


class OperationalStatusTests(unittest.IsolatedAsyncioTestCase):
    async def test_provider_observation_uses_one_signed_inventory_get_and_retires(self) -> None:
        body = (
            json
            .dumps(
                {'schema_id': 'nmr.provider.execution_attempts.list.response.v1', 'attempts': [], 'next_cursor': None}
            )
            .encode()
        )

        transport = Transport(reply(body))
        client = api(transport, 'https://api.example')
        transport.retire = AsyncMock(wraps=transport.retire)
        clients = SimpleNamespace(new_api=lambda: client, provider_ref='provider:example')

        with patch('provider_core.operational_status.provider_clients', autospec=True, return_value=clients):
            observed = await provider_status({'config': '/config.toml'})

        self.assertEqual({'status': 'connected', 'provider_ref': 'provider:example'}, observed)
        self.assertEqual(1, len(transport.calls))
        (request, _maximum_bytes) = transport.calls[0]

        self.assertEqual('GET', request.method)
        self.assertIn(b'state=in_progress', request.url.raw_path)
        self.assertIn('Signature', request.headers)
        transport.retire.assert_awaited_once_with(owner=client)

    async def test_only_an_opted_in_host_receives_the_recorded_hello(self) -> None:
        """The optional observation adds no authenticated request."""
        client = SimpleNamespace(execution_attempts=AsyncMock(), retire=AsyncMock())
        clients = SimpleNamespace(new_api=lambda: client, provider_ref='provider:example')
        receipt = {'accepted_at': '2026-12-29T00:00:00+00:00', 'offering_count': 0}

        with (
            patch('provider_core.operational_status.provider_clients', autospec=True, return_value=clients),
            patch('provider_core.process_status.last_accepted_hello', autospec=True, return_value=receipt) as read,
        ):
            observed = await provider_status({'config': '/config.toml', 'include_last_hello': True})

        self.assertEqual(receipt, observed['last_accepted_hello'])
        read.assert_called_once_with(clients.provider_ref)
        client.execution_attempts.assert_awaited_once()
        client.retire.assert_awaited_once_with(owner=client)

    async def test_rejected_inventory_still_retires_the_original_exchange(self) -> None:
        transport = Transport(reply(b'private rejected response'))
        client = api(transport, 'https://api.example')
        transport.retire = AsyncMock(wraps=transport.retire)
        clients = SimpleNamespace(new_api=lambda: client, provider_ref='provider:example')

        with (
            patch('provider_core.operational_status.provider_clients', autospec=True, return_value=clients),
            self.assertRaises(ApiFailure),
        ):
            await provider_status({'config': '/config.toml'})

        transport.retire.assert_awaited_once_with(owner=client)
        self.assertEqual(['GET'], [request.method for (request, _maximum) in transport.calls])

    async def test_inventory_and_retirement_failures_preserve_both_causes(self) -> None:
        """A cleanup failure must not replace the original probe failure."""
        inventory_error = TimeoutError('inventory timed out')
        retirement_error = OSError('exchange retirement failed')
        probe_api = SimpleNamespace(
            execution_attempts=AsyncMock(side_effect=inventory_error),
            retire=AsyncMock(side_effect=retirement_error),
        )
        probe_clients = SimpleNamespace(new_api=lambda: probe_api)

        with (
            patch('provider_core.operational_status.provider_clients', autospec=True, return_value=probe_clients),
            self.assertRaises(ExceptionGroup) as probe_errors,
        ):
            await provider_status({'config': '/config.toml'})

        self.assertEqual((inventory_error, retirement_error), probe_errors.exception.exceptions)
        probe_api.retire.assert_awaited_once_with(owner=probe_api)

    def test_worker_status_is_correlated_and_excludes_private_details(self) -> None:
        with TemporaryDirectory() as directory:
            root = Path(directory)

            ProcessStatus(root, 'runner').refresh('ready', details={'private': 'worker-canary'})
            observed = worker_status({'path': str(root / 'status.json'), 'role': 'runner'})

            self.assertEqual('ready', observed['status'])
            self.assertEqual('runner', observed['role'])
            self.assertNotIn('worker-canary', json.dumps(observed))

            with self.assertRaises(ValueError):
                worker_status({'path': str(root / 'status.json'), 'role': 'other-runner'})

    def test_cli_failure_has_structured_result_and_uses_sdk_disclosure_owner(self) -> None:
        (output, errors) = (io.StringIO(), io.StringIO())
        failure = ValueError('private-probe-error-canary')

        with (
            patch('sys.argv', ['operational-status', '{}']),
            patch('provider_core.operational_status.sdk_identity', side_effect=failure),
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            status = main()

        self.assertEqual(1, status)
        self.assertEqual({'failure': {'exception_type': 'ValueError'}}, json.loads(output.getvalue()))
        self.assertNotIn('private-probe-error-canary', output.getvalue() + errors.getvalue())
        self.assertIn('Operational readiness not confirmed', errors.getvalue())


if __name__ == '__main__':
    unittest.main()
