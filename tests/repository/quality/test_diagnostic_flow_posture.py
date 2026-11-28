"""Find diagnostic flattening without requiring adoption of a particular SDK.

The scanner reports direct syntax, not whole-program information flow. Catch
bindings and annotated exception parameters identify exceptions; message-field
stringification is also reported when the value's type is unknown. JSON or
byte decoding inside recognized logging calls needs review at the output owner.
Records with both message and diagnostic need review for duplicated authority.
No finding claims that sensitive data actually leaked.
"""

from tools.container_guard import require_container

require_container()

import ast
from dataclasses import dataclass
import pathlib
import unittest

from .fstrings import FIELD_NODES
from .sources import python_sources


@dataclass(frozen=True, slots=True)
class Finding:
    line: int
    rule: str
    expression: str


def _name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return _name(node.value) + "." + node.attr
    return ""


def diagnostic_flow_findings(source: str) -> list[Finding]:
    tree = ast.parse(source)
    findings: set[tuple[int, str, str]] = set()
    json_encoders = {"json.dumps"}
    logger_names: set[str] = set()
    logging_modules = {"logging"}
    logging_functions: set[str] = set()
    logger_factories: set[str] = set()
    template_types = {"Template", "string.templatelib.Template"}
    structured_rejections: set[str] = set()
    methods = {"debug", "info", "warning", "warn", "error", "exception", "critical", "fatal", "log"}
    exception_types = {"Exception", "BaseException", "ValueError", "TypeError", "OSError", "RuntimeError"}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "json":
                    json_encoders.add((alias.asname or alias.name) + ".dumps")
                if alias.name == "logging":
                    logging_modules.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if node.module == "string.templatelib" and alias.name == "Template":
                    template_types.add(alias.asname or alias.name)
                if node.module in {"provider_core.conversation", "provider_core.conversation_errors"} and alias.name == "ToolRejected":
                    structured_rejections.add(alias.asname or alias.name)
                if node.module == "json" and alias.name == "dumps":
                    json_encoders.add(alias.asname or alias.name)
                if node.module == "logging" and alias.name in methods:
                    logging_functions.add(alias.asname or alias.name)
                if node.module == "logging" and alias.name in {"getLogger", "LoggerAdapter"}:
                    logger_factories.add(alias.asname or alias.name)
        elif isinstance(node, ast.ExceptHandler) and node.type is not None:
            exception_types.update(_name(item) for item in ast.walk(node.type) if isinstance(item, (ast.Name, ast.Attribute)))

    # Resolve ordinary module-level logger creation and aliases. Do not infer a
    # logger merely because an unrelated object has an .error() method.
    changed = True
    while changed:
        previous = len(logger_names)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                value = node.value
                factory = isinstance(value, ast.Call) and (
                    _name(value.func) in {name + ".getLogger" for name in logging_modules} or
                    _name(value.func) in {name + ".LoggerAdapter" for name in logging_modules} or
                    _name(value.func) in logger_factories
                )
                if factory or value is not None and _name(value) in logger_names:
                    logger_names.update(_name(target) for target in targets if isinstance(target, (ast.Name, ast.Attribute)))
        changed = len(logger_names) != previous

    def report(node: ast.AST, rule: str) -> None:
        findings.add((node.lineno, rule, ast.unparse(node)))

    def direct_log_values(node: ast.AST):
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            for item in node.elts:
                yield from direct_log_values(item)
        elif isinstance(node, ast.Dict):
            for item in node.values:
                yield from direct_log_values(item)
        else:
            yield node

    class Scanner(ast.NodeVisitor):
        def __init__(self):
            self.exceptions: set[str] = set()
            self.templates: set[str] = set()

        def visit_ExceptHandler(self, node):
            previous = self.exceptions.copy()
            if node.name:
                self.exceptions.add(node.name)
            for statement in node.body:
                self.visit(statement)
            self.exceptions = previous

        def visit_FunctionDef(self, node):
            previous = self.exceptions
            previous_templates = self.templates
            arguments = (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)
            bound = {argument.arg for argument in arguments}
            self.exceptions = previous - bound
            self.templates = previous_templates - bound
            for argument in arguments:
                if argument.annotation is not None and any(_name(item) in exception_types for item in ast.walk(argument.annotation)):
                    self.exceptions.add(argument.arg)
                if argument.annotation is not None and any(_name(item) in template_types for item in ast.walk(argument.annotation)):
                    self.templates.add(argument.arg)
            for statement in node.body:
                self.visit(statement)
            self.exceptions = previous
            self.templates = previous_templates

        visit_AsyncFunctionDef = visit_FunctionDef

        def visit_Lambda(self, node):
            previous = self.exceptions
            previous_templates = self.templates
            bound = {argument.arg for argument in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)}
            self.exceptions = previous - bound
            self.templates = previous_templates - bound
            self.visit(node.body)
            self.exceptions = previous
            self.templates = previous_templates

        def visit_Assign(self, node):
            self.visit(node.value)
            targets = {_name(target) for target in node.targets if isinstance(target, (ast.Name, ast.Attribute))}
            if isinstance(node.value, getattr(ast, "TemplateStr", ())) or _name(node.value) in self.templates:
                self.templates.update(targets)
            else:
                self.templates.difference_update(targets)
            if isinstance(node.value, ast.Name) and node.value.id in self.exceptions:
                self.exceptions.update(target.id for target in node.targets if isinstance(target, ast.Name))
            else:
                self.exceptions.difference_update(target.id for target in node.targets if isinstance(target, ast.Name))

        def visit_AnnAssign(self, node):
            if node.value is not None:
                self.visit(node.value)
            target = _name(node.target)
            if isinstance(node.value, getattr(ast, "TemplateStr", ())) or _name(node.value) in self.templates:
                self.templates.add(target)
            else:
                self.templates.discard(target)

        def visit_Call(self, node):
            if _name(node.func) in structured_rejections and node.args:
                argument = node.args[0]
                formatted = isinstance(argument, ast.JoinedStr) or (
                    isinstance(argument, ast.Call) and (
                        _name(argument.func) in {"str", "repr"} or
                        isinstance(argument.func, ast.Attribute) and argument.func.attr in {"format", "format_map"}
                    )
                )
                if formatted:
                    report(argument, "preformatted-tool-rejection")
            if (_name(node.func) in {"str", "repr"} and len(node.args) == 1 and
                isinstance(node.args[0], ast.Name) and node.args[0].id in self.exceptions):
                report(node, "exception-text-flattening")
            if (isinstance(node.func, ast.Attribute) and node.func.attr in {"format", "format_map"} and
                isinstance(node.func.value, ast.Constant) and isinstance(node.func.value.value, str)):
                if any(isinstance(value, ast.Name) and value.id in self.exceptions for value in [*node.args, *(item.value for item in node.keywords)]):
                    report(node, "exception-text-flattening")
            is_log = _name(node.func) in logging_functions or (
                isinstance(node.func, ast.Attribute) and node.func.attr in methods and
                _name(node.func.value) in logger_names | logging_modules
            )
            if is_log:
                # exc_info carries an exception correctly; inspect message/args
                # and extra fields, not the native exception attachment itself.
                arguments = [*node.args, *(item.value for item in node.keywords if item.arg != "exc_info")]
                for argument in arguments:
                    for item in ast.walk(argument):
                        if isinstance(item, ast.Call) and (
                            _name(item.func) in json_encoders or
                            isinstance(item.func, ast.Attribute) and item.func.attr == "decode"
                        ):
                            report(item, "eager-diagnostic-log-serialization")
                    for item in direct_log_values(argument):
                        if isinstance(item, getattr(ast, "TemplateStr", ())) or _name(item) in self.templates:
                            report(item, "template-to-standard-logging")
                        if isinstance(item, ast.Name) and item.id in self.exceptions:
                            report(item, "exception-as-log-text")
            self.generic_visit(node)

        def visit_FormattedValue(self, node):
            if isinstance(node.value, ast.Name) and node.value.id in self.exceptions:
                report(node, "exception-text-flattening")
            self.generic_visit(node)

        visit_Interpolation = visit_FormattedValue

        def visit_BinOp(self, node):
            if isinstance(node.op, ast.Mod) and isinstance(node.left, ast.Constant) and isinstance(node.left.value, str):
                values = node.right.elts if isinstance(node.right, ast.Tuple) else [node.right]
                if any(isinstance(value, ast.Name) and value.id in self.exceptions for value in values):
                    report(node, "exception-text-flattening")
            self.generic_visit(node)

        def visit_Dict(self, node):
            names = {key.value for key in node.keys if isinstance(key, ast.Constant) and isinstance(key.value, str)}
            if {"message", "diagnostic"} <= names:
                report(node, "parallel-diagnostic-message")
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and key.value == "message":
                    if isinstance(value, ast.Call) and _name(value.func) in {"str", "repr"}:
                        report(value, "message-field-stringification")
            self.generic_visit(node)

        def visit_ClassDef(self, node):
            names = {statement.target.id for statement in node.body if isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name)}
            if {"message", "diagnostic"} <= names:
                report(node, "parallel-diagnostic-message")
            previous = self.exceptions
            self.exceptions = set()
            self.generic_visit(node)
            self.exceptions = previous

    Scanner().visit(tree)
    return [Finding(*finding) for finding in sorted(findings)]


