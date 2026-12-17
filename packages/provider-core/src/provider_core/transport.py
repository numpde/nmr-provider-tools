"""Own one bounded HTTP exchange and its retirement before admitting another.

Each exchange uses a fresh client. Source precedent: Magnet provider_http._send
at the revision pinned in README. Unlike its best-effort response cleanup, failed
or unfinished cleanup here remains owned and blocks subsequent exchanges.
"""

from provider_core.container_guard import require_container

require_container()

import asyncio
import errno
import fcntl
import hashlib
import os
import ssl
import socket
import stat
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import anyio
import httpcore

from nmr_diagnostics import Sensitive, Sensitivity

from provider_core.adapters import httpcore as backend_wire
from provider_core.network import NetworkIOObservation, OwnedNetworkBackend
from provider_core.http_response import HttpFileResponse, HttpResponse, HttpResponseHead
from provider_core.decoded_body import DecodedBody, DecodedBodyRejected, require_decoded_limit
from provider_core.transport_errors import ExchangeFailed
from provider_core.tools import require_absolute_path, require_positive_number
from provider_core.time_limits import require_positive_seconds
from provider_core.type_requirements import require_instance, require_type
from provider_core.validation.upstream.http import require_http_status
from provider_core.validation.errors import ValueRejected


def temporary_io_failure(cause, remaining, *, network_failure=None):
    """Recognize bounded native/httpcore cause chains, never their error text.

    httpcore1.0.9 _exceptions.map_exceptions retains the native cause. AnyIO can
    group failed address attempts beneath OSError; every leaf must be temporary.
    The pinned connection pool rethrows the same exception from None, suppressing
    its explicit cause after the network owner has captured the original links.
    A marker-proven ReadError may retain the pinned pool's erased cause through
    exact BrokenResourceError context and its explicit native cause. Other
    unknown wrappers, TLS/protocol defects and excessive nesting remain fatal.
    These verdicts are SDK policy; a backend exception alone grants no resend.
    """

    if remaining == 0:
        return False

    if type(cause) in (TimeoutError, httpcore.ConnectTimeout, httpcore.ReadTimeout, httpcore.WriteTimeout):
        return True

    if type(cause) is socket.gaierror:
        return (cause.errno == socket.EAI_AGAIN)

    if type(cause) is ExceptionGroup:
        return all(temporary_io_failure(child, remaining - 1) for child in cause.exceptions)

    if type(cause) in (OSError, ConnectionRefusedError, ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
        if cause.errno in {
            errno.ECONNREFUSED,
            errno.ECONNRESET,
            errno.ECONNABORTED,
            errno.ETIMEDOUT,
            errno.ENETDOWN,
            errno.ENETUNREACH,
            errno.EHOSTUNREACH,
            errno.EPIPE,
        }:
            return True

        if cause.errno is not None:
            return False
    elif type(cause) not in (httpcore.ConnectError, httpcore.ReadError, httpcore.WriteError):
        return False

    preceding = cause.__cause__

    if (preceding is None) and (cause is network_failure) and (type(cause) is httpcore.ReadError):
        context = cause.__context__

        if type(context) is anyio.BrokenResourceError:
            if remaining <= 2:
                return False

            return temporary_io_failure(context.__cause__, remaining - 2)

    if (preceding is None) and (type(cause) is httpcore.ConnectError):
        preceding = cause.__context__

    return temporary_io_failure(preceding, remaining - 1)


def _require_output_file(output_fd):
    try:
        output_file_stat = os.fstat(output_fd)
        output_file_flags = fcntl.fcntl(output_fd, fcntl.F_GETFL)
    except OSError as cause:
        raise ExchangeFailed(
            f"Cannot inspect {output_fd=} before sending the request",
            primary=cause,
        ) from None

    access_mode = output_file_flags & os.O_ACCMODE

    if not stat.S_ISREG(output_file_stat.st_mode):
        raise ExchangeFailed(f"{output_fd=} should refer to a regular file; {output_file_stat.st_mode=:#o}; request was not sent")

    writable_access_modes = [os.O_WRONLY, os.O_RDWR]

    if not (access_mode in writable_access_modes):
        raise ExchangeFailed(f"{output_fd=}: {access_mode=} should be one of {writable_access_modes=}; request was not sent")

    if not ((output_file_flags & os.O_APPEND) == 0):
        raise ExchangeFailed(f"{output_fd=}: {output_file_flags=:#o} should exclude {os.O_APPEND=:#o}; request was not sent")


def _write_file_chunk(output_fd, chunk):
    unwritten_bytes = memoryview(chunk)

    while unwritten_bytes:
        written_byte_count = os.write(output_fd, unwritten_bytes)

        if written_byte_count <= 0:
            raise OSError(errno.EIO, f"{written_byte_count=} should be positive when writing to {output_fd=}")

        unwritten_bytes = unwritten_bytes[written_byte_count:]


def _observe_file_write(waiter):
    if not waiter.cancelled():
        waiter.exception()


class _FileBody:
    """One bounded disk write at a time, borrowing the caller's descriptor.

    A cancelled waiter never cancels the original disk operation or permits
    descriptor reuse before that same operation settles.
    This executor handles response writes only; it is not another storage queue.
    """

    def __init__(self, descriptor):
        self._descriptor = descriptor
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="provider-response")
        self._pending = None

    @property
    def pending(self):
        return (self._pending is not None)

    async def validate(self):
        await self._run_file_io(_require_output_file, self._descriptor)

    async def write(self, chunk):
        await self._run_file_io(_write_file_chunk, self._descriptor, chunk)

    async def _run_file_io(self, operation, *args):
        # Register the original future before yielding. File admission and each
        # bounded write finish before network work can advance to its next phase.
        worker = self._executor.submit(operation, *args)

        waiter = asyncio.wrap_future(worker)

        waiter.add_done_callback(_observe_file_write)
        self._pending = (worker, waiter)

        await self.settle()

    async def settle(self):
        (worker, waiter) = self._pending

        await asyncio.wait({waiter})
        self._pending = None

        worker.result()

    def shutdown(self):
        # Every submitted effect is already observed; the borrowed fd stays open.
        self._executor.shutdown(wait=False)


