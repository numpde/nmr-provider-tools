"""Serve one private CONNECT route for exact API and model authorities.

Each destination grants its canonical host and port, optionally with an observed
IPv4 address. DNS and TCP use the explicitly selected interface; system routing
is used only when selected by name. A failed mapped connection never falls back
to DNS. Client TLS still authenticates the original name. The
health command separately verifies that identity through the actual Unix route,
without credentials or an HTTP request.

The host must retire this exact container after controller drain; closing a
listener does not establish tunnel retirement. Header, thread, DNS/TCP and relay
owners are reused from provider_core.bound_http_proxy.
"""

from provider_core.container_guard import require_container

require_container()

import argparse
import dataclasses
import fcntl
import ipaddress
import json
import logging
import os
import re
import reprlib
import select
import socket
import ssl
import stat
import sys
import threading
import time
import tomllib
import pathlib
from collections import deque
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from http import HTTPStatus
from typing import Literal, NotRequired, Self, TypedDict
from urllib.parse import urlsplit

from provider_core import bound_http_proxy
from provider_core.adapters import http_proxy
from provider_core.diagnostic_text import CredentialRedactingFormatter, OperatorNote
from provider_core.policy_defaults import policy_default
from provider_core.startup_file import read_startup_file
from provider_core.tools import require_absolute_path
from provider_core.time_limits import require_nonnegative_seconds, require_positive_seconds
from provider_core.type_requirements import require_type
from provider_core.validation.upstream.dns import read_dns_labels
from provider_core.validation.upstream.http_proxy import read_port


def _proxy_routine_record(record: logging.LogRecord) -> bool:
    return (record.name == "provider_core.proxy") or (record.levelno >= logging.WARNING)


def _configure_proxy_logging(level: str) -> None:
    """Keep this proxy's routine logs and the existing dependency WARNING floor.

    Ports nmrnet_provider/runtime_logging.py at 765958643bd3371bc908218d09caaa73fcb406a4.
    This executable needs no scientific binding merely to configure its logger.
    """

    expected_levels = ("INFO", "DEBUG", "WARNING")

    if not (level in expected_levels):
        raise ValueError(f"{level=} should be in {expected_levels=}")

    handler = logging.StreamHandler(sys.stderr)

    handler.addFilter(_proxy_routine_record)
    handler.setFormatter(CredentialRedactingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.WARNING, handlers=[handler], force=True)
    logging.getLogger("provider_core.proxy").setLevel(level)


class ServiceRefused(ValueError):
    """A request or configuration violates the proxy's local authority policy."""


def authority_parts(authority: str) -> tuple[str, int]:
    """Parse authority structure without accepting URL normalization as a grant.

    The CONNECT wire parser is intentionally separate: configured grants require
    the existing lower-case ASCII name profile and exact decimal port spelling.
    """

    # repo-check: allow-literal-guard-error -- An authority can contain pasted credentials; identify the forbidden character class without echoing it.
    if not all(
        (not (character.isspace() or (ord(character) < 32) or (ord(character) == 127)))
        for character in authority
    ):
        raise ServiceRefused(
            OperatorNote(
                "Cannot admit service proxy authority: whitespace and control characters are forbidden; use host:port, for example api.openai.com:443."
            )
        )

    try:
        parsed_authority = urlsplit(
            f"//{authority}",  # machine-string: urlsplit recognizes an authority only after the URI network-location prefix.
        )
    except ValueError as cause:
        raise ServiceRefused(
            OperatorNote(
                "Cannot admit service proxy host: its URI host structure is invalid; use an unbracketed lower-case ASCII DNS name or IPv4 address."
            )
        ) from cause

    # repo-check: allow-literal-guard-error -- URI components may contain credentials or private paths; disclose only which grammar is supported.
    if not (
        (not parsed_authority.scheme) and
        (not parsed_authority.path) and
        (not parsed_authority.query) and
        (not parsed_authority.fragment) and
        (parsed_authority.username is None) and
        (parsed_authority.password is None) and
        ("?" not in authority) and
        ("#" not in authority)
    ):
        raise ServiceRefused(
            OperatorNote(
                "Cannot admit service proxy authority: schemes, user information, paths, queries, and fragments are forbidden; use only host:port."
            )
        )

    host = parsed_authority.hostname

    # repo-check: allow-literal-guard-error -- The missing host needs an example, not an echo of an untrusted authority.
    if not (host is not None):
        raise ServiceRefused(
            OperatorNote(
                "Cannot admit service proxy host: the host is missing; use host:port, for example api.openai.com:443."
            )
        )

    try:
        port = parsed_authority.port
    except ValueError as cause:
        raise ServiceRefused(
            OperatorNote(
                "Cannot admit service proxy port: use a decimal TCP port between 1 and 65535, for example api.openai.com:443."
            )
        ) from cause

    # repo-check: allow-literal-guard-error -- The port is absent, so the canonical example supplies useful evidence without disclosing the host.
    if not (port is not None):
        raise ServiceRefused(
            OperatorNote(
                "Cannot admit service proxy port: an explicit port is missing; use host:port, for example api.openai.com:443."
            )
        )

    try:
        read_port(str(port))
    except ValueError as cause:
        raise ServiceRefused(
            OperatorNote(f"Cannot admit service proxy port: {port = } must be between 1 and 65535.")
        ) from cause

    # repo-check: allow-literal-guard-error -- Invalid hosts and pasted authorities may be private; name the admitted spelling rather than rendering them.
    if not (
        re.fullmatch(r"[a-z0-9][a-z0-9.-]*", host) and
        parsed_authority.netloc.isascii() and
        (parsed_authority.netloc == parsed_authority.netloc.lower())
    ):
        raise ServiceRefused(
            OperatorNote(
                "Cannot admit service proxy host: use the exact lower-case ASCII DNS name or IPv4 address; IPv6 and normalized spellings are not granted."
            )
        )

    try:
        read_dns_labels(host)
    except (UnicodeError, ValueError) as cause:
        raise ServiceRefused(
            OperatorNote(
                "Cannot admit service proxy host: DNS labels must contain 1 to 63 bytes and the complete name must not exceed 253 bytes."
            )
        ) from cause

    canonical_authority = f"{host}:{port}"  # machine-string: Exact CONNECT authority comparison requires host:port without expression labels.

    # repo-check: allow-literal-guard-error -- Noncanonical port text is untrusted; explain decimal spelling without echoing the authority.
    if not (authority == canonical_authority):
        raise ServiceRefused(
            OperatorNote(
                "Cannot admit service proxy port: use its canonical decimal spelling without signs or leading zeros, for example api.openai.com:443."
            )
        )

    return (host, port)


