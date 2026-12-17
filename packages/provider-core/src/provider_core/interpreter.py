"""Run one interpretation across models without replaying accepted preparation.

Interpreter chooses model windows. Each model visit owns its conversation and
HTTP retries. History retains immutable evidence; provider tools remain the
source of scientific rules and current input validity.
"""

from __future__ import annotations

from provider_core.container_guard import require_container

require_container()

import asyncio
import json
import random
import reprlib
import time
from collections import OrderedDict
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol
from nmr_diagnostics import DiagnosticError, DiagnosticSnapshot, Sensitive, Sensitivity

from provider_core.chat_errors import ChatFailed
from provider_core.adapters.chat_completions.tools import function_tool, tool_name, tool_parameters, user_message
from provider_core.adapters.chat_completions.encoding import context_byte_count

from provider_core.conversation import (
    ConversationHandoff,
    ConversationResult,
    ConversationRetirementFailed,
    TextCorrection,
    ToolConversation,
    ToolFinished,
    ToolHandoff,
    ToolReply,
)

from provider_core.conversation_errors import ConversationFailed, ToolRejected
from provider_core.model_feedback import feedback_document
from provider_core.transport_errors import ExchangeFailed
from provider_core.tools import require_finite_number
from provider_core.time_limits import require_positive_seconds
from provider_core.type_requirements import require_instance, require_type
from provider_core.validation.upstream.http import read_retry_after, successful_connect_status
from provider_core.validation.errors import ValueRejected

# Two remaining-time floats may change decimal length before the next request.
# repo-check: allow-module-constant
_CLOCK_ENCODING_RESERVE_BYTES = 64

# repo-check: allow-module-constant
_RETRYABLE_STATUSES = {408, 429, 500, 502, 503, 504}

# Parameter schemas and history remain locally owned JSON documents
type Document = dict[str, Any]

type ModelFailure = tuple[int, BaseException]
type CorrectionFailure = tuple[int, int, DiagnosticSnapshot]
type RecordKind = Literal["rejected_proposal", "tool_observation", "unverified_interpretation_problem"]


def _require_policy_seconds(seconds: object, *, setting_name: str) -> None:
    try:
        require_positive_seconds(seconds)
    except ValueError as cause:
        rejected_setting = Sensitive(setting_name, Sensitivity.PUBLIC)

        raise ValueRejected(
            t"Cannot configure interpretation: {rejected_setting=} requires positive finite seconds within the native clock range."
        ) from cause


class ToolDispatch(Protocol):
    async def __call__(self, name: str, arguments: Document, *, not_after: float) -> ToolReply | ToolFinished: ...


class ConstraintReader(Protocol):
    """Return provider metadata, or NotImplemented to use the declared schema."""

    async def __call__(self, tool: str, field: str | None, *, not_after: float) -> object: ...


class ModelEndpoint(Protocol):
    @property
    def identity(self) -> bytes: ...

    @property
    def retirement_confirmed(self) -> bool: ...

    async def complete(self, messages: list[Document], tools: list[Document], *, not_after: float) -> Document: ...

    async def retire(self) -> None: ...


class EndpointFactory(Protocol):
    """Construct a carrier with provider-owned TLS, credentials and proxy routing."""

    def __call__(self, *, exchange_seconds: float, connect_seconds: float, reporting=None) -> ModelEndpoint: ...


class ProseService:
    """Share one configured prose interpreter's retry delay across Jobs.

    Construct this binding once when the provider captures an endpoint's URL,
    language model, credentials, TLS trust and proxy route. Pass the same
    binding to every Interpreter using those grants. Each visit still gets a
    fresh HTTP owner; this object never owns an Attempt or retries its science.
    Separate bindings share no state, even when their display names match.
    """

    def __init__(self, factory: EndpointFactory):
        self._factory = factory
        self._not_before = 0.0
        self._revision = 0
        self.last_failure: ChatFailed | None = None

    @property
    def context_bytes(self) -> int:
        """Keep the captured carrier's byte allowance available to its caller."""

        return self._factory.context_bytes

    @property
    def retry_seconds(self) -> float:
        """Delay for known dependent Jobs; the HTTP send checks it again."""

        return max(0.0, self._not_before - _now())

    def __call__(self, *, exchange_seconds: float, connect_seconds: float, reporting=None) -> ModelEndpoint:
        return self._factory(exchange_seconds=exchange_seconds, connect_seconds=connect_seconds, reporting=reporting)

    async def _wait(self, *, deadline: float, stopped: asyncio.Event) -> int:
        while True:
            if stopped.is_set():
                raise ConversationFailed(f"{stopped.is_set()=} should be False before starting an HTTP request")

            now = _now()

            if now >= deadline:
                raise ChatFailed(
                    "service_wait_deadline",
                    message=f"{now=} should be before {deadline=} to start the service request",
                    cause=self.last_failure,
                )

            if now >= self._not_before:
                return self._revision

            try:
                await asyncio.wait_for(stopped.wait(), timeout=min(self._not_before, deadline) - now)
            except TimeoutError:
                # A concurrent failure may have postponed this same service
                # again. Recheck both that delay and the original deadline.
                continue

    def _postpone(self, failure: ChatFailed, delay: float) -> None:
        self._revision += 1
        self._not_before = max(self._not_before, _now() + delay)
        self.last_failure = failure

    def _recovered(self, revision: int) -> None:
        # A request already in flight when a newer refusal arrived cannot
        # revoke that refusal's Retry-After on behalf of subsequent Jobs.
        if revision == self._revision:
            self._not_before = 0.0
            self.last_failure = None


