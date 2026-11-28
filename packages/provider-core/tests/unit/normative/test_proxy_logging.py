"""Proxy logs expose original failures while the formatter scrubs credentials."""

import io
import logging
import unittest
import os
from unittest.mock import MagicMock, patch

from provider_core import bound_http_proxy
from provider_core.diagnostic_text import CredentialRedactingFormatter, OperatorNote
from tests.fakes.proxy_logs import capture_proxy_logs


class ProxyLoggingTests(unittest.TestCase):
    def test_foreign_exception_properties_are_not_executed(self):
        class ForeignFailure(Exception):
            @property
            def args(self):
                raise AssertionError("Foreign property executed")

        failure = ForeignFailure("PRIVATE-NATIVE-PROSE")
        record = logging.LogRecord("provider_core.proxy", logging.ERROR, __file__, 1, "Forwarding failed", (), (type(failure), failure, None))
        rendered = CredentialRedactingFormatter("%(message)s").format(record)
        self.assertIn("ForeignFailure", rendered)
        self.assertNotIn("PRIVATE-NATIVE-PROSE", rendered)

    def test_formatter_withholds_native_prose_and_bounds_approved_output(self):
        failure = RuntimeError("PRIVATE-NATIVE-PROSE")
        failure.__notes__ = None
        record = logging.LogRecord("provider_core.proxy", logging.ERROR, __file__, 1, "Proxy forwarding failed", (), (RuntimeError, failure, None))
        formatter = CredentialRedactingFormatter("%(message)s")
        record.exc_text = "PRIVATE-CACHED-TRACEBACK"
        rendered = formatter.format(record)
        self.assertIn("Proxy forwarding failed", rendered)
        self.assertIn("RuntimeError", rendered)
        self.assertNotIn("PRIVATE-NATIVE-PROSE", rendered)
        self.assertNotIn("PRIVATE-CACHED-TRACEBACK", rendered)
        self.assertEqual("PRIVATE-CACHED-TRACEBACK", record.exc_text)
        self.assertIs(failure, record.exc_info[1])
        failure.__notes__ = [OperatorNote("x" * 20000 + " token=PRIVATE-CREDENTIAL")]
        record.exc_text = None
        rendered = formatter.format(record)
        self.assertIn("diagnostic details omitted", rendered)
        self.assertNotIn("PRIVATE-CREDENTIAL", rendered)
        self.assertLessEqual(len(rendered), 16416)

    def _formatted_failure(self):
        cause = OSError(32, "Broken pipe; Bearer credential-in-cause")
        failure = RuntimeError("Forwarding stopped; api_key=credential-in-message")
        failure.__cause__ = cause

        failure.add_note(OperatorNote("upstream-to-client: write 24 bytes; token=credential-in-note"))
        failure.add_note("PRIVATE_UNREVIEWED_NOTE")

        record = logging.LogRecord(
            "provider_core.proxy",
            logging.ERROR,
            __file__,
            1,
            "Operation failed; password=%s",
            ("credential-in-argument",),
            (type(failure), failure, failure.__traceback__),
        )

        formatted = CredentialRedactingFormatter("%(message)s").format(record)

        return (formatted, record, failure, cause)

    def test_formatter_preserves_facts_record_and_exception(self):
        (formatted, record, failure, cause) = self._formatted_failure()

        for fact in ("Broken pipe", "Errno 32", "RuntimeError", "upstream-to-client", "write 24 bytes"):
            self.assertIn(fact, formatted)

        self.assertIs(record.exc_info[1], failure)
        self.assertIs(failure.__cause__, cause)
        self.assertIn("credential-in-message", str(failure))
        self.assertIn("credential-in-note", failure.__notes__[0])
        self.assertEqual(record.args, ("credential-in-argument",))
        self.assertNotIn("PRIVATE_UNREVIEWED_NOTE", formatted)

    @unittest.skipIf(os.environ.get("PRIVACY_TESTS", "1") == "0", "Privacy tests disabled")
    def test_formatter_scrubs_credentials_from_output(self):
        (formatted, _record, _failure, _cause) = self._formatted_failure()

        for secret in ("credential-in-cause", "credential-in-message", "credential-in-note", "credential-in-argument"):
            self.assertNotIn(secret, formatted)

    def test_relay_logs_direction_and_operation_on_the_original_native_failure(self):
        """Never infer HTTP success or zero delivery from a failed socket write."""

        for upstream in (False, True):
            for operation in ("read", "write", "half-close"):
                with self.subTest(upstream=upstream, operation=operation):
                    (left, right) = (MagicMock(), MagicMock())

                    if upstream:
                        (source, destination) = (right, left)
                        direction = "upstream-to-client"
                    else:
                        (source, destination) = (left, right)
                        direction = "client-to-upstream"

                    original = BrokenPipeError(32, "Broken pipe")
                    source.recv.return_value = b"x" * 24

                    if operation == "read":
                        source.recv.side_effect = original
                    elif operation == "write":
                        destination.sendall.side_effect = original
                    else:
                        source.recv.return_value = b""
                        destination.shutdown.side_effect = original

                    output = io.StringIO()

                    with patch.object(bound_http_proxy.select, "select", return_value=([source], [], [])):
                        try:
                            bound_http_proxy.relay(left, right)
                        except BrokenPipeError as observed:
                            self.assertIs(observed, original)

                            with capture_proxy_logs(output):
                                bound_http_proxy.log_failure("Proxy forwarding", observed)
                        else:
                            self.fail("The native socket failure must propagate")

                    for fact in (direction, operation, "BrokenPipeError", "Broken pipe", "relay"):
                        self.assertIn(fact, output.getvalue())

                    if operation == "write":
                        self.assertRegex(output.getvalue(), r"\bwrite\b[^\n]*\b24\b")
                        self.assertIn("may be partial", output.getvalue())

    def test_worker_failure_keeps_traceback_and_original_reason(self):
        output = io.StringIO()
        failure = RuntimeError("worker could not start")

        with capture_proxy_logs(output):
            try:
                raise failure
            except RuntimeError:
                bound_http_proxy.ProxyServer.handle_error(None, None, None)

        self.assertIn("Proxy worker", output.getvalue())
        self.assertIn("RuntimeError", output.getvalue())
        self.assertNotIn("worker could not start", output.getvalue())
        self.assertIn("test_worker_failure", output.getvalue())