class DiagnosticFlowPostureTests(unittest.TestCase):
    def rules(self, source):
        return [finding.rule for finding in diagnostic_flow_findings(source)]

    @unittest.skipUnless(hasattr(ast, "TemplateStr"), "Template checks require Python 3.14")
    def test_standard_logging_does_not_process_classified_templates(self):
        source = 'import logging\nlog = logging.getLogger(__name__)\nlog.error(t"{expected_points=} but {got_points=}")\n'
        self.assertEqual(["template-to-standard-logging"], self.rules(source))
        self.assertEqual([], self.rules('import logging\nlog = logging.getLogger(__name__)\nlog.error("Already admitted text")\n'))
        for assignment in ('message = t"{private_value=}"\n', 'message = t"{private_value=}"\nalias = message\n'):
            target = "alias" if "alias =" in assignment else "message"
            source = 'import logging\nlog = logging.getLogger(__name__)\n' + assignment + f'log.error({target})\n'
            self.assertEqual(["template-to-standard-logging"], self.rules(source))
        self.assertEqual([], self.rules('import logging\nlog=logging.getLogger(__name__)\nmessage=t"{value=}"\nmessage="static"\nlog.error(message)\n'))

    def test_structured_tool_rejection_accepts_errors_and_templates_not_preformatted_text(self):
        prefix = "from provider_core.conversation import ToolRejected as Rejected\n"
        self.assertEqual(["preformatted-tool-rejection"], self.rules(prefix + 'raise Rejected(f"{points=}")\n'))
        self.assertEqual([], self.rules(prefix + 'raise Rejected(original_error) from original_error\n'))

    def test_caught_exception_flattening_does_not_require_sdk_adoption(self):
        for expression in ("str(cause)", "repr(cause)", 'f"{cause}"', '"failed: %s" % cause', '"failed: {}".format(cause)'):
            with self.subTest(expression=expression):
                source = "try: work()\nexcept ValueError as cause:\n    raise ToolRejected(" + expression + ") from cause\n"
                self.assertIn("exception-text-flattening", self.rules(source))

    def test_preserved_causes_and_owned_scalar_fields_are_accepted(self):
        self.assertEqual([], self.rules('try: work()\nexcept OSError as cause:\n    raise ReadError(f"{cause.errno=}") from cause\n'))
        self.assertEqual([], self.rules('try: work()\nexcept ValueError as cause:\n    raise\n'))
        self.assertEqual([], self.rules('import logging\nlog = logging.getLogger(__name__)\ntry: work()\nexcept ValueError as cause:\n    log.error("Cannot decode", exc_info=cause)\n'))
        self.assertEqual([], self.rules('import logging\nlog = logging.getLogger(__name__)\ntry: work()\nexcept OSError as cause:\n    log.warning("%s %s", type(cause).__name__, cause.errno)\n'))
        self.assertEqual(["exception-as-log-text"], self.rules('import logging\nlog = logging.getLogger(__name__)\ntry: work()\nexcept OSError as cause:\n    log.warning("%s", cause)\n'))

    def test_aliases_and_annotated_exception_parameters_are_followed(self):
        self.assertEqual(["exception-text-flattening"], self.rules('def describe(failure: BaseException):\n    return str(failure)\n'))
        self.assertEqual(["exception-text-flattening"], self.rules('try: work()\nexcept ValueError as cause:\n    original = cause\n    text = str(original)\n'))

    def test_new_scope_bindings_are_not_confused_with_caught_exception(self):
        source = 'try: work()\nexcept ValueError as cause:\n    def unrelated(cause):\n        return str(cause)\n    callback = lambda cause: str(cause)\n'
        self.assertEqual([], self.rules(source))
        self.assertEqual([], self.rules('text = str(count)\nreturn_value = repr(result)\n'))

    def test_logging_serialization_follows_imports_and_logger_aliases(self):
        source = 'import logging as logs\nfrom json import dumps as encode\nlog = logs.getLogger(__name__)\nalias = log\nalias.error(f"evidence={encode(diagnostic)}")\n'
        self.assertEqual(["eager-diagnostic-log-serialization"], self.rules(source))
        self.assertEqual(["eager-diagnostic-log-serialization"], self.rules('from logging import error as emit\nemit(evidence.content.decode("utf8"))\n'))
        self.assertEqual(["eager-diagnostic-log-serialization"], self.rules('from logging import getLogger as logger\nfrom json import dumps\nsink = logger(__name__)\nsink.error(dumps(diagnostic))\n'))
        self.assertEqual([], self.rules('import json\nresult = json.dumps(scientific_result)\nservice.error(result)\n'))

    def test_message_dictionary_and_parallel_carriers_are_reported_for_review(self):
        self.assertEqual(["message-field-stringification"], self.rules('record = {"message": str(failure)}\n'))
        self.assertEqual(["parallel-diagnostic-message"], self.rules('class ModelFailure:\n    message: str\n    diagnostic: dict\n'))
        self.assertEqual(["parallel-diagnostic-message"], self.rules('record = {"message": text, "diagnostic": diagnostic}\n'))
        self.assertEqual([], self.rules('class ModelFailure:\n    diagnostic: Snapshot\n'))

    def test_production_diagnostic_flows_preserve_evidence(self):
        findings = [
            f"{path}:{finding.line}: {finding.rule}: {finding.expression}"
            for path in python_sources(production_only=True)
            for finding in diagnostic_flow_findings(path.read_text(encoding="utf-8"))
        ]
        self.assertEqual([], findings, msg="\n".join(findings))
