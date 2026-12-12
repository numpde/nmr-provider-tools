"""Decode common execution settings and construct their selected SDK host.

Providers select scientific declarations and deployment settings. Explicit host
construction supports custom topologies; open_process_call owns the standard
single-model runner lifetime.
"""

from __future__ import annotations

from provider_core.container_guard import require_container

require_container()

from collections.abc import AsyncIterator, Callable, Collection, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
import reprlib
from types import MappingProxyType

from provider_core.contribution import ResourceRequirement
from provider_core.embedded_host import InProcessExecutionHost
from provider_core.hosting import AdmissionCode, OperationPolicy
from provider_core.policy_defaults import policy_default
from provider_core.process_call import ProcessCall
from provider_core.process_host import ProcessExecutionHost
from provider_core.process_wire import MAX_PAYLOAD_BYTES
from provider_core.runner_session import RunnerSession
from provider_core.scientific import Contribution, HostedContribution
from provider_core.scientific_call import ErrorPolicy, ScientificCall
from provider_core.type_requirements import require_instance, require_type


def parse_resource_requirements(requirements) -> frozenset[ResourceRequirement]:
    """Project the resource-only field for full startup or direct binding callers."""

    return frozenset(ResourceRequirement(**requirement) for requirement in requirements)


@dataclass(frozen=True, slots=True, init=False)
class ExecutionSettings:
    """Snapshot the shared execution section while leaving provider extensions local."""

    backend: str
    host: Mapping
    operation_policy: OperationPolicy
    error_policy: ErrorPolicy
    resource_requirements: frozenset[ResourceRequirement]

    def __init__(self, execution: Mapping):
        require_instance(execution, Mapping)
        backend = execution["backend"]

        require_type(backend, str)

        if not (backend in (expected_backends := {"thread", "process"})):
            raise ValueError(f"{reprlib.repr(backend)=} ∉ {expected_backends=}")

        require_instance(execution["host"], Mapping)
        host_options = dict(execution["host"])

        object.__setattr__(self, "backend", backend)
        object.__setattr__(self, "host", MappingProxyType(host_options))
        operation_policy = OperationPolicy(**execution["operation_policy"])

        if operation_policy.reject_encoded_result_over_bytes > host_options["result_bytes"]:
            raise ValueError(f"{operation_policy.reject_encoded_result_over_bytes=} should fit configured {host_options['result_bytes']=}")

        if backend == "process":
            for policy_name in ("reject_encoded_input_over_bytes", "reject_encoded_result_over_bytes"):
                policy_limit = getattr(operation_policy, policy_name)

                if policy_limit > MAX_PAYLOAD_BYTES:
                    raise ValueError(f"{policy_name}={policy_limit} should not exceed process wire {MAX_PAYLOAD_BYTES=}")

        object.__setattr__(self, "operation_policy", operation_policy)

        object.__setattr__(
            self,
            "resource_requirements",
            parse_resource_requirements(execution["resource_requirement"])
        )

        error_options = dict(execution.get("error_policy", {}))

        if "retry_admission_codes" in error_options:
            error_options["retry_admission_codes"] = frozenset(
                AdmissionCode(code)
                for code in error_options["retry_admission_codes"]
            )

        error_policy = ErrorPolicy(**error_options)

        object.__setattr__(self, "error_policy", error_policy)

    def bind_call(
        self,
        *,
        host: InProcessExecutionHost | ProcessExecutionHost,
        contribution: HostedContribution,
        method: Callable,
    ) -> ScientificCall:
        """Bind a typed method to the deployment's execution and recovery policy."""

        return ScientificCall(
            host=host,
            allocation=contribution.allocation,
            binding=contribution.call(method=method),
            operation_policy=self.operation_policy,
            error_policy=self.error_policy,
        )

    async def start_contribution(
        self,
        *,
        host: InProcessExecutionHost | ProcessExecutionHost,
        contribution_type: type[Contribution],
        constructor: Callable,
        startup: Mapping,
    ) -> HostedContribution:
        """Initialize selected science inside an already owned execution host."""

        if self.backend == "process":
            return await host.start(
                contribution_type=contribution_type,
                constructor=host._member_path(constructor),
                startup=startup,
                requirements=self.resource_requirements,
            )

        contribution = host.adopt(
            contribution=constructor(startup=startup),
            requirements=self.resource_requirements,
        )

        await host.initialize(allocation=contribution.allocation)

        return contribution

    @asynccontextmanager
    async def open_contribution(
        self,
        *,
        contribution_type: type[Contribution],
        constructor: Callable,
        startup: Mapping,
        process_session: RunnerSession | None = None,
        host: Mapping | None = None,
    ) -> AsyncIterator[tuple[InProcessExecutionHost | ProcessExecutionHost, HostedContribution]]:
        """Own host startup and retirement for one configured contribution.

        Injected process sessions transfer custody on successful host construction,
        just as with create_host(). Earlier configuration failures leave them with
        the caller. Both backends initialize science before yielding.
        """
        execution_host = self.create_host(process_session=process_session, host=host)

        async with execution_host:
            contribution = await self.start_contribution(
                host=execution_host,
                contribution_type=contribution_type,
                constructor=constructor,
                startup=startup,
            )

            yield (execution_host, contribution)

    def open_process_call(
        self,
        *,
        runner: Mapping,
        contribution_type: type[Contribution],
        constructor: Callable,
        startup: Mapping,
        method: Callable,
        identity_method: Callable | None = None,
        load_reporting=None,
    ) -> ProcessCall:
        """Own a scientific call and any workers needed for its permitted retries.

        Calls serialize across worker replacement. Eligible scientific failures
        retire the old worker before acquiring another from the same settings;
        admission retries keep the current worker. An optional no-input method
        reports stable runtime evidence, which must match on every replacement.
        Startup and cleanup remain owned when a caller times out or cancels.
        """

        if not (self.backend == "process"):
            raise ValueError(f"{self.backend=} should be 'process' to open a runner-backed scientific call")

        return ProcessCall(
            settings=self,
            runner=runner,
            contribution_type=contribution_type,
            constructor=constructor,
            startup=startup,
            method=method,
            identity_method=identity_method,
            load_reporting=load_reporting,
        )

    def require_sessions(self, *, process_sessions: Mapping | None, expected_keys: Collection) -> None:
        """Check a provider's inventory before any host takes session custody.

        Keys belong to provider assembly. This preflight neither inspects session
        state nor connects or closes sessions; each host still checks freshness.
        """

        if self.backend == "thread":
            require_type(process_sessions, type(None), error_factory=ValueError)

            return

        if not (process_sessions is not None):
            raise ValueError(f"{process_sessions=} should map configured keys to runner sessions")

        require_instance(process_sessions, Mapping)
        expected_session_keys = set(expected_keys)
        supplied_session_keys = set(process_sessions)

        if not (supplied_session_keys == expected_session_keys):
            raise ValueError(f"{reprlib.repr(supplied_session_keys)=} ≠ {reprlib.repr(expected_session_keys)=}")

        distinct_session_count = len({id(session) for session in process_sessions.values()})

        if not (distinct_session_count == len(process_sessions)):
            raise ValueError(f"{distinct_session_count=} should equal {len(process_sessions)=}")

    # silent-defaults: allow-contract -- Threads take no session; omitted host overrides use this settings snapshot.
    def create_host(
        self,
        *,
        process_session: RunnerSession | None = None,
        host: Mapping | None = None,
        load_reporting=None,
    ) -> InProcessExecutionHost | ProcessExecutionHost:
        """Construct only; the caller immediately enters the returned host lifetime.

        Successful process-host construction transfers session custody. Refusal
        leaves it with its caller. No adoption, initialization or start occurs here.
        """
        host_options = dict(self.host if host is None else host)

        if (
            (host is not None) and
            (
                self.operation_policy.reject_encoded_result_over_bytes > host_options["result_bytes"]
            )
        ):
            raise ValueError(f"{self.operation_policy.reject_encoded_result_over_bytes=} should fit selected {host_options['result_bytes']=}")

        if self.backend == "thread":
            require_type(process_session, type(None), error_factory=ValueError)

            return InProcessExecutionHost(load_reporting=load_reporting, **host_options)

        if not (process_session is not None):
            raise ValueError(f"{process_session=} should be a {RunnerSession=}")

        control_exchange_seconds = host_options.pop(
            "control_exchange_seconds",
            policy_default("process_host", "control_exchange_seconds"),
        )

        return ProcessExecutionHost(
            session=process_session,
            control_exchange_seconds=control_exchange_seconds,
            load_reporting=load_reporting,
            **host_options,
        )
