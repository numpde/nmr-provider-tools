"""Installed, single-allocation scientific worker for a private process host.

The worker constructs and retains its contribution after an SDK resident owns
its lifetime. Prepared values never leave this process: only SDK references,
encoded inputs and results cross the channel.
"""

from __future__ import annotations

from provider_core.container_guard import require_container

require_container()

import argparse
import asyncio
from collections.abc import Mapping
import importlib
import os
import reprlib
import socket

from provider_core.embedded_host import InProcessExecutionHost

from provider_core.hosting import (
    AdmissionCode,
    CapacityUnavailable,
    CleanupObservation,
    NotAdmitted,
    ResultState,
    settle_cleanup,
)

from provider_core.process_wire import RemoteScienceError, frame, receive_async
from provider_core.scientific import Contribution
from provider_core.source_cache import SourceCache
from provider_core.type_requirements import require_subclass, require_type


def _installed_member(member_location: str):
    (module_name, separator, member_path) = member_location.partition(":")

    if not (separator and module_name and member_path and ("<locals>" not in member_path)):
        raise ValueError(f"{reprlib.repr(member_location)=} should identify an installed module:member")

    installed_member = importlib.import_module(module_name)

    for name in member_path.split("."):
        installed_member = getattr(installed_member, name)

    return installed_member


