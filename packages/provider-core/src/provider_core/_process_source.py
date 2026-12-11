"""Original runner-owned source workspaces and non-replayable file writers."""

from __future__ import annotations

from provider_core.container_guard import require_container

require_container()

import asyncio
from collections.abc import Callable
import time
from typing import TYPE_CHECKING

from provider_core._process_analysis import _ProcessAnalysis
from provider_core._process_channel import _acknowledged
from provider_core.hosting import CapacityUnavailable, _start_owned_task
from provider_core.process_wire import RemoteScienceError
from provider_core.tools import require_positive_number
from provider_core.type_requirements import require_type
from provider_core.upload_file import UploadFileReadFailed

if TYPE_CHECKING:
    from provider_core.process_host import ProcessExecutionHost


class ProcessSourceWorkspace:
    """Client for one runner-granted file workspace in the native child."""

    def __init__(self, host: ProcessExecutionHost, analysis: _ProcessAnalysis, *, expires_at: float) -> None:
        # Import only at construction: the public host creates these clients.
        from provider_core.process_host import ProcessExecutionHost

        require_type(host, ProcessExecutionHost)
        require_type(analysis, _ProcessAnalysis)
        require_positive_number(expires_at)

        if not ((analysis.host is host) and (host.active_analysis is analysis)):
            raise ValueError("Source workspace requires this host's active analysis")

        if not (analysis.closed is False):
            raise CapacityUnavailable("Source workspace requires an open analysis")

        if not (host.source_cache_available):
            raise CapacityUnavailable("The installed worker was not started with source-cache support")

        self.host = host
        self.analysis = analysis
        self.expires_at = expires_at
        self.workspace: str | None = None
        self._directory: str | None = None
        self.incoming: ProcessSourceFileWriter | None = None
        self._pending_task: asyncio.Task[object] | None = None
        self.uncertain = False
        self.closed = False
        self.failure: BaseException | None = None

        host.source_workspaces.add(self)

    @property
    def scratch_released(self) -> bool:
        receipt = self.host.session.retirement

        return self.host.retired and (receipt is not None) and receipt.scratch_released

    @property
    def pending(self) -> bool:
        return (self._pending_task is not None)

    @property
    def directory(self) -> str | None:
        return self._directory

    async def _request(self, message, *, accept=None, on_success=None):
        if not ((self.uncertain is False) and (self.pending is False)):
            raise RemoteScienceError("Source operation is unresolved; do not repeat it")

        if message["action"] == "source_close":
            if not (self.analysis.closed and self.analysis.forgotten and (self.host.active_analysis is None)):
                raise CapacityUnavailable("Source workspace closes only after its analysis is forgotten")
        elif (
            (message["action"] == "source_abort") and
            self.analysis.closed and
            self.analysis.forgotten and
            (self.host.active_analysis is None)
        ):
            pass  # Original-file cleanup remains available after reader retirement.
        elif not ((self.analysis.closed is False) and (self.host.active_analysis is self.analysis)):
            raise CapacityUnavailable("Source operation requires its original open analysis")

        remaining = self.expires_at - time.monotonic()

        if not (remaining > 0):
            self.uncertain = True

            raise TimeoutError("Source workspace reached its fixed expiry before the next request")

        async def exchange_and_retain():
            try:
                result = await self.host._exchange_async(message, seconds=remaining, accept=accept)

                if (on_success is not None) and (not self.closed):
                    on_success(result)
            except BaseException as cause:
                self.failure = cause

                raise

            return result

        task = _start_owned_task(exchange_and_retain)
        self._pending_task = task

        task.add_done_callback(self._retain_task_failure)

        try:
            result = await asyncio.shield(task)
        except asyncio.CancelledError:
            raise
        except BaseException:
            if self._pending_task is task:
                self._pending_task = None

            self.uncertain = True

            raise
        else:
            if self._pending_task is task:
                self._pending_task = None

            return result

    def _retain_task_failure(self, task: asyncio.Task[object]) -> None:
        if not task.cancelled():
            failure = task.exception()

            if (failure is not None) and (self.failure is None):
                self.failure = failure

    async def settle(self) -> object | None:
        task = self._pending_task

        if task is None:
            return None

        try:
            result = await asyncio.shield(task)
        except asyncio.CancelledError:
            raise
        except BaseException:
            if self._pending_task is task:
                self._pending_task = None

            self.uncertain = True

            if self.scratch_released:
                return None

            raise
        else:
            if self._pending_task is task:
                self._pending_task = None

            return result

    async def open(self) -> ProcessSourceWorkspace:
        if not ((self.workspace is None) and (self.closed is False)):
            raise RuntimeError("Source workspace open is a single operation")

        def accepted(value):
            if not (set(value) == {'workspace', 'directory', 'expires_at'}):
                raise ValueError("Source workspace grant has an unexpected shape")

            require_type(value["workspace"], str, error_factory=ValueError)
            require_type(value["directory"], str, error_factory=ValueError)
            require_positive_number(value["expires_at"])

            if not (value['expires_at'] == self.expires_at):
                raise ValueError("Source workspace grant changed the requested expiry")

            return value

        def retain_workspace(opened):
            self.workspace = opened["workspace"]
            self._directory = opened["directory"]

        await self._request(
            {
                "action": "source_open",
                "analysis": self.analysis.identity,
                "expires_at": self.expires_at,
            },
            accept=accepted,
            on_success=retain_workspace,
        )

        return self

    def incoming_file(self, *, expected_bytes: int, expected_hash: str) -> ProcessSourceFileWriter:
        require_type(expected_bytes, int)
        require_type(expected_hash, str)

        if not (expected_bytes >= 0):
            raise ValueError(f"Source file length must be nonnegative; {expected_bytes=}")

        if not ((self.workspace is not None) and (self.closed is False) and (self.uncertain is False)):
            raise RuntimeError("An open, resolved source workspace is required")

        if not (self.incoming is None):
            raise CapacityUnavailable("The source workspace already owns an unfinished file")

        incoming = ProcessSourceFileWriter(self, expected_bytes=expected_bytes, expected_hash=expected_hash)
        self.incoming = incoming

        return incoming

    async def close(self) -> None:
        if self.pending:
            await self.settle()

        if self.closed:
            self.host.source_workspaces.discard(self)

            return

        if self.scratch_released:
            self.closed = True
            self.incoming = None

            self.host.source_workspaces.discard(self)

            return

        if (self.workspace is None) and (self.incoming is None) and (not self.uncertain):
            # No native grant exists and any attempted open has settled above.
            # Release the local registration when admission stopped before open.
            self.closed = True

            self.host.source_workspaces.discard(self)

            return

        if not ((self.workspace is not None) and (self.incoming is None) and (self.uncertain is False)):
            raise RemoteScienceError("Source workspace cannot be closed after uncertain or unfinished work")

        if not (self.analysis.closed and self.analysis.forgotten and (self.host.active_analysis is None)):
            raise CapacityUnavailable("Close the source workspace after the original analysis is forgotten")

        def retain_closed(_: None) -> None:
            self.closed = True

            self.host.source_workspaces.remove(self)

        await self._request(
            {
                "action": "source_close",
                "analysis": self.analysis.identity,
                "workspace": self.workspace,
            },
            accept=_acknowledged,
            on_success=retain_closed,
        )