@dataclass(slots=True, repr=False)
class _Outcome:
    response: HttpResponse | HttpFileResponse | None = None
    response_head: HttpResponseHead | None = None
    proxy_connect_status: int | None = None
    primary: BaseException | None = None
    network_failure: BaseException | None = None
    network_io: NetworkIOObservation | None = None
    network_backend: OwnedNetworkBackend | None = None
    cleanup_failures: list[BaseException] = field(default_factory=list)


@dataclass(slots=True, repr=False)
class _Exchange:
    """Keep received evidence reachable while this exact task still owns cleanup."""

    task: asyncio.Task
    outcome: _Outcome
    owner: object
    not_after: float | None
    retirement_deadline: float | None = None


def require_unix_socket_path(path):
    """Admit an absolute UTF-8 Unix socket pathname within Linux's byte limit.

    Inspect the path without replacing the original string passed to native I/O.
    """

    require_type(path, str)

    require_absolute_path(path)

    try:
        path_byte_count = len(path.encode("utf-8"))
    except UnicodeError as cause:
        raise ValueRejected(t"Unix socket {path=} should be valid UTF-8") from cause

    # Linux sun_path[108] includes its terminating NUL
    if not (path_byte_count <= (maximum_path_bytes := 107)):
        path_byte_count = Sensitive(path_byte_count, Sensitivity.OPERATOR)
        maximum_path_bytes = Sensitive(maximum_path_bytes, Sensitivity.PUBLIC)

        raise ValueRejected(t"Unix socket {path=} has {path_byte_count=}, exceeding {maximum_path_bytes=}")


