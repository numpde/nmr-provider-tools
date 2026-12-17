"""Keep tool turns, corrections and endpoint fallback in one bounded transcript.

The transcript/correction boundary follows SECS 7356c354368f2355d3ab5cef00cf48c67cea9c2c,
src/secs_inference/provider/interpreter.py:40-151. This implementation owns no
scientific tools or report policy. The caller owns its aggregate deadline and
run-task lifetime; each endpoint owns bounded I/O and confirmed retirement.
"""

from provider_core.container_guard import require_container

require_container()

import asyncio
import hashlib
import json
import re
import reprlib
from dataclasses import dataclass, field
from nmr_diagnostics import Sensitivity, render

from provider_core.chat_errors import ChatFailed
from provider_core.conversation_errors import ConversationFailed, ToolRejected
from provider_core.adapters.chat_completions import tools as chat_tools
from provider_core.adapters.chat_completions.encoding import context_byte_count
from provider_core.transport_errors import ExchangeFailed
from provider_core.type_requirements import require_type
from provider_core.validation.upstream.chat_completions.response import is_completion_success

from provider_core.validation.upstream.chat_completions.tool_calls import (
    assistant_text_fields,
    read_arguments_text,
    read_call_id,
    read_function_name,
    require_assistant,
    require_tool_calls,
)


