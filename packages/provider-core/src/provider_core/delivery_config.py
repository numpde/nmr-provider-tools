"""Load frozen delivery bindings derived from providers' admitted API settings.

Operators do not maintain another copy of signing identities or destinations.
The deployment emits this closed service document; core reuses the existing
credential, TLS and route owners before acquiring SQLite, listeners or API I/O.
"""

from provider_core.container_guard import require_container

require_container()

import reprlib
import tomllib
from dataclasses import replace
from string.templatelib import Template
from typing import LiteralString

from nmr_diagnostics import Sensitive, Sensitivity

from provider_core.api import ProviderAPI
from provider_core.api_config import api_settings
from provider_core.delivery_client import DeliveryEndpoint
from provider_core.delivery_service import MAX_BINDINGS, DeliveryBinding, DeliveryService
from provider_core.delivery_store import QueueLimits
from provider_core.diagnostic_reporting import ReportingSettings
from provider_core.policy_defaults import policy_default
from provider_core.startup_file import StartupFileRejected, read_startup_file
from provider_core.tools import require_absolute_path
from provider_core.type_requirements import require_type
from provider_core.validation.errors import ValueRejected


class DeliveryConfigurationRejected(ValueRejected):
    """Safe configuration context; original admission evidence stays protected."""

    # A closed-field refusal has no underlying exception; parser and existing owner refusals retain their original cause.
    def __init__(self, reason: Template | LiteralString, *, cause=None):
        super().__init__(reason)
        self.cause = cause


def _fields(table, expected_fields, section_name, *, optional_fields=frozenset()):
    require_type(
        table,
        dict,
        error_factory=DeliveryConfigurationRejected.from_type_error,
    )

    actual_fields = set(table)
    allowed_fields = expected_fields | optional_fields

    if not (expected_fields <= actual_fields <= allowed_fields):
        section_name = Sensitive(section_name, Sensitivity.PUBLIC)
        actual_fields = tuple(sorted(actual_fields))
        allowed_fields = Sensitive(tuple(sorted(allowed_fields)), Sensitivity.PUBLIC)

        raise DeliveryConfigurationRejected(t"{section_name=}; {actual_fields=} should fit {allowed_fields=}")


def _binding(table):
    _fields(table, {"api", "socket_path", "socket_group_id", "proxy_socket"}, "binding")
    (settings, provider_ref) = api_settings(table["api"], read_startup_file)

    endpoint = DeliveryEndpoint(
        settings.identity.origin,
        provider_ref,
        require_absolute_path(table["socket_path"]),
        socket_group_id=table["socket_group_id"],
    )

    http = replace(settings.http, proxy_socket=str(require_absolute_path(table["proxy_socket"])))
    client = ProviderAPI(settings.identity, http.new_transport(), expected_topology=settings.expected_topology)

    return DeliveryBinding(endpoint, client)


def load_delivery_service(path, *, on_notice, diagnostic_status):
    """Consume immutable received bytes; construct owners without starting them."""

    try:
        raw = read_startup_file(path, maximum_bytes=65536)
    except StartupFileRejected as cause:
        raise DeliveryConfigurationRejected("Cannot read the delivery configuration.", cause=cause) from None

    try:
        service_configuration = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError) as cause:
        raise DeliveryConfigurationRejected("require UTF-8 TOML within 65536 bytes.", cause=cause) from None

    _fields(
        service_configuration,
        {
            "schema_id",
            "state_directory",
            "request_seconds",
            "retry_initial_seconds",
            "retry_max_seconds",
            "limits",
            "bindings",
            "reporting",
        },
        "configuration",
        optional_fields={"maximum_connections"},
    )

    expected_schema_id = "provider-core.delivery.v1"

    if not (service_configuration["schema_id"] == expected_schema_id):
        expected_schema_id = Sensitive(expected_schema_id, Sensitivity.PUBLIC)

        raise DeliveryConfigurationRejected(t"{service_configuration['schema_id']=} should match {expected_schema_id=}")

    _fields(
        service_configuration["limits"],
        {"provider_items", "provider_bytes", "total_items", "total_bytes"},
        "limits"
    )

    bindings = service_configuration["bindings"]

    require_type(bindings, list, error_factory=DeliveryConfigurationRejected.from_type_error)

    min_bindings = 1

    if not (min_bindings <= len(bindings) <= MAX_BINDINGS):
        min_bindings = Sensitive(min_bindings, Sensitivity.PUBLIC)

        raise DeliveryConfigurationRejected(t"Expected {min_bindings=} ≤ {len(bindings)=} ≤ {MAX_BINDINGS=}")

    try:
        # Only existing code-owned admission errors cross this translation.
        # TOML parsing is outside it so parser excerpts never become messages.
        reporting = ReportingSettings.from_config(service_configuration["reporting"])

        on_notice.configure_reporting(reporting)

        service = DeliveryService(
            require_absolute_path(service_configuration["state_directory"]),
            limits=QueueLimits(**service_configuration["limits"]),
            # repo-check: allow-tuple-generator -- Freeze the completely admitted binding set before constructing its service.
            bindings=tuple(
                _binding(table)
                for table in bindings
            ),
            request_seconds=service_configuration["request_seconds"],
            maximum_connections=service_configuration.get(
                "maximum_connections",
                policy_default("delivery_intake", "maximum_connections"),
            ),
            retry_initial_seconds=service_configuration["retry_initial_seconds"],
            retry_max_seconds=service_configuration["retry_max_seconds"],
            on_notice=on_notice,
            diagnostic_status=diagnostic_status,
        )

        return service
    except DeliveryConfigurationRejected:
        raise
    except OverflowError as cause:
        raise DeliveryConfigurationRejected(
            "time limits must fit the runtime's finite seconds representation.",
            cause=cause
        ) from None
    except (KeyError, TypeError, ValueError) as cause:
        raise DeliveryConfigurationRejected("Cannot admit the delivery configuration.", cause=cause) from None