# silent-defaults: allow-contract -- Existing signed/API transports require HTTPS; direct model HTTP needs explicit opt-in.
def require_transport_settings(*, trust, exchange_seconds, retirement_seconds, proxy_socket=None, allow_http=False):
    """Admit TLS and deadlines before composition acquires any transport."""

    require_instance(trust, ssl.SSLContext)

    if not (trust.verify_mode == ssl.CERT_REQUIRED):
        raise ValueError(f"{trust.verify_mode=} should match {ssl.CERT_REQUIRED=}")

    if not trust.check_hostname:
        raise ValueError(f"{trust.check_hostname=} should be True")

    require_type(allow_http, bool)

    if (allow_http) and (proxy_socket is not None):
        raise ValueError(f"{proxy_socket=} should be None when {allow_http=}")

    require_positive_seconds(exchange_seconds)
    require_positive_seconds(retirement_seconds)

    if proxy_socket is not None:
        require_unix_socket_path(proxy_socket)


class HttpTransport:
    """Serial exchange owner with a total deadline and additional cleanup grace.

    The composition owns this object and must await retire() before replacement
    or shutdown. An unconfirmed retirement requires enclosing process retirement;
    constructing another owner does not discharge the old owner's obligations.
    An explicit proxy_socket routes HTTPS CONNECT through that fixed Unix path;
    None selects direct TCP. A configured proxy never falls back to direct I/O.
    Plain HTTP must be explicitly enabled and cannot use a proxy.
    TLS certificate and hostname verification remain required for HTTPS.
    Optional connect_seconds bounds total setup through DNS, connection, CONNECT
    and TLS; it ends when the origin request starts. Without it, the existing
    aggregate exchange deadline also bounds setup.
    """

    # silent-defaults: allow-contract -- HTTPS remains required unless a direct model transport explicitly admits HTTP.
    def __init__(
        self,
        *,
        trust,
        exchange_seconds,
        retirement_seconds,
        proxy_socket=None,
        allow_http=False,
        connect_seconds=None
    ):
        require_transport_settings(
            trust=trust,
            exchange_seconds=exchange_seconds,
            retirement_seconds=retirement_seconds,
            proxy_socket=proxy_socket,
            allow_http=allow_http,
        )

        self._trust = trust
        self._allow_http = allow_http
        self._exchange_seconds = exchange_seconds

        if connect_seconds is not None:
            require_positive_seconds(connect_seconds)

        self._connect_seconds = connect_seconds
        self._retirement_seconds = retirement_seconds
        self._proxy_socket = proxy_socket
        self._active = None
        self.last_failure = None

    @property
    def exchange_seconds(self):
        return self._exchange_seconds

    @property
    def retirement_seconds(self):
        return self._retirement_seconds

    @property
    def retirement_confirmed(self):
        """Whether no exchange or unresolved cleanup remains owned here."""

        return (self._active is None)

    @property
    def pending_owner(self):
        """Caller whose admitted exchange still owns I/O or unresolved cleanup."""

        # silent-defaults: allow-contract -- No active exchange means there is no pending I/O owner.
        return None if self._active is None else self._active.owner

    def _connection_pool(self, options):
        return backend_wire.connection_pool(options, via_unix_proxy=(self._proxy_socket is not None))

    def _require_destination(self, http_request):
        if (http_request.url.scheme == "http") and self._allow_http:
            return

        if not (http_request.url.scheme == (expected_scheme := "https")):
            raise ValueError(f"{http_request.url.scheme=} should equal {expected_scheme=}")

        if self._proxy_socket is not None:
            backend_wire.require_connect_host(http_request.url.raw_host)

    async def _perform(
        self,
        http_request,
        maximum_bytes,
        account_bytes,
        outcome,
        output_fd,
        writer,
        before_body,
        decoder_factory,
        not_after,
    ):
        if (not_after is not None) and ((monotonic_now := asyncio.get_running_loop().time()) >= not_after):
            outcome.primary = TimeoutError(f"{not_after=} expired before task entry at {monotonic_now=}")

            return outcome

        client = None
        response = None

        # The caller retains a remote writer; only a borrowed local descriptor
        # creates an executor owned by this transport.
        file_body = writer if output_fd is None else _FileBody(output_fd)

        network = None

        try:
            if file_body is not None:
                await file_body.validate()

            if (not_after is not None) and ((monotonic_now := asyncio.get_running_loop().time()) >= not_after):
                raise TimeoutError(f"{not_after=} expired before request dispatch at {monotonic_now=}")

            network = OwnedNetworkBackend(proxy_socket=self._proxy_socket)
            outcome.network_io = network.observation
            outcome.network_backend = network

            options = {
                "trust": self._trust,
                "network_backend": network,
                "max_connections": 1,
                "max_keepalive_connections": 0,
                "retries": 0,
            }

            client = self._connection_pool(options)
            connect_timeout_seconds = self._exchange_seconds

            if self._connect_seconds is not None:
                connect_timeout_seconds = min(self._connect_seconds, self._exchange_seconds)

            async def observe_setup(name, info):
                # The original request starts only after DNS, TCP/Unix,
                # proxy CONNECT and TLS. Disable the aggregate setup timer here so a
                # connected model can use the full response window. CONNECT's
                # synthesized request is a different object (httpcore 1.0.9).
                if backend_wire.origin_headers_started(name, info, wire_request):
                    setup.reschedule(None)

                if (self._proxy_socket is not None) and (outcome.proxy_connect_status is None):
                    connect_status = backend_wire.received_header_status(name, info)

                    if connect_status is not None:
                        outcome.proxy_connect_status = connect_status

            wire_request = backend_wire.request_for_backend(
                http_request,
                io_timeout_seconds=self._exchange_seconds,
                connect_timeout_seconds=connect_timeout_seconds,
                trace=observe_setup,
            )

            try:
                async with asyncio.timeout(self._connect_seconds) as setup:
                    response = await client.handle_async_request(wire_request)
            except BaseException as failure:
                if (type(failure) is TimeoutError) and setup.expired():
                    network.observation.deadline_cancelled = True
                    outcome.network_failure = network.observation.error

                    raise TimeoutError(f"Connection setup exceeded {self._connect_seconds=}") from failure
                else:
                    outcome.network_failure = failure

                raise

            outcome.response_head = backend_wire.response_head(response)

            if before_body is not None:
                before_body(outcome.response_head)

            # silent-defaults: allow-contract -- Raw/file exchanges have no decoder; only exchange_decoded supplies one.
            decoder = None if decoder_factory is None else decoder_factory(outcome.response_head)

            # silent-defaults: allow-contract -- Only a buffered response owns an in-memory body; file mode does not buffer it.
            body = bytearray() if file_body is None else None

            received_body_bytes = 0
            digest = hashlib.sha256()
            iterator = response.aiter_stream().__aiter__()

            while True:
                try:
                    chunk = await anext(iterator)
                except StopAsyncIteration:
                    break
                except BaseException as failure:
                    outcome.network_failure = failure

                    raise

                # Acquisition charges consumed work even if this chunk makes
                # the response unusable. Accounting is synchronous and bounded.
                if account_bytes is not None:
                    account_bytes(len(chunk))

                received_body_bytes += len(chunk)

                if received_body_bytes > maximum_bytes:
                    if not (decoder is None):
                        raise DecodedBodyRejected(
                            "size_limit",
                            message=f"{received_body_bytes=} should be at most {maximum_bytes=}"
                        )

                    raise ExchangeFailed(f"{received_body_bytes=} should be at most {maximum_bytes=}")

                if file_body is None:
                    body.extend(chunk if decoder is None else decoder.feed(chunk))
                else:
                    for offset in range(0, len(chunk), 65536):
                        await file_body.write(bytes(chunk[offset : offset + 65536]))

                    digest.update(chunk)

            if decoder is not None:
                decoder.finish()

            head = outcome.response_head

            if file_body is None:
                outcome.response = HttpResponse(head.status, head.headers, bytes(body))
            else:
                outcome.response = HttpFileResponse(
                    head.status,
                    head.headers,
                    received_body_bytes,
                    "sha256:" + digest.hexdigest()
                )
        except BaseException as failure:
            # The owner observes this task separately, so cancellation cannot
            # discard either the primary cause or ownership of unfinished I/O.
            outcome.primary = failure

            if network is not None:
                network.abort_tls_shutdown()
        finally:
            if response is not None:
                try:
                    await response.aclose()
                except BaseException as failure:
                    # A peer can reset during unwrap after a complete response.
                    # Preserve that I/O error for the route owner only after
                    # local closure succeeds. A failed close remains cleanup.
                    if (
                        (network is not None) and
                        network.retirement_confirmed and
                        ((failure is network.peer_shutdown_failure) or isinstance(failure, asyncio.CancelledError))
                    ):
                        if outcome.primary is None:
                            outcome.primary = failure
                            outcome.network_failure = failure
                    else:
                        outcome.cleanup_failures.append(failure)

            if network is not None:
                try:
                    await network.aclose()
                except BaseException as failure:
                    outcome.cleanup_failures.append(failure)

            if client is not None:
                try:
                    await client.aclose()
                except BaseException as failure:
                    outcome.cleanup_failures.append(failure)

            if file_body is not None:
                # Stop network I/O first, then join the original disk write or
                # remote request. Cancellation cannot grant a competing write.
                while file_body.pending:
                    try:
                        await file_body.settle()
                    except asyncio.CancelledError as failure:
                        if outcome.primary is None:
                            outcome.primary = failure
                    except BaseException as failure:
                        if (outcome.primary is None) or isinstance(outcome.primary, asyncio.CancelledError):
                            outcome.primary = failure
                        else:
                            outcome.cleanup_failures.append(failure)

                if output_fd is not None:
                    file_body.shutdown()

        return outcome

    async def _observe_retirement(self, exchange):
        """Observe original cleanup; an inherited cap gets one fixed grace period."""
        task = exchange.task
        deadline = asyncio.get_running_loop().time() + self._retirement_seconds

        if exchange.not_after is not None:
            if exchange.retirement_deadline is None:
                exchange.retirement_deadline = deadline

            deadline = exchange.retirement_deadline

        cancellation = None

        while not task.done():
            remaining = deadline - asyncio.get_running_loop().time()

            if remaining <= 0:
                break

            try:
                await asyncio.wait({task}, timeout=remaining)
            except asyncio.CancelledError as failure:
                if cancellation is None:
                    cancellation = failure

        return cancellation

    def _completed(self, exchange):
        task = exchange.task

        if not task.done():
            return None

        # _perform catches cancellation after entry. A cancelled task here
        # therefore never entered its body and acquired no client or response.
        outcome = _Outcome(primary=asyncio.CancelledError()) if task.cancelled() else task.result()

        if (not outcome.cleanup_failures) and (self._active is exchange):
            self._active = None

        return outcome

    async def exchange(
        self,
        request,
        *,
        maximum_bytes,
        account_bytes=None,
        owner=None,
        before_body=None,
        not_after=None
    ):
        """Return complete responses after cleanup; preserve cancellation.

        before_body is an optional bounded synchronous head-admission callback.
        It runs before body iteration, accounting or writes; a refusal still
        retires the original response, connection and file I/O. not_after is an
        optional absolute running-loop deadline for request work. On interruption,
        the original task receives one additional retirement_seconds allowance
        for closure. Later retire calls share that cleanup deadline; they cannot
        renew it, but can observe original work that has already finished.
        Without not_after, each retirement observation retains its configured
        bounded wait; the caller owns its overall recovery/shutdown deadline.
        """

        return await self._exchange(
            request,
            maximum_bytes=maximum_bytes,
            account_bytes=account_bytes,
            owner=owner,
            output_fd=None,
            writer=None,
            before_body=before_body,
            decoder_factory=None,
            not_after=not_after,
        )

    # silent-defaults: allow-contract -- HTTP 200 selects the success limit unless the caller names another supported status.
    async def exchange_decoded(
        self,
        request,
        *,
        maximum_bytes,
        error_maximum_bytes,
        success_status=200,
        account_bytes=None,
        owner=None,
        before_body=None,
        not_after=None,
    ):
        """Decode one bounded entity under the original exchange and retirement.

        The actual success_status head selects maximum_bytes; every other head
        selects error_maximum_bytes. Both limits apply to each decoded stage.
        Wire bytes are charged before decoding and bounded by the larger limit.
        before_body admits the original head before constructing any decoder.
        Original headers are retained even though the returned body is decoded.
        """
        require_decoded_limit(maximum_bytes)
        require_decoded_limit(error_maximum_bytes)

        require_http_status(success_status)

        def decoder_for(head):
            max_decoded_stage_bytes = maximum_bytes if head.status == success_status else error_maximum_bytes

            return DecodedBody(head.headers, maximum_bytes=max_decoded_stage_bytes)

        return await self._exchange(
            request,
            maximum_bytes=max(maximum_bytes, error_maximum_bytes),
            account_bytes=account_bytes,
            owner=owner,
            output_fd=None,
            writer=None,
            before_body=before_body,
            decoder_factory=decoder_for,
            not_after=not_after,
        )

    async def exchange_file(
        self,
        request,
        *,
        output_fd,
        maximum_bytes,
        account_bytes=None,
        owner=None,
        before_body=None,
        not_after=None
    ):
        """Write a body without buffering it; return raw count/hash after retirement.

        The caller lends an exclusively used writable regular file descriptor
        without append mode, at its current position. Keep it open and unchanged
        until retirement_confirmed,
        including after failure or cancellation. This transport never closes or
        unlinks the file. Failure may leave partial or complete response bytes;
        their presence does not admit an Upload. Acquisition owns verification
        and finalization.
        """

        require_type(output_fd, int)

        if not (0 <= output_fd):
            raise ValueError(f"{output_fd=} should be nonnegative")

        return await self._exchange(
            request,
            maximum_bytes=maximum_bytes,
            account_bytes=account_bytes,
            owner=owner,
            output_fd=output_fd,
            writer=None,
            before_body=before_body,
            decoder_factory=None,
            not_after=not_after,
        )

    async def exchange_to(
        self,
        request,
        *,
        writer,
        maximum_bytes,
        account_bytes=None,
        owner=None,
        before_body=None,
        not_after=None
    ):
        """Stream bounded chunks to a retained writer without lending a file fd.

        The writer admits its original file before network dispatch. Each write
        completes before the next chunk is requested. Its pending operation must
        remain joinable through settle() after cancellation; this transport joins
        it after closing the network, without closing or aborting the file itself.
        Acquisition owns final receipt verification and file retirement.
        """

        if writer is None:
            raise TypeError("Streaming a response requires its retained file writer")

        return await self._exchange(
            request,
            maximum_bytes=maximum_bytes,
            account_bytes=account_bytes,
            owner=owner,
            output_fd=None,
            writer=writer,
            before_body=before_body,
            decoder_factory=None,
            not_after=not_after,
        )

    async def _exchange(
        self,
        http_request,
        *,
        maximum_bytes,
        account_bytes,
        owner,
        output_fd,
        writer,
        before_body,
        decoder_factory,
        not_after,
    ):
        if not (self._active is None):
            raise ExchangeFailed(f"{self._active=} should be None before starting another HTTP exchange")

        require_type(maximum_bytes, int)

        if not (0 <= maximum_bytes):
            raise ValueError(f"{maximum_bytes=} should be nonnegative")

        self._require_destination(http_request)

        if not_after is not None:
            require_positive_number(not_after)

        self.last_failure = None

        loop = asyncio.get_running_loop()

        if (not_after is not None) and ((monotonic_now := loop.time()) >= not_after):
            failure = ExchangeFailed(
                "HTTP exchange was not dispatched",
                primary=TimeoutError(f"{not_after=} expired at {monotonic_now=}"),
            )

            self.last_failure = failure

            raise failure from None

        received = _Outcome()

        task = asyncio.create_task(
            self._perform(
                http_request,
                maximum_bytes,
                account_bytes,
                received,
                output_fd,
                writer,
                before_body,
                decoder_factory,
                not_after,
            ),
            name="provider-core-http-exchange",
        )

        exchange = _Exchange(task, received, owner, not_after)
        self._active = exchange

        primary = None
        cancellation = None

        try:
            seconds = self._exchange_seconds

            if not_after is not None:
                seconds = max(0, min(seconds, not_after - loop.time()))

            (done, _) = await asyncio.wait({task}, timeout=seconds)

            if (not done) or ((not_after is not None) and (loop.time() >= not_after)):
                primary = TimeoutError(f"HTTP exchange exceeded its observation window; {seconds=}, {not_after=}")
        except asyncio.CancelledError as failure:
            primary = cancellation = failure

        if not task.done():
            if not task.cancelling():
                if (type(primary) is TimeoutError) and (received.network_backend is not None):
                    received.network_backend.cancel_pending_for_deadline()

                task.cancel()

            later_cancellation = await self._observe_retirement(exchange)

            if (cancellation is None) and (later_cancellation is not None):
                cancellation = later_cancellation

        outcome = self._completed(exchange)
        interruption = None

        if (received.primary is not None) and (not isinstance(received.primary, asyncio.CancelledError)):
            interruption = primary
            primary = received.primary

        if (outcome is not None) and (primary is None):
            primary = outcome.primary

        cleanup_failures = received.cleanup_failures

        if (primary is None) and (outcome is not None) and (not cleanup_failures):
            return outcome.response

        if (outcome is None) or cleanup_failures:
            message = "Cannot complete HTTP exchange: resource retirement is unconfirmed; this transport cannot accept more work"
        elif isinstance(primary, TimeoutError):
            message = "Cannot complete HTTP exchange: the HTTP operation timed out; resources were retired"
        elif type(primary) is DecodedBodyRejected:
            message = "Cannot complete HTTP exchange: " + str(primary) + " Resources were retired."
        elif isinstance(primary, ExchangeFailed):
            message = str(primary)
        else:
            message = "Cannot complete HTTP exchange: request or response I/O failed; resources were retired"

        if isinstance(interruption, TimeoutError):
            message += "; the aggregate deadline also expired"

        failure = ExchangeFailed(
            message,
            primary=primary,
            cleanup_failures=cleanup_failures,
            interruption=interruption,
            response_head=received.response_head,
            proxy_connect_status=received.proxy_connect_status,
            network_failure=received.network_failure,
            network_io=received.network_io,
            caller_interruption=cancellation,
        )

        self.last_failure = failure

        if (cancellation is not None) or (isinstance(primary, asyncio.CancelledError)):
            raise cancellation if cancellation is not None else primary

        if isinstance(primary, (KeyboardInterrupt, SystemExit)):
            raise primary

        raise failure from None

    async def retire(self, *, owner=None):
        """Stop outstanding I/O and confirm closure; retain failed obligations."""
        exchange = self._active

        if exchange is None:
            return

        if not (exchange.owner is owner):
            # Owners are arbitrary identity tokens; avoid rendering their object graphs
            raise ExchangeFailed(f"{id(owner)=} should match {id(exchange.owner)=} to retire the HTTP exchange")

        task = exchange.task

        if (not task.done()) and (not task.cancelling()):
            task.cancel()

        cancellation = await self._observe_retirement(exchange)
        outcome = self._completed(exchange)
        observed = outcome if outcome is not None else exchange.outcome

        if self.last_failure is not None:
            self.last_failure.response_head = observed.response_head
            self.last_failure.proxy_connect_status = observed.proxy_connect_status
            self.last_failure.network_failure = observed.network_failure
            self.last_failure.network_io = observed.network_io

            # Late retirement augments the retained exchange evidence; a pending
            # task or its expected cancellation must not erase the original cause.
            if (
                (observed.primary is not None) and
                (not isinstance(observed.primary, asyncio.CancelledError)) and
                (self.last_failure.primary is not observed.primary)
            ):
                self.last_failure.interruption = self.last_failure.primary
                self.last_failure.primary = observed.primary

            self.last_failure.cleanup_failures = tuple(observed.cleanup_failures)

        if (outcome is None) or outcome.cleanup_failures:
            if self.last_failure is None:
                self.last_failure = ExchangeFailed(
                    "Cannot retire HTTP transport: resource closure remains unconfirmed; retire the enclosing process before replacement",
                    primary=observed.primary,
                    cleanup_failures=observed.cleanup_failures,
                    response_head=observed.response_head,
                    proxy_connect_status=observed.proxy_connect_status,
                    network_failure=observed.network_failure,
                    network_io=observed.network_io,
                )

            if cancellation is None:
                raise self.last_failure from None

        if not (cancellation is None):
            if (self.last_failure is not None) and (self.last_failure.caller_interruption is None):
                self.last_failure.caller_interruption = cancellation

            raise cancellation