@dataclass(frozen=True, slots=True)
class ServiceDestination:
    """One exact CONNECT grant, optional address, and public health trust."""

    authority: tuple[str, int]
    connect_address: str | None = None
    ca_file: pathlib.Path | None = None

    @property
    def authority_text(self) -> str:
        (host, port) = self.authority

        return (
            f"{host}:{port}"  # machine-string: CONNECT requires host:port authority syntax without expression labels.
        )


@dataclass(frozen=True, slots=True)
class ServicePolicy:
    """Exact destination grant and optional frozen local address projection."""

    destinations: tuple[ServiceDestination, ...]

    @property
    def authorities(self) -> frozenset[tuple[str, int]]:
        return frozenset(destination.authority for destination in self.destinations)

    @classmethod
    def admit(cls, mode: str, authorities: Sequence[str], addresses: Sequence[str]) -> Self:
        expected_modes = ("local", "mapped", "external")

        if not (mode in expected_modes):
            raise ServiceRefused(f"{mode=} should be in {expected_modes=}")

        admitted = frozenset(authority_parts(authority_text) for authority_text in authorities)

        if not (admitted):
            raise ServiceRefused(f"{admitted=} should be nonempty")

        if (unique_authority_count := len(admitted)) != (configured_authority_count := len(authorities)):
            raise ServiceRefused(f"{unique_authority_count=} should match {configured_authority_count=}")

        mapped = {}

        for address_assignment in addresses:
            (host, separator, address_text) = address_assignment.partition("=")

            try:
                address = str(ipaddress.IPv4Address(address_text))
            except ipaddress.AddressValueError:
                raise ServiceRefused(
                    OperatorNote("Cannot configure local service proxy: each peer requires a literal IPv4 address.")
                ) from None

            if not (separator):
                raise ServiceRefused(f"{reprlib.repr(address_assignment)=} should include an address separator")

            if host in mapped:
                raise ServiceRefused(f"{host=} should have one address assignment; {mapped[host]=}")

            try:
                literal = ipaddress.IPv4Address(host)
            except ipaddress.AddressValueError:
                literal = None

            if (literal is not None) and (str(literal) != address):
                raise ServiceRefused(f"{address=} should match {str(literal)=}")

            mapped[host] = address

        if (mode == "external") and mapped:
            raise ServiceRefused(f"{reprlib.repr(mapped)=} should be empty for {mode=}")

        if (mode in ("local", "mapped")) and (mapped.keys() != (expected_hosts := {host for (host, _) in admitted})):
            raise ServiceRefused(f"{reprlib.repr(set(mapped))=} should match {reprlib.repr(expected_hosts)=}")

        # repo-check: allow-tuple-generator -- Fixed CLI grants become an immutable destination inventory retained by active tunnel handlers.
        return cls(tuple(ServiceDestination(authority, mapped.get(authority[0])) for authority in sorted(admitted)))

    def destination(self, header: bytes) -> tuple[str, str, int, bytes]:
        if not header.startswith(expected_start := b"CONNECT "):
            raise ServiceRefused(f"Request header does not have {expected_start=}.")

        try:
            destination = http_proxy.parse_destination(header)
            (_, host, port, _) = destination
            (_, target, _) = http_proxy.request_line(header)

            if authority_parts(target) != (host, port):
                raise ValueError
        except (UnicodeError, ValueError) as cause:
            raise ServiceRefused(
                OperatorNote("Cannot admit service proxy request: the CONNECT authority is malformed.")
            ) from cause

        if not ((host, port) in self.authorities):
            raise ServiceRefused(
                OperatorNote(
                    "Cannot forward service proxy request: its destination is outside the configured authority grant."
                )
            )

        return destination

    def connect(
        self,
        host: str,
        port: int,
        interface: str,
        *,
        transport_policy: bound_http_proxy.ProxyTransportPolicy = bound_http_proxy.DEFAULT_TRANSPORT_POLICY,
    ) -> socket.socket:
        """Explicit addresses use the existing literal shortcut, with no DNS fallback."""

        for destination in self.destinations:
            if destination.authority == (host, port):
                address = destination.connect_address if destination.connect_address is not None else host

                return bound_http_proxy.connect_bound(
                    address,
                    port,
                    interface,
                    transport_policy=transport_policy,
                )

        raise ServiceRefused("Cannot connect service proxy destination: its exact authority is not granted.")