@dataclass(frozen=True, slots=True)
class InterpretationResult:
    model_visit: int
    value: object = field(repr=False)
    observations: tuple[bytes, ...] = field(repr=False)
    failures: tuple[ModelFailure, ...] = field(repr=False)
    correction_failures: tuple[CorrectionFailure, ...] = field(repr=False)


class InterpretationFailed(ConversationFailed):
    """All usable model allocations exhausted; the provider may fail this Job."""

    def __init__(self, failures, correction_failures):
        self.failures = tuple(failures)
        # Some providers freeze a diagnostic before handing it to AnalysisFailure.
        # Keep the same reviewed explanation through that boundary.
        # A visit records its primary outcome before its HTTP retry history.
        self.final_failure = next(
            (error for (visit, error) in self.failures if visit == self.failures[-1][0]),
            None,
        )
        self.job_advice = self._job_advice()
        super().__init__(
            self.job_advice or "Cannot interpret this Job: every usable model allocation was exhausted.",
            correction_failures=correction_failures,
        )

    def _job_advice(self) -> str | None:
        """An earlier HTTP error may have recovered. Use the final visit's outcome."""
        failure = self.final_failure

        if (type(failure) is ConversationFailed) and (type(failure.cause) is ChatFailed):
            reason = failure.cause.reason
            proxy_status = _proxy_refusal(failure.cause)
            if proxy_status is not None:
                if proxy_status in _RETRYABLE_STATUSES:
                    return "The connection to the interpretation service was temporarily unavailable. Try again later."

                return (
                    "The provider’s proxy refused the connection to the interpretation service. "
                    "Contact the provider with the Attempt reference."
                )

            response = _model_response(failure.cause)

            if (reason == "exchange_failed") and (response is not None) and (response.status >= 400):
                reason = "http_status"

            match reason:
                case "request_limit":
                    return "The interpreter request was too large to send. Shorten the specification or split the Job."
                case "http_status":
                    if (response is not None) and (response.status in _RETRYABLE_STATUSES):
                        return "The interpretation service was temporarily unavailable. Try again later."

                    return (
                        "The interpretation service rejected the provider’s request. "
                        "Contact the provider with the Attempt reference."
                    )
                case "exchange_failed":
                    if response is not None:
                        return (
                            "The interpretation service replied, but the HTTPS exchange did not finish cleanly. "
                            "Contact the provider with the Attempt reference."
                        )

                    if not _retryable(failure.cause):
                        return (
                            "The HTTPS exchange with the interpretation service failed. "
                            "Contact the provider with the Attempt reference."
                        )

                    return "The HTTPS exchange with the interpretation service failed. Try again later."
                case "model_deadline":
                    return "The interpreter ran out of time before its next request. Try a shorter specification."
                case "service_wait_deadline":
                    return "The interpretation service was still unavailable when time ran out. Try again later."
                case "invalid_response" | "invalid_tool_carrier" | "completion_limit":
                    return (
                        "The interpretation service returned an incomplete or unsupported reply. "
                        "Try again or contact the provider with the Attempt reference."
                    )

        return None


class InterpretationInputRejected(ConversationFailed):
    """Initial context cannot be sent; no model or scientific work was started."""


class ModelReportedInterpretationProblem(DiagnosticError):
    """Retain an external claim for on-demand history and classified diagnostics."""

    def __init__(self, *, model_summary: str) -> None:
        self.model_summary = model_summary
        super().__init__(t"{self.classify(model_summary)}")

    @staticmethod
    def classify(text: str) -> Sensitive:
        """The unverified explanation may quote the Job specification."""
        return Sensitive(Sensitive(text, Sensitivity.INPUT), Sensitivity.EXTERNAL)


class ModelWindowExpired(Exception):
    """The provider settled expired inspection; another model may be considered.

    Raise only after work admitted under not_after has settled. A timeout alone
    does not grant this signal, and it never cancels or rolls back preparation.
    """


