"""Emit safe delivery notices through one ordinary Docker-backed stream handler.

Plain handler precedent: magnet-deploy0619d9ffd92a4326758b442c532aa09496161098,
magnet_provider/provider_process.py::_configure_process_logging, lines718-742.
The deployment owns bounded Docker non-blocking logging. Python cannot detect
Docker's full-buffer drops and does not promise diagnostic durability:
https://docs.docker.com/engine/logging/configure/#configure-the-delivery-mode-of-log-messages-from-container-to-log-driver
No whole-record PIPE_BUF gate, fd-mode changes or background queue belongs here.
"""

from provider_core.container_guard import require_container

require_container()

import logging
import sys

from nmr_diagnostics import Sensitivity

from provider_core.diagnostics import failure_evidence_json, operator_redactor
from provider_core.diagnostic_text import namespace_logging_threshold
from provider_core.diagnostic_reporting import ReportingSettings
from provider_core.type_requirements import require_type


class _DeliveryStreamHandler(logging.StreamHandler):
    """Retain output failure instead of logging's recursive stderr traceback."""

    last_failure = None

    def handleError(self, record):
        self.last_failure = sys.exception()


class DeliveryNotices:
    """Project one service's captured policy, independent of its providers' Jobs.

    Event extensions require EXTERNAL permission until their meaning is reviewed.
    Output is redacted before the existing encoder's 64 KiB record bound; a
    refusal changes diagnostic health, never queue or publication ownership.
    """

    def __init__(self, stream, *, secrets, reporting):
        self.secrets = tuple(secrets)
        self.redact = operator_redactor(secrets=self.secrets)
        self.handler = _DeliveryStreamHandler(stream)

        self.handler.setFormatter(logging.Formatter("%(message)s"))
        self.logger = None

        (self.output_failures, self.latest_failure) = (0, None)

        self.configure_reporting(reporting)

    def _failed(self, failure, facts, output_failure):
        self.output_failures += 1
        self.latest_failure = (failure, facts, output_failure)

    def configure_reporting(self, reporting):
        """Replace severity and disclosure together on the service loop."""
        require_type(reporting, ReportingSettings)

        # This isolated Logger is outside logging's global registry, whose
        # setLevel cache invalidation therefore cannot refresh it on reload.
        levels = logging.getLevelNamesMapping()

        threshold = namespace_logging_threshold(
            "provider_core.delivery",
            levels[reporting.logging_level_name],
            tuple(
                (namespace, levels[level])
                for (namespace, level) in reporting.logging_namespaces
            ),
        )

        logger = logging.Logger("provider_core.delivery", max(1, threshold))

        logger.propagate = False

        logger.addHandler(self.handler)

        if self.logger is not None:
            self.logger.removeHandler(self.handler)

        self.logger = logger
        self.reporting = reporting

    def __call__(self, failure, facts, *, severity=None):
        # All callers emit on the service loop; StreamHandler owns serialized
        # writes. Serialization/output failure affects diagnostics, never the
        # API receipt, queue transaction or another publication decision.
        try:
            event_fields = {}
            allowed = self.reporting.diagnostic_categories.operator_categories

            for (fact_name, fact_value) in facts.items():
                if fact_name in {"event", "operation", "reporting_policy", "retirement_confirmed"}:
                    category = Sensitivity.PUBLIC
                elif fact_name in {"job_ref", "execution_attempt_ref", "source_ref", "upload_ref", "body_sha256"}:
                    category = Sensitivity.INPUT
                elif fact_name in {
                    "api_origin",
                    "provider_ref",
                    "binding_count",
                    "count",
                    "failure_type",
                    "publication_wait_seconds",
                    "api_receipt_received",
                    "alert_after_seconds",
                    "retry_seconds",
                    "replayed",
                    "recovered",
                    "socket_path",
                    "durable_enqueue_confirmed",
                }:
                    category = Sensitivity.OPERATOR
                else:
                    # Unknown extensions have no reviewed operational meaning.
                    category = Sensitivity.EXTERNAL

                if category not in allowed:
                    continue

                if type(fact_value) not in (str, bool, int, float, type(None)):
                    raise TypeError("Cannot log delivery notice: event facts must be scalar values.")

                event_fields[fact_name] = self.redact(fact_value) if type(fact_value) is str else fact_value

            if failure is not None:
                event_fields["failure"] = failure

            encoded = failure_evidence_json(
                event_fields,
                secrets=self.secrets,
                maximum_bytes=65536,
                reporting=self.reporting,
            )

            self.handler.last_failure = None

            # Source-admission failures use ERROR; ordinary delivery failures
            # retain their established WARNING severity.
            if severity is None:
                severity = logging.WARNING if failure is not None else logging.INFO

            self.logger.log(severity, "%s", encoded.decode("utf-8"))

            if self.handler.last_failure is not None:
                self._failed(failure, facts, self.handler.last_failure)
        except Exception as output_failure:
            self._failed(failure, facts, output_failure)

    def status(self):
        """Observed local output errors; zero does not establish retained logs."""
        failure_type = failure_errno = failed_event = None

        if self.latest_failure is not None:
            (_, facts, error) = self.latest_failure
            failure_type = type(error).__name__[:128]

            if isinstance(error, OSError) and (type(error.errno) is int):
                failure_errno = error.errno

            if type(facts.get("event")) is str:
                failed_event = self.redact(facts["event"])[:128]

        return {
            "output_failures": self.output_failures,
            "last_failure_type": failure_type,
            "last_failure_errno": failure_errno,
            "last_failed_event": failed_event,
        }

    def close(self):
        """Release this handler without closing the process-owned stderr stream."""
        self.logger.removeHandler(self.handler)
        self.handler.close()