class ProcessSourceFileWriter:
    """One non-replayable file writer whose descriptor stays in the child."""

    def __init__(self, workspace: ProcessSourceWorkspace, *, expected_bytes: int, expected_hash: str) -> None:
        self.workspace = workspace
        self.expected_bytes = expected_bytes
        self.expected_hash = expected_hash
        self.name: str | None = None
        self.receipt: dict[str, str | int] | None = None
        self.finished = False

    @property
    def pending(self) -> bool:
        return self.workspace.pending

    async def settle(self) -> object | None:
        result = await self.workspace.settle()

        if self.workspace.scratch_released:
            self.finished = True

            self.workspace.incoming = None

            return None

        return result

    async def create(self) -> ProcessSourceFileWriter:
        if not ((self.name is None) and (self.finished is False)):
            raise RuntimeError("Source file creation is a single operation")

        def accepted(value):
            if not (set(value) == {'name'}):
                raise ValueError("Source file creation receipt has an unexpected shape")

            require_type(value["name"], str, error_factory=ValueError)

            return value

        def retain_name(created):
            self.name = created["name"]

        await self.workspace._request(
            {
                "action": "source_create",
                "analysis": self.workspace.analysis.identity,
                "workspace": self.workspace.workspace,
                "expected_bytes": self.expected_bytes,
                "expected_hash": self.expected_hash,
            },
            accept=accepted,
            on_success=retain_name,
        )

        return self

    async def validate(self) -> None:
        """Admit this original created writer before any store request starts."""

        if not (self.pending is False):
            raise RemoteScienceError("The original source request must settle before another file operation")

        if not (
            (self.name is not None) and
            (self.finished is False) and
            (self.workspace.closed is False) and
            (self.workspace.uncertain is False)
        ):
            raise RemoteScienceError("The native source writer is not available for a store response")

        if not (
            (self.workspace.analysis.closed is False) and
            (self.workspace.host.active_analysis is self.workspace.analysis)
        ):
            raise CapacityUnavailable("The native source writer requires its original open analysis")

        if not (time.monotonic() < self.workspace.expires_at):
            raise TimeoutError("Native source lifetime expired before the store request")

    async def write(self, chunk: bytes) -> dict[str, int]:
        await self.validate()
        require_type(chunk, bytes)

        if not (0 < len(chunk) <= 65536):
            raise ValueError(f"Source chunk must contain 1 through 65536 bytes; {len(chunk)=}")

        if not ((self.name is not None) and (self.finished is False)):
            raise RuntimeError("Source file must be created and unfinished before writing")

        def accepted(value):
            if not (value == {'written': len(chunk)}):
                raise ValueError("Source worker did not acknowledge the exact chunk length")

            return value

        return await self.workspace._request(
            {
                "action": "source_write",
                "analysis": self.workspace.analysis.identity,
                "workspace": self.workspace.workspace,
                "name": self.name,
                "chunk": chunk,
            },
            accept=accepted,
        )

    async def finish(
        self,
        *,
        on_finished: Callable[[dict[str, str | int]], None] | None = None
    ) -> dict[str, str | int]:
        await self.validate()

        if not ((self.name is not None) and (self.finished is False)):
            raise RuntimeError("Source file must be created and unfinished before finishing")

        def accepted(value):
            if not (set(value) == {'name', 'byte_length', 'content_hash'}):
                raise ValueError("Source file receipt has an unexpected shape")

            require_type(value["name"], str, error_factory=ValueError)
            require_type(value["byte_length"], int, error_factory=ValueError)
            require_type(value["content_hash"], str, error_factory=ValueError)

            if not (
                (value['name'] == self.name) and
                (value['byte_length'] == self.expected_bytes) and
                (value['content_hash'] == self.expected_hash)
            ):
                raise ValueError("Source file receipt differs from its admitted identity")

            return value

        def retain_receipt(receipt):
            self.receipt = receipt
            self.finished = True

            self.workspace.incoming = None

            if on_finished is not None:
                on_finished(receipt)

        return await self.workspace._request(
            {
                "action": "source_finish",
                "analysis": self.workspace.analysis.identity,
                "workspace": self.workspace.workspace,
                "name": self.name,
            },
            accept=accepted,
            on_success=retain_receipt,
        )

    async def abort(self) -> None:
        if self.workspace.pending:
            await self.settle()

        if self.workspace.scratch_released:
            self.finished = True

            self.workspace.incoming = None

            return

        if self.finished:
            if not (self.receipt is None):
                raise UploadFileReadFailed("A finished source file cannot be aborted")

            return

        if not ((self.name is not None) and (self.finished is False)):
            raise RuntimeError("Only an unfinished created source file can be aborted")

        def retain_abort(_: None) -> None:
            self.finished = True

            self.workspace.incoming = None

        await self.workspace._request(
            {
                "action": "source_abort",
                "analysis": self.workspace.analysis.identity,
                "workspace": self.workspace.workspace,
                "name": self.name,
            },
            accept=_acknowledged,
            on_success=retain_abort,
        )
