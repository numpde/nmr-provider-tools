"""Retained process cleanup actions, independent of their observers."""

from __future__ import annotations

from provider_core.container_guard import require_container

require_container()

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING

from provider_core._embedded_support import _CleanupState
from provider_core.hosting import CleanupObservation, Failure, _start_owned_task
from provider_core.type_requirements import require_type

if TYPE_CHECKING:
    from provider_core.process_host import ProcessExecutionHost


def _cleanup_observation(observation: CleanupObservation) -> CleanupObservation:
    require_type(observation, CleanupObservation)

    return observation


async def _join_originals(tasks: Sequence[Awaitable[object]]) -> None:
    if tasks:
        # Independent earlier failures retain their own owners. They do not
        # prevent this cleanup from making its own attempt.
        await asyncio.gather(*(asyncio.shield(task) for task in tasks), return_exceptions=True)


class _ProcessCleanup(_CleanupState):
    """Own one cleanup action; callers only observe its original retained task.

    ``before`` captures earlier handoffs; later reads/releases wait for this
    control instead. The host registry retains the task for whole-host shutdown.
    ``seconds`` flags overdue cleanup without cancelling it or granting another
    allowance. The action owns its actual I/O deadlines and settlement evidence.
    """

    def __init__(
        self,
        host: ProcessExecutionHost,
        action: Callable[[], Awaitable[CleanupObservation]],
        *,
        seconds: float,
        before: tuple[asyncio.Task[object], ...] = (),
    ) -> None:
        super().__init__(seconds)
        self.action = action
        self.before = before
        self.task = _start_owned_task(self._run_cleanup)

        host.cleanups.add(self.task)
        self.task.add_done_callback(host.cleanups.discard)

    async def _run_cleanup(self) -> None:
        timer = self.loop.call_later(self.seconds, self._expire)

        try:
            await _join_originals(self.before)

            while True:
                observed = await self.action()
                self.settled = observed.settled
                self.expired = self.expired or observed.allowance_expired
                self.failures = observed.failures

                self.changed()

                if self.settled or self.failures:
                    return

                await asyncio.sleep(0.05)
        except BaseException as cause:
            self.failures = (*self.failures, Failure("cleanup", cause))

            self.changed()
        finally:
            timer.cancel()
