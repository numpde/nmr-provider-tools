"""Actual TLS bytes are acquired into a native-owned workspace and read there."""

import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import signal
import sys
import time
import unittest
from unittest.mock import AsyncMock, patch

from provider_core.transport import ExchangeFailed, HttpTransport
from provider_core.uploads import JobUploads, UploadFailed
from provider_core.upload_workspace import UploadWorkspace, UploadWorkspaceExpired
from tests.fakes.acquisition import sources, store_headers
from tests.fakes.analysis_calls import AnalysisCallsTestCase, AnalysisCallScience, Input
from tests.fakes.runner import RunningSupervisor
from tests.failure_report import failure_report
from tests.fakes.tls_peer import TlsPeer
from tests.fakes.uploads import UPLOAD_REF


class NativeSourceAcquisitionTests(AnalysisCallsTestCase):
    source_cache = True

    async def test_reserve_refusal_retires_an_unopened_source_without_a_cleanup_failure(self):
        uploads, api, store = sources()
        api.retire = AsyncMock()
        store.retire = AsyncMock()
        calls = self.open_calls()
        source = calls.source_workspace(expires_at=time.monotonic() + 30)
        workspace = UploadWorkspace(source, uploads=uploads, retirement_seconds=60, retire_readers=calls.close)

        with self.assertRaises(UploadWorkspaceExpired):
            await workspace.open()

        await workspace.retire()
        self.assertTrue(source.closed)
        self.assertIsNone(source.directory)
        self.assertNotIn(source, self.host.source_workspaces)
        self.assertFalse(self.host.retiring)
        following = self.open_calls()

        try:
            result = await following.invoke(method=AnalysisCallScience.calculate, scientific_input=Input(value=2))

            self.assertEqual(3, result.value)
        finally:
            await following.close(deadline=time.monotonic() + self.host.reader_retirement_seconds)

    async def test_tls_acquisition_uses_native_file_custody_and_keeps_the_model_warm(self):
        body = b'geometry'
        # repo-check: allow-tuple-generator -- TlsPeer consumes immutable HTTP header pairs without the store-supplied Content-Length.
        headers = tuple((key, header_value) for key, header_value in store_headers(body) if key != b'content-length')

        async with TlsPeer('success', response_body=body, response_headers=headers) as peer:
            store = HttpTransport(trust=peer.trust, exchange_seconds=2, retirement_seconds=0.2)
            original, api, _ = sources(store=store)
            api.grant = replace(api.grant, download_url=peer.origin + '/upload/v1/uploads/' + UPLOAD_REF + '/bytes')
            api.retire = AsyncMock()
            uploads = JobUploads('job:example', api=api, store=store, store_origin=peer.origin, limits=original.limits)
            calls = self.open_calls()
            source = calls.source_workspace(expires_at=asyncio.get_running_loop().time() + 30)
            workspace = UploadWorkspace(source, uploads=uploads, retirement_seconds=10, retire_readers=calls.close)

            self.addAsyncCleanup(workspace.retire)
            await workspace.open()
            await workspace.inspect()
            receipt = await workspace.acquire(UPLOAD_REF)
            selected = workspace.selection()

            self.assertEqual(receipt.byte_length, len(body))
            self.assertEqual(uploads.received_bytes, len(body))

            source_identities = {
                (observed.st_dev, observed.st_ino)
                for observed in (workspace.directory.stat(), (workspace.directory / receipt.name).stat())
            }

            for name in os.listdir('/proc/self/fd'):
                try:
                    observed = os.stat('/proc/self/fd/' + name)
                except FileNotFoundError:
                    continue

                self.assertNotIn((observed.st_dev, observed.st_ino), source_identities)

            read_result = await calls.invoke(
                method=AnalysisCallScience.read_sources,
                scientific_input=selected,
                require_execution=lambda: workspace.require_available(selection=selected),
            )

            self.assertEqual(body.decode(), read_result.data)
            self.assertEqual(receipt.content_hash, read_result.content_hash)
            worker_pid = self.host.process_id

            await workspace.retire()
            self.assertFalse(workspace.directory.exists())
            self.assertTrue(source.closed)
            self.assertFalse(self.host.retiring)
            self.assertEqual(len(peer.requests), 1)
            following = self.open_calls()

            try:
                calculation_result = await following.invoke(method=AnalysisCallScience.calculate, scientific_input=Input(value=2))

                self.assertEqual(worker_pid, calculation_result.process_id)
            finally:
                await following.close(deadline=asyncio.get_running_loop().time() + 5)