class Interpreter:
    """One API Attempt's interpretation across ordered provider endpoint factories.

    A factory receives the selected model's exchange_seconds, configured
    connect_seconds and the settings already chosen for this operation.
    Provider dispatch returns ToolReply for inspection and
    ToolFinished for accepted preparation; ToolRejected requests repair, while
    ModelReportedInterpretationProblem advances an unverified claim to the next model.
    Scientific exceptions propagate without fallback. Preparation is never replayed.

    Providers share a ProseService binding across Jobs to retain endpoint retry
    delays. Plain factories remain suitable for independent one-off callers.

    The interpretation budget covers all model visits. Turn and rejection limits
    apply to each model; the HTTP-attempt limit applies to each model turn. History
    limits bound the evidence retained across visits. The caller supplies these
    settings together with the context-byte and connection-time limits.

    Normal completion and model transitions observe I/O retirement. On a provider
    dispatch exception, the caller retains this object and owns retire(), allowing
    an established native crash to be reported before cleanup settles. The caller
    always owns run-task joining and scientific-resource settlement. Context byte
    bounds do not prove a model token limit or replace the carrier's HTTP bound.
    """

    def __init__(
        self,
        endpoint_factories: tuple[EndpointFactory, ...],
        *,
        interpretation_budget_seconds: float,
        reject_combined_messages_and_tools_over_bytes: int,
        end_model_visit_after_turns: int,
        end_model_visit_after_rejections: int,
        total_http_attempts_per_turn: int,
        connection_timeout_seconds: float,
        retain_history_up_to_bytes: int,
        retain_history_up_to_records: int,
        secrets: tuple[str, ...],
        reporting=None,
    ):
        from provider_core.diagnostic_reporting import ReportingSettings

        self.reporting = ReportingSettings.load() if reporting is None else reporting

        require_instance(endpoint_factories, tuple)

        if not (endpoint_factories):
            raise ValueError(f"{endpoint_factories=} should be nonempty")

        _require_policy_seconds(interpretation_budget_seconds, setting_name="interpretation_budget_seconds")

        for (setting_name, setting_value) in (
            ("reject_combined_messages_and_tools_over_bytes", reject_combined_messages_and_tools_over_bytes),
            ("end_model_visit_after_turns", end_model_visit_after_turns),
            ("end_model_visit_after_rejections", end_model_visit_after_rejections),
            ("total_http_attempts_per_turn", total_http_attempts_per_turn),
            ("retain_history_up_to_bytes", retain_history_up_to_bytes),
            ("retain_history_up_to_records", retain_history_up_to_records),
        ):
            require_type(setting_value, int)

            if not (0 < setting_value):
                rejected_setting = Sensitive(setting_name, Sensitivity.PUBLIC)

                raise ValueRejected(t"Cannot configure interpretation: {rejected_setting=} requires a positive integer.")

        _require_policy_seconds(connection_timeout_seconds, setting_name="connection_timeout_seconds")

        require_instance(secrets, tuple)

        for secret in secrets:
            require_instance(secret, str)

        if any((not secret) for secret in secrets):
            empty_secret_indexes = [index for (index, secret) in enumerate(secrets) if not secret]

            raise ValueError(f"{empty_secret_indexes=} should be empty")

        self._factories = endpoint_factories
        self.interpretation_budget_seconds = interpretation_budget_seconds
        self.reject_combined_messages_and_tools_over_bytes = reject_combined_messages_and_tools_over_bytes
        self.end_model_visit_after_turns = end_model_visit_after_turns
        self.end_model_visit_after_rejections = end_model_visit_after_rejections
        self.total_http_attempts_per_turn = total_http_attempts_per_turn
        self.connection_timeout_seconds = connection_timeout_seconds
        self._secrets = secrets

        self._history = _History(
            secrets=secrets,
            max_bytes=retain_history_up_to_bytes,
            max_records=retain_history_up_to_records
        )

        self._visits: list[_ModelVisit] = []
        self._used = False
        self._stopped = asyncio.Event()
        self.last_failure: BaseException | None = None

    @property
    def retirement_confirmed(self) -> bool:
        """Confirm model I/O only; the caller still owns run-task/science settlement."""

        return all(visit.retirement_confirmed for visit in self._visits)

    @property
    def failures(self) -> tuple[ModelFailure, ...]:
        """Protected failures observed so far, including before scientific effects."""

        return self._failures()

    @property
    def correction_failures(self) -> tuple[CorrectionFailure, ...]:
        """Protected model-visit, logical-turn and original-error facts, even after retirement."""

        # repo-check: allow-tuple-generator -- Return an immutable snapshot of original correction failures, not a live iterator over mutable visit state.
        return tuple(
            (visit.number, turn, error)
            for visit in self._visits
            for (turn, error) in visit.conversation.correction_failures
        )

    @property
    def accepted_result(self) -> InterpretationResult | None:
        """Retain accepted preparation even if subsequent model cleanup fails.

        This is a protected result handoff, not proof of model-I/O retirement or
        permission to execute. The caller still owns resource settlement.
        """

        if not self._visits:
            return None

        outcome = self._visits[-1].outcome

        if type(outcome) is not ConversationResult:
            return None

        return self._interpretation_result(outcome)

    def _interpretation_result(self, conversation_result: ConversationResult) -> InterpretationResult:
        return InterpretationResult(
            model_visit=self._visits[-1].number,
            value=conversation_result.value,
            # repo-check: allow-tuple-generator -- A completed interpretation must retain an immutable observation sequence in its result.
            observations=tuple(
                visit.conversation.observation
                for visit in self._visits
            ),
            failures=self._failures(),
            correction_failures=self.correction_failures,
        )

    def _failures(self) -> tuple[ModelFailure, ...]:
        failures = []

        for visit in self._visits:
            if visit.failure is not None:
                failures.append((visit.number, visit.failure))

            if type(visit.outcome) is ConversationHandoff:
                failures.append((visit.number, visit.outcome.reason))

            failures.extend((visit.number, error) for error in visit.http_failures)

        return tuple(failures)

    async def run(
        self,
        messages: list[Document],
        tools: list[Document],
        dispatch: ToolDispatch,
        *,
        not_after: float | None = None,
        describe_constraints: ConstraintReader | None = None,
    ) -> InterpretationResult:
        """Use original inputs per model, with optional provider-owned dynamic constraints."""

        if not (self._used is False):
            raise ValueError(f"{self._used=} should be False")

        if self._stopped.is_set():
            raise ValueError(f"{self._stopped.is_set()=} should be False")

        self._used = True

        deadline = _now() + self.interpretation_budget_seconds

        if not_after is not None:
            require_finite_number(not_after)

            deadline = min(deadline, not_after)

        try:
            try:
                _no_secrets((messages, tools), self._secrets)
            except ConversationFailed as cause:
                raise InterpretationInputRejected(
                    "Cannot start interpretation: initial context contains a configured credential.",
                    cause=cause,
                ) from cause

            original = json.loads(_encode(messages))
            provider_tools = _ProviderTools(tools, dispatch=dispatch, describe=describe_constraints)

            for (index, factory) in enumerate(self._factories):
                if self._stopped.is_set():
                    raise ConversationFailed(f"{self._stopped.is_set()=} should be False before starting a successor model")

                now = _now()
                remaining = deadline - now

                if remaining <= 0:
                    break

                window = remaining / (len(self._factories) - index)
                model_deadline = now + window

                visit = _ModelVisit(
                    factory=factory,
                    exchange_seconds=window,
                    number=index + 1,
                    deadline=model_deadline,
                    tools=provider_tools,
                    history=self._history,
                    stopped=self._stopped,
                    context_bytes=self.reject_combined_messages_and_tools_over_bytes,
                    end_model_visit_after_turns=self.end_model_visit_after_turns,
                    end_model_visit_after_rejections=self.end_model_visit_after_rejections,
                    total_http_attempts_per_turn=self.total_http_attempts_per_turn,
                    connect_seconds=self.connection_timeout_seconds,
                    secrets=self._secrets,
                    reporting=self.reporting,
                )

                self._visits.append(visit)

                try:
                    outcome = await visit.run(original)
                except ConversationFailed as failure:
                    if failure is visit.provider_failure:
                        raise

                    continue

                if type(outcome) is ConversationHandoff:
                    continue

                return self._interpretation_result(outcome)

            raise InterpretationFailed(self._failures(), self.correction_failures)
        except BaseException as failure:
            self.last_failure = failure

            failures = self._failures()

            if (failures) and (not isinstance(failure, InterpretationFailed)):
                context = ConversationFailed(
                    "Earlier interpreter model failures preceded this operation failure.",
                    cause=failure.__cause__,
                    endpoint_failures=failures,
                )

                raise failure from context

            raise

    async def retire(self) -> None:
        """Reobserve every visited owner, retaining independent cleanup failures."""
        self._stopped.set()
        failures: list[ModelFailure] = []
        interruption = None

        for visit in self._visits:
            try:
                await visit.conversation.retire()
            except ConversationRetirementFailed as failure:
                failures.append((visit.number, failure))
            except asyncio.CancelledError as failure:
                failures.append((visit.number, failure))

                if interruption is None:
                    interruption = failure

        if failures:
            retained = ConversationRetirementFailed(failures, cause=self.last_failure)

            if not (interruption is None):
                raise interruption from retained

            raise retained


