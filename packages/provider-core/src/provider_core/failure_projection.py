"""Protected projections for exact core-owned failures, without graph traversal.

Ports the core branches of nmrnet-repro37cf6a15cdd58de7bd2ec0a02b33442a2c14f032,
nmrnet_provider/process_reports.py::_owned_relationships/_safe_owner_details
(SHA-256 ee13ebc042ba407d957608477f3343a084cc7ce0143f84ed6971371468e25f7b).
The consumer still owns standard cause/context/groups, cycle and display bounds,
credential redaction and its recipient policy. Returned facts are PROTECTED and
unredacted; borrowed exceptions may contain secrets or private data. This module
never renders raw response bodies, arbitrary exception text or scientific output.
"""

from provider_core.container_guard import require_container

require_container()

import builtins
import sys
import time
from types import ModuleType

from provider_core.validation.upstream.http import read_visible_ascii_header
from provider_core.diagnostic_text import OperatorNote


def _owner(value):
    """Match an exact declared owner without importing its optional runtime.

    An existing error already loaded its defining module. Resolve that live
    identity on each visit so later API imports work without stale aliases.
    """
    kind = type(value)
    module_name = type.__getattribute__(kind, "__module__")
    class_name = type.__getattribute__(kind, "__name__")

    if (type(module_name) is not str) or (type(class_name) is not str):
        return None

    module = sys.modules.get(module_name)

    if type(module) is not ModuleType:
        return None

    if ModuleType.__getattribute__(module, "__dict__").get(class_name) is not kind:
        return None

    return module_name + "." + class_name


def current_model_report(error):
    """Only a direct SDK interpreter outcome can lend its selected report."""
    if (
        (_owner(error) == "provider_core.interpreter.InterpretationFailed") and
        (_owner(error.final_failure) == "provider_core.interpreter.ModelReportedInterpretationProblem")
    ):
        return error.final_failure

    return None


def job_summary(error: object, provider_summary: str) -> str:
    """Return standalone text. AnalysisFailure selects its own summary before capture."""

    return select_job_summary(error, provider_summary)[0]


def select_job_summary(
    error: object,
    provider_summary: str,
    *,
    service_context: str | None = None,
) -> tuple[str, bool]:
    """Select the summary and whether it already explains the primary failure."""
    current = error
    seen = set()

    while isinstance(current, BaseException) and (id(current) not in seen):
        if _owner(current) == "provider_core.interpreter.InterpretationFailed":
            if not current.job_advice:
                break

            if (service_context is None) and (current is not error):
                service_context = provider_summary

            if service_context:
                return (f"{current.job_advice} {service_context}", True)

            return (current.job_advice, True)

        seen.add(id(current))
        current = BaseException.__cause__.__get__(current)

    return (provider_summary, False)


def _diagnostic_request_id(headers):
    """Apply the local display cap without admitting a service reply or effect."""

    max_diagnostic_id_bytes = 128

    return read_visible_ascii_header(headers, header_name=b"x-request-id", max_value_bytes=max_diagnostic_id_bytes)


