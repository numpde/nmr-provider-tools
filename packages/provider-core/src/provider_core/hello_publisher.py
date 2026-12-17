"""Publish one provider's complete offering snapshot through one exchange owner.

Hello replaces the API directory entry atomically. Offerings therefore share a
publisher even when their workers start, fail or recover independently. The
provider supplies its current catalog or ready subset; retries sample it again.
"""

from __future__ import annotations

from provider_core.container_guard import require_container

require_container()

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING

from provider_core.api_errors import ApiFailure
from provider_core.failure_collection import FailureCollector
from provider_core.time_limits import require_positive_seconds

if TYPE_CHECKING:
    from provider_core.api import ProviderAPI
    from provider_core.validation.upstream.nmr.v1.hello import AnalysisOffering, HelloAccepted


log = logging.getLogger(__name__)


def _has_licensing_hint(hello_text: str) -> bool:
    """Look for a web reference or familiar licensing language without following links."""

    return bool(
        re.search(
            r'\bhttps?://(?:\w|\[[\da-f:]+\])'
            r'|\b(?:MIT|Apache[- ]2(?:\.0)?|CC[-\s]BY|CC0|[AL]?GPL(?:v\d)?|BSD|MPL|'
            r'licen[sc]ed\s+under|non[-\s]?commercial|public domain|all rights reserved)\b',
            hello_text,
            re.IGNORECASE,
        )
    )


def fixed_hello_retry_policy(api: ProviderAPI, *, retry_seconds: float) -> Callable[[ApiFailure], float]:
    """Use the configured delay only when this API authorizes a fresh Hello."""

    def retry(failure: ApiFailure) -> float:
        if api.can_refresh_hello(failure):
            return retry_seconds

        raise failure

    return retry


