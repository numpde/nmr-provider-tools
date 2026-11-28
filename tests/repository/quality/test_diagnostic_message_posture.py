"""Keep owned diagnostic arguments deferred and preserve native causes.

Selected consumer runs must include their domain exception definitions. This
check follows ordinary imported aliases and inheritance, not arbitrary runtime
class factories. Typed signatures handle indirect argument assignments.
"""

from tools.container_guard import require_container

require_container()

import ast
import unittest

from .fstrings import FIELD_NODES
from .sources import python_sources


def _name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return _name(node.value) + "." + node.attr
    return ""


def _message_parameter(function: ast.FunctionDef | ast.AsyncFunctionDef, name: str) -> bool:
    parameters = (*function.args.posonlyargs, *function.args.args, *function.args.kwonlyargs)
    for parameter in parameters:
        if parameter.arg == name and parameter.annotation is not None:
            annotation_names = {node.id for node in ast.walk(parameter.annotation) if isinstance(node, ast.Name)}
            if annotation_names and annotation_names <= {"Template", "LiteralString"}:
                # A forwarding parameter cannot acquire a new unqualified value.
                return not any(isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id == name for node in ast.walk(function))
    return False


def _preformatted(node: ast.AST) -> bool:
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.BinOp):
        return not any(isinstance(part, getattr(ast, "TemplateStr", ())) for part in ast.walk(node))
    return isinstance(node, ast.Call) and (
        _name(node.func) in {"str", "repr", "format"} or
        isinstance(node.func, ast.Attribute) and node.func.attr in {"format", "format_map"}
    )