@dataclass(frozen=True, slots=True)
class LiveProxySettings:
    policy: ServicePolicy
    interface: str
    max_connections: int
    transport_policy: bound_http_proxy.ProxyTransportPolicy
    configuration_refresh_seconds: float
    log_level: str
    max_admission_delay_seconds: float
    admission_order: str
    health_timeout_seconds: float
    health_interval_seconds: float


class LiveProxyConfiguration:
    """Read the host-owned proxy settings and apply changes between accepts."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = path
        self.next_poll = 0.0
        self.configuration_refresh_seconds = policy_default("proxy", "configuration_refresh_seconds")

    def read(self) -> LiveProxySettings:
        descriptor = os.open(self.path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)

        try:
            if not stat.S_ISREG(observed_stat_mode := os.fstat(descriptor).st_mode):
                raise ServiceRefused(f"Proxy configuration must be a regular file but {observed_stat_mode=}.")

            max_configuration_bytes = 65536
            raw = bytearray()

            while len(raw) <= max_configuration_bytes:
                part = os.read(descriptor, max_configuration_bytes + 1 - len(raw))

                if not part:
                    break

                raw.extend(part)
        finally:
            os.close(descriptor)

        if (configuration_bytes := len(raw)) > max_configuration_bytes:
            raise ServiceRefused(f"{configuration_bytes=} should be at most {max_configuration_bytes=}")

        try:
            proxy_configuration = tomllib.loads(raw.decode("utf-8"))
        except RecursionError:
            raise ServiceRefused(OperatorNote("Proxy configuration is too deeply nested.")) from None

        # repo-check: allow-literal-guard-error -- Name the removed section without rendering host-owned configuration contents.
        if not ("api_proxy" not in proxy_configuration):
            raise ServiceRefused(
                OperatorNote(
                    "Cannot configure the shared proxy: replace the old api_proxy section with proxy.destinations."
                )
            )

        proxy_fields = proxy_configuration.get("proxy")

        require_type(proxy_fields, dict, error_factory=ServiceRefused)

        transport_fields = dataclasses.fields(bound_http_proxy.ProxyTransportPolicy)

        allowed_fields = {
            "destinations",
            "interface",
            "max_connections",
            *(
                field.name
                for field in transport_fields
            ),
            "configuration_refresh_seconds",
            "log_level",
            "max_admission_delay_seconds",
            "admission_order",
            "health_timeout_seconds",
            "health_interval_seconds",
        }

        # repo-check: allow-literal-guard-error -- Unknown configuration keys are untrusted and may contain private material.
        if not (proxy_fields.keys() <= allowed_fields):
            raise ServiceRefused(OperatorNote("Cannot configure the shared proxy: the proxy section contains unrecognized fields."))

        if "max_connections" not in proxy_fields:
            raise ServiceRefused(OperatorNote("Cannot configure the shared proxy: set proxy.max_connections explicitly."))

        max_connections = proxy_fields["max_connections"]
        log_level = proxy_fields.get("log_level")
        interface = proxy_fields.get("interface")

        if not isinstance(interface, str):
            raise ServiceRefused(
                OperatorNote(
                    "Cannot configure the shared proxy: set proxy.interface explicitly to a Linux interface name or system."
                )
            )

        try:
            bound_http_proxy.require_interface_name(interface)
        except ValueError as cause:
            raise ServiceRefused(
                OperatorNote(
                    "Cannot configure the shared proxy: proxy.interface must name one Linux network interface, or system."
                )
            ) from cause

        defaults = {
            field: policy_default("proxy", field)
            for field in (
                "configuration_refresh_seconds",
                "max_admission_delay_seconds",
                "admission_order",
                "health_timeout_seconds",
                "health_interval_seconds",
            )
        }

        try:
            transport_policy = bound_http_proxy.ProxyTransportPolicy(
                **{
                    field.name: proxy_fields.get(
                        field.name,
                        policy_default("proxy", field.name),
                    )
                    for field in transport_fields
                }
            )
        except (TypeError, ValueError, OverflowError) as cause:
            raise ServiceRefused(
                OperatorNote("Cannot configure proxy transport timing: all timeout values must be finite and positive.")
            ) from cause

        configuration_refresh_seconds = proxy_fields.get(
            "configuration_refresh_seconds",
            defaults["configuration_refresh_seconds"],
        )

        max_admission_delay_seconds = proxy_fields.get(
            "max_admission_delay_seconds",
            defaults["max_admission_delay_seconds"],
        )

        admission_order = proxy_fields.get("admission_order", defaults["admission_order"])
        health_timeout_seconds = proxy_fields.get("health_timeout_seconds", defaults["health_timeout_seconds"])
        health_interval_seconds = proxy_fields.get("health_interval_seconds", defaults["health_interval_seconds"])

        require_type(max_connections, int, error_factory=ServiceRefused)

        if max_connections <= 0:
            raise ServiceRefused(OperatorNote(f"Cannot configure shared proxy capacity: {max_connections = } must be positive."))

        for (timing_field, timing_value, requirement, timing_bound) in (
            (
                "max_admission_delay_seconds",
                max_admission_delay_seconds,
                require_nonnegative_seconds,
                "finite and nonnegative",
            ),
            ("health_timeout_seconds", health_timeout_seconds, require_positive_seconds, "finite and positive"),
            ("health_interval_seconds", health_interval_seconds, require_positive_seconds, "finite and positive"),
            (
                "configuration_refresh_seconds",
                configuration_refresh_seconds,
                require_positive_seconds,
                "finite and positive",
            ),
        ):
            try:
                requirement(timing_value)
            except (TypeError, ValueError, OverflowError) as cause:
                raise ServiceRefused(
                    OperatorNote(f"Cannot configure shared proxy timing: {timing_field = } must be {timing_bound = }.")
                ) from cause

        if not (max_admission_delay_seconds <= transport_policy.header_seconds):
            raise ServiceRefused(
                OperatorNote(
                    f"Cannot configure proxy admission: {max_admission_delay_seconds = } exceeds the configured header deadline."
                )
            )

        # repo-check: allow-literal-guard-error -- Report the supported schema choices without echoing an untrusted configuration value.
        if not (admission_order in ("ready", "fifo")):
            raise ServiceRefused(OperatorNote("Cannot configure proxy admission: admission_order must be ready or fifo."))

        # repo-check: allow-literal-guard-error -- An invalid log-level value may contain accidentally supplied private data.
        if not (log_level in ("INFO", "DEBUG", "WARNING")):
            raise ServiceRefused(OperatorNote("Cannot configure proxy logging: log_level must be INFO, DEBUG, or WARNING."))

        configured = proxy_fields.get("destinations")

        require_type(configured, dict, error_factory=ServiceRefused)

        if not ((destination_count := len(configured)) <= 64):
            raise ServiceRefused(
                OperatorNote(
                    f"Cannot configure shared proxy destinations: {destination_count = } exceeds the limit of 64 exact authorities."
                )
            )

        destinations = []

        for (authority_text, fields) in configured.items():
            authority = authority_parts(authority_text)

            require_type(fields, dict, error_factory=ServiceRefused)

            # repo-check: allow-literal-guard-error -- Unknown destination keys are untrusted and need not be disclosed to explain the permitted schema.
            if not (fields.keys() <= {"connect_address", "ca_file"}):
                raise ServiceRefused(
                    OperatorNote(
                        "Cannot configure a proxy destination: only connect_address and ca_file are permitted."
                    )
                )

            connect_address = fields.get("connect_address")

            if connect_address is not None:
                require_type(connect_address, str, error_factory=ServiceRefused)

                try:
                    connect_address = str(ipaddress.IPv4Address(connect_address))
                except ipaddress.AddressValueError as cause:
                    raise ServiceRefused(
                        OperatorNote(
                            "Cannot configure a proxy destination: connect_address must be a literal IPv4 address."
                        )
                    ) from cause

                try:
                    literal_host = ipaddress.IPv4Address(authority[0])
                except ipaddress.AddressValueError:
                    literal_host = None

                # repo-check: allow-literal-guard-error -- Explain the literal-address mismatch without disclosing deployment routing addresses.
                if not ((literal_host is None) or (str(literal_host) == connect_address)):
                    raise ServiceRefused(
                        OperatorNote(
                            "Cannot configure a literal proxy authority: connect_address must match its host address."
                        )
                    )

            ca_file = fields.get("ca_file")

            if ca_file is not None:
                require_type(ca_file, str, error_factory=ServiceRefused)
                ca_file = pathlib.Path(ca_file)

                # repo-check: allow-literal-guard-error -- A host-owned trust path may be private; its required absolute form explains the refusal.
                if not ca_file.is_absolute():
                    raise ServiceRefused(OperatorNote("Cannot configure proxy health trust: ca_file must be an absolute container path."))

            destinations.append(ServiceDestination(authority, connect_address, ca_file))

        return LiveProxySettings(
            ServicePolicy(tuple(destinations)),
            interface,
            max_connections,
            transport_policy,
            configuration_refresh_seconds,
            log_level,
            max_admission_delay_seconds,
            admission_order,
            health_timeout_seconds,
            health_interval_seconds,
        )

    def apply(self, server: "ServiceProxyServer", settings: LiveProxySettings) -> None:
        if not (settings.interface == server.outbound_interface):
            raise ServiceRefused(
                OperatorNote(
                    "Cannot reload the shared proxy onto another network interface; use the managed proxy restart to change its outbound route."
                )
            )

        # Handlers capture this frozen object once, so a reload cannot combine
        # route grants from one revision with transport deadlines from another.
        server.settings_snapshot = settings

        server.policy = settings.policy
        server.transport_policy = settings.transport_policy
        self.configuration_refresh_seconds = settings.configuration_refresh_seconds

        server.set_maximum_connections(settings.max_connections)
        server.max_admission_delay_seconds = settings.max_admission_delay_seconds
        server.admission_order = settings.admission_order

        logging.getLogger("provider_core.proxy").setLevel(settings.log_level)

    def refresh(self, server: "ServiceProxyServer") -> None:
        now = time.monotonic()

        if now < self.next_poll:
            return

        self.next_poll = now + self.configuration_refresh_seconds

        try:
            settings = self.read()

            self.apply(server, settings)
        except ServiceRefused as error:
            (
                logging
                .getLogger("provider_core.proxy")
                .warning(
                    "Cannot reload proxy settings: %s Retaining the current settings.",
                    error
                )
            )

            return
        except (OSError, UnicodeError, ValueError) as error:
            (
                logging
                .getLogger("provider_core.proxy")
                .warning(
                    "Cannot reload proxy settings; retaining current settings",
                    exc_info=error
                )
            )

            return


class ServiceProxyHandler(bound_http_proxy.ProxyHandler):
    server: "ServiceProxyServer"

    def destination(self, header: bytes) -> tuple[str, str, int, bytes]:
        if not hasattr(self, "policy"):
            self.policy = self.server.policy

        return self.policy.destination(header)

    def connect(self, host: str, port: int) -> socket.socket:
        policy = getattr(self, "policy", self.server.policy)

        return policy.connect(
            host,
            port,
            self.server.outbound_interface,
            transport_policy=getattr(
                self,
                "transport_policy",
                getattr(self.server, "transport_policy", bound_http_proxy.DEFAULT_TRANSPORT_POLICY),
            ),
        )

    def admission_reply(self, error: BaseException) -> bytes:
        if isinstance(error, ServiceRefused):
            return http_proxy.closing_response(HTTPStatus.FORBIDDEN)

        return super().admission_reply(error)


class ServiceProxyServer(bound_http_proxy.ProxyServer):
    """Reuse bounded workers/relay on an exclusively created Unix listener."""

    address_family = socket.AF_UNIX
    request_handler = ServiceProxyHandler

    # silent-defaults: allow-contract -- Existing private proxy callers retain their private socket unless a shared grant is requested.
    def __init__(
        self,
        path: pathlib.Path,
        interface: str,
        policy: ServicePolicy,
        *,
        status_directory: pathlib.Path,
        live_configuration: LiveProxyConfiguration | None = None,
        initial_settings: LiveProxySettings | None = None,
        shared_socket: bool = False,
    ) -> None:
        from provider_core.process_status import ProcessStatus

        if (initial_settings is None) and (live_configuration is not None):
            initial_settings = live_configuration.read()

        if (initial_settings is not None) and (interface != initial_settings.interface):
            raise ServiceRefused("Cannot start proxy on an interface that differs from its admitted settings.")

        self.policy = policy if initial_settings is None else initial_settings.policy
        self.settings_snapshot = initial_settings

        self.transport_policy = (
            bound_http_proxy.DEFAULT_TRANSPORT_POLICY if initial_settings is None else initial_settings.transport_policy
        )

        self.live_configuration = live_configuration
        self.shared_socket = shared_socket

        self.max_admission_delay_seconds = (
            0.0 if initial_settings is None else initial_settings.max_admission_delay_seconds
        )

        self.admission_order = "ready" if initial_settings is None else initial_settings.admission_order
        self.pending: deque[tuple[float, float, socket.socket, str | bytes, LiveProxySettings | None]] = deque()
        self._request_settings_lock = threading.Lock()
        self._request_settings: dict[socket.socket, LiveProxySettings | None] = {}

        super().__init__(
            str(path),
            interface,
            max_connections=None if initial_settings is None else initial_settings.max_connections,
            transport_policy=self.transport_policy,
        )

        try:
            self.process_status = ProcessStatus(status_directory, "proxy")

            self.process_status.refresh("ready")
        except BaseException:
            self.server_close()
            raise

    def service_actions(self) -> None:
        self.process_status.refresh("ready")

        if self.live_configuration is not None:
            self.live_configuration.refresh(self)

        self._start_waiting()

    def process_request(self, request: socket.socket, client_address: str | bytes) -> None:
        settings_snapshot = self.settings_snapshot

        if (self.live_configuration is None) and (not self.shared_socket):
            if not self._slots.acquire():
                self.shutdown_request(request)

                return

            return self._start_with_snapshot(request, client_address, settings_snapshot)

        self._start_waiting()
        (active, capacity) = self._slots.load()

        if (active * 2) <= capacity:
            fraction = 0.0
        elif active >= capacity:
            fraction = 1.0
        else:
            fraction = 2 * active / capacity - 1

        delay_seconds = self.max_admission_delay_seconds * fraction

        if (delay_seconds == 0) and (self.admission_order == "ready") and self._slots.acquire():
            self._start_with_snapshot(request, client_address, settings_snapshot)

            return

        if len(self.pending) >= capacity:
            self.shutdown_request(request)

            return

        ready_at = time.monotonic() + delay_seconds

        connection_transport_policy = (
            settings_snapshot.transport_policy if settings_snapshot is not None else self.transport_policy
        )

        self.pending.append(
            (
                ready_at,
                ready_at + connection_transport_policy.header_seconds,
                request,
                client_address,
                settings_snapshot,
            )
        )

        self._start_waiting()

    def _start_waiting(self) -> None:
        poller = select.poll()

        for (_, _, client_socket, _, _) in self.pending:
            poller.register(client_socket, select.POLLHUP | select.POLLERR)

        closed = {fd for (fd, events) in poller.poll(0) if events & (select.POLLHUP | select.POLLERR | select.POLLNVAL)}
        blocked = False

        for _ in range(len(self.pending)):
            (ready_at, expires_at, client_socket, client_address, settings_snapshot) = self.pending.popleft()
            now = time.monotonic()

            if (client_socket.fileno() in closed) or (now >= expires_at):
                self.shutdown_request(client_socket)
                continue

            if (blocked) or (ready_at > now) or (not self._slots.acquire()):
                self.pending.append((ready_at, expires_at, client_socket, client_address, settings_snapshot))

                if self.admission_order == "fifo":
                    blocked = True

                continue

            self._start_with_snapshot(client_socket, client_address, settings_snapshot)

    def _start_with_snapshot(
        self,
        client_socket: socket.socket,
        client_address: str | bytes,
        settings_snapshot: LiveProxySettings | None,
    ) -> None:
        with self._request_settings_lock:
            self._request_settings[client_socket] = settings_snapshot

        try:
            self._start_reserved(client_socket, client_address)
        except BaseException:
            with self._request_settings_lock:
                self._request_settings.pop(client_socket, None)

            raise

    def request_settings_snapshot(self, request: socket.socket) -> LiveProxySettings | None:
        with self._request_settings_lock:
            return self._request_settings.get(request, self.settings_snapshot)

    def process_request_thread(self, request: socket.socket, client_address: tuple[str, int]) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._request_settings_lock:
                self._request_settings.pop(request, None)

    def _start_reserved(self, client_socket: socket.socket, client_address: str | bytes) -> None:
        try:
            self.start_reserved_request(client_socket, client_address)
        except BaseException as error:
            self.shutdown_request(client_socket)

            with self._request_settings_lock:
                self._request_settings.pop(client_socket, None)

            if not isinstance(error, Exception):
                raise

            self.handle_error(client_socket, client_address)

    def server_close(self) -> None:
        while self.pending:
            (_, _, client_socket, _, _) = self.pending.popleft()

            self.shutdown_request(client_socket)

        super().server_close()

    def server_bind(self) -> None:
        # Birth must be private too: a crash before a later chmod would leave
        # a stale public socket that the restart owner must refuse to remove.
        # silent-defaults: allow-contract -- Socket birth mode follows the explicit private or shared grant.
        previous = os.umask(0o117 if self.shared_socket else 0o177)

        try:
            super().server_bind()
        finally:
            os.umask(previous)


@contextmanager
def socket_grant(
    path: str | os.PathLike[str],
    ready: str | os.PathLike[str],
    *,
    socket_group_id: int | None = None,
) -> Iterator[pathlib.Path]:
    """Hold exclusive directory ownership before replacing retired private leaves.

    Directory flock follows provider_workers_open's held-parent pattern at
    e1984c46f00190b1dc51a3774ea62a53f7608a4b, tools/provider_workers.sh. A live
    proxy blocks a successor without altering its listener/readiness; after exit
    the successor admits stale leaf type, owner and mode before removal. Serving
    and publication use the held directory, not a reopened replaceable ancestor.
    No host cleanup loop or extra lifetime registry participates in restart.
    """

    try:
        path = require_absolute_path(path)
        ready = require_absolute_path(ready)
    except (TypeError, ValueError) as cause:
        raise ServiceRefused(OperatorNote("Cannot admit service proxy paths")) from cause

    if path == ready:
        raise ServiceRefused(f"{path=} should differ from {ready=}")

    if path.parent != ready.parent:
        raise ServiceRefused(f"{path.parent=} should match {ready.parent=}")

    descriptor = None

    try:
        try:
            max_socket_path_bytes = 107

            if (socket_path_bytes := len(str(path).encode("utf-8"))) > max_socket_path_bytes:
                raise ServiceRefused(f"{socket_path_bytes=} should be at most {max_socket_path_bytes=}")

            parent = path.parent.lstat()
            shared = (socket_group_id is not None)

            if shared:
                require_type(
                    socket_group_id,
                    int,
                    error_factory=lambda diagnostic: ServiceRefused("Cannot start service proxy: " + diagnostic),
                )

                if socket_group_id <= 0:
                    raise ServiceRefused(f"{socket_group_id=} should be positive")

                primary_group_id = os.getegid()

                if socket_group_id != primary_group_id:
                    raise ServiceRefused(f"{socket_group_id=} should match {primary_group_id=}")

            # silent-defaults: allow-contract -- Directory modes follow the selected shared or private grant.
            parent_modes = (0o710, 0o2710) if shared else (0o700,)

            if (resolved_parent := path.parent.resolve()) != path.parent:
                raise ServiceRefused(f"{resolved_parent=} should match {path.parent=}")

            if not stat.S_ISDIR(parent.st_mode):
                raise ServiceRefused(f"{path.parent=}: {stat.S_IFMT(parent.st_mode)=:#o} should be {stat.S_IFDIR=:#o}")

            if not (parent.st_uid == (owner_uid := os.geteuid())):
                raise ServiceRefused(f"{parent.st_uid=} should match {owner_uid=}")

            if not ((parent_mode := stat.S_IMODE(parent.st_mode)) in parent_modes):
                raise ServiceRefused(f"{parent_mode=:#o} should be in {parent_modes=}")

            if shared:
                if not (parent.st_gid == socket_group_id):
                    raise ServiceRefused(f"{parent.st_gid=} should match {socket_group_id=}")

            descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
            held = os.fstat(descriptor)

            if (held.st_dev, held.st_ino, held.st_uid, held.st_mode) != (
                parent.st_dev,
                parent.st_ino,
                parent.st_uid,
                parent.st_mode,
            ):
                raise ServiceRefused(
                    f"{(held.st_dev, held.st_ino, held.st_uid, held.st_mode)=} "
                    f"should match {(parent.st_dev, parent.st_ino, parent.st_uid, parent.st_mode)=}"
                )

            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ServiceRefused(
                    OperatorNote("Cannot start service proxy: another proxy owns this private route directory.")
                ) from error

            retired = []

            for (leaf, required) in ((path, stat.S_ISSOCK), (ready, stat.S_ISREG)):
                try:
                    observed = os.stat(leaf.name, dir_fd=descriptor, follow_symlinks=False)
                except FileNotFoundError:
                    continue

                # silent-defaults: allow-contract -- Only the explicitly shared socket is group writable; readiness remains private.
                mode = 0o660 if shared and (leaf == path) else 0o600

                if not required(observed.st_mode):
                    raise ServiceRefused(f"{leaf=}: {observed.st_mode=:#o} should satisfy {required.__name__=}")

                if not (observed.st_uid == (owner_uid := os.geteuid())):
                    raise ServiceRefused(f"{leaf=}: {observed.st_uid=} should match {owner_uid=}")

                if not ((leaf_mode := stat.S_IMODE(observed.st_mode)) == mode):
                    raise ServiceRefused(f"{leaf=}: {leaf_mode=:#o} should be {mode=:#o}")

                if shared and (leaf == path) and (observed.st_gid != socket_group_id):
                    raise ServiceRefused(f"{leaf=}: {observed.st_gid=} should match {socket_group_id=}")

                if leaf == ready:
                    with os.fdopen(
                        os.open(leaf.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=descriptor),
                        "rb"
                    ) as receipt:
                        expected_receipt = b"ready\n"

                        if (ready_receipt := receipt.read(7)) != expected_receipt:
                            raise ServiceRefused(f"{ready_receipt=} should match {expected_receipt=}")

                retired.append(leaf.name)

            for name in retired:
                os.unlink(name, dir_fd=descriptor)
        except OSError as error:
            cause_type = type(error).__name__

            raise ServiceRefused(
                f"Cannot start service proxy: private filesystem grant admission failed with {cause_type = } and {error.errno = }."
            ) from error
        except UnicodeError as error:
            raise ServiceRefused(
                OperatorNote("Cannot start service proxy: its Unix path must be valid UTF-8.")
            ) from error

        yield pathlib.Path("/proc/self/fd") / str(descriptor)
    finally:
        if descriptor is not None:
            os.close(descriptor)


class DestinationHealth(TypedDict):
    """Safe per-authority facts emitted by the health command."""

    authority: str
    status: NotRequired[Literal["ready", "failed", "unchecked"]]
    connect_status: NotRequired[int]
    phase: NotRequired[Literal["trust", "unix_connect", "connect", "tls"]]
    error_type: NotRequired[str]


class ProxyLiveness(TypedDict):
    """Local status-file admission, independent of upstream TLS readiness."""

    status: Literal["ready", "failed"]
    error_type: NotRequired[str]


class ProxyHealth(TypedDict):
    """The health command's public JSON result."""

    ready: bool
    liveness: ProxyLiveness
    destinations: list[DestinationHealth]
    configuration_error_type: NotRequired[str]


