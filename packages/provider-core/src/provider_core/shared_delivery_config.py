"""Capture outbox policy and canonical disclosure from one operator document.

outbox.log_level selects notice severity. An omitted diagnostics section uses
the SDK's documented category defaults; a malformed section refuses the read.
"""

from provider_core.container_guard import require_container

require_container()

import os
import stat
import tomllib
from dataclasses import dataclass

from provider_core.delivery_store import QueueLimits
from provider_core.delivery_worker import require_delivery_retry_settings
from provider_core.diagnostic_reporting import DiagnosticSettings, ReportingSettings
from provider_core.policy_defaults import policy_default
from provider_core.time_limits import require_positive_seconds
from provider_core.type_requirements import require_type


@dataclass(frozen=True, slots=True)
class SharedDeliverySettings:
    limits: QueueLimits
    maximum_connections: int
    configuration_refresh_seconds: float
    retry_initial_seconds: float
    retry_max_seconds: float
    reporting: ReportingSettings


class SharedDeliveryConfiguration:
    def __init__(self, path):
        self.path = path

    def read(self):
        outbox_settings_fd = os.open(self.path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)

        try:
            if not stat.S_ISREG(file_mode := os.fstat(outbox_settings_fd).st_mode):
                raise ValueError(f"{outbox_settings_fd=} has bad {file_mode=}")

            outbox_settings_bytes = bytearray()
            max_settings_bytes = 65536

            while len(outbox_settings_bytes) <= max_settings_bytes:
                settings_chunk = os.read(outbox_settings_fd, (max_settings_bytes + 1) - len(outbox_settings_bytes))

                if not settings_chunk:
                    break

                outbox_settings_bytes.extend(settings_chunk)
        finally:
            os.close(outbox_settings_fd)

        if not ((settings_byte_count := len(outbox_settings_bytes)) <= max_settings_bytes):
            raise ValueError(f"{settings_byte_count=} should be at most {max_settings_bytes=}")

        try:
            operator_settings = tomllib.loads(outbox_settings_bytes.decode("utf-8"))
            outbox_settings = operator_settings["outbox"]

            require_type(outbox_settings, dict)

            queue_limits = QueueLimits(
                outbox_settings["provider_items"],
                outbox_settings["provider_bytes"],
                outbox_settings["total_items"],
                outbox_settings["total_bytes"],
            )

            maximum_connections = outbox_settings.get(
                "maximum_connections",
                policy_default("delivery_intake", "maximum_connections"),
            )

            if (type(maximum_connections) is not int) or (maximum_connections <= 0):
                raise ValueError(f"{maximum_connections=} should be a positive integer")

            configuration_refresh_seconds = outbox_settings.get(
                "configuration_refresh_seconds",
                policy_default("delivery_intake", "configuration_refresh_seconds"),
            )

            require_positive_seconds(configuration_refresh_seconds)

            (retry_initial_seconds, retry_max_seconds, log_level) = (
                outbox_settings["retry_initial_seconds"],
                outbox_settings["retry_max_seconds"],
                outbox_settings["log_level"],
            )

            require_delivery_retry_settings(retry_initial_seconds, retry_max_seconds)

            if not (log_level in (expected_log_levels := ("INFO", "DEBUG", "WARNING"))):
                raise ValueError(f"log_level should be one of {expected_log_levels=}")

            # Outbox severity has its own existing selector; disclosure uses the
            # canonical diagnostics section from these same captured bytes.
            diagnostics = operator_settings.get("diagnostics", {})

            reporting = ReportingSettings(
                logging_level_name=log_level,
                diagnostic_categories=DiagnosticSettings.from_config(diagnostics),
            )
        except (KeyError, TypeError, ValueError, UnicodeError, RecursionError, OverflowError) as cause:
            raise ValueError(f"Cannot read outbox settings from {self.path=}") from cause

        return SharedDeliverySettings(
            queue_limits,
            maximum_connections,
            configuration_refresh_seconds,
            retry_initial_seconds,
            retry_max_seconds,
            reporting,
        )
