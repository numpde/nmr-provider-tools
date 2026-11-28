"""Core operator output preserves owned causes without provider/scientific imports."""

import errno
import json
import os
import sqlite3
import unittest
from contextlib import closing
from contextlib import redirect_stderr

from provider_core.api_errors import ApiFailure
from provider_core.delivery_worker import DeliveryWorkerFailed
from provider_core.delivery_store import DeliveryStorageFailed
from provider_core.diagnostics import failure_evidence, write_stderr
from provider_core.transport import HttpResponse


class DeliveryDiagnosticsTests(unittest.TestCase):
    def test_system_exit_numeric_facts_remain_exact_without_status_interpretation(self):
        for code in (None, 0, 7, -1, -(2 ** 63), 2 ** 63 - 1, True, False):
            with self.subTest(code=code):
                failure = SystemExit(code)
                report = json.loads(json.dumps(failure_evidence(failure, secrets=())))

                self.assertEqual(report["system_exit_code"], code)
                self.assertIs(type(report["system_exit_code"]), type(code))
                self.assertNotIn("system_exit_code_omitted", report)
                self.assertIs(failure.code, code)

    def _non_numeric_exit_reports(self):
        class PrivateCode:
            def __str__(self):
                raise AssertionError("Private code must not be rendered")

            def __int__(self):
                raise AssertionError("Private code must not be interpreted")

        class PrivateInteger(int):
            def __int__(self):
                raise AssertionError("Private integer must not be interpreted")

        for code in ("PRIVATE credential", PrivateCode(), PrivateInteger(7), 1 << 20000, -(2 ** 63) - 1):
            failure = SystemExit(code)
            rendered = json.dumps(failure_evidence(failure, secrets=()))
            report = json.loads(rendered)

            yield (failure, code, report, rendered)

    def test_system_exit_unbounded_codes_and_objects_are_not_converted(self):
        for (failure, code, report, _rendered) in self._non_numeric_exit_reports():
            self.assertTrue(report["system_exit_code_omitted"])
            self.assertNotIn("system_exit_code", report)
            self.assertIs(failure.code, code)

    @unittest.skipIf(os.environ.get("PRIVACY_TESTS", "1") == "0", "Privacy tests disabled")
    def test_system_exit_diagnostics_omit_string_content(self):
        for (_failure, _code, _report, rendered) in self._non_numeric_exit_reports():
            self.assertNotIn("PRIVATE", rendered)

    def test_system_exit_subclass_code_is_not_inspected(self):
        class PrivateExit(SystemExit):
            @property
            def code(self):
                raise AssertionError("Subclass code must not be inspected")

        report = failure_evidence(PrivateExit(7), secrets=())

        self.assertEqual(report["exception_type"], "PrivateExit")
        self.assertNotIn("system_exit_code", report)

    def _sqlite_failure_report(self):
        with closing(sqlite3.connect(":memory:")) as database:
            try:
                database.execute('SELECT * FROM "PRIVATE_SQL_TABLE"')
            except sqlite3.Error as cause:
                failure = DeliveryStorageFailed("Cannot inspect delivery storage.", cause=cause)

        return json.dumps(failure_evidence(failure, secrets=()))

    def test_sqlite_native_code_and_name_survive(self):
        rendered = self._sqlite_failure_report()

        self.assertIn('"sqlite_errorcode": 1', rendered)
        self.assertIn('"sqlite_errorname": "SQLITE_ERROR"', rendered)

    @unittest.skipIf(os.environ.get("PRIVACY_TESTS", "1") == "0", "Privacy tests disabled")
    def test_sqlite_diagnostics_omit_sql_and_exception_text(self):
        rendered = self._sqlite_failure_report()

        self.assertNotIn("PRIVATE_SQL_TABLE", rendered)
        self.assertNotIn("SELECT", rendered)

    def test_sqlite_extended_result_codes_remain_exact_and_absent_codes_are_not_invented(self):
        with closing(sqlite3.connect(":memory:")) as database:
            database.execute("CREATE TABLE private_values(value UNIQUE)")
            database.execute("INSERT INTO private_values VALUES (1)")

            try:
                database.execute("INSERT INTO private_values VALUES (1)")
            except sqlite3.IntegrityError as failure:
                report = failure_evidence(failure, secrets=())

        self.assertEqual(report["sqlite_errorcode"], sqlite3.SQLITE_CONSTRAINT_UNIQUE)
        self.assertEqual(report["sqlite_errorname"], "SQLITE_CONSTRAINT_UNIQUE")
        unreported = failure_evidence(sqlite3.OperationalError("PRIVATE_SQL_TEXT"), secrets=())

        self.assertNotIn("sqlite_errorcode", unreported)
        self.assertNotIn("sqlite_errorname", unreported)

    @unittest.skipIf(os.environ.get("PRIVACY_TESTS", "1") == "0", "Privacy tests disabled")
    def test_sqlite_diagnostics_omit_unreported_native_text(self):
        unreported = failure_evidence(sqlite3.OperationalError("PRIVATE_SQL_TEXT"), secrets=())

        self.assertNotIn("PRIVATE_SQL_TEXT", json.dumps(unreported))

    def _api_and_cleanup_report(self):
        api = ApiFailure(
            "publish Attempt failure",
            "received API refusal",
            response=HttpResponse(
                429,
                ((b"x-request-id", b"request:delivery"), (b"authorization", b"Bearer PRIVATE_HEADER")),
                b"PRIVATE_BODY"
            )
        )

        api.attempt_mutation_may_have_committed = True
        cleanup = OSError(errno.EIO, "PRIVATE_NATIVE")
        failure = DeliveryWorkerFailed(cause=api, api_failure=api, cleanup_failures=(cleanup,), api_receipt_received=False)

        return json.dumps(failure_evidence(failure, secrets=()))

    def test_api_effect_and_independent_cleanup_reach_the_core_renderer(self):
        rendered = self._api_and_cleanup_report()

        self.assertIn('"status": 429', rendered)
        self.assertIn("request:delivery", rendered)
        self.assertIn('"errno": 5', rendered)
        self.assertIn('"attempt_mutation_may_have_committed": true', rendered)

    @unittest.skipIf(os.environ.get("PRIVACY_TESTS", "1") == "0", "Privacy tests disabled")
    def test_api_and_cleanup_diagnostics_omit_payloads(self):
        self.assertNotIn("PRIVATE", self._api_and_cleanup_report())

    def _unknown_exception_report(self):
        unknown = ValueError("PRIVATE_BODY token=sk-PRIVATE_VALUE")
        failure = ApiFailure("publish Attempt failure", 'secret="escaped\\\"PRIVATE_SECRET"; header Bearer PRIVATE_AUTH', cause=unknown)

        return json.dumps(failure_evidence(failure, secrets=("PRIVATE_SECRET",)))

    def test_unknown_exception_type_reaches_operator_output(self):
        self.assertIn("ValueError", self._unknown_exception_report())

    @unittest.skipIf(os.environ.get("PRIVACY_TESTS", "1") == "0", "Privacy tests disabled")
    def test_unknown_exception_text_and_credential_fields_stay_out_of_operator_output(self):
        self.assertNotIn("PRIVATE", self._unknown_exception_report())

    def test_full_stderr_pipe_refuses_without_blocking_or_changing_descriptor_policy(self):
        (reader, writer) = os.pipe()

        try:
            os.set_blocking(writer, False)

            while True:
                try:
                    os.write(writer, b"x" * 4096)
                except BlockingIOError:
                    break

            os.set_blocking(writer, True)

            with os.fdopen(writer, "w", closefd=False) as output, redirect_stderr(output):
                with self.assertRaises(BlockingIOError):
                    write_stderr(b"owned diagnostic\n")

            self.assertTrue(os.get_blocking(writer))
        finally:
            os.close(writer)
            os.close(reader)