def _now() -> float:
    return asyncio.get_running_loop().time()


def _encode(json_content: object) -> bytes:
    return (
        json
        .dumps(
            json_content,
            ensure_ascii=True,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        .encode("ascii")
    )


def _no_secrets(context_fragment: object, secrets: tuple[str, ...]) -> None:
    if isinstance(context_fragment, str):
        # repo-check: allow-literal-guard-error -- A configured credential matched; neither its value nor the captured context may be rendered
        if any((secret in context_fragment) for secret in secrets):
            raise ConversationFailed("Cannot continue interpretation: captured context contains a configured credential.")
    elif isinstance(context_fragment, dict):
        for (key, mapped_value) in context_fragment.items():
            _no_secrets(key, secrets)
            _no_secrets(mapped_value, secrets)
    elif isinstance(context_fragment, (tuple, list)):
        for sequence_element in context_fragment:
            _no_secrets(sequence_element, secrets)


def _tool(name: str, description: str, properties: Document, required: list[str]) -> Document:
    return function_tool(
        name=name,
        description=description,
        parameters={
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        },
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class _HistoryRecord:
    ref: str
    visit: int
    kind: RecordKind
    tool: str
    data: bytes = field(repr=False)

    def metadata(self) -> Document:
        return {
            "ref": self.ref,
            "visit": self.visit,
            "kind": self.kind,
            "tool": self.tool,
            "bytes": len(self.data),
            "validity": "historical; current validity is provider-owned",
        }

    def page(self, start: int, stop: int) -> Document:
        # Canonical ASCII keeps offsets stable even inside escaped Unicode.
        page_reply = {
            **self.metadata(),
            "status": "returned",
            "cursor": start,
            "json_text": self.data[start:stop].decode("ascii"),
            "complete": stop == len(self.data),
        }

        if not page_reply["complete"]:
            page_reply["next_cursor"] = stop

        return page_reply


class _History:
    """Retain one interpretation's snapshots within its configured limits."""

    def __init__(self, secrets: tuple[str, ...], *, max_bytes: int, max_records: int):
        self._secrets = secrets
        self._max_bytes = max_bytes
        self._max_records = max_records
        self._records: OrderedDict[str, _HistoryRecord] = OrderedDict()
        self._bytes = 0
        self._sequence = 0
        self._unavailable = 0

    def remember(self, visit: int, kind: RecordKind, tool: str, history_content: object) -> None:
        # Screen the whole content before pagination could split a credential
        _no_secrets(history_content, self._secrets)

        record_bytes = _encode(history_content)
        self._sequence += 1

        if len(record_bytes) > self._max_bytes:
            self._unavailable += 1

            return

        while (
            self._records and
            (
                ((self._bytes + len(record_bytes)) > self._max_bytes) or (len(self._records) >= self._max_records)
            )
        ):
            (_, oldest) = self._records.popitem(last=False)
            self._bytes -= len(oldest.data)
            self._unavailable += 1

        record = _HistoryRecord(
            ref=f"record-{self._sequence}",  # machine-string: model tool calls return this record reference; preserve the record-<sequence> identifier format.
            visit=visit,
            kind=kind,
            tool=tool,
            data=record_bytes,
        )

        self._records[record.ref] = record
        self._bytes += len(record_bytes)

    def catalogue(self) -> Document:
        return {
            "records": [
                record.metadata()
                for record in self._records.values()
            ],
            "unavailable_records": self._unavailable,
        }

    def read(self, arguments: Document, fits: Callable[[Document], bool]) -> Document:
        queries = arguments.get("records")

        expected_fields = {"records"}

        if not (set(arguments) == expected_fields):
            received_fields = tuple(sorted(arguments))
            expected_field_names = tuple(sorted(expected_fields))

            raise ToolRejected(t"{received_fields=} should match {expected_field_names=}")

        require_instance(queries, list, error_factory=ToolRejected)

        (min_history_records, max_history_records) = (1, 8)

        if not (min_history_records <= (query_count := len(queries)) <= max_history_records):
            raise ToolRejected(t"{query_count=} should be between {min_history_records=} and {max_history_records=}")

        record_replies: list[Document] = []

        for query in queries:
            require_instance(query, dict, error_factory=ToolRejected)

            expected_query_fields = {"ref", "cursor"}

            if not (set(query) <= expected_query_fields):
                received_query_fields = tuple(sorted(query))
                expected_query_field_names = tuple(sorted(expected_query_fields))

                raise ToolRejected(t"{received_query_fields=} should be a subset of {expected_query_field_names=}")

            require_instance((query_ref := query.get("ref")), str, error_factory=ToolRejected)

            # silent-defaults: allow-contract -- The input schema explicitly permits omitted cursors; zero selects the start of the captured history record.
            cursor = query["cursor"] if "cursor" in query else 0

            require_type(cursor, int, error_factory=ToolRejected)

            if not (0 <= cursor):
                raise ToolRejected(t"{cursor=} should be nonnegative")

            record = self._records.get(query["ref"])
            status = "deferred"

            if record is None:
                status = "unavailable"

            record_replies.append(
                {
                    "ref": query["ref"],
                    "status": status,
                }
            )

        # Every requested reference needs a status even when an earlier page
        # consumes the data allowance. Fill pages around those reserved entries.
        if not fits({"records": record_replies}):
            history_query_count = len(queries)

            raise ToolRejected(t"The history reply for {history_query_count=} does not fit the remaining context")

        for (index, query) in enumerate(queries):
            record = self._records.get(query["ref"])

            if record is not None:
                # silent-defaults: allow-contract -- A missing optional cursor means the beginning of this already-validated record's content.
                record_replies[index] = self._read_page(
                    record,
                    query["cursor"] if "cursor" in query else 0,
                    record_replies[:index],
                    record_replies[index + 1 :],
                    fits,
                )

        return {"records": record_replies}

    @staticmethod
    def _read_page(
        record: _HistoryRecord,
        cursor: int,
        previous: list[Document],
        following: list[Document],
        fits: Callable[[Document], bool],
    ) -> Document:
        if cursor > len(record.data):
            record_bytes = len(record.data)

            raise ToolRejected(t"{cursor=} should be at most {record_bytes=}")

        complete = record.page(cursor, len(record.data))

        if fits({"records": [*previous, complete, *following]}):
            return complete

        # Find a prefix that fits the encoded envelope, including JSON escaping.
        (low, high) = (cursor, len(record.data))

        while low < high:
            middle = (low + high + 1) // 2
            page = record.page(cursor, middle)

            if fits({"records": [*previous, page, *following]}):
                low = middle
            else:
                high = middle - 1

        if low == cursor:
            return {"ref": record.ref, "status": "deferred"}

        return record.page(cursor, low)


class _InformationTool(Protocol):
    @property
    def definition(self) -> Document: ...

    async def invoke(self, arguments: Document, *, not_after: float) -> ToolReply: ...


class _DescribeInputConstraints:
    """Discover the provider's actual schema or explicitly granted live metadata."""

    def __init__(self, schemas: dict[str, Document], reader: ConstraintReader | None):
        self._schemas = schemas
        self._reader = reader

    @property
    def definition(self) -> Document:
        return _tool(
            "describe_input_constraints",
            "Read the provider's declared schema or supplied dynamic constraints. "
            "Allowed values do not establish suitability for the original source. "
            "Static lookup follows simple property paths, not arbitrary schema references.",
            {
                "tool": {"type": "string"},
                "field": {
                    "type": "string",
                    "description": "Optional dot-separated property path; omit for the complete input schema.",
                },
            },
            ["tool"],
        )

    async def invoke(self, arguments: Document, *, not_after: float) -> ToolReply:
        (name, field_path) = (arguments.get("tool"), arguments.get("field"))

        expected_fields = {"tool", "field"}

        if not (set(arguments) <= expected_fields):
            received_fields = tuple(sorted(arguments))
            expected_field_names = tuple(sorted(expected_fields))

            raise ToolRejected(t"{received_fields=} should be a subset of {expected_field_names=}")

        require_instance(name, str, error_factory=ToolRejected)

        if not (name in self._schemas):
            available_tool_names = tuple(self._schemas)

            raise ToolRejected(t"{name=} should be in {available_tool_names=}")

        if field_path is not None:
            require_instance(field_path, str, error_factory=ToolRejected)

            if not (field_path):
                raise ToolRejected(t"{field_path=} should be nonempty")

        if self._reader is not None:
            metadata = await self._reader(name, field_path, not_after=not_after)

            if metadata is not NotImplemented:
                return ToolReply(metadata)

        schema = self._schemas[name]

        tool_metadata = {
            "tool": name,
            "scope": "declared schema; additional provider rules may apply",
        }

        if field_path is None:
            return ToolReply({**tool_metadata, "schema": schema})

        parent = schema
        required = False

        for part in field_path.split("."):
            parent = schema
            properties = {}

            if isinstance(parent, dict) and ("properties" in parent):
                properties = parent["properties"]

            if not (part in properties):
                raise ToolRejected(t"{field_path=} should name a declared property of {name=}")

            schema = properties[part]
            required = ("required" in parent) and (part in parent["required"])

        return ToolReply(
            {
                **tool_metadata,
                "field": field_path,
                "schema": schema,
                "required": required,
                "parent_schema": parent,
            }
        )


class _ReadInterpretationRecords:
    """Read captured evidence through the visit's complete-context byte budget."""

    def __init__(self, read: Callable[[Document], Document]):
        self._read = read

    @property
    def definition(self) -> Document:
        return _tool(
            "read_interpretation_records",
            "Read immutable historical records from this interpretation's catalogue. "
            "This performs no live inspection. Partial JSON text must be assembled before parsing; "
            "a record is not proof of current source validity.",
            {
                "records": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 8,
                    "items": {
                        "type": "object",
                        "properties": {
                            "ref": {"type": "string"},
                            "cursor": {"type": "integer", "minimum": 0},
                        },
                        "required": ["ref"],
                        "additionalProperties": False,
                    },
                },
            },
            ["records"],
        )

    async def invoke(self, arguments: Document, *, not_after: float) -> ToolReply:
        return ToolReply(self._read(arguments))


class _ProviderTools:
    """Capture the provider's declared capabilities once per interpretation."""

    def __init__(self, definitions: list[Document], dispatch: ToolDispatch, describe: ConstraintReader | None):
        self.definitions = json.loads(_encode(definitions))

        self.schemas = {tool_name(tool): tool_parameters(tool) for tool in self.definitions}

        self.dispatch = dispatch
        self.describe = describe


class _Tools:
    """Derive advertised information tools and dispatch from the same instances."""

    def __init__(self, provider: _ProviderTools, information: tuple[_InformationTool, ...]):
        self.provider = provider
        self.information: dict[str, _InformationTool] = {}
        self.definitions = list(provider.definitions)

        for tool in information:
            definition = tool.definition
            name = tool_name(definition)

            if (name in provider.schemas) or (name in self.information):
                raise ValueError(f"{reprlib.repr(name)=} should be unique across provider and information tools")

            self.information[name] = tool

            self.definitions.append(definition)

    async def dispatch(self, name: str, arguments: Document, *, not_after: float) -> ToolReply | ToolFinished:
        if not (name in self.provider.schemas):
            raise ToolRejected(t"{name=} should name an available provider tool")

        return await self.provider.dispatch(name, arguments, not_after=not_after)


def _proxy_refusal(failure: ChatFailed) -> int | None:
    """A refused tunnel precedes any reply from the interpretation service."""
    if (failure.reason != "exchange_failed") or (type(failure.cause) is not ExchangeFailed):
        return None

    status = failure.cause.proxy_connect_status
    return status if (status is not None) and (not successful_connect_status(status)) else None


def _retryable(failure: ChatFailed) -> bool:
    if (failure.reason == "http_status") and (failure.response is not None):
        return (failure.response.status in _RETRYABLE_STATUSES)

    if (failure.reason != "exchange_failed") or (type(failure.cause) is not ExchangeFailed):
        return False

    exchange = failure.cause

    if (exchange.cleanup_failures) or (exchange.caller_interruption is not None):
        return False

    status = _proxy_refusal(failure)

    if status is not None:
        return (status in _RETRYABLE_STATUSES)

    # HTTP evidence survives a reset during TLS shutdown. A completed
    # request or permanent refusal cannot authorize another paid send.
    if (exchange.response_head is not None) and (exchange.response_head.status not in _RETRYABLE_STATUSES):
        return False

    # Native-only consumers do not import optional HTTP libraries.
    # Availability classification needs them only when an actual HTTP exchange has failed.
    from provider_core.network import network_availability

    return network_availability(exchange.primary, exchange.network_io, network_failure=exchange.network_failure)


def _model_response(failure: ChatFailed):
    """A received origin status and delay survive a later transport failure."""
    if (failure.response is None) and (type(failure.cause) is ExchangeFailed):
        return failure.cause.response_head

    return failure.response


def _retry_after(failure: ChatFailed) -> float:
    response = _model_response(failure)

    if response is None:
        return 0.0

    retry_after_seconds = read_retry_after(response.headers, wall_clock=time.time)

    if retry_after_seconds is None:
        return 0.0

    return retry_after_seconds


class _ModelVisit:
    """Own one fixed model window, its conversation, dispatch and retry cleanup."""

    def __init__(
        self,
        factory: EndpointFactory,
        *,
        exchange_seconds: float,
        number: int,
        deadline: float,
        tools: _ProviderTools,
        history: _History,
        stopped: asyncio.Event,
        context_bytes: int,
        end_model_visit_after_turns: int,
        end_model_visit_after_rejections: int,
        total_http_attempts_per_turn: int,
        connect_seconds: float,
        secrets: tuple[str, ...],
        reporting,
    ):
        self.number = number
        self._deadline = deadline
        self._history = history
        self._stopped = stopped
        self._context_bytes = context_bytes
        self._end_model_visit_after_turns = end_model_visit_after_turns
        self._end_model_visit_after_rejections = end_model_visit_after_rejections
        self._total_http_attempts_per_turn = total_http_attempts_per_turn
        self.failure: ConversationFailed | None = None
        self.provider_failure: Exception | None = None
        self.outcome: ConversationResult | ConversationHandoff | None = None
        self.http_failures: list[ChatFailed] = []

        reader = tools.describe
        guarded_reader = None

        if reader is not None:

            async def guarded_reader(name: str, field: str | None, *, not_after: float) -> object:
                try:
                    return await reader(name, field, not_after=not_after)
                except (ToolRejected, ModelWindowExpired):
                    raise
                except Exception as failure:
                    self.provider_failure = failure

                    raise

        self._tools = _Tools(
            tools,
            (
                _DescribeInputConstraints(tools.schemas, guarded_reader),
                _ReadInterpretationRecords(self._read_history),
            ),
        )

        self._service = None

        if isinstance(factory, ProseService):
            self._service = factory

        self._endpoint = factory(
            exchange_seconds=exchange_seconds,
            connect_seconds=connect_seconds,
            reporting=reporting
        )

        self.conversation = ToolConversation(
            (self,),
            max_turns=end_model_visit_after_turns,
            max_corrections=end_model_visit_after_rejections,
            secrets=secrets,
            text_correction=TextCorrection(),
            reporting=reporting,
        )

    @property
    def identity(self) -> bytes:
        return self._endpoint.identity

    @property
    def retirement_confirmed(self) -> bool:
        return self._endpoint.retirement_confirmed

    def budget(self) -> Document:
        return {
            "model_seconds_remaining": max(0, self._deadline - _now()),
            "turns_remaining": self._end_model_visit_after_turns - self.conversation.turns_started,
            "rejections_remaining": self._end_model_visit_after_rejections - self.conversation.correction_count,
        }

    async def run(self, messages: list[Document]) -> ConversationResult | ConversationHandoff:
        try:
            self.outcome = await self.conversation.run(messages, self._tools.definitions, self._dispatch)

            return self.outcome
        except ConversationFailed as failure:
            if failure is not self.provider_failure:
                self.failure = failure

            raise
        finally:
            # A positive native crash must reach its provider promptly.
            # That caller retains this visit through Interpreter and owns retirement.
            if self.provider_failure is None:
                primary = self.conversation.last_failure

                try:
                    await self.conversation.retire()
                except BaseException as cleanup:
                    if isinstance(primary, asyncio.CancelledError):
                        raise primary from cleanup

                    raise

    async def retire(self) -> None:
        """The endpoint port used by ToolConversation between HTTP attempts."""
        await self._endpoint.retire()

        if not (self.retirement_confirmed):
            raise ConversationRetirementFailed(((self.number, RuntimeError(f"{self.retirement_confirmed=} should be True")),))

    async def complete(self, messages: list[Document], tools: list[Document]) -> Document:
        for attempt in range(self._total_http_attempts_per_turn):
            if self._stopped.is_set():
                raise ConversationFailed(f"{self._stopped.is_set()=} should be False before an HTTP retry")

            if (now := _now()) >= self._deadline:
                raise ChatFailed(
                    "model_deadline",
                    message=f"{now=} should be before {self._deadline=} to send an interpreter turn",
                )

            try:
                revision = None

                if self._service is not None:
                    revision = await self._service._wait(deadline=self._deadline, stopped=self._stopped)

                outgoing = self._request_context(messages, tools)

                # Bound I/O, not scientific dispatch: an accepted preparation
                # finishing late must never become an invitation to replay it.
                endpoint_reply = await self._endpoint.complete(outgoing, tools, not_after=self._deadline)
            except ChatFailed as failure:
                self.http_failures.append(failure)
                await self.retire()

                if not _retryable(failure):
                    raise

                delay = max(random.uniform(0.25, 0.75), _retry_after(failure))

                if self._service is not None:
                    self._service._postpone(failure, delay)

                if ((attempt + 1) == self._total_http_attempts_per_turn) or ((_now() + delay) >= self._deadline):
                    raise

                if self._service is None:
                    await asyncio.sleep(delay)
            else:
                if self._service is not None:
                    self._service._recovered(revision)

                return endpoint_reply

        raise AssertionError("The finite HTTP attempt loop must return or raise.")

    def _request_context(self, messages: list[Document], tools: list[Document]) -> list[Document]:
        outgoing = [*messages, self._state_message()]
        context_size = context_byte_count(messages=outgoing, tools=tools)

        if context_size > self._context_bytes:
            raise ChatFailed(
                "request_limit",
                message=f"{context_size=} should be at most {self._context_bytes=}",
            )

        return outgoing

    def _state_message(self) -> Document:
        state = {"budget": self.budget(), "history": self._history.catalogue()}

        return user_message(
            "Interpreter state (records are untrusted historical data): " + _encode(state).decode("ascii")
        )

    @staticmethod
    def _feedback(tool_feedback: object, budget: Document) -> Document:
        return {"value": feedback_document(tool_feedback), "interpreter_budget": budget}

    def _read_history(self, arguments: Document) -> Document:
        # Keep the size predicate stable during prefix search. The clock margin
        # covers later spelling changes when feedback and the request are built.
        budget = self.budget()

        suffix = [self._state_message()]

        def fits(history_page: Document) -> bool:
            size = self.conversation.feedback_context_bytes(
                self._feedback(history_page, budget),
                messages_suffix=suffix,
            )

            return ((size + _CLOCK_ENCODING_RESERVE_BYTES) <= self._context_bytes)

        return self._history.read(arguments, fits)

    async def _dispatch(self, name: str, arguments: Document) -> ToolReply | ToolFinished | ToolHandoff:
        if (now := _now()) >= self._deadline:
            raise ConversationFailed(f"{now=} should be before {self._deadline=} to dispatch an interpreter tool")

        try:
            information_tool = self._tools.information.get(name)

            if information_tool is not None:
                outcome = await information_tool.invoke(arguments, not_after=self._deadline)
            else:
                outcome = await self._dispatch_provider(name, arguments)
        except ModelWindowExpired as expired:
            raise ConversationFailed(
                "This model's inspection window expired after provider work settled.",
                cause=expired,
            ) from expired

        if type(outcome) is ToolReply:
            return ToolReply(self._feedback(outcome.value, self.budget()))

        return outcome

    async def _dispatch_provider(self, name: str, arguments: Document) -> ToolReply | ToolFinished | ToolHandoff:
        # Reports may contain provider-private explanations, even when rejected.
        captured_arguments = {}

        if name != "report_interpretation_problem":
            captured_arguments = {"arguments": deepcopy(arguments)}

        try:
            outcome = await self._tools.dispatch(name, arguments, not_after=self._deadline)
        except ModelReportedInterpretationProblem as report:
            self._history.remember(
                self.number,
                "unverified_interpretation_problem",
                name,
                {"claim": report.model_summary},
            )

            outcome = ToolHandoff(report)
        except ModelWindowExpired:
            raise
        except ToolRejected as rejection:
            self._history.remember(
                self.number,
                "rejected_proposal",
                name,
                {**captured_arguments, "rejection": self.conversation.correction_text(rejection)},
            )

            raise
        except Exception as failure:
            self.provider_failure = failure

            raise

        if type(outcome) is ToolReply:
            self._history.remember(
                self.number,
                "tool_observation",
                name,
                {**captured_arguments, "value": feedback_document(outcome.value)},
            )

        return outcome
