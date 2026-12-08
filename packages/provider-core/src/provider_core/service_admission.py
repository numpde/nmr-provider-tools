"""Decode one service's admission policy while retaining existing limit owners."""

from dataclasses import dataclass, fields

from provider_core.ownership import LiveAttemptLimits
from provider_core.type_requirements import require_type


def require_maximum_preparations(maximum_preparations):
    require_type(maximum_preparations, int)

    if not (maximum_preparations >= 1):
        raise ValueError(f"Cannot configure preparation concurrency: {maximum_preparations=} must be positive")


@dataclass(frozen=True, slots=True)
class ServiceAdmissionSettings:
    """Keep service-lifetime capacity independent of its acquisition source."""

    limits: LiveAttemptLimits
    maximum_preparations: int

    def __post_init__(self):
        require_maximum_preparations(self.maximum_preparations)

    @classmethod
    def from_config(cls, service):
        limits = service["limits"]

        missing = {field.name for field in fields(LiveAttemptLimits)} - limits.keys()

        if missing:
            raise ValueError(f"Cannot configure service admission: [service.limits] is missing {sorted(missing)!r}")

        return cls(LiveAttemptLimits(**limits), service["maximum_preparations"])