def diagnostic_findings(sources: dict[str, str]) -> list[tuple[str, int, str]]:
    trees = {path: ast.parse(source, filename=path) for path, source in sources.items()}
    owned = {"DiagnosticError"}
    message_parameters = {}
    aliases: dict[str, set[str]] = {}
    # Domain definitions are selected inputs, so their imports and subclasses
    # can extend the same small rule without a second consumer-maintained list.
    changed = True
    while changed:
        before = len(owned)
        for path, tree in trees.items():
            names = set(owned)
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    names.update(alias.asname or alias.name for alias in node.names if alias.name in owned)
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == "nmr_diagnostics":
                            names.add((alias.asname or alias.name) + ".DiagnosticError")
            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef) and any(_name(base) in names for base in node.bases):
                    owned.add(node.name)
                    names.add(node.name)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for call in ast.walk(node):
                        if (isinstance(call, ast.Call) and _name(call.func) in names and call.args and
                            isinstance(call.args[0], ast.Name) and _message_parameter(node, call.args[0].id)):
                            owned.add(node.name)
                            names.add(node.name)
                            message_parameters[node.name] = call.args[0].id
            aliases[path] = names
        changed = len(owned) != before

    # A domain constructor may accept scientific facts rather than a message.
    # Check the diagnostic base call it owns, not its caller's SourceRef/count.
    # Message-forwarding constructors still expose their typed message argument.
    semantic_constructors = set()
    diagnostic_base_calls = {}
    constructors = {}
    for path, tree in trees.items():
        for definition in ast.walk(tree):
            if not isinstance(definition, ast.ClassDef) or not any(_name(base) in aliases[path] for base in definition.bases):
                continue
            constructor = next((item for item in definition.body if isinstance(item, ast.FunctionDef) and item.name == "__init__"), None)
            constructors[definition.name] = (definition, constructor)
            if constructor is None:
                continue
            parameters = (*constructor.args.posonlyargs, *constructor.args.args, *constructor.args.kwonlyargs)
            message_parameter = next((item.arg for item in parameters if item.arg != "self" and _message_parameter(constructor, item.arg)), None)
            if message_parameter is None:
                semantic_constructors.add(definition.name)
            else:
                message_parameters[definition.name] = message_parameter
            for call in ast.walk(constructor):
                if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute) or call.func.attr != "__init__":
                    continue
                target = call.func.value
                if isinstance(target, ast.Call) and _name(target.func) == "super":
                    diagnostic_base_calls[call] = 0
                elif _name(target) in aliases[path]:
                    diagnostic_base_calls[call] = 1
    changed = True
    while changed:
        before = len(semantic_constructors)
        for name, (definition, constructor) in constructors.items():
            if constructor is None and any(_name(base) in semantic_constructors for base in definition.bases):
                semantic_constructors.add(name)
        changed = len(semantic_constructors) != before
    semantic_aliases = {}
    mixed_parameters = {}
    snapshot_symbols = {}
    for path, tree in trees.items():
        annotation_names = {name: name for name in ("DiagnosticSnapshot", "BaseException", "Template", "LiteralString")}
        snapshots = {"DiagnosticSnapshot"}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name in annotation_names:
                        annotation_names[alias.asname or alias.name] = alias.name
                    if node.module == "nmr_diagnostics" and alias.name == "DiagnosticSnapshot":
                        snapshots.add(alias.asname or alias.name)
            elif isinstance(node, ast.Import):
                snapshots.update((alias.asname or alias.name) + ".DiagnosticSnapshot" for alias in node.names if alias.name == "nmr_diagnostics")
        snapshot_symbols[path] = snapshots
        for definition in ast.walk(tree):
            if not isinstance(definition, ast.ClassDef):
                continue
            constructor = next((item for item in definition.body if isinstance(item, ast.FunctionDef) and item.name == "__init__"), None)
            if constructor is None:
                continue
            parameters = (*constructor.args.posonlyargs, *constructor.args.args, *constructor.args.kwonlyargs)
            for index, parameter in enumerate(item for item in parameters if item.arg != "self"):
                kinds = {annotation_names.get(_name(item), _name(item).split(".")[-1]) for item in ast.walk(parameter.annotation)} if parameter.annotation is not None else set()
                if {"DiagnosticSnapshot", "BaseException"} <= kinds and kinds & {"Template", "LiteralString"}:
                    mixed_parameters[definition.name] = (index, parameter.arg)
    for path, tree in trees.items():
        names = set(semantic_constructors)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                names.update(alias.asname or alias.name for alias in node.names if alias.name in semantic_constructors)
        semantic_aliases[path] = names
    findings = []
    for path, tree in trees.items():
        parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
        carriers = dict(mixed_parameters)
        for imported in ast.walk(tree):
            if isinstance(imported, ast.ImportFrom):
                carriers.update({alias.asname or alias.name: mixed_parameters[alias.name] for alias in imported.names if alias.name in mixed_parameters})
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            base_call = node in diagnostic_base_calls
            observation = _name(node.func) in carriers or _name(node.func) in {name + ".from_message" for name in snapshot_symbols[path]}
            if not observation and not base_call and (_name(node.func) not in aliases[path] or _name(node.func) in semantic_aliases[path]):
                continue
            parameter = carriers[_name(node.func)][1] if _name(node.func) in carriers else message_parameters.get(_name(node.func), "message")
            offset = carriers[_name(node.func)][0] if _name(node.func) in carriers else diagnostic_base_calls[node] if base_call else 0
            message = node.args[offset] if len(node.args) > offset else next((item.value for item in node.keywords if item.arg == parameter), None)
            if message is None:
                continue
            function = parents.get(node)
            while function is not None and not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                function = parents.get(function)
            forwarded = (isinstance(message, ast.Name) and isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)) and
                         _message_parameter(function, message.id))
            template_node = getattr(ast, "TemplateStr", ())
            literal_or_template = ((isinstance(message, ast.Constant) and type(message.value) is str) or
                                   isinstance(message, template_node))
            # Mixed carriers intentionally accept original exception/snapshot
            # references. Their types own indirect admission; reject visible
            # flattening here without pretending to infer arbitrary dataflow.
            if (_preformatted(message) if observation else not literal_or_template and not forwarded):
                findings.append((path, node.lineno, "use a t-string or literal diagnostic message"))
            enclosing = parents.get(node)
            while enclosing is not None and not isinstance(enclosing, (ast.ExceptHandler, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                enclosing = parents.get(enclosing)
            if isinstance(enclosing, ast.ExceptHandler) and enclosing.name:
                for child in ast.walk(message):
                    if isinstance(child, FIELD_NODES) and any(isinstance(value, ast.Name) and value.id == enclosing.name for value in ast.walk(child.value)):
                        findings.append((path, node.lineno, "preserve the exception with raise/from cause, not message interpolation"))
                        break
            for child in ast.walk(message):
                if isinstance(child, FIELD_NODES) and child.format_spec is not None:
                    if any(isinstance(part, ast.FormattedValue) for part in ast.walk(child.format_spec)):
                        findings.append((path, node.lineno, "diagnostic format specs must be literal"))
    return findings


class DiagnosticMessagePostureTests(unittest.TestCase):
    @unittest.skipUnless(hasattr(ast, "TemplateStr"), "Template checks require Python 3.14")
    def test_observations_and_mixed_carriers_reject_visible_preformatting(self):
        prefix = (
            "from nmr_diagnostics import DiagnosticSnapshot as Snapshot\n"
            "from string.templatelib import Template\n"
            "from typing import LiteralString\n"
            "class InspectionIssue:\n"
            "    def __init__(self, source, diagnostic: Snapshot | BaseException | Template | LiteralString):\n"
            "        if isinstance(diagnostic, BaseException): self.error = diagnostic\n"
            "        elif isinstance(diagnostic, Snapshot): self.error = diagnostic\n"
            "        else: self.error = Snapshot.from_message(diagnostic)\n"
        )
        for argument in ('f"{private_value=}"', 'str(private_value)', 'repr(private_value)', 'format(private_value)', '"value={}".format(private_value)', 'template.format(private_value)', 'template.format_map(private_value)'):
            for call in (f"InspectionIssue(source, {argument})", f"Snapshot.from_message({argument})"):
                with self.subTest(call=call):
                    self.assertEqual(1, len(diagnostic_findings({"inspection.py": prefix + call + "\n"})))
        for call in ('InspectionIssue(source, original_error)', 'InspectionIssue(source, diagnostic=original_snapshot)', 'InspectionIssue(source, t"{points=}")', 'Snapshot.from_message(t"{points=}")'):
            self.assertEqual([], diagnostic_findings({"inspection.py": prefix + call + "\n"}))
        self.assertEqual([], diagnostic_findings({"inspection.py": prefix, "reader.py": "from .inspection import InspectionIssue as Issue\nIssue(source, original_error)\n"}))
        self.assertEqual(1, len(diagnostic_findings({"inspection.py": prefix, "reader.py": "from .inspection import InspectionIssue as Issue\nIssue(source, f'{points=}')\n"})))

    @unittest.skipUnless(hasattr(ast, "TemplateStr"), "Template checks require Python 3.14")
    def test_semantic_constructors_check_their_base_message_not_their_facts(self):
        source = (
            "from nmr_diagnostics import DiagnosticError\n"
            "class ScopeLimitError(DiagnosticError):\n"
            "    def __init__(self, source: SourceRef, inspection_budget: int):\n"
            "        super().__init__(t'Cannot read within {inspection_budget=}')\n"
            "ScopeLimitError(source, inspection_budget)\n"
        )
        self.assertEqual([], diagnostic_findings({"access.py": source}))
        self.assertEqual(1, len(diagnostic_findings({"access.py": source.replace("t'Cannot", "f'Cannot")})))
        self.assertEqual([], diagnostic_findings({"access.py": source, "reader.py": "from .access import ScopeLimitError as Limit\nraise Limit(source, budget)\n"}))

    def test_aliases_and_domain_subclasses_reject_preformatted_messages(self):
        source = (
            "from nmr_diagnostics import DiagnosticError as Error\n"
            "class SpectrumReadError(Error, ValueError): pass\n"
            "raise SpectrumReadError(f'{points=}')\n"
        )
        self.assertEqual([("reader.py", 3, "use a t-string or literal diagnostic message")], diagnostic_findings({"reader.py": source}))

    def test_selected_domain_definition_and_imported_alias_are_followed(self):
        sources = {
            "errors.py": "from nmr_diagnostics import DiagnosticError\nclass SpectrumReadError(DiagnosticError): pass\n",
            "reader.py": "from .errors import SpectrumReadError as Rejected\nraise Rejected(str(error))\n",
        }
        self.assertEqual(1, len(diagnostic_findings(sources)))

    def test_native_errors_and_contextual_chaining_are_not_repackaging(self):
        source = (
            "from nmr_diagnostics import DiagnosticError\n"
            "try: work()\n"
            "except ValueError as cause:\n"
            "    raise DiagnosticError('Cannot decode pair') from cause\n"
            "raise ValueError(f'{points=}')\n"
        )
        self.assertEqual([], diagnostic_findings({"reader.py": source}))

    def test_unclassified_variables_and_subscripts_are_rejected(self):
        for argument in ("dynamic_text", "error.args[0]", "make_text()", "str(error)"):
            source = "from nmr_diagnostics import DiagnosticError\nraise DiagnosticError(" + argument + ")\n"
            self.assertEqual(1, len(diagnostic_findings({"reader.py": source})))

    def test_typed_forwarder_checks_its_callers_without_repackaging(self):
        source = (
            "from nmr_diagnostics import DiagnosticError\n"
            "from typing import LiteralString\n"
            "def reject(reason: LiteralString):\n"
            "    raise DiagnosticError(reason)\n"
            "reject('known reason')\n"
        )
        self.assertEqual([], diagnostic_findings({"reader.py": source}))
        self.assertEqual(1, len(diagnostic_findings({"reader.py": source + "reject(dynamic_text)\n"})))
        self.assertEqual(1, len(diagnostic_findings({"reader.py": source + "reject(f'{points=}')\n"})))
        self.assertEqual(1, len(diagnostic_findings({"reader.py": source + "reject(reason=f'{points=}')\n"})))

    @unittest.skipUnless(hasattr(ast, "TemplateStr"), "Template checks require Python 3.14")
    def test_templates_preserve_facts_but_not_flattened_causes(self):
        prefix = "from nmr_diagnostics import DiagnosticError\n"
        self.assertEqual([], diagnostic_findings({"reader.py": prefix + 'raise DiagnosticError(t"{points=}")\n'}))
        source = prefix + 'try: work()\nexcept ValueError as cause:\n    raise DiagnosticError(t"{cause=}")\n'
        self.assertEqual(1, len(diagnostic_findings({"reader.py": source})))
        source = prefix + 'raise DiagnosticError(t"{points=:{width}}")\n'
        self.assertEqual(1, len(diagnostic_findings({"reader.py": source})))

    def test_owned_diagnostic_messages_preserve_deferred_evidence(self):
        sources = {str(path): path.read_text(encoding="utf-8") for path in python_sources(production_only=True)}
        self.assertEqual([], diagnostic_findings(sources))