def _encode(json_content):
    return json.dumps(json_content, allow_nan=False, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")


@dataclass(frozen=True, slots=True)
class ToolReply:
    value: object = field(repr=False)


@dataclass(frozen=True, slots=True)
class ToolFinished:
    value: object = field(repr=False)


@dataclass(frozen=True, slots=True)
class ToolHandoff:
    """End this conversation; its caller owns selection of the next model."""

    reason: BaseException = field(repr=False)


@dataclass(frozen=True, slots=True)
class TextCorrection:
    """Use plain tool feedback, optionally followed by a user repair instruction."""

    user_content: str | None = field(default=None, repr=False)

    def __post_init__(self):
        if self.user_content is None:
            return

        actual_user_content = self.user_content

        require_type(actual_user_content, str)

        if not (self.user_content):
            raise ValueError(f"{self.user_content=} should be nonempty")


@dataclass(frozen=True, slots=True)
class ConversationResult:
    value: object = field(repr=False)
    observation: bytes = field(repr=False)
    endpoint_failures: tuple = field(default=(), repr=False)
    correction_failures: tuple = field(default=(), repr=False)


@dataclass(frozen=True, slots=True)
class ConversationHandoff:
    """An observed decision to yield control, without accepting preparation."""

    reason: BaseException = field(repr=False)
    observation: bytes = field(repr=False)
    endpoint_failures: tuple = field(repr=False)
    correction_failures: tuple = field(repr=False)


class ConversationRetirementFailed(RuntimeError):
    """Retain the operation and every independently observed endpoint failure."""

    # silent-defaults: allow-contract -- Retirement can fail before any model operation fails; cleanup causes remain separate from the possibly empty operation history.
    def __init__(self, failures, *, cause=None, endpoint_failures=(), correction_failures=()):
        super().__init__("Cannot confirm interpreter connection cleanup; retain its endpoints and private failure evidence.")
        self.failures = tuple(failures)
        self.cause = cause
        self.interruption_cause = None
        self.endpoint_failures = tuple(endpoint_failures)
        self.correction_failures = tuple(correction_failures)


def independent_interruption_failure(failure):
    """Identify retained faults beyond the original model-request cancellation.

    Inspect after retirement: the exchange can acquire a late I/O or cleanup
    failure while its original operation settles. Returning None makes no claim
    about scientific effects or their outcome; this observation has no independent
    fault.
    """

    if not isinstance(failure, asyncio.CancelledError):
        return failure

    retained = failure.__cause__

    # This owner can add earlier endpoint/correction history around the original
    # cause. Unwrap that one known carrier, never arbitrary exception graphs.
    cause = retained.cause if type(retained) is ConversationFailed else retained

    if cause is None:
        return None

    if (type(cause) is ChatFailed) and (cause.reason == "request_cancelled") and (cause.interruption_cause is None):
        exchange = cause.cause

        if (
            (type(exchange) is ExchangeFailed) and
            (exchange.primary is failure) and
            (not exchange.cleanup_failures) and
            ((exchange.response_head is None) or is_completion_success(exchange.response_head.status))
        ):
            return None

    return retained


def require_turn_limit(max_turns):
    """Admit the conversation budget before startup acquires model carriers."""

    require_type(max_turns, int)

    if not (0 < max_turns):
        raise ValueError(f"{max_turns=} should be positive")


class ToolConversation:
    """One serial conversation; only a carrier failure permits endpoint fallback.

    dispatch is awaited exactly once for an admitted call, returning ToolReply,
    ToolFinished or ToolHandoff. A handoff ends the conversation normally; its
    caller observes retirement before selecting another model. Only ToolRejected
    requests correction. The caller supplies all
    known endpoint secrets; transcripts are transient and never observations.
    retire() must also be observed after failure or cancellation. It may recheck
    cleanup, but neither run nor scientific effects can restart on this object.
    TextCorrection retains canonical admitted arguments after caller rejection.
    With a user instruction it also permits plain assistant turns to request
    repair. Without one, feedback is a plain tool message only. Invalid or
    unparsed argument text is still erased before continuation. Omitting the
    grant keeps JSON rejection feedback and strict tool-call admission.
    max_corrections adds a separate repair cap; omitting it retains the existing
    total-turn policy. Inspection replies do not count as corrections.
    """

    def __init__(self, endpoints, *, max_turns, secrets, text_correction=None, argument_bytes=None, max_corrections=None, reporting=None):
        from provider_core.diagnostic_reporting import ReportingSettings

        self.reporting = ReportingSettings.load() if reporting is None else reporting
        require_type(endpoints, tuple)

        if not (endpoints):
            raise ValueError(f"{endpoints=} should be nonempty")

        require_turn_limit(max_turns)

        if max_corrections is not None:
            require_turn_limit(max_corrections)

        require_type(secrets, tuple)

        for secret in secrets:
            require_type(secret, str)

        if any((not secret) for secret in secrets):
            empty_secret_indexes = [index for (index, secret) in enumerate(secrets) if not secret]

            raise ValueError(f"{empty_secret_indexes=} should be empty")

        if text_correction is not None:
            require_type(text_correction, TextCorrection)

        if argument_bytes is not None:
            require_type(argument_bytes, int)

            if not (0 < argument_bytes):
                raise ValueError(f"{argument_bytes=} should be positive")

        (self._endpoints, self._max_turns) = (endpoints, max_turns)
        self._argument_bytes = argument_bytes
        self._max_corrections = max_corrections
        self._text_correction = text_correction
        self._secrets = tuple(sorted(set(secrets), key=len, reverse=True))
        self._used = self._retired = False
        self._turns = self._corrections = 0
        self._seen_ids = set()
        self._routes = []
        self._messages = []
        self._tools = []
        self._tools_sha256 = None
        self.last_rejection = None
        self.last_failure = None
        self.endpoint_failures = []

        # One rejection per started turn bounds this private, one-based history.
        self.correction_failures = []

    def redact(self, text):
        """Remove configured keys; this does not classify arbitrary private data."""

        for secret in self._secrets:
            text = text.replace(secret, "[redacted]")

        return text

    @property
    def turns_started(self):
        """Logical turns admitted so far; HTTP retries do not add turns."""

        return self._turns

    @property
    def correction_count(self):
        """Corrections admitted so far, including protocol and argument repairs."""

        return self._corrections

    @property
    def observation(self):
        """Bounded route and turn facts, also available after an unsuccessful run."""

        return self._observation()

    def feedback_context_bytes(self, value, *, messages_suffix):
        """Measure prospective feedback during dispatch, including its admitted call.

        Keep sizing with the transcript owner so escaped tool content, model
        reasoning and call identifiers use the same framing as actual feedback.
        The caller supplies its own request suffix and decides the byte grant.
        """
        identifier = chat_tools.call_id(chat_tools.message_tool_calls(self._messages[-1])[0])
        feedback = chat_tools.tool_message(identifier, _encode(value).decode("ascii"))

        return context_byte_count(
            messages=[*self._messages, feedback, *messages_suffix],
            tools=self._tools,
        )

    def _require_no_secrets(self, context_fragment):
        if type(context_fragment) is str:
            # repo-check: allow-literal-guard-error -- A configured credential matched; neither its value nor the outgoing context may be rendered
            if any((secret in context_fragment) for secret in self._secrets):
                raise ConversationFailed("Cannot continue interpretation: its outgoing context contains a configured credential.")
        elif type(context_fragment) is dict:
            for (key, mapped_value) in context_fragment.items():
                self._require_no_secrets(key)
                self._require_no_secrets(mapped_value)
        elif type(context_fragment) in (tuple, list):
            for sequence_element in context_fragment:
                self._require_no_secrets(sequence_element)

    async def run(self, messages, tools, dispatch):
        if not (self._used is False):
            raise ValueError(f"{self._used=} should be False")

        if not (self._retired is False):
            raise ValueError(f"{self._retired=} should be False")

        self._used = True

        try:
            return await self._conduct_conversation(messages, tools, dispatch)
        except BaseException as failure:
            # Retirement must retain the failed operation even when a later,
            # independent endpoint cleanup also fails.
            self.last_failure = failure

            history = tuple(self.endpoint_failures)
            corrections = tuple(self.correction_failures)

            if type(failure) in (ConversationFailed, ConversationRetirementFailed):
                failure.endpoint_failures = history
                failure.correction_failures = corrections
            elif history or corrections:
                # Keep foreign/scientific exception identity and classification.
                # This owned context retains earlier interpreter failures and the
                # previous explicit cause without pointing back to the primary.
                context = ConversationFailed(
                    "Earlier interpreter failures preceded this operation failure.",
                    cause=failure.__cause__,
                    endpoint_failures=history,
                    correction_failures=corrections,
                )

                raise failure from context

            raise

    async def _conduct_conversation(self, messages, tools, dispatch):
        self._require_no_secrets(messages)
        self._require_no_secrets(tools)

        if self._text_correction is not None:
            self._require_no_secrets(self._text_correction.user_content)

        (self._messages, self._tools) = (
            json.loads(_encode(messages)),
            json.loads(_encode(tools)),
        )

        self._tools_sha256 = hashlib.sha256(_encode(tools)).hexdigest()

        index = 0

        self._route(self._endpoints[index])

        while self._turns < self._max_turns:
            if self._retired:
                raise ConversationFailed(f"{self._retired=} should be False before accepting a decision")

            endpoint = self._endpoints[index]
            self._turns += 1
            self._routes[-1]["turns_started"] += 1

            try:
                message = await endpoint.complete(self._messages, self._tools)
                try:
                    (message, calls) = self._admit_carrier(message)
                except ConversationFailed as rejection:
                    # Only admission of a received reply establishes this cause.
                    # A stop before the exchange can also raise ConversationFailed.
                    raise ChatFailed(
                        "invalid_tool_carrier",
                        "The interpretation service returned an unsupported reply. No tool call from this reply was accepted.",
                        cause=rejection,
                    ) from None
            except (ChatFailed, ConversationFailed) as failure:
                self.last_failure = failure

                # Keep each bounded private observation, including failures
                # before a successful fallback. Public routes contain no body.
                self.endpoint_failures.append((index, failure))

                self._routes[-1]["failure"] = "invalid_tool_carrier"

                if isinstance(failure, ChatFailed):
                    self._routes[-1]["failure"] = failure.reason

                    if failure.response is not None:
                        self._routes[-1]["http_status"] = failure.response.status

                await self._retire_endpoint(index, cause=failure)

                if not ((index + 1) < len(self._endpoints)):
                    raise ConversationFailed(
                        "Cannot continue this conversation: the last configured endpoint failed.",
                        cause=failure,
                    ) from None

                if not (self._turns < self._max_turns):
                    raise ConversationFailed(
                        f"{self._turns=} should be below {self._max_turns=} for another model turn",
                        cause=failure,
                    ) from None

                index += 1

                self._route(self._endpoints[index])
                continue

            self._require_active()
            self._messages.append(message)

            if len(calls) != 1:
                for call in calls:
                    chat_tools.replace_call_arguments(call, "{}")

                self._correct_turn(calls, ToolRejected("Choose exactly one tool per turn; no operations were performed."))
                continue

            call = calls[0]

            try:
                (arguments, canonical_arguments_text) = self._arguments(chat_tools.call_arguments(call))
            except ToolRejected as rejection:
                # Invalid argument text may contain encoded credentials.
                # Keep its call identity and safe correction, not that raw text.
                chat_tools.replace_call_arguments(call, "{}")

                self._correct_turn(calls, rejection)
                continue

            chat_tools.replace_call_arguments(call, canonical_arguments_text)

            try:
                outcome = await dispatch(chat_tools.call_name(call), arguments)
            except ToolRejected as rejection:
                if self._text_correction is None:
                    chat_tools.replace_call_arguments(call, "{}")

                self._correct_turn(calls, rejection)
                continue

            if type(outcome) is ToolFinished:
                # Retirement stops new work, not acceptance from an already
                # admitted dispatch. Its caller still owns scientific settlement.
                return ConversationResult(
                    outcome.value,
                    self._observation(),
                    tuple(self.endpoint_failures),
                    tuple(self.correction_failures)
                )

            self._require_active()

            if type(outcome) is ToolHandoff:
                return ConversationHandoff(
                    outcome.reason,
                    self._observation(),
                    tuple(self.endpoint_failures),
                    tuple(self.correction_failures)
                )

            require_type(outcome, ToolReply)

            self._feedback(chat_tools.call_id(call), outcome.value)

        # silent-defaults: allow-contract -- Absent usable correction text reports exhaustion without choosing another endpoint or input.
        reason = self.last_rejection or "No tool submitted a supported input."

        raise ConversationFailed(
            f"Cannot interpret the request: the {self._max_turns = } turn budget was exhausted. "
            f"{reason = }"
        )

    def _route(self, endpoint):
        # Identity comes from the trusted adapter, not model response fields.
        identity = json.loads(endpoint.identity)

        identity = {
            identity_field: (self.redact(identity_fact) if type(identity_fact) is str else identity_fact)
            for (identity_field, identity_fact) in identity.items()
        }

        self._routes.append({"endpoint": identity, "turns_started": 0})

    def _require_active(self):
        if self._retired:
            raise ConversationFailed(f"{self._retired=} should be False before accepting a decision")

    def _admit_carrier(self, message):
        require_assistant(message)
        canonical = chat_tools.assistant_message()

        for (text_field, assistant_text) in assistant_text_fields(message):
            self._require_no_secrets(assistant_text)
            canonical[text_field] = assistant_text

        calls = chat_tools.message_tool_calls(message)

        if (
            (calls is None) and
            (self._text_correction is not None) and
            (self._text_correction.user_content is not None)
        ):
            return (canonical, [])

        calls = require_tool_calls(calls)
        tool_call_count = len(calls)

        if not (tool_call_count > 0):
            raise ConversationFailed(f"{tool_call_count=} should be positive")

        identifiers = set()
        admitted = []

        for call in calls:
            call_id = read_call_id(call)

            if not re.fullmatch((expected_pattern := r"[!-~]{1,128}"), call_id):
                raise ConversationFailed(f"{reprlib.repr(call_id)=} should match {expected_pattern=}")

            if not ((call_id not in self._seen_ids) and (call_id not in identifiers)):
                raise ConversationFailed(f"{call_id=} should be new in this conversation")

            function_name = read_function_name(call)

            if not re.fullmatch((expected_pattern := r"[A-Za-z0-9_-]{1,64}"), function_name):
                raise ConversationFailed(f"{reprlib.repr(function_name)=} should match {expected_pattern=}")

            function_arguments = read_arguments_text(call)

            identifiers.add(call_id)
            self._require_no_secrets((call_id, function_name))

            admitted.append(chat_tools.function_call(call_id=call_id, name=function_name, arguments=function_arguments))

        chat_tools.attach_tool_calls(canonical, admitted)

        self._seen_ids.update(identifiers)

        return (canonical, admitted)

    def _arguments(self, arguments_text: str) -> tuple[dict, str]:
        try:
            argument_bytes = arguments_text.encode("utf-8")
        except UnicodeError as cause:
            raise ToolRejected("arguments_text should encode as UTF-8") from cause

        argument_byte_count = len(argument_bytes)
        max_argument_bytes = self._argument_bytes

        if (max_argument_bytes is not None) and (argument_byte_count > max_argument_bytes):
            raise ToolRejected(t"{argument_byte_count=} should be at most {max_argument_bytes=}")

        try:
            (arguments, canonical_arguments_text) = chat_tools.decode_arguments(argument_bytes)
        except (ValueError, OverflowError, RecursionError) as cause:
            raise ToolRejected("arguments_text should encode JSON with unique fields and finite numbers") from cause

        require_type(arguments, dict, error_factory=ToolRejected)

        self._require_no_secrets(arguments)

        return (arguments, canonical_arguments_text)

    def _feedback(self, identifier, tool_feedback):
        from provider_core.model_feedback import feedback_document

        tool_feedback = feedback_document(tool_feedback)
        self._require_no_secrets(tool_feedback)
        self._messages.append(chat_tools.tool_message(identifier, _encode(tool_feedback).decode("ascii")))

    def correction_text(self, rejection):
        """Project the same retained rejection for feedback and later history."""
        from provider_core.diagnostic_reporting import admit_diagnostic

        captured, _ = admit_diagnostic(rejection.retained_diagnostic(), reporting=self.reporting, diagnostic_secrets=self._secrets)
        origins = rejection.input_origins
        return render(captured, allowed=self.reporting.diagnostic_categories.model_categories, origins=origins)

    def _correct_turn(self, calls, rejection):
        reason = self.correction_text(rejection)

        self._require_no_secrets(reason)
        self.last_rejection = reason

        self._corrections += 1

        self.correction_failures.append((self._turns, rejection.retained_diagnostic()))

        if (self._max_corrections is not None) and (self._corrections >= self._max_corrections):
            raise ConversationFailed(f"Cannot interpret the request: the {self._max_corrections = } correction budget was exhausted.")

        content = reason

        if self._text_correction is None:
            content = _encode({"rejected": reason}).decode("ascii")

        for call in calls:
            self._messages.append(chat_tools.tool_message(chat_tools.call_id(call), content))

        if (self._text_correction is not None) and (self._text_correction.user_content is not None):
            self._messages.append(chat_tools.user_message(self._text_correction.user_content))

    def _observation(self):
        return _encode(
            {
                "tools_sha256": self._tools_sha256,
                "turn_limit": self._max_turns,
                "turns_started": self._turns,
                "corrections": self._corrections,
                "routes": self._routes,
            }
        )

    async def _retire_endpoint(self, index, *, cause=None):
        endpoint = self._endpoints[index]

        try:
            await endpoint.retire()

            if not (endpoint.retirement_confirmed):
                raise RuntimeError(f"{endpoint.retirement_confirmed=} should be True")
        except (Exception, asyncio.CancelledError) as cleanup:
            failure = ConversationRetirementFailed(
                ((index, cleanup),),
                cause=cause,
                endpoint_failures=self.endpoint_failures,
                correction_failures=self.correction_failures,
            )

            if isinstance(cleanup, asyncio.CancelledError):
                failure.interruption_cause = cleanup.__cause__

                raise cleanup from failure

            raise failure from None

    async def retire(self):
        self._retired = True

        primary = self.last_failure
        failures = []
        interruption = None

        for index in range(len(self._endpoints)):
            try:
                await self._retire_endpoint(index)
            except ConversationRetirementFailed as failure:
                failures.extend(failure.failures)
            except asyncio.CancelledError as cause:
                failures.append((index, cause))

                if interruption is None:
                    interruption = cause

        if failures:
            failure = ConversationRetirementFailed(
                failures,
                cause=primary,
                endpoint_failures=self.endpoint_failures,
                correction_failures=self.correction_failures,
            )

            self.last_failure = failure

            if not (interruption is None):
                failure.interruption_cause = interruption.__cause__

                raise interruption from failure

            raise failure from None