class HelloPublisher:
    """Own publication ordering without deciding which offerings are usable.

    retry_policy, when supplied, must authorize a fresh snapshot by returning a
    positive delay, or raise the failure. It runs after transport retirement.
    The policy owns authorization: ordinary recovery uses
    ProviderAPI.can_refresh_hello; deployments may separately permit catalog
    refusal refresh without claiming that their workers became unavailable.
    on_accepted receives the actual API receipt. Neither callback grants job
    admission or changes local readiness. An explicit owner lets enclosing
    resource cleanup retire the same exchange after the publisher task exits.
    """

    def __init__(
        self,
        api: ProviderAPI,
        *,
        provider_ref: str,  # repo-check: allow-identifier-type -- Configured API principal; ProviderAPI.publish_hello validates it before dispatch.
        display_name: str,
        description: str,
        offerings: Callable[[], tuple[AnalysisOffering, ...]],
        stopping: asyncio.Event,
        retry_policy: Callable[[ApiFailure], float] | None = None,
        on_accepted: Callable[[HelloAccepted], None] | None = None,
        owner: object | None = None,
    ) -> None:
        self.api = api
        self.owner = self if owner is None else owner
        self.provider_ref = provider_ref
        self.display_name = display_name
        self.description = description
        self.offerings = offerings
        self.stopping = stopping
        self.retry_policy = retry_policy
        self.on_accepted = on_accepted
        self.withdrawal_required = False
        self._announced: tuple[AnalysisOffering, ...] | None = None
        self._publication = asyncio.Lock()

    @property
    def retirement_confirmed(self) -> bool:
        """Whether this publisher's original API exchange has settled."""

        return self.api.retirement_confirmed

    async def _send(self, offerings: tuple[AnalysisOffering, ...]) -> HelloAccepted:
        # An accepted snapshot can outlive its missing acknowledgement.
        # Retain withdrawal duty before sending any nonempty inventory.
        if offerings:
            self.withdrawal_required = True

        accepted = await self.api.publish_hello(
            provider_ref=self.provider_ref,
            display_name=self.display_name,
            description=self.description,
            analysis_offerings=offerings,
            owner=self.owner,
        )

        previous_offerings = self._announced or ()
        self._announced = offerings
        self.withdrawal_required = bool(offerings)

        log.info("API accepted Hello at %s with %d offerings", accepted.accepted_at, len(offerings))

        if self.on_accepted is not None:
            self.on_accepted(accepted)

        if offerings and (offerings != previous_offerings) and not _has_licensing_hint(self.description):
            for offering in offerings:
                if (offering not in previous_offerings) and not _has_licensing_hint(offering.description):
                    log.warning(
                        "Hello accepted for analysis_kind_ref=%r. No web link or licensing language detected. "
                        "Consider adding either to the provider or offering description.",
                        offering.analysis_kind_ref,
                    )

        return accepted

    async def refresh(self, *, retry_wait: Callable[..., Awaitable[bool]] | None = None) -> HelloAccepted | None:
        """Publish current state; each permitted retry samples a fresh snapshot.

        An optional retry_wait receives the nominal seconds and the server's
        minimum_delay_seconds separately, so jitter cannot shorten that floor.
        It returns True when interrupted; refresh then returns without another
        send. The default wait uses the larger delay and this publisher's stop.
        """

        async with self._publication:
            failures = 0

            while not self.stopping.is_set():
                try:
                    return await self._send(self.offerings())
                except ApiFailure as failure:
                    await self.retire()

                    if not (self.retry_policy is not None):
                        raise

                    seconds = self.retry_policy(failure)

                    require_positive_seconds(seconds)

                    # Report the outage immediately and at doubling intervals.
                    # A successful refresh ends this streak. Never log response text.
                    failures += 1

                    if failures.bit_count() == 1:
                        status = failure.status

                        log.warning(
                            "Hello publication failed (consecutive failures %d, HTTP status %s). "
                            "The publisher retries automatically unless stopped.",
                            failures,
                            status if status is not None else "unavailable",
                        )

                    if retry_wait is None:
                        if failure.retry_after_seconds is not None:
                            seconds = max(seconds, failure.retry_after_seconds)

                        interrupted = await self.pause(seconds)
                    else:
                        interrupted = await retry_wait(
                            seconds,
                            minimum_delay_seconds=failure.retry_after_seconds,
                        )

                    if interrupted:
                        return None

        return None

    async def run(self, *, refresh_seconds: float, poll_seconds: float) -> None:
        """Refresh on inventory changes or heartbeat, with only one send in flight."""
        require_positive_seconds(refresh_seconds)
        require_positive_seconds(poll_seconds)
        next_refresh = monotonic()

        if self._announced is not None:
            next_refresh += refresh_seconds

        while not self.stopping.is_set():
            if (self.offerings() != self._announced) or (monotonic() >= next_refresh):
                await self.refresh()
                next_refresh = monotonic() + refresh_seconds

                # A worker may have changed while the old snapshot was in flight.
                # Recheck before sleeping so its replacement is sent immediately.
                continue

            await self.pause(min(poll_seconds, max(0, next_refresh - monotonic())))

    async def withdraw(self) -> HelloAccepted | None:
        """Replace uncertain or acknowledged availability with an empty snapshot.

        The service first stops and joins its publisher loop. Retirement confirms
        the old exchange ended before withdrawal can supersede it. A failed
        withdrawal retains the duty; it is not evidence of API acceptance.
        The configured recovery policy may authorize one fresh empty snapshot.
        A server delay beyond that policy's pacing allowance keeps the failure.
        """

        async with self._publication:
            if self.withdrawal_required:
                await self.retire()

                try:
                    return await self._send(())
                except ApiFailure as failure:
                    await self.retire()

                    if self.retry_policy is None:
                        raise

                    seconds = self.retry_policy(failure)

                    require_positive_seconds(seconds)

                    if (failure.retry_after_seconds is not None) and (failure.retry_after_seconds > seconds):
                        raise

                    # Shutdown has already set stopping; its event cannot pace
                    # this single authorized retry of the empty announcement.
                    await asyncio.sleep(seconds)

                    return await self._send(())

        return None

    async def retire(self) -> None:
        """Settle only this publisher's original transport exchange."""
        await self.api.retire(owner=self.owner)

    async def pause(self, seconds: float) -> bool:
        """Wait for the next observation or stop without admitting another send."""

        try:
            await asyncio.wait_for(self.stopping.wait(), timeout=seconds)
        # silent-defaults: allow-exception-outcome -- Expiry schedules another observation; it does not report a successful publication.
        except TimeoutError:
            return False

        return True


@dataclass(frozen=True, slots=True)
class HelloService:
    """Keep standalone publication in the ordinary provider lifetime envelope.

    The original publisher owns every exchange and its withdrawal duty. This
    adapter supplies the service entrypoint without inventing a scientific host.
    """

    publisher: HelloPublisher
    refresh_seconds: float
    poll_seconds: float

    def __post_init__(self) -> None:
        """Validate the refresh and observation intervals."""
        require_positive_seconds(self.refresh_seconds)
        require_positive_seconds(self.poll_seconds)

    async def serve(self) -> None:
        failures = FailureCollector(message="Hello service and retirement failed")

        with failures.capture():
            await self.publisher.run(refresh_seconds=self.refresh_seconds, poll_seconds=self.poll_seconds)

        self.publisher.stopping.set()

        with failures.capture():
            await self.publisher.withdraw()

        with failures.capture():
            await self.publisher.retire()

        failures.raise_if_any()