def _health_destination(
    destination: ServiceDestination,
    socket_path: str | os.PathLike[str],
    deadline: float,
    transport_policy: bound_http_proxy.ProxyTransportPolicy = bound_http_proxy.DEFAULT_TRANSPORT_POLICY,
) -> DestinationHealth:
    """Verify one original TLS identity, retaining only safe protocol phase facts."""
    destination_health: DestinationHealth = {"authority": destination.authority_text}
    phase: Literal["trust", "unix_connect", "connect", "tls"] = "trust"

    try:
        if destination.ca_file is None:
            context = ssl.create_default_context()
        else:
            ca_bytes = read_startup_file(destination.ca_file, maximum_bytes=1024 * 1024)
            context = ssl.create_default_context(cadata=ca_bytes.decode("ascii"))

        phase = "unix_connect"

        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(bound_http_proxy._remaining(deadline, "health socket connection"))
            channel.connect(str(socket_path))
            phase = "connect"
            authority = destination.authority_text

            connect_request = (
                (
                    f"CONNECT {authority} HTTP/1.1\r\n"
                    f"Host: {authority}\r\n"
                    f"\r\n"  # machine-string: HTTP CONNECT request bytes require authority syntax without expression labels.
                ).encode("ascii")
            )

            channel.settimeout(bound_http_proxy._remaining(deadline, "health CONNECT write"))
            channel.sendall(connect_request)

            (header, remainder) = bound_http_proxy.receive_headers(
                channel,
                deadline=deadline,
                transport_policy=transport_policy,
            )

            response = header.split(b"\r\n", 1)[0].split(b" ", 2)

            if (len(response) >= 2) and (response[0] in (b"HTTP/1.0", b"HTTP/1.1")):
                status_token = response[1]

                if (len(status_token) == 3) and status_token.isdigit() and (100 <= int(status_token) <= 599):
                    destination_health["connect_status"] = int(status_token)

            connect_status = destination_health.get("connect_status")

            if not ((connect_status == 200) and (not remainder)):
                received_tunnel_bytes = len(remainder)

                raise ServiceRefused(
                    OperatorNote(
                        f"Cannot verify proxy destination: {connect_status = } must be 200 and {received_tunnel_bytes = } must be zero before TLS."
                    )
                )

            phase = "tls"

            channel.settimeout(bound_http_proxy._remaining(deadline, "health TLS handshake"))

            with context.wrap_socket(channel, server_hostname=destination.authority[0]) as verified:
                remaining = bound_http_proxy._remaining(deadline, "health TLS verification")

                # Let the relay deliver post-handshake tickets and close_notify.
                # A silent peer cannot spend the entire remaining probe budget.
                verified.settimeout(min(transport_policy.health_close_seconds, remaining / 2))

                # Readiness measures the verified handshake. A missing shutdown
                # acknowledgement does not revoke it. The context closes either way.
                with suppress(TimeoutError, ConnectionError, ssl.SSLError):
                    verified.unwrap()

        destination_health["status"] = "ready"
    except (OSError, ValueError, UnicodeError) as error:
        destination_health.update(status="failed", phase=phase, error_type=type(error).__name__)

    return destination_health


