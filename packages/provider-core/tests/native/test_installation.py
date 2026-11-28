"""Scientific workers use installed native helpers without API dependencies."""

import asyncio
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import sys
import tempfile
import unittest
import pathlib
import subprocess
import ast

from provider_core.upload_file import VerifiedUploadFile, UploadFileReadFailed, read_upload_file
from tests.fakes.runner import RunningSupervisor, worker_pid


class NativeInstallationTests(unittest.TestCase):
    def test_native_diagnostic_admission_keeps_facts_without_api_imports(self):
        probe = '''
import sys
from nmr_diagnostics import Sensitivity, render
from provider_core.diagnostic_reporting import admit_diagnostic
from provider_core.failure_projection import owned_details, owned_relationships
error = OSError(5, "PRIVATE_ERROR", "/PRIVATE_PATH")
error.__cause__ = OSError(2, "PRIVATE_CAUSE")
captured, evidence = admit_diagnostic(error)
assert captured.error_type == "OSError", captured.error_type
assert captured.cause.error_type == "FileNotFoundError", captured.cause
assert b"PRIVATE" not in evidence.content
view = render(captured, allowed=frozenset({Sensitivity.OPERATOR}))
assert "errno" in view and "5" in view and "2" in view, view
assert not {"httpx", "cryptography", "provider_core.api", "provider_core.execution"}.intersection(sys.modules)
from provider_core.api_errors import ApiFailure
failure = ApiFailure("read Job input", "Response rejected", cause=error)
assert owned_details(failure)["operation"] == "read Job input"
assert ("owned cause", error) in tuple(owned_relationships(failure))
assert not {"httpx", "cryptography"}.intersection(sys.modules)
'''
        completed = subprocess.run([sys.executable, "-I", "-B", "-c", probe], capture_output=True, text=True)
        self.assertEqual(0, completed.returncode, completed.stderr)

    def test_diagnostic_owner_references_name_existing_source_declarations(self):
        import provider_core
        from provider_core import failure_projection

        package = pathlib.Path(provider_core.__file__).parent
        source = ast.parse(pathlib.Path(failure_projection.__file__).read_text())
        references = {
            node.value for node in ast.walk(source)
            if isinstance(node, ast.Constant) and type(node.value) is str and node.value.startswith("provider_core.")
        }
        self.assertTrue(references)
        for reference in sorted(references):
            with self.subTest(reference=reference):
                module, _, name = reference.rpartition(".")
                owner_source = package.joinpath(*module.split(".")[1:]).with_suffix(".py")
                declarations = ast.parse(owner_source.read_text()).body
                self.assertIn(name, [node.name for node in declarations if isinstance(node, ast.ClassDef)])

    def test_native_conversation_dispatches_without_api_dependencies(self):
        from provider_core.conversation import ToolConversation, ToolFinished
        from tests.fakes.conversation import call, endpoint

        async def run():
            model = endpoint("native", call("selected", "prepare", {"record": 1}))
            conversation = ToolConversation((model,), max_turns=1, secrets=())

            async def dispatch(name, arguments):
                self.assertEqual((name, arguments), ("prepare", {"record": 1}))

                return ToolFinished("accepted")

            try:
                self.assertEqual((await conversation.run([], [], dispatch)).value, "accepted")
            finally:
                await conversation.retire()

        asyncio.run(run())

    def test_native_conversation_handoff_returns_control_without_a_model_failure(self):
        from provider_core.conversation import ConversationHandoff, ToolConversation, ToolHandoff, ToolRejected
        from tests.fakes.conversation import call, endpoint

        async def run():
            model = endpoint("native", call("report", "report_interpretation_problem", {}))
            reason = ToolRejected("This model needs to hand the decision back to its caller.")
            conversation = ToolConversation((model,), max_turns=1, secrets=())

            async def dispatch(name, arguments):
                return ToolHandoff(reason)

            try:
                outcome = await conversation.run([], [], dispatch)

                self.assertIsInstance(outcome, ConversationHandoff)
                self.assertIs(outcome.reason, reason)
                self.assertIsNone(conversation.last_failure)
                self.assertEqual(model.complete.await_count, 1)
                model.retire.assert_not_awaited()
            finally:
                await conversation.retire()

        asyncio.run(run())

    def test_native_interpreter_runs_shared_flow_without_api_dependencies(self):
        from provider_core.interpreter import Interpreter
        from provider_core.conversation import ToolFinished
        from tests.fakes.conversation import call, endpoint, interpreter_test_limits

        async def run():
            model = endpoint("native", call("selected", "prepare", {}))

            owner = Interpreter(
                (lambda **grant: model,),
                interpretation_budget_seconds=30,
                reject_combined_messages_and_tools_over_bytes=16384,
                **interpreter_test_limits(),
                secrets=()
            )

            async def dispatch(name, arguments, *, not_after):
                return ToolFinished("accepted")

            tools = [{"type": "function", "function": {"name": "prepare", "parameters": {"type": "object"}}}]

            self.assertEqual((await owner.run([], tools, dispatch)).value, "accepted")
            self.assertTrue(owner.retirement_confirmed)

        asyncio.run(run())

    def test_native_imports_need_validation_but_no_api_dependencies(self):
        for name in ("httpx", "httpcore", "http_sf", "cryptography", "tomli_w"):
            self.assertIsNone(importlib.util.find_spec(name), name)

        import provider_core.runner
        import provider_core.runner_protocol
        import provider_core.runner_session
        import provider_core.process_status
        import provider_core.lifetime
        import provider_core.conversation
        import provider_core.interpreter
        import provider_core.contribution
        import provider_core.hosting
        import provider_core.embedded_host

        self.assertFalse(
            {
                "provider_core.chat",
                "provider_core.chat_process",
                "provider_core.chat_tls",
                "provider_core.chat_wire",
                "provider_core.chat_worker",
                "provider_core.api",
                "provider_core.execution",
                "provider_core.controller",
            }.intersection(sys.modules),
            msg="Native conversation imports must not acquire model HTTP/process dependencies"
        )

        distribution = importlib.metadata.distribution("provider-core")

        self.assertTrue(distribution.requires)
        expected = {
            name + "==" + importlib.metadata.version(name)
            for name in ("pydantic", "nmr-diagnostics")
        }
        self.assertEqual(expected, {requirement for requirement in distribution.requires if ";" not in requirement})
        installer = json.loads(pathlib.Path("/opt/provider-tools/installer/release.json").read_text())

        self.assertEqual(f"pip-{importlib.metadata.version('pip')}-py3-none-any.whl", installer["name"])

    def test_core_distribution_excludes_provider_examples(self):
        distribution_files = importlib.metadata.distribution("provider-core").files

        self.assertIsNotNone(distribution_files)

        packaged_python = {
            installed_member.parts
            for installed_member in distribution_files
            if installed_member.suffix == ".py"
        }

        unexpected_examples = [
            member_parts
            for member_parts in packaged_python
            if
            (member_parts[:2] == ("provider_core", "examples")) or
            (member_parts[0] == "dummy_provider")
        ]

        self.assertEqual([], unexpected_examples)

    def test_native_runner_retires_its_real_child_and_releases_scratch(self):
        runner = RunningSupervisor(operation_seconds=None)

        self.addCleanup(runner.close)
        session = runner.session(startup_seconds=2, retirement_seconds=3)

        self.addCleanup(session.close)
        session.connect()
        self.assertGreater(worker_pid(session.science), 0)
        session.observe_retirement()
        self.assertEqual(0, session.retirement.returncode)
        self.assertTrue(session.retirement.scratch_released)

    def test_native_reader_returns_verified_bytes_and_refuses_later_mutation(self):
        source_bytes = b"scientific input"

        with tempfile.TemporaryDirectory() as directory:
            source_path = pathlib.Path(directory) / "source"

            source_path.write_bytes(source_bytes)
            source_directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)

            try:
                receipt = VerifiedUploadFile(
                    "job",
                    "upload",
                    len(source_bytes),
                    "sha256:" + hashlib.sha256(source_bytes).hexdigest(),
                    "source",
                )

                snapshot = read_upload_file(receipt, directory_fd=source_directory_fd, maximum_bytes=64)

                self.assertEqual(source_bytes, snapshot.data)
                source_path.write_bytes(b"X" * len(source_bytes))

                with self.assertRaises(UploadFileReadFailed):
                    read_upload_file(receipt, directory_fd=source_directory_fd, maximum_bytes=64)

                self.assertEqual(source_bytes, snapshot.data)
            finally:
                os.close(source_directory_fd)
