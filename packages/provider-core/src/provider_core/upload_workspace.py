"""Expire private Upload copies through their original reader and I/O owners."""

from provider_core.container_guard import require_container

require_container()

import asyncio
import os
from pathlib import Path
import shutil
from time import monotonic
from types import MappingProxyType
from typing import LiteralString

from provider_core.diagnostic_text import OperatorNote
from provider_core.upload_file import UploadFailed, UploadFileSet, UploadInputRejected
from provider_core.tools import require_positive_number


class UploadWorkspaceExpired(UploadFailed):
    """The fixed source lifetime no longer admits acquisition or readers."""

    def __init__(self, reason: LiteralString):
        super().__init__(OperatorNote(reason))


class UploadWorkspaceExpiryFailed(UploadFailed):
    """Source removal was not confirmed within its fixed lifetime.

    The original cleanup remains owned and can be joined again. This failure
    requires the enclosing supervisor; it never establishes successful expiry.
    """

    def __init__(self, reason: LiteralString, *, cause):
        super().__init__(OperatorNote(reason), cause=cause)


class UploadWorkspace:
    """Own one fresh directory with a fixed monotonic removal deadline.

    expires_at is a caller-selected policy deadline, not renewed by reads or
    acquisitions. New work stops retirement_seconds before it, leaving that
    interval for reader stop/join, transfer settlement and directory removal.
    retire_readers(*, deadline) must seal scientific dispatch and stop, kill and
    reap admitted readers by that deadline. An analysis timeout alone does not
    satisfy this contract. Call require_available after the last await before
    dispatching a source reader; cached paths are not fresh admission authority.

    Call open in a running event loop. Join wait_closed or retire through the
    enclosing lifetime. A cleanup failure or missed deadline is retained and
    raised, never treated as successful deletion. Files remain owned when
    quiescence is uncertain; the enclosing process supervisor must settle them.
    Direct untracked operations on the borrowed JobUploads are forbidden while
    this workspace is open. Use workspace.inspect for membership changes and
    acquire for files.
    """

    def __init__(self, directory, *, uploads, expires_at, retirement_seconds, file_retirement_seconds, retire_readers):
        require_positive_number(retirement_seconds)
        require_positive_number(file_retirement_seconds)
        require_positive_number(expires_at)

        if file_retirement_seconds > retirement_seconds:
            raise ValueError("File cleanup allowance cannot exceed the workspace teardown reserve")

        self._directory = Path(directory).absolute()
        self.uploads = uploads
        self._expires_at = expires_at
        self._retirement_seconds = retirement_seconds
        self._file_retirement_seconds = file_retirement_seconds
        self._retire_readers = retire_readers
        self._directory_fd = None
        self._created = False
        self._retiring = False
        self._expired = False
        self._retired = False
        self._close_failure = None
        self._receipts = {}
        self._receipt_members = {}
        self._operation = asyncio.Lock()
        self._source_operation = None
        self._retirement = None
        self._filesystem_cleanup = None
        self._expiry_timer = None
        self._deadline_timer = None
        self._closed = None

    @property
    def expires_at(self):
        """The removal deadline fixed by construction; no renewal is supported."""

        return self._expires_at

    @property
    def directory(self):
        """Stable location for provenance; require_available owns reader admission."""

        return self._directory

    @property
    def receipts(self):
        """Read-only transfer facts, retained after expiry for diagnostic provenance."""

        return MappingProxyType(self._receipts)

    @property
    def membership(self):
        """Actual last observed membership, not a promise of future server state."""

        return self.uploads.observed_membership

    def _sync_receipts(self):
        # Without an observed membership, no receipt has a current source binding.
        members = {}

        if self.membership is not None:
            members = {
                member.upload_ref: member for member in self.membership.members
            }

        self._receipt_members = {
            ref: member for ref, member in self._receipt_members.items()
            if members.get(ref) == member
        }

        return members

    def selection(self, refs=None):
        """Detach current acquired files; absent refs selects the valid cache.

        Historical receipts never restore a removed binding. Original immutable
        Upload limits also cap each reader snapshot without refunding acquisition.
        """
        self.require_available()

        return self._selected_file_set(refs)

    def _selected_file_set(self, refs):
        self._sync_receipts()
        selected = tuple(self._receipt_members) if refs is None else tuple(dict.fromkeys(refs))

        if not all((ref in self._receipt_members for ref in selected)):
            # repo-check: allow-literal-guard-error -- The unavailable Upload reference is private source metadata and is not rendered.
            raise UploadInputRejected(OperatorNote("Selected Upload has no current verified source receipt"))

        # repo-check: allow-tuple-generator -- The wire DTO requires an immutable receipt tuple, built in selection order without an intermediate mutable list.
        return UploadFileSet(
            self.uploads.job_ref,
            str(self.directory),
            tuple(self._receipts[ref] for ref in selected),
            self.uploads.limits.per_source_bytes,
            self.uploads.limits.total_bytes,
        )

    def _require_lifetime(self):
        if self._created and (monotonic() >= self.expires_at - self._retirement_seconds):
            self._begin_expiry()

        if self._expired:
            raise UploadWorkspaceExpired("The source lifetime ended; no further source work is admitted")

    def require_available(self, *, selection=None):
        """Check lifetime and optional exact selection after the last await before dispatch."""
        self._require_lifetime()

        if not (self._created and (not self._retiring)):
            # repo-check: allow-literal-guard-error -- The fixed message names the workspace state without disclosing its source binding.
            raise UploadFailed("Source work requires an open workspace")

        if selection is not None:
            if not ((selection.job_ref == self.uploads.job_ref) and (selection.directory == str(self.directory))):
                # repo-check: allow-literal-guard-error -- Workspace paths and Job identifiers are private source metadata.
                raise UploadFailed(OperatorNote("Reader selection belongs to another source workspace"))

            current = self._selected_file_set(receipt.upload_ref for receipt in selection.receipts)

            if not (current == selection):
                # repo-check: allow-literal-guard-error -- Selection identity is private; this refusal does not echo refs or paths.
                raise UploadInputRejected(OperatorNote("The verified source selection changed before reader dispatch"))

    def open(self):
        """Create exclusively and arm the fixed lifetime before any acquisition."""

        if self._created or self._retiring:
            raise UploadFailed("Cannot open a source workspace more than once")

        loop = asyncio.get_running_loop()
        remaining = self.expires_at - monotonic()

        if remaining <= self._retirement_seconds:
            raise UploadWorkspaceExpired("Source lifetime leaves no work interval before the retirement reserve")

        self._directory.mkdir(mode=0o700)
        self._created = True

        self._directory_fd = os.open(
            self._directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
        )

        self._closed = loop.create_future()
        self._expiry_timer = loop.call_later(remaining - self._retirement_seconds, self._begin_expiry)
        self._deadline_timer = loop.call_later(remaining, self._deadline_passed)

    def _begin_expiry(self):
        if self._retired or self._expired:
            return

        self._expired = self._retiring = True

        if self._source_operation is not None:
            self._source_operation.cancel()

        self._start_retirement()

    def _deadline_passed(self):
        if (not self._retired) and not self._closed.done():
            self._closed.set_exception(UploadWorkspaceExpiryFailed(
                "Source lifetime elapsed before reader retirement and file removal were confirmed",
                cause=TimeoutError("Source retirement missed its fixed deadline"),
            ))

    async def inspect(self):
        """Inspect membership under the same fixed lifetime as file acquisition."""

        async with self._operation:
            try:
                return await self._run_source_operation(self.uploads.inspect)
            finally:
                self._sync_receipts()

    async def acquire(self, upload_ref):
        """Reuse an exactly observed member or acquire once through JobUploads."""

        async with self._operation:
            self.require_available()
            members = self._sync_receipts()

            if not (upload_ref in members):
                # repo-check: allow-literal-guard-error -- The absent Upload ref is private source metadata and must not be echoed.
                raise UploadInputRejected(OperatorNote("Select an Upload from this workspace's observed membership"))

            selected = members[upload_ref]

            if self._receipt_members.get(upload_ref) == selected:
                return self._receipts[upload_ref]

            async def acquire_file():
                receipt = await self.uploads.acquire_file(
                    upload_ref, directory_fd=self._directory_fd,
                    retirement_seconds=self._file_retirement_seconds,
                )

                # Retain the verified handoff before this owned task completes;
                # caller cancellation or the post-await expiry guard may refuse
                # delivery while these transfer facts still belong here.
                self._receipts[receipt.upload_ref] = receipt

                self._receipt_members[receipt.upload_ref] = selected

                return receipt

            try:
                return await self._run_source_operation(acquire_file)
            finally:
                # A grant refresh may observe a changed sibling before refusing
                # acquisition. Adopt that actual observation even on failure.
                self._sync_receipts()

    async def _run_source_operation(self, operation):
        self.require_available()
        self._source_operation = asyncio.create_task(operation())

        try:
            result = await self._source_operation
        except asyncio.CancelledError:
            if self._expired and not asyncio.current_task().cancelling():
                raise UploadWorkspaceExpired("Source acquisition was stopped at the fixed lifetime") from None

            raise
        finally:
            self._source_operation = None

        self._require_lifetime()

        return result

    def _start_retirement(self):
        self._retiring = True

        if (self._retirement is None) or self._retirement.done():
            self._retirement = asyncio.create_task(self._retire_resources())

            self._retirement.add_done_callback(self._observe_retirement)

    def _observe_retirement(self, task):
        if task.cancelled():
            failure = asyncio.CancelledError("Source reader retirement was interrupted")
        else:
            failure = task.exception()

        if (failure is not None) and self._expired and not self._closed.done():
            self._closed.set_exception(UploadWorkspaceExpiryFailed(
                "Source expiry could not confirm retirement and removal", cause=failure,
            ))

    async def wait_closed(self):
        """Observe automatic expiry or early retirement, including cleanup failure."""

        if self._closed is None:
            raise UploadFailed("Cannot observe a source workspace before open")

        await asyncio.shield(self._closed)

    async def retire(self):
        """Join the owned teardown; cancellation never abandons its original work.

        Failed cleanup can be retried. A missed expiry remains a failed policy
        observation even if later cleanup succeeds. Its task is retained so the
        enclosing owner can still settle the original operation.
        """

        if self._retired:
            if self._closed is not None:
                await self.wait_closed()

            return

        self._start_retirement()
        observed = {self._retirement}

        if (self._closed is not None) and not self._closed.done():
            observed.add(self._closed)

        await asyncio.wait(observed, return_when=asyncio.FIRST_COMPLETED)

        if self._retirement.done():
            try:
                self._retirement.result()
            except BaseException:
                if (self._closed is not None) and self._closed.done():
                    await self.wait_closed()

                raise

        if (self._closed is not None) and self._closed.done():
            await self.wait_closed()

    async def _retire_resources(self):
        # A post-expiry attempt is recovery of the same retained resources, not
        # a new source lease. The failed expiry observation remains immutable.
        now = monotonic()

        deadline = now + self._retirement_seconds

        if now < self.expires_at:
            deadline = min(deadline, self.expires_at)

        async with asyncio.timeout_at(deadline):
            await self._remove_after_retirement(deadline=deadline)

    async def _remove_after_retirement(self, *, deadline):
        async with self._operation:
            if self._retired:
                return

            if self._filesystem_cleanup is None:
                failures = []

                for operation in (lambda: self._retire_readers(deadline=deadline), self.uploads.retire):
                    try:
                        await operation()
                    except (Exception, BaseExceptionGroup) as cause:
                        failures.append(cause)

                if failures:
                    raise BaseExceptionGroup("Source workspace retained because retirement is unconfirmed", failures)

                self._start_filesystem_cleanup()
            elif self._filesystem_cleanup.done():
                if self._filesystem_cleanup.cancelled():
                    raise UploadFailed("Source removal was interrupted; retire the enclosing process before external cleanup")

                if self._filesystem_cleanup.exception() is not None:
                    if self._close_failure is not None:
                        raise BaseExceptionGroup("Source directory closure remains unconfirmed", [self._close_failure])

                    self._start_filesystem_cleanup()

            # Closing or unlinking can stall in the OS. Keep that original
            # operation alive across timeout/cancellation; never start a second
            # removal while it can still act on this directory.
            await asyncio.shield(self._filesystem_cleanup)

            self._retired = True

            for timer in (self._expiry_timer, self._deadline_timer):
                if timer is not None:
                    timer.cancel()

            if (self._closed is not None) and not self._closed.done():
                if monotonic() >= self.expires_at:
                    self._closed.set_exception(UploadWorkspaceExpiryFailed(
                        "Source removal completed after its fixed lifetime",
                        cause=TimeoutError("Source removal missed its fixed deadline"),
                    ))
                else:
                    self._closed.set_result(None)

    def _start_filesystem_cleanup(self):
        self._filesystem_cleanup = asyncio.create_task(asyncio.to_thread(self._remove_files))

    def _remove_files(self):
        if self._directory_fd is not None:
            descriptor, self._directory_fd = self._directory_fd, None

            try:
                os.close(descriptor)
            except OSError as cause:
                self._close_failure = UploadFailed(
                    "Source directory closure is unconfirmed; retire the enclosing process before cleanup",
                    cause=cause,
                )

                raise self._close_failure from None

        if self._created:
            shutil.rmtree(self._directory)
