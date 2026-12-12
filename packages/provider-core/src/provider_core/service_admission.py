"""Decode one service's admission policy while retaining existing limit owners."""

from dataclasses import dataclass, fields

from provider_core.ownership import (
    CONTROL_BYTES_PER_ATTEMPT,
    LiveAttemptLimits,
    require_terminal_allowance,
)

from provider_core.policy_defaults import policy_default
from provider_core.type_requirements import require_type


def require_maximum_preparations(maximum_preparations):
    require_type(maximum_preparations, int)

    if not (maximum_preparations >= 1):
        raise ValueError(f"Cannot configure preparation concurrency: {maximum_preparations=} must be positive")


def require_admission_capacity(limits, terminal_allowances):
    """Reject capacity policies that cannot admit every offering independently."""
    require_type(limits, LiveAttemptLimits)
    terminal_allowances = tuple(terminal_allowances)

    if not terminal_allowances:
        raise ValueError("Cannot configure service admission without a terminal allowance")

    for terminal_bytes in terminal_allowances:
        require_terminal_allowance(terminal_bytes)

    if limits.maximum_control_bytes < CONTROL_BYTES_PER_ATTEMPT:
        raise ValueError(f"Cannot configure service admission: {limits.maximum_control_bytes=} must admit one Attempt using {CONTROL_BYTES_PER_ATTEMPT=}")

    maximum_terminal_bytes = max(terminal_allowances)

    if limits.maximum_pending_terminal_bytes < maximum_terminal_bytes:
        raise ValueError(f"Cannot configure service admission: {limits.maximum_pending_terminal_bytes=} must admit every offering's terminal allowance through {maximum_terminal_bytes=}")


@dataclass(frozen=True, slots=True)
class ServiceAdmissionSettings:
    """Keep service-lifetime capacity independent of its acquisition source."""

    limits: LiveAttemptLimits
    maximum_preparations: int
    maximum_terminal_bytes: int = policy_default("job_service", "maximum_terminal_bytes")

    def __post_init__(self):
        require_maximum_preparations(self.maximum_preparations)
        require_admission_capacity(self.limits, (self.maximum_terminal_bytes,))

    @classmethod
    def from_config(cls, service):
        limits = service["limits"]

        missing = {field.name for field in fields(LiveAttemptLimits)} - limits.keys()

        if missing:
            raise ValueError(f"Cannot configure service admission: [service.limits] is missing {sorted(missing)!r}")

        return cls(
            LiveAttemptLimits(**limits),
            service["maximum_preparations"],
            service.get("maximum_terminal_bytes", policy_default("job_service", "maximum_terminal_bytes")),
        )