def owned_relationships(error):
    """Yield labelled original owner references, including absent/repeated causes.

    Unknown types and subclasses expose nothing. The caller decides how to walk,
    redact and bound this protected graph; ordinary Python chaining is not copied.
    """
    kind = _owner(error)

    from provider_core.process_wire import decoded_error_evidence

    remote = decoded_error_evidence(error)

    if (remote is not None) and (remote.diagnostic is not None):
        yield ("retained process diagnostic", remote.diagnostic)

    if kind == "provider_core.conversation_errors.ToolRejected":
        yield ("retained rejection diagnostic", error.error)

    if kind == "provider_core.payload.PayloadRejected":
        retained = error._captured_diagnostic

        yield ("retained rejection diagnostic", error._diagnostic if retained is None else retained)

    if kind == "provider_core.interpreter.InterpretationFailed":
        # Capture the final visit first so earlier retry history cannot crowd
        # its outcome out of a bounded diagnostic. Keep every original edge.
        for (visit, cause) in sorted(error.failures, key=lambda pair: pair[1] is not error.final_failure):
            yield (f"interpreter model {visit = } failure", cause)

        for (visit, turn, cause) in error.correction_failures:
            yield (f"interpreter model {visit = } turn {turn = } correction failure", cause)

    if kind == "provider_core.conversation.ConversationRetirementFailed":
        for (endpoint_index, cause) in error.failures:
            yield (f"interpreter endpoint {endpoint_index = } cleanup", cause)

    if kind in (
        "provider_core.conversation_errors.ConversationFailed",
        "provider_core.conversation.ConversationRetirementFailed",
    ):
        for (endpoint_index, cause) in error.endpoint_failures:
            yield (f"interpreter endpoint {endpoint_index = } failure", cause)

        for (turn_index, cause) in error.correction_failures:
            yield (f"interpreter turn {turn_index = } correction failure", cause)

    if kind in (
        "provider_core.validation.upstream.nmr.v1.credential.CredentialRejected",
        "provider_core.analysis.ObservedWorkerCrash",
        "provider_core.api_errors.ApiFailure",
        "provider_core.controller.ControllerFailed",
        "provider_core.execution.ExecutionFailed",
        "provider_core.execution.ObservationGapExpired",
        "provider_core.execution.ConditionRecoveryExpired",
        "provider_core.starting.StartFailed",
        "provider_core.chat_errors.ChatFailed",
        "provider_core.upload_file.UploadFailed",
        "provider_core.upload_workspace.UploadWorkspaceExpired",
        "provider_core.upload_workspace.UploadWorkspaceExpiryFailed",
        "provider_core.uploads.UploadRecoveryExhausted",
        "provider_core.upload_file.UploadInputRejected",
        "provider_core.upload_file.UploadFileReadFailed",
        "provider_core.conversation_errors.ConversationFailed",
        "provider_core.interpreter.InterpretationFailed",
        "provider_core.interpreter.InterpretationInputRejected",
        "provider_core.conversation.ConversationRetirementFailed",
        "provider_core.delivery_client.DeliveryUnavailable",
        "provider_core.delivery_store.DeliveryStorageFailed",
        "provider_core.delivery_worker.DeliveryWorkerFailed",
        "provider_core.startup_file.StartupFileRejected",
        "provider_core.api_config.ApiConfigurationRejected",
        "provider_core.delivery_config.DeliveryConfigurationRejected",
    ):
        yield ("owned cause", error.cause)

    if kind in (
        "provider_core.controller.ControllerFailed",
        "provider_core.execution.ExecutionFailed",
        "provider_core.transport_errors.ExchangeFailed",
        "provider_core.upload_file.UploadFailed",
        "provider_core.upload_workspace.UploadWorkspaceExpired",
        "provider_core.upload_workspace.UploadWorkspaceExpiryFailed",
        "provider_core.uploads.UploadRecoveryExhausted",
        "provider_core.upload_file.UploadInputRejected",
        "provider_core.upload_file.UploadFileReadFailed",
        "provider_core.delivery_worker.DeliveryWorkerFailed",
        "provider_core.startup_file.StartupFileRejected",
    ):
        for cause in error.cleanup_failures:
            yield ("independent cleanup", cause)

    if kind in (
        "provider_core.conversation.ConversationRetirementFailed",
        "provider_core.chat_errors.ChatFailed",
        "provider_core.execution.ExecutionFailed",
        "provider_core.controller.ControllerFailed",
    ):
        yield ("interruption cause", error.interruption_cause)

    if kind == "provider_core.execution.ExecutionFailed":
        yield ("local delivery failure", error.delivery_failure)

        if error.delivery_diagnostic_failure is not None:
            yield ("delivery retry diagnostic", error.delivery_diagnostic_failure)

        yield ("handoff interruption", error.handoff_interruption)
        yield ("analysis operation interruption", error.operation_interruption)
        yield ("first condition failure", error.condition_failure)
        yield ("latest condition failure", error.latest_condition_failure)

    if kind == "provider_core.starting.StartFailed":
        for cause in error.settlement_failures:
            yield ("independent settlement", cause)

    if kind in (
        "provider_core.execution.ExecutionFailed",
        "provider_core.starting.StartFailed",
        "provider_core.delivery_worker.DeliveryWorkerFailed",
    ):
        yield ("API failure", error.api_failure)

    if kind == "provider_core.transport_errors.ExchangeFailed":
        yield ("transport primary", error.primary)
        yield ("transport interruption", error.interruption)

        if error.child_failure is not None:
            yield ("model HTTP child evidence", error.child_failure)

        if error.caller_interruption is not None:
            yield ("transport caller interruption", error.caller_interruption)

        if (
            (_owner(error.network_io) == "provider_core.network.NetworkIOObservation") and
            (
                error.network_io.error is not None
            )
        ):
            yield ("network I/O error", error.network_io.error)

            if error.network_io.cause is not None:
                yield ("network I/O original cause", error.network_io.cause)
            elif error.network_io.context is not None:
                yield ("network I/O original context", error.network_io.context)

    if kind in (
        "provider_core.upload_file.UploadFailed",
        "provider_core.upload_file.UploadInputRejected",
        "provider_core.uploads.UploadRecoveryExhausted",
        "provider_core.upload_workspace.UploadWorkspaceExpired",
        "provider_core.upload_workspace.UploadWorkspaceExpiryFailed",
    ):
        yield ("acquisition interruption", error.interruption)

    if kind == "provider_core.upload_file.UploadFileReadFailed":
        yield ("source reader interruption", error.interruption)