class ProviderFailureReportTests(unittest.TestCase):
    def test_report_identifies_primary_interruption_and_both_cleanups_without_private_text(self):
        exchange = ExchangeFailed(
            "private exchange",
            primary=ConnectionResetError("private fault"),
            interruption=asyncio.CancelledError("private cancellation"),
            cleanup_failures=(TimeoutError("private shutdown"),),
        )
        failure = UploadFailed("private grant", cause=exchange, cleanup_failures=(OSError("private file"),))
        report = failure_report(failure)

        self.assertIn("ConnectionResetError", report["types"])
        self.assertIn("CancelledError", report["types"])
        self.assertCountEqual(["OSError", "TimeoutError"], report["cleanup"])
        self.assertNotIn("private", json.dumps(report))

    def test_reporting_failure_preserves_the_original_failure(self):
        with patch("provider_core.diagnostics.failure_evidence", autospec=True, side_effect=ValueError("private")):
            report = failure_report(asyncio.CancelledError("private"))

        self.assertEqual({"error": "CancelledError", "diagnostic_error": "ValueError"}, report)


class StoppedProviderExpiryTests(unittest.IsolatedAsyncioTestCase):
    def start_runner(self):
        worker = Path(__file__).parents[1] / "fakes/scientific_process_worker.py"
        runner = RunningSupervisor(
            operation_seconds=None,
            role="stopped-provider-expiry",
            worker_argv=(sys.executable, "-I", "-B", str(worker)),
            source_cache=True,
        )

        self.addCleanup(runner.close)

        return runner

    async def start_provider(self, runner, peer, *, trust):
        lock = (runner.endpoint / ".owner-session.lock").stat()

        provider = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-B",
            str(Path(__file__).parents[1] / "fakes/stopped_provider.py"),
            str(runner.socket_path),
            str(lock.st_dev),
            str(lock.st_ino),
            peer.origin,
            str(Path(trust.scratch.name) / "cert.pem"),
            "10",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )

        async def retire_child() -> None:
            if provider.returncode is None:
                provider.kill()
                await asyncio.wait_for(provider.communicate(), timeout=5)

        self.addAsyncCleanup(retire_child)

        return provider

    async def read_report(self, provider, peer):
        try:
            line = await asyncio.wait_for(provider.stdout.readline(), timeout=8)
        except TimeoutError as error:
            error.add_note(
                f"No provider report after 8 seconds, handshake observed={peer.handshake_received.is_set()}, "
                f"requests received={len(peer.requests)}"
            )
            raise

        peer_state = f"handshake observed={peer.handshake_received.is_set()}, requests received={len(peer.requests)}"
        if not line:
            status = await asyncio.wait_for(provider.wait(), timeout=5)
            self.fail(f"Provider exited without a report with {status=}, {peer_state}")

        report = json.loads(line)

        if "error" in report:
            try:
                status = await asyncio.wait_for(provider.wait(), timeout=5)
            except TimeoutError as error:
                error.add_note(f"Provider failed but did not exit, {peer_state}, {report=}")
                raise

            failures = ", ".join(report.get("types", [report["error"]]))
            self.fail(f"Provider failed with {failures}, {status=}, {peer_state}\n{report=}")

        return report

    async def test_missing_trust_file_identifies_setup_failure_without_disclosing_paths(self):
        async with TlsPeer("success") as peer:
            (Path(peer.scratch.name) / "cert.pem").unlink()
            provider = await self.start_provider(self.start_runner(), peer, trust=peer)

            with self.assertRaises(AssertionError) as caught:
                await self.read_report(provider, peer)

            message = str(caught.exception)
            self.assertIn("FileNotFoundError", message)
            self.assertIn("'function':", message)
            self.assertNotIn(peer.scratch.name, message)
            self.assertFalse(peer.handshake_received.is_set())
            self.assertNotEqual(0, provider.returncode)

    async def test_certificate_rejection_precedes_http_and_omits_credentials(self):
        async with TlsPeer("success") as peer, TlsPeer("success") as unrelated:
            provider = await self.start_provider(self.start_runner(), peer, trust=unrelated)

            with self.assertRaises(AssertionError) as caught:
                await self.read_report(provider, peer)

            message = str(caught.exception)

            self.assertIn("SSLCertVerificationError", message.splitlines()[0])
            self.assertIn("certificate_verification_code", message)
            self.assertIn("start_tls", message)
            self.assertNotIn("private-bearer", message)
            self.assertNotIn("private-description", message)
            self.assertTrue(peer.handshake_received.is_set())
            self.assertEqual([], peer.requests)
            self.assertNotEqual(0, provider.returncode)

    async def test_stalled_handshake_reports_the_client_deadline_before_http(self):
        async with TlsPeer("tls-stall") as peer:
            provider = await self.start_provider(self.start_runner(), peer, trust=peer)

            with self.assertRaises(AssertionError) as caught:
                await self.read_report(provider, peer)

            self.assertIn("Timeout", str(caught.exception))
            self.assertIn("start_tls", str(caught.exception))
            self.assertTrue(peer.received.is_set())
            self.assertEqual([], peer.requests)
            self.assertNotEqual(0, provider.returncode)

    async def test_disconnect_after_request_is_distinct_from_handshake_failure(self):
        async with TlsPeer("success", response_bodies=[None]) as peer:
            provider = await self.start_provider(self.start_runner(), peer, trust=peer)

            with self.assertRaises(AssertionError) as caught:
                await self.read_report(provider, peer)

            self.assertIn("RemoteProtocolError", str(caught.exception))
            self.assertIn("'headers': False", str(caught.exception))
            self.assertNotIn("private-bearer", str(caught.exception))
            self.assertEqual(1, len(peer.requests))
            self.assertNotEqual(0, provider.returncode)

    async def test_truncated_body_retains_header_evidence_without_response_data(self):
        class TruncatedPeer(TlsPeer):
            async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                self.requests.append(await reader.readuntil(b"\r\n\r\n"))
                writer.write(b"HTTP/1.1 200 OK\r\nX-Test: private-header\r\n")

                for (name, value) in store_headers(b"geometry"):
                    writer.write(name + b": " + value + b"\r\n")

                writer.write(b"\r\nge")
                await writer.drain()
                writer.close()
                await writer.wait_closed()

        async with TruncatedPeer("success") as peer:
            provider = await self.start_provider(self.start_runner(), peer, trust=peer)

            with self.assertRaises(AssertionError) as caught:
                await self.read_report(provider, peer)

            self.assertIn("RemoteProtocolError", str(caught.exception))
            self.assertIn("'headers': True", str(caught.exception))
            self.assertNotIn("private-header", str(caught.exception))
            self.assertNotEqual(0, provider.returncode)

    async def test_runner_removes_real_tls_cache_after_provider_is_killed(self):
        runner = self.start_runner()

        # repo-check: allow-tuple-generator -- TlsPeer supplies the exact immutable header pairs without duplicating Content-Length.
        headers = tuple((key, header_value) for key, header_value in store_headers(b"geometry") if key != b"content-length")

        async with TlsPeer("success", response_body=b"geometry", response_headers=headers) as peer:
            provider = await self.start_provider(runner, peer, trust=peer)
            child_pidfd = None

            try:
                ready = await self.read_report(provider, peer)
                directory = Path(ready["directory"]).resolve(strict=True)
                source_path = directory / ready["name"]

                self.assertEqual(b"geometry", source_path.read_bytes())
                child_pidfd = os.pidfd_open(ready["native_pid"])
                provider.kill()
                await asyncio.wait_for(provider.communicate(), timeout=5)
                self.assertEqual(-signal.SIGKILL, provider.returncode)

                while directory.exists() and (time.monotonic() < ready["expires_at"]):
                    await asyncio.sleep(0.01)

                self.assertFalse(source_path.exists())
                self.assertFalse(directory.exists())
                self.assertLess(time.monotonic(), ready["expires_at"])

                with self.assertRaises(ProcessLookupError):
                    signal.pidfd_send_signal(child_pidfd, 0)

                self.assertTrue(peer.server.is_serving())
                self.assertIsNone(runner.supervisor_process.poll())
                self.assertEqual(1, len(peer.requests))
            finally:
                if child_pidfd is not None:
                    os.close(child_pidfd)

    async def test_runner_removes_real_tls_cache_while_provider_is_stopped(self):
        runner = self.start_runner()

        # repo-check: allow-tuple-generator -- TlsPeer consumes immutable HTTP header pairs without the store-supplied Content-Length.
        headers = tuple((key, header_value) for key, header_value in store_headers(b"geometry") if key != b"content-length")

        async with TlsPeer("success", response_body=b"geometry", response_headers=headers) as peer:
            provider = await self.start_provider(runner, peer, trust=peer)

            child_pidfd = None
            provider_stopped = False

            try:
                ready = await self.read_report(provider, peer)
                directory = Path(ready["directory"]).resolve(strict=True)
                source_path = directory / ready["name"]

                self.assertTrue(directory.is_dir())
                self.assertEqual(ready["byte_length"], len(b"geometry"))
                await asyncio.wait_for(peer.received.wait(), timeout=2)
                child_pidfd = os.pidfd_open(ready["native_pid"])
                source_identities = {
                    (observed.st_dev, observed.st_ino)
                    for observed in (directory.stat(), source_path.stat())
                }

                for descriptor in os.listdir(f"/proc/{provider.pid}/fd"):
                    try:
                        observed = os.stat(f"/proc/{provider.pid}/fd/{descriptor}")
                    except FileNotFoundError:
                        continue

                    self.assertNotIn((observed.st_dev, observed.st_ino), source_identities)

                provider.send_signal(signal.SIGSTOP)
                provider_stopped = True
                stop_deadline = time.monotonic() + 2

                while time.monotonic() < stop_deadline:
                    status = Path(f"/proc/{provider.pid}/status").read_text(encoding="ascii")
                    state = next(line for line in status.splitlines() if line.startswith("State:"))

                    if state.split()[1] in ("T", "t"):
                        break

                    await asyncio.sleep(0.01)
                else:
                    self.fail("provider process did not enter SIGSTOP state")

                while (source_path.exists() and (time.monotonic() < ready["expires_at"])):
                    await asyncio.sleep(0.01)

                self.assertFalse(source_path.exists())
                self.assertFalse(directory.exists())
                self.assertLess(time.monotonic(), ready["expires_at"])

                with self.assertRaises(ProcessLookupError):
                    signal.pidfd_send_signal(child_pidfd, 0)

                self.assertIsNone(provider.returncode)
                self.assertIsNone(runner.supervisor_process.poll())
                self.assertEqual(1, len(peer.requests))

                # Let the provider-side observation deadline pass while it is
                # stopped; the native runner has already removed the bytes.
                while time.monotonic() <= ready["expires_at"]:
                    await asyncio.sleep(0.01)

                status = Path(f"/proc/{provider.pid}/status").read_text(encoding="ascii")
                state = next(line for line in status.splitlines() if line.startswith("State:"))

                self.assertIn(state.split()[1], ("T", "t"))
                self.assertTrue(peer.server.is_serving())
                self.assertIsNone(runner.supervisor_process.poll())
                provider.send_signal(signal.SIGCONT)
                provider_stopped = False
                observed = await self.read_report(provider, peer)

                self.assertEqual("UploadWorkspaceExpiryFailed", observed["failure_type"])
                self.assertEqual("TimeoutError", observed["cause_type"])
                self.assertTrue(observed["missed_deadline"])
                self.assertEqual("source_deadline", observed["retirement_reason"])
                self.assertTrue(observed["scratch_released"])
                self.assertTrue(observed["workspace_closed"])
                self.assertEqual(ready["byte_length"], observed["receipt_bytes"])
                self.assertEqual(ready["content_hash"], observed["receipt_hash"])
                await asyncio.wait_for(provider.wait(), timeout=8)
                self.assertEqual(0, provider.returncode)
            finally:
                if child_pidfd is not None:
                    os.close(child_pidfd)

                if (provider_stopped and (provider.returncode is None)):
                    provider.send_signal(signal.SIGCONT)
