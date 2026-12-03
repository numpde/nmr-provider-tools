"""Captured logging settings select operator output without widening dependencies."""

import dataclasses
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

from provider_core.diagnostic_reporting import ReportingSettings


def configuration(level="WARNING", namespaces=None):
    logging = {"level": level}

    if namespaces is not None:
        logging["namespaces"] = namespaces

    return {"logging": logging, "diagnostics": {}}


class LoggingSettingsTests(unittest.TestCase):
    def test_level_only_configuration_keeps_its_existing_wire_shape(self):
        supplied = configuration("INFO")
        settings = ReportingSettings.from_config(supplied)

        self.assertEqual("INFO", settings.logging_level_name)
        self.assertEqual((), settings.logging_namespaces)
        self.assertEqual({"level": "INFO"}, settings.as_config()["logging"])
        self.assertEqual(settings, ReportingSettings.from_config(settings.as_config()))

    def test_namespace_settings_are_a_detached_immutable_operation_snapshot(self):
        supplied = configuration(namespaces={"application": "INFO", "application.reader": "DEBUG"})
        settings = ReportingSettings.from_config(supplied)
        supplied["logging"]["namespaces"]["application"] = "ERROR"
        supplied["logging"]["namespaces"]["late"] = "DEBUG"
        child = settings.as_config()

        self.assertEqual({"application": "INFO", "application.reader": "DEBUG"}, child["logging"]["namespaces"])
        self.assertEqual(settings, ReportingSettings.from_config(json.loads(json.dumps(child))))
        child["logging"]["namespaces"]["application"] = "CRITICAL"

        self.assertEqual("INFO", dict(settings.logging_namespaces)["application"])

        with self.assertRaises(dataclasses.FrozenInstanceError):
            settings.logging_namespaces = ()

        self.assertIsInstance(settings.logging_namespaces, tuple)
        self.assertTrue(all(isinstance(pair, tuple) for pair in settings.logging_namespaces))

    def test_loading_next_operation_does_not_change_existing_namespaces(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "reporting.toml"

            source.write_text(
                '[logging]\n'
                'level = "WARNING"\n'
                '[logging.namespaces]\n'
                'application = "INFO"\n'
                '[diagnostics]\n'
            )

            first = ReportingSettings.load(source)

            source.write_text(
                '[logging]\n'
                'level = "ERROR"\n'
                '[logging.namespaces]\n'
                'application = "DEBUG"\n'
                '[diagnostics]\n'
            )

            second = ReportingSettings.load(source)

        self.assertEqual({"level": "WARNING", "namespaces": {"application": "INFO"}}, first.as_config()["logging"])
        self.assertEqual({"level": "ERROR", "namespaces": {"application": "DEBUG"}}, second.as_config()["logging"])

    def test_malformed_logging_configurations_are_refused(self):
        malformed = (
            {},
            {"namespaces": {"application": "INFO"}},
            {"level": "INFO", "unexpected": True},
            {"level": False},
            {"level": 20},
            {"level": "info"},
            {"level": "NOT_A_LEVEL"},
            {"level": "INFO", "namespaces": []},
            {"level": "INFO", "namespaces": None},
            {"level": "INFO", "namespaces": "application"},
            {"level": "INFO", "namespaces": {"application": False}},
            {"level": "INFO", "namespaces": {"application": 10}},
            {"level": "INFO", "namespaces": {"application": "debug"}},
            {"level": "INFO", "namespaces": {"application": "NOT_A_LEVEL"}},
            {"level": "INFO", "namespaces": {1: "DEBUG"}},
        )

        for logging in malformed:
            with self.subTest(logging=logging), self.assertRaises((ValueError, TypeError, KeyError)):
                ReportingSettings.from_config({"logging": logging, "diagnostics": {}})

    def test_namespace_names_have_nonempty_printable_dotted_segments(self):
        for name in (
            "",
            "root",
            ".application",
            "application.",
            "application..reader",
            "application reader",
            "application\n"
            "reader",
        ):
            with self.subTest(name=name), self.assertRaises((ValueError, TypeError)):
                ReportingSettings.from_config(configuration(namespaces={name: "DEBUG"}))

        settings = ReportingSettings.from_config(configuration(namespaces={"1applicatiön.reader-2": "INFO"}))

        self.assertEqual({"1applicatiön.reader-2": "INFO"}, settings.as_config()["logging"]["namespaces"])


class NamespaceOutputTests(unittest.TestCase):
    def run_script(self, script):
        completed = subprocess.run(
            [sys.executable, "-B", "-c", textwrap.dedent(script)],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

        self.assertEqual(0, completed.returncode, completed.stderr)

        return completed

    def test_root_floor_and_namespace_override_filter_real_dependency_records(self):
        result = self.run_script('''
            import logging
            from provider_core.diagnostic_text import configure_logging
            configure_logging("WARNING", namespaces=(("application", "INFO"),))
            logging.getLogger("application").info("selected-info")
            logging.getLogger("application.reader").info("selected-child-info")
            logging.getLogger("application.reader").debug("selected-child-debug-hidden")
            logging.getLogger("application_extra").setLevel(logging.DEBUG)
            logging.getLogger("application_extra").info("similar-prefix-hidden")
            dependency = logging.getLogger("unrelated_dependency")
            dependency.setLevel(logging.DEBUG)
            dependency.debug("dependency-debug-hidden")
            dependency.info("dependency-info-hidden")
            dependency.warning("dependency-warning")
        ''')

        self.assertIn("selected-info", result.stderr)
        self.assertIn("selected-child-info", result.stderr)
        self.assertIn("dependency-warning", result.stderr)
        self.assertNotIn("hidden", result.stderr)
        self.assertEqual("", result.stdout)

    def test_longest_dot_prefix_wins_independently_of_configuration_order(self):
        result = self.run_script('''
            import logging
            from provider_core.diagnostic_text import configure_logging
            for namespaces in (
                (("application.reader", "DEBUG"), ("application", "ERROR")),
                (("application", "ERROR"), ("application.reader", "DEBUG")),
            ):
                configure_logging("WARNING", namespaces=namespaces)
                logging.getLogger("application.reader.detail").debug("specific-debug")
                logging.getLogger("application.reader_extra").warning("parent-floor-hidden")
                logging.getLogger("application.writer").error("parent-error")
        ''')

        self.assertEqual(2, result.stderr.count("specific-debug"))
        self.assertEqual(2, result.stderr.count("parent-error"))
        self.assertNotIn("hidden", result.stderr)

    def test_nested_override_can_raise_the_threshold(self):
        result = self.run_script('''
            import logging
            from provider_core.diagnostic_text import configure_logging
            configure_logging("WARNING", namespaces=(("application", "DEBUG"), ("application.private", "ERROR")))
            logging.getLogger("application.worker").debug("outer-debug")
            logging.getLogger("application.private.child").warning("nested-warning-hidden")
            logging.getLogger("application.private.child").error("nested-error")
        ''')

        self.assertIn("outer-debug", result.stderr)
        self.assertIn("nested-error", result.stderr)
        self.assertNotIn("hidden", result.stderr)

    def test_named_override_preserves_stricter_explicit_descendant_admission(self):
        result = self.run_script('''
            import logging
            from provider_core.diagnostic_text import configure_logging
            logging.getLogger("application").setLevel(logging.WARNING)
            logging.getLogger("application.reader").setLevel(logging.ERROR)
            configure_logging("WARNING", namespaces=(("application", "INFO"),))
            logging.getLogger("application").info("existing-parent-info")
            logging.getLogger("application.reader").info("stricter-child-info-hidden")
            logging.getLogger("application.reader").error("existing-child-error")
        ''')

        self.assertIn("existing-parent-info", result.stderr)
        self.assertIn("existing-child-error", result.stderr)
        self.assertNotIn("hidden", result.stderr)

    def test_notset_nested_override_enables_records_below_parent_floor(self):
        result = self.run_script('''
            import logging
            from provider_core.diagnostic_text import configure_logging
            configure_logging("ERROR", namespaces=(("application", "WARNING"), ("application.reader", "NOTSET")))
            logging.getLogger("application.reader.child").debug("nested-notset-debug")
            logging.getLogger("application.writer").info("parent-info-hidden")
        ''')

        self.assertIn("nested-notset-debug", result.stderr)
        self.assertNotIn("hidden", result.stderr)

    def test_reconfiguration_preserves_a_subsequent_external_logger_change(self):
        result = self.run_script('''
            import logging
            from provider_core.diagnostic_text import configure_logging
            logger = logging.getLogger("application")
            logger.setLevel(logging.ERROR)
            configure_logging("WARNING", namespaces=(("application", "INFO"),))
            logger.setLevel(logging.CRITICAL)
            configure_logging("WARNING")
            assert logger.level == logging.CRITICAL, logger.level
            logger.warning("external-floor-hidden")
            logger.critical("external-critical")
        ''')

        self.assertIn("external-critical", result.stderr)
        self.assertNotIn("hidden", result.stderr)

    def test_reconfiguration_removes_old_overrides_and_restores_prior_logger_levels(self):
        result = self.run_script('''
            import logging
            from provider_core.diagnostic_text import configure_logging
            original = logging.getLogger("application")
            original.setLevel(logging.ERROR)
            configure_logging("WARNING", namespaces=(("application", "DEBUG"),))
            original.debug("first-debug")
            configure_logging("WARNING", namespaces=(("replacement", "INFO"),))
            assert original.level == logging.ERROR, original.level
            original.debug("stale-debug-hidden")
            logging.getLogger("replacement.child").info("replacement-info")
            configure_logging("WARNING")
            assert logging.getLogger("replacement").level == logging.NOTSET
            logging.getLogger("replacement.child").info("removed-info-hidden")
            logging.getLogger("replacement.child").warning("final-warning")
        ''')

        self.assertEqual(1, result.stderr.count("first-debug"))
        self.assertEqual(1, result.stderr.count("replacement-info"))
        self.assertEqual(1, result.stderr.count("final-warning"))
        self.assertNotIn("hidden", result.stderr)

    def test_enabled_namespace_keeps_credential_redaction(self):
        result = self.run_script('''
            import logging
            from provider_core.diagnostic_text import configure_logging
            configure_logging("WARNING", namespaces={"application": "DEBUG"})
            logging.getLogger("application.reader").debug("operation failed: Bearer PRIVATE_BEARER token=PRIVATE_TOKEN api_key=sk-PRIVATE_KEY")
        ''')

        self.assertIn("operation failed", result.stderr)
        self.assertIn("[redacted]", result.stderr)

        for secret in ("PRIVATE_BEARER", "PRIVATE_TOKEN", "PRIVATE_KEY"):
            self.assertNotIn(secret, result.stderr)

    def test_invalid_reconfiguration_keeps_the_existing_handler_and_thresholds(self):
        result = self.run_script('''
            import logging
            from provider_core.diagnostic_text import configure_logging
            configure_logging("WARNING", namespaces=(("application", "DEBUG"),))
            handlers = tuple(logging.getLogger().handlers)
            for level, namespaces in (
                ("NOT_A_LEVEL", ()),
                ("INFO", (("replacement", "INFO"), ("replacement", "DEBUG"))),
                ("INFO", (("replacement", "NOT_A_LEVEL"),)),
            ):
                try:
                    configure_logging(level, namespaces=namespaces)
                except (TypeError, ValueError):
                    pass
                else:
                    raise AssertionError("Invalid logging settings were admitted")
                assert tuple(logging.getLogger().handlers) == handlers
                assert logging.getLogger().level == logging.WARNING
                logging.getLogger("application.child").debug("preserved-debug")
                logging.getLogger("replacement").info("unadmitted-info-hidden")
        ''')

        self.assertEqual(3, result.stderr.count("preserved-debug"))
        self.assertNotIn("hidden", result.stderr)

    def test_logging_bootstrap_needs_no_runtime_or_third_party_imports(self):
        result = self.run_script('''
            import builtins, logging, sys
            original_import = builtins.__import__
            def bootstrap_import(name, *args, **kwargs):
                if name.startswith(("nmr_diagnostics", "httpx", "cryptography", "provider_core.diagnostic_reporting")):
                    raise AssertionError("Runtime dependency imported by logging bootstrap: " + name)
                return original_import(name, *args, **kwargs)
            builtins.__import__ = bootstrap_import
            from provider_core.diagnostic_text import configure_logging
            configure_logging("WARNING", namespaces=(("bootstrap", "INFO"),))
            logging.getLogger("bootstrap.worker").info("bootstrap-info")
            assert "provider_core.diagnostic_reporting" not in sys.modules
            assert "nmr_diagnostics" not in sys.modules
        ''')

        self.assertIn("bootstrap-info", result.stderr)

    def test_scientific_worker_applies_parent_snapshot_then_next_analysis_snapshot(self):
        result = self.run_script('''
            import asyncio, json, logging
            from dataclasses import dataclass
            from provider_core.diagnostic_reporting import ReportingSettings
            from provider_core.process_worker import _Worker
            from provider_core.scientific import Contribution, operation

            @dataclass(frozen=True, slots=True, kw_only=True)
            class Number:
                value: int

            class Science(Contribution):
                @operation()
                def calculate(self, *, number: Number) -> Number:
                    return number

            def construct(*, startup):
                logging.getLogger("science.constructor").info("worker-start-info")
                return Science()

            async def run():
                startup = ReportingSettings.from_config({"logging": {"level": "WARNING", "namespaces": {"science": "INFO"}}, "diagnostics": {}})
                analysis = ReportingSettings.from_config({"logging": {"level": "WARNING", "namespaces": {"analysis": "DEBUG"}}, "diagnostics": {}})
                worker = _Worker()
                try:
                    await worker.command({
                        "action": "start", "reporting": json.loads(json.dumps(startup.as_config())),
                        "host_options": {"input_bytes": 1024, "result_bytes": 1024, "state_values": 1, "progress_records": 1, "initialization_seconds": 2, "retirement_seconds": 2},
                        "constructor": "__main__:construct", "contribution_type": "__main__:Science", "startup": {}, "requirements": (),
                    })
                    assert worker.reporting == startup
                    await worker.command({"action": "open_analysis", "analysis": "next", "retain_results": True, "reporting": json.loads(json.dumps(analysis.as_config()))})
                    assert worker.reporting == analysis
                    logging.getLogger("science.constructor").info("old-worker-info-hidden")
                    logging.getLogger("analysis.science").debug("worker-analysis-debug")
                finally:
                    observed = await worker.retire()
                    assert observed.settled and not observed.failures, observed
            asyncio.run(run())
        ''')

        self.assertIn("worker-start-info", result.stderr)
        self.assertIn("worker-analysis-debug", result.stderr)
        self.assertNotIn("hidden", result.stderr)

    def test_chat_child_applies_serialized_namespace_settings_before_transport(self):
        result = self.run_script('''
            import asyncio, json, logging
            from unittest.mock import patch
            from provider_core import chat_worker
            from provider_core.diagnostic_reporting import ReportingSettings

            settings = ReportingSettings.from_config({"logging": {"level": "WARNING", "namespaces": {"model.exchange": "DEBUG"}}, "diagnostics": {}})
            message = {"reporting": json.loads(json.dumps(settings.as_config())), "trust": {}, "trust_directory": "/unused"}
            def observe_trust(*args, **kwargs):
                logging.getLogger("model.exchange.transport").debug("child-settings-debug")
                logging.getLogger("model.other").setLevel(logging.DEBUG)
                logging.getLogger("model.other").info("unselected-child-info-hidden")
                raise RuntimeError("Stop before transport acquisition")
            async def run():
                with patch.object(chat_worker, "_decode_http_request", return_value=object()), patch.object(chat_worker, "restore_trust", side_effect=observe_trust), patch.object(chat_worker, "write_message") as write:
                    await chat_worker._exchange(message, chat_worker._Cancellation())
                    write.assert_called_once()
            asyncio.run(run())
        ''')

        self.assertIn("child-settings-debug", result.stderr)
        self.assertNotIn("hidden", result.stderr)