def owned_details(error, *, include_message=True):
    """Return fresh scalar facts for protected, redacted consumer reporting.

    Only exact reviewed owner types may provide text/fields. Received metadata
    says nothing about durable acceptance; transport correlation keeps its own
    header admission. Redaction and display truncation remain with the consumer.
    """
    kind = type(error)

    if kind in (UnicodeDecodeError, UnicodeEncodeError):
        # Codec names and reason text are constructor-controlled foreign data.
        # The enclosing reader owns its reviewed codec/operation explanation.
        return {"start": error.start, "end": error.end}

    if (isinstance(error, OSError)) and (kind in vars(builtins).values()):
        # Native errno is useful independently of source-bearing strerror/path
        # arguments. Unknown subclasses cannot supply properties to this owner.
        return {"errno": error.errno} if type(error.errno) is int else {}

    kind = _owner(error)

    if kind == "provider_core.scientific_call.ExecutionStopGraceExpired":
        # diagnostic-flow: allow-message-field-stringification -- Exact execution-owner prose accompanies its retained operation and timing facts only in protected operator evidence; proof=packages/provider-core/tests/unit/normative/test_failure_projection.py::CoreFailureProjectionTests.test_execution_stop_grace_retains_operation_and_allowances
        return {
            "message": str(error),
            "operation_id": error.operation.operation_id,
            "execution_stop_request_seconds": error.execution_stop_request_seconds,
            "execution_stop_grace_seconds": error.execution_stop_grace_seconds,
        }

    if kind == "provider_core.analysis.AnalysisOutcomeUnresolved":
        return {"message": "No publishable analysis outcome was established; retain this Attempt."}

    if kind not in (
        "provider_core.validation.upstream.nmr.v1.credential.CredentialRejected",
        "provider_core.analysis.ObservedWorkerCrash",
        "provider_core.scientific_call.AdmissionRejected",
        "provider_core.api_errors.ApiFailure",
        "provider_core.controller.ControllerFailed",
        "provider_core.controller.ControllerRefused",
        "provider_core.execution.ExecutionFailed",
        "provider_core.execution.ExecutionRefused",
        "provider_core.execution.ExecutionStopped",
        "provider_core.execution.ExecutionStopRequested",
        "provider_core.execution.ObservationGapExpired",
        "provider_core.execution.ConditionRecoveryExpired",
        "provider_core.ownership.OwnershipRefused",
        "provider_core.ownership.LiveCapacityFull",
        "provider_core.lifetime.LifetimeRefused",
        "provider_core.starting.StartFailed",
        "provider_core.starting.StartRefused",
        "provider_core.chat_errors.ChatFailed",
        "provider_core.conversation_errors.ConversationFailed",
        "provider_core.interpreter.InterpretationFailed",
        "provider_core.interpreter.InterpretationInputRejected",
        "provider_core.conversation.ConversationRetirementFailed",
        "provider_core.conversation_errors.ToolRejected",
        "provider_core.upload_file.UploadFailed",
        "provider_core.upload_workspace.UploadWorkspaceExpired",
        "provider_core.upload_workspace.UploadWorkspaceExpiryFailed",
        "provider_core.uploads.UploadRecoveryExhausted",
        "provider_core.upload_file.UploadInputRejected",
        "provider_core.upload_file.UploadFileReadFailed",
        "provider_core.transport_errors.ExchangeFailed",
        "provider_core.runner_protocol.LifecycleRejected",
        "provider_core.decoded_body.DecodedBodyRejected",
        "provider_core.runner_protocol.RetirementUnconfirmed",
        "provider_core.delivery_client.DeliveryRejected",
        "provider_core.delivery_ipc.DeliveryRequestRejected",
        "provider_core.delivery_client.DeliveryUnavailable",
        "provider_core.delivery_store.DeliveryConflict",
        "provider_core.delivery_store.DeliveryFull",
        "provider_core.delivery_store.DeliveryInventoryUnavailable",
        "provider_core.delivery_store.DeliveryStorageFailed",
        "provider_core.delivery_worker.DeliveryWorkerFailed",
        "provider_core.startup_file.StartupFileRejected",
        "provider_core.api_config.ApiConfigurationRejected",
        "provider_core.delivery_config.DeliveryConfigurationRejected",
        "provider_core.deployment_errors.BindingDefinitionRejected",
        "provider_core.deployment_errors.RouteProjectionRejected",
    ):
        return {}

    # Shared snapshots already own classified prose. Their scalar projection
    # must not stringify an old unreviewed message merely to discard it later.
    # diagnostic-flow: allow-message-field-stringification -- The closed exact-owner registry supplies protected legacy operator prose; source-bound shared capture explicitly disables it; proof=packages/provider-core/tests/unit/normative/test_failure_projection.py::CoreFailureProjectionTests.test_reviewed_owner_message_is_separate_from_unreviewed_cause_text
    details = {"message": str(error)} if include_message else {}

    if kind == "provider_core.scientific_call.AdmissionRejected":
        details["admission_code"] = error.refusal.code.value

    if kind == "provider_core.decoded_body.DecodedBodyRejected":
        details["reason"] = error.reason

    if kind == "provider_core.interpreter.InterpretationFailed":
        # Preserve allocation facts from the owner without inventing a causal
        # role for generic group edges or copying unreviewed endpoint prose.
        details["failed_model_visits"] = tuple(visit for (visit, _) in error.failures)

        details["correction_locations"] = tuple((visit, turn) for (visit, turn, _) in error.correction_failures)

    if kind == "provider_core.analysis.ObservedWorkerCrash":
        details.update(
            {
                "phase": error.phase,
                "returncode": error.native_exit.returncode,
                "worker_role": error.native_exit.role,
                "worker_generation": error.native_exit.generation,
                "worker_operation": error.native_exit.operation,
            }
        )

    if kind == "provider_core.delivery_client.DeliveryUnavailable":
        details["status"] = error.status

    if kind == "provider_core.delivery_worker.DeliveryWorkerFailed":
        details["api_receipt_received"] = error.api_receipt_received

    if kind == "provider_core.runner_protocol.LifecycleRejected":
        if error.returncode is not None:
            details["returncode"] = error.returncode

        if error.scratch_released is not None:
            details["scratch_released"] = error.scratch_released

    if kind == "provider_core.api_errors.ApiFailure":
        details.update(
            operation=error.operation,
            status=error.status,
            request_id=error.request_id,
            problem_code=error.problem_code,
            issuance_may_have_committed=error.issuance_may_have_committed,
            attempt_mutation_may_have_committed=error.attempt_mutation_may_have_committed,
        )

    if (
        (kind == "provider_core.execution.ExecutionFailed") and
        (
            _owner(error.attempt) == "provider_core.attempt_record.AcknowledgedAttempt"
        )
    ):
        details.update(
            job_ref=error.attempt.admission.job_ref,
            execution_attempt_ref=error.attempt.admission.execution_attempt_ref,
            delivery_acceptance_received=(error.delivery_acceptance is not None),
        )

    if kind == "provider_core.execution.ObservationGapExpired":
        details.update(
            gap_seconds=error.gap_seconds,
            read_started=error.read_started,
            observation_pending=error.observation_pending,
        )

    if kind == "provider_core.execution.ConditionRecoveryExpired":
        details.update(window_seconds=error.window_seconds, phase=error.phase, condition_code=error.condition_code)

    if kind == "provider_core.execution.ExecutionFailed":
        # Historical failure age is not a live claim or worker-readiness check.
        details["failure_age_seconds"] = time.monotonic() - error.observed_at

        details["outcome_in_memory"] = (error.outcome is not None)
        details["condition_receipt_received"] = (error.condition_receipt is not None)

    if kind in (
        "provider_core.upload_file.UploadFailed",
        "provider_core.upload_file.UploadInputRejected",
        "provider_core.uploads.UploadRecoveryExhausted",
        "provider_core.upload_workspace.UploadWorkspaceExpired",
        "provider_core.upload_workspace.UploadWorkspaceExpiryFailed",
    ):
        details["grant_issued"] = error.grant_issued

        if type(error.reason) is OperatorNote:
            # Only explicitly reviewed literal context, never an arbitrary
            # grant URL or the old unclassified reason string, survives capture.
            details["reason"] = str(error.reason)

        if error.response is not None:
            details.update(status=error.response.status, request_id=_diagnostic_request_id(error.response.headers))

    if kind == "provider_core.chat_errors.ChatFailed":
        from provider_core.adapters.chat_completions.diagnostics import endpoint_error_fields

        details["reason"] = error.reason

        if error.endpoint_error is not None:
            details["endpoint_error_unverified"] = True

            for (name, diagnostic_text) in endpoint_error_fields(error.endpoint_error):
                details["endpoint_error_" + name] = diagnostic_text

        head = error.response

        if (head is None) and (_owner(error.cause) == "provider_core.transport_errors.ExchangeFailed"):
            head = error.cause.response_head

        if head is not None:
            details.update(status=head.status, request_id=_diagnostic_request_id(head.headers))

    if (
        (kind == "provider_core.transport_errors.ExchangeFailed") and
        (
            _owner(error.network_io) == "provider_core.network.NetworkIOObservation"
        )
    ):
        details["network_io_stage"] = error.network_io.stage
        details["network_io_eof"] = error.network_io.eof
        details["network_io_deadline_cancelled"] = error.network_io.deadline_cancelled

    if (kind == "provider_core.transport_errors.ExchangeFailed") and (error.response_head is not None):
        details.update(
            status=error.response_head.status,
            request_id=_diagnostic_request_id(error.response_head.headers)
        )

    if (kind == "provider_core.transport_errors.ExchangeFailed") and (error.proxy_connect_status is not None):
        details["proxy_connect_status"] = error.proxy_connect_status

    if (
        (kind == "provider_core.transport_errors.ExchangeFailed") and
        (
            _owner(error.process) == "provider_core.chat_process.ChatProcessResult"
        )
    ):
        # silent-defaults: allow-contract -- No sent signal has no last-signal identity; retain that absence alongside its zero count.
        details.update(
            model_http_pid=error.process.pid,
            model_http_returncode=error.process.returncode,
            model_http_signals_sent=len(error.process.signals_sent),
            model_http_last_signal=error.process.signals_sent[-1] if error.process.signals_sent else None,
        )

    if kind == "provider_core.starting.StartFailed":
        details["acknowledgement_received"] = (error.acknowledgement is not None)

        if error.acknowledgement is not None:
            details["observed_attempt_state"] = error.acknowledgement.admission.state

    return details