def health(
    settings_path: str | os.PathLike[str],
    socket_path: str | os.PathLike[str],
    status_directory: str | os.PathLike[str],
) -> ProxyHealth:
    """Report bounded upstream TLS readiness separately from local process liveness.

    No credential, HTTP request, or model invocation crosses the resulting tunnel.
    A failed destination does not hide later results; expiry marks the unattempted
    tail explicitly. CA files configure this probe, never client TLS policy.
    Rejected settings leave process liveness independent and make no destination
    claims: this probe cannot borrow the server's last admitted inventory.
    """
    from provider_core.process_status import check_status

    try:
        check_status(pathlib.Path(status_directory) / "status.json", "proxy")
        liveness: ProxyLiveness = {"status": "ready"}
    except (OSError, ValueError, KeyError, TypeError) as error:
        liveness = {"status": "failed", "error_type": type(error).__name__}

    try:
        settings = LiveProxyConfiguration(settings_path).read()
    except (OSError, ValueError, UnicodeError) as error:
        return {
            "ready": False,
            "liveness": liveness,
            "destinations": [],
            "configuration_error_type": type(error).__name__,
        }

    deadline = time.monotonic() + settings.health_timeout_seconds
    destination_results: list[DestinationHealth] = []

    for destination in settings.policy.destinations:
        destination_health: DestinationHealth = {"authority": destination.authority_text}

        if time.monotonic() >= deadline:
            destination_health["status"] = "unchecked"
        else:
            destination_health = _health_destination(
                destination,
                socket_path,
                deadline,
                settings.transport_policy,
            )

        destination_results.append(destination_health)

    ready = (
        (liveness["status"] == "ready") and
        bool(destination_results) and
        all(
            (destination_health["status"] == "ready")
            for destination_health in destination_results
        )
    )

    return {"ready": ready, "liveness": liveness, "destinations": destination_results}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)

    # Omitted subcommand preserves the fixed-route serving CLI; health is explicit.
    parser.add_argument("command", nargs="?", choices=("serve", "health"), default="serve")

    parser.add_argument("--interface")
    parser.add_argument("--mode", choices=("local", "mapped", "external"))
    parser.add_argument("--authority", action="append")
    parser.add_argument("--address", action="append")
    parser.add_argument("--socket", type=pathlib.Path, required=True)
    parser.add_argument("--ready-file", type=pathlib.Path)
    parser.add_argument("--status-directory", type=pathlib.Path, required=True)
    parser.add_argument("--log-level", choices=("INFO", "DEBUG", "WARNING"))
    parser.add_argument("--live-config", type=pathlib.Path)
    parser.add_argument("--socket-group-id", type=int)
    args = parser.parse_args()

    if not (args.command == "serve"):
        if args.live_config is None:
            parser.error("health requires --live-config")

        health_report = health(args.live_config, args.socket, args.status_directory)

        print(json.dumps(health_report, separators=(",", ":")))

        # silent-defaults: allow-contract -- CLI success means all configured TLS destinations and local liveness passed; every other result exits one.
        raise SystemExit(0 if health_report["ready"] else 1)

    if args.ready_file is None:
        parser.error("serving requires --ready-file")

    if args.live_config is None:
        if (not args.authority) or (not args.log_level) or (args.mode is None) or (args.interface is None):
            parser.error("fixed routes require --mode, --interface, --authority, and --log-level")
    elif any(
        (cli_override is not None)
        for cli_override in (args.interface, args.authority, args.log_level, args.address, args.mode)
    ):
        parser.error("live routes take their interface and policy from --live-config")

    _configure_proxy_logging("WARNING")

    try:
        live = None

        if args.live_config is None:
            # Omitted --address supplies no mappings. External mode requires none;
            # local mode still requires complete coverage in ServicePolicy.admit.
            addresses = args.address

            if addresses is None:
                addresses = ()

            policy = ServicePolicy.admit(args.mode, args.authority, addresses)

            interface = args.interface

            _configure_proxy_logging(args.log_level)
        else:
            # repo-check: allow-literal-guard-error -- The configuration path is private; state its required absolute form without rendering it.
            if not args.live_config.is_absolute():
                raise ServiceRefused(OperatorNote("Cannot start shared proxy: --live-config must be an absolute path."))

            live = LiveProxyConfiguration(args.live_config)
            settings = live.read()
            policy = settings.policy
            interface = settings.interface

            _configure_proxy_logging(settings.log_level)

        if interface != "system":
            bound_http_proxy.require_interface(interface)

            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, interface.encode() + b"\0")

        with socket_grant(args.socket, args.ready_file, socket_group_id=args.socket_group_id) as parent:
            with ServiceProxyServer(
                parent / args.socket.name,
                interface,
                policy,
                status_directory=args.status_directory,
                live_configuration=live,
                initial_settings=settings if live is not None else None,
                shared_socket=(args.socket_group_id is not None),
            ) as server:
                if live is not None:
                    live.apply(server, settings)

                bound_http_proxy.publish_readiness(parent / args.ready_file.name, "ready\n")
                logging.getLogger("provider_core.proxy").info("Service proxy ready.")
                server.serve_forever()
    except (ValueError, UnicodeError, OSError) as error:
        bound_http_proxy.log_failure("Starting service proxy", error)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