class _Worker:
    def __init__(self, *, source_cache=None):
        self.host = None
        self.hosted = None
        self.ready = False
        self.analysis = None
        self.operations = {}
        self.source_cache = source_cache
        self.source_analysis = None
        self.reporting = None

        if self.source_cache is not None:
            self.source_cache.install_reader()

    async def start(self, message: Mapping) -> dict:
        require_type(self.host, type(None), error_factory=RuntimeError)

        from provider_core.diagnostic_reporting import ReportingSettings
        from provider_core.diagnostic_text import configure_logging

        # Use the parent's settings during startup. Each new analysis supplies
        # its own settings before its scientific work starts.
        self.reporting = ReportingSettings.from_config(message["reporting"])

        configure_logging(self.reporting.logging_level_name, namespaces=self.reporting.logging_namespaces)
        host = InProcessExecutionHost(load_reporting=lambda: self.reporting, **message["host_options"])
        self.host = host

        await host.__aenter__()

        constructor = _installed_member(message["constructor"])
        contribution_type = _installed_member(message["contribution_type"])

        require_subclass(contribution_type, Contribution)

        startup = message["startup"]

        def construct() -> Contribution:
            return constructor(startup=startup)

        hosted = host.adopt_class(
            contribution_type=contribution_type,
            constructor=construct,
            requirements=frozenset(message["requirements"]),
        )

        self.hosted = hosted

        await host.initialize(allocation=hosted.allocation)

        self.ready = True

        return {
            "allocation": hosted.allocation,
            "binding_revision": hosted.description.binding_revision,
            "process_id": os.getpid(),
            "source_cache_available": self.source_cache is not None,
        }

    def _source_context(self, message):
        if not (self.source_cache is not None):
            raise RuntimeError("This worker was not started with source-cache support")

        if message["action"] == "source_close":
            if not (set(message) == {'action', 'analysis', 'workspace'}):
                raise ValueError("Source workspace close has an unexpected request shape")

            if not (
                (self.analysis is None) and
                (self.source_analysis == message['analysis']) and
                (message['workspace'] == self.source_cache.workspace)
            ):
                raise RuntimeError("Source workspace closes only after its matching analysis is forgotten")

            return None

        if (message["action"] == "source_abort") and (self.analysis is None):
            if not (
                (self.source_analysis == message.get('analysis')) and
                (message.get('workspace') == self.source_cache.workspace)
            ):
                raise RuntimeError("Source file cleanup must identify its original forgotten analysis")

            return None

        analysis = self._analysis(message.get("analysis"))

        if not ((self.source_analysis is None) or (self.source_analysis == analysis.identity)):
            raise RuntimeError("Source workspace belongs to another analysis")

        return analysis

    def _source_command(self, message: Mapping) -> object:
        """Dispatch source work within its original workspace and analysis gates."""
        action = message["action"]
        analysis = self._source_context(message)
        cache = self.source_cache

        if action == "source_close":
            cache.close()
            self.source_analysis = None

            return None

        if action == "source_abort":
            if not (set(message) == {'action', 'analysis', 'workspace', 'name'}):
                raise ValueError("Source file abort has an unexpected request shape")

            if not ((self.source_analysis == message['analysis']) and (message['workspace'] == cache.workspace)):
                raise RuntimeError("Source file cleanup must identify its original workspace")

            cache.abort(name=message["name"])

            return None

        if not (analysis is not None):
            raise RuntimeError("Source operation requires its active analysis")

        if action == "source_open":
            if not (set(message) == {'action', 'analysis', 'expires_at'}):
                raise ValueError("Source workspace open has an unexpected request shape")

            opened = cache.open(expires_at=message["expires_at"])
            self.source_analysis = analysis.identity

            return {
                "workspace": opened["workspace"],
                "directory": opened["directory"],
                "expires_at": opened["expires_at"],
            }

        if not ((self.source_analysis == analysis.identity) and (message.get('workspace') == cache.workspace)):
            raise RuntimeError("Source operation does not identify the active analysis workspace")

        match action:
            case "source_create":
                if not (set(message) == {'action', 'analysis', 'workspace', 'expected_bytes', 'expected_hash'}):
                    raise ValueError("Source file creation has an unexpected request shape")

                name = cache.create_file(
                    expected_bytes=message["expected_bytes"],
                    expected_hash=message["expected_hash"]
                )

                return {"name": name}

            case "source_write":
                if not (set(message) == {'action', 'analysis', 'workspace', 'name', 'chunk'}):
                    raise ValueError("Source chunk write has an unexpected request shape")

                written = cache.write(name=message["name"], chunk=message["chunk"])

                return {"written": written}

            case "source_finish":
                if not (set(message) == {'action', 'analysis', 'workspace', 'name'}):
                    raise ValueError("Source file finish has an unexpected request shape")

                return cache.finish(name=message["name"])

            case _:
                raise ValueError(f"{reprlib.repr(action)=} should name a supported source operation")

    def _analysis(self, analysis_id):
        if not (self.analysis is not None):
            raise LookupError(f"{self.analysis=} should identify an open analysis")

        if not (self.analysis.identity == analysis_id):
            raise LookupError(f"{reprlib.repr(analysis_id)=} ≠ {self.analysis.identity=}")

        return self.analysis

    def _operation(self, message):
        operation_key = (message["analysis"], message["operation"])
        operation = self.operations.get(operation_key)

        if not (operation is not None):
            raise LookupError(f"{reprlib.repr(operation_key)=} should identify work retained by this worker")

        return operation

    async def _forget_analysis(self, analysis_id):
        """Release transferred evidence only after successful analysis cleanup."""

        analysis = self._analysis(analysis_id)

        if not (analysis.cleanup is not None):
            raise RuntimeError(f"{analysis.cleanup=} should identify requested cleanup for {analysis_id=}")

        observed = await analysis.cleanup.observe(after=None, wait_seconds=0)

        if not (observed.settled):
            raise RuntimeError(f"{analysis_id=}; {observed.settled=} should be True before forgetting cleanup evidence")

        if not (not observed.failures):
            raise RuntimeError(f"{analysis_id=}; {len(observed.failures)=} should be zero before forgetting cleanup evidence")

        for (key, operation) in list(self.operations.items()):
            if key[0] != analysis_id:
                continue

            current = await operation.observe(after=None, wait_seconds=0)

            if current.result_state is not ResultState.AVAILABLE:
                del self.operations[key]

        self.analysis = None

    async def command(self, message: Mapping) -> object:
        """Keep startup and retirement available before the readiness gate."""
        action = message["action"]

        if action == "start":
            return await self.start(message)

        # Retirement must remain available after partial startup, even if no
        # contribution was constructed or initialized.
        if action == "retire":
            return await self.retire()

        if not (self.ready):
            raise RuntimeError(f"{self.ready=} should be True before {reprlib.repr(action)=}")

        match action:
            case "open_analysis":
                if not (self.analysis is None):
                    raise CapacityUnavailable(f"Analysis {self.analysis.identity=} still occupies the scientific allocation")

                if not (
                    (self.source_cache is None) or
                    (
                        (self.source_analysis is None) and
                        (self.source_cache.workspace is None) and
                        (self.source_cache.control_failure is None)
                    )
                ):
                    raise CapacityUnavailable("Close the previous source workspace before opening another analysis")

                from provider_core.diagnostic_reporting import ReportingSettings
                from provider_core.diagnostic_text import configure_logging

                self.reporting = ReportingSettings.from_config(message["reporting"])

                configure_logging(self.reporting.logging_level_name, namespaces=self.reporting.logging_namespaces)

                self.analysis = self.host._open_analysis(
                    analysis_id=message["analysis"],
                    allocations=frozenset({self.hosted.allocation}),
                    retain_results=message["retain_results"],
                )

                return self.analysis.reservation(allocation=self.hosted.allocation)

            case _ if action.startswith("source_"):
                return self._source_command(message)

            case "submit":
                invocation = message["invocation"]
                analysis_id = invocation.reservation.analysis
                analysis = self.analysis

                if not (analysis is not None):
                    return {
                        "refusal": NotAdmitted(
                            AdmissionCode.INVALID_REFERENCE,
                            f"{analysis=} should identify an open analysis before submission",
                        )
                    }

                if not (analysis.identity == analysis_id):
                    return {
                        "refusal": NotAdmitted(
                            AdmissionCode.INVALID_REFERENCE,
                            f"{reprlib.repr(analysis_id)=} ≠ {analysis.identity=}"
                        )
                    }

                decision = analysis.submit(invocation=invocation)

                if isinstance(decision, NotAdmitted):
                    return {"refusal": decision}

                self.operations[(analysis_id, invocation.operation_id)] = decision

                return {"operation": decision.reference}

            case "observe":
                return await self._operation(message).observe(after=None, wait_seconds=0)

            case "read_result":
                return await self._operation(message).read_result(result=message["result"])

            case "stop_operation":
                self._operation(message).request_stop()

                return None

            case "release_result":
                operation = self._operation(message)
                control = operation.release_result(result=message["result"])
                observed = await control.observe(after=None, wait_seconds=0)
                current = await operation.observe(after=None, wait_seconds=0)

                if observed.settled and ((self.analysis is None) or (self.analysis.identity != message["analysis"])):
                    del self.operations[(message["analysis"], message["operation"])]

                return {"cleanup": observed, "operation": current}

            case "stop_analysis":
                self._analysis(message["analysis"]).request_stop()

                return None

            case "close_analysis":
                control = self._analysis(message["analysis"]).close()

                return await control.observe(after=None, wait_seconds=0)

            case "forget_analysis":
                await self._forget_analysis(message["analysis"])

                return None

            case _:
                raise ValueError(f"{reprlib.repr(action)=} should name a supported scientific command")

    async def retire(self) -> CleanupObservation:
        self.ready = False

        if self.host is None:
            return CleanupObservation(revision=0, settled=True, allowance_expired=False, failures=())

        return await settle_cleanup(control=self.host.retire())


async def _serve(science_socket: socket.socket, *, source_cache=None) -> None:
    science_socket.setblocking(False)

    worker = _Worker(source_cache=source_cache)

    try:
        while True:
            try:
                message = await receive_async(science_socket)
            except EOFError:
                break

            try:
                command_result = await worker.command(message)
            except BaseException as cause:
                response_envelope = {"ok": False, "error": cause}
            else:
                response_envelope = {"ok": True, "value": command_result}

            try:
                response_bytes = frame(response_envelope, reporting=worker.reporting)
            except Exception as cause:
                failure = RemoteScienceError(
                    "Scientific reply could not be encoded; retain the original work without repeating it"
                )

                failure.__cause__ = cause
                response_bytes = frame({"ok": False, "error": failure}, reporting=worker.reporting)

            # Framing has no I/O effects. A failed send may have delivered a
            # partial reply and is never retried on this stream.
            await asyncio.get_running_loop().sock_sendall(science_socket, response_bytes)

            if message["action"] == "retire":
                break
    finally:
        try:
            # Always join the original host owner, including after a failed
            # factory import or partial model construction.
            await worker.retire()
        finally:
            science_socket.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Serve one installed scientific allocation")

    parser.add_argument("--session-fd", required=True, type=int)
    parser.add_argument("--lease-fd", required=True, type=int)
    parser.add_argument("--operation", required=True)
    parser.add_argument("--source-cache-fd", type=int)
    args = parser.parse_args(argv)

    # The native runner passes its lifetime lease. Keep that descriptor open
    # until process exit, including while scientific executor threads unwind.
    # pass_fds cleared close-on-exec; unrelated executed processes must not own it.
    os.set_inheritable(args.lease_fd, False)

    science_socket = socket.socket(fileno=args.session_fd)
    source_control = None

    if args.source_cache_fd is not None:
        os.set_inheritable(args.source_cache_fd, False)
        source_control = socket.socket(fileno=args.source_cache_fd)

    try:
        # silent-defaults: allow-contract -- An ordinary worker without the source-control descriptor has no source-custody owner.
        asyncio.run(
            _serve(science_socket, source_cache=None if source_control is None else SourceCache(source_control))
        )
    finally:
        if source_control is not None:
            source_control.close()


if __name__ == "__main__":
    main()
