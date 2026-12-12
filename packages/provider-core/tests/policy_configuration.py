"""Find SDK policy defaults and overrides that bypass their configuration owner."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
import re


@dataclass(frozen=True)
class PolicyFinding:
    source_path: Path
    line_number: int
    policy_field: str
    problem: str = "hardcoded policy value"


def _name(expression: ast.expr) -> str:
    match expression:
        case ast.Name(id=name) | ast.Attribute(attr=name):
            return name
        case _:
            return ""


def _literal(expression: ast.expr, bindings: dict[str, ast.expr], seen: frozenset[str] = frozenset()) -> bool:
    match expression:
        case ast.Constant(value=value):
            return (value is not None)
        case ast.Name(id=name) if (name in bindings) and (name not in seen):
            return _literal(bindings[name], bindings, seen | {name})
        case ast.Name(id=name) if name.isupper() and (name not in bindings):
            return True
        case ast.UnaryOp(operand=operand):
            return _literal(operand, bindings, seen)
        case ast.BinOp(left=left, right=right):
            return _literal(left, bindings, seen) and _literal(right, bindings, seen)
        case ast.Tuple(elts=members) | ast.List(elts=members) | ast.Set(elts=members):
            return any(_literal(member, bindings, seen) for member in members)
        case ast.Call(func=constructor) if _name(constructor) in {"field", "frozenset", "tuple", "set"}:
            return (
                any(
                    _literal(argument, bindings, seen)
                    for argument in expression.args
                ) or
                any(
                    _literal(keyword.value, bindings, seen)
                    for keyword in expression.keywords
                    if keyword.arg == "default"
                )
            )
        case _:
            return False


@dataclass(frozen=True)
class _PolicyDeclaration:
    positional_fields: tuple[str, ...]
    policy_fields: frozenset[str]


def _policy_declarations(trees: dict[Path, ast.Module]) -> dict[str, _PolicyDeclaration]:
    declarations = {}

    for syntax_tree in trees.values():
        for declaration in ast.walk(syntax_tree):
            if (
                not isinstance(declaration, ast.ClassDef) or
                not declaration.name.endswith(
                    ("Policy", "Limits", "Settings", "Offering")
                )
            ):
                continue

            decorators = [
                decorator
                for decorator in declaration.decorator_list
                if _name(decorator.func if isinstance(decorator, ast.Call) else decorator) == "dataclass"
            ]

            if not decorators:
                continue

            keyword_only = any(
                (
                    isinstance(decorator, ast.Call) and
                    any(
                        (
                            (keyword.arg == "kw_only") and
                            isinstance(keyword.value, ast.Constant) and
                            (keyword.value.value is True)
                        )
                        for keyword in decorator.keywords
                    )
                )
                for decorator in decorators
            )

            fields = [
                field
                for field in declaration.body
                if isinstance(field, ast.AnnAssign) and isinstance(field.target, ast.Name)
            ]

            declarations[declaration.name] = _PolicyDeclaration(
                () if keyword_only else tuple(
                    field.target.id
                    for field in fields
                ),
                frozenset(
                    field.target.id
                    for field in fields
                    if
                    not declaration.name.endswith("Offering") or
                    any(
                        (isinstance(annotation, ast.Name) and (annotation.id in {"int", "float", "bool"}))
                        for annotation in ast.walk(field.annotation)
                    )
                ),
            )

    return declarations


class _ModulePolicyVisitor(ast.NodeVisitor):
    """Keep each diagnostic and its policy context bound to one source module."""

    def __init__(
        self,
        source_path: Path,
        source_text: str,
        syntax_tree: ast.Module,
        declarations: dict[str, _PolicyDeclaration]
    ) -> None:
        self.source_path = source_path
        self.source_lines = source_text.splitlines()
        self.declarations = declarations

        self.policy_fields = frozenset(
            field
            for declaration in declarations.values()
            for field in declaration.policy_fields
        )

        self.bindings = {
            target.id: assignment.value
            for assignment in syntax_tree.body
            if isinstance(assignment, ast.Assign)
            for target in assignment.targets
            if isinstance(target, ast.Name)
        }

        self.findings: list[PolicyFinding] = []

    def report(self, node: ast.AST, policy_field: str, problem: str = "hardcoded policy value") -> None:
        # Fixed protocol or ownership invariants need a local explanation.
        nearby_source = "\n".join(self.source_lines[max(0, node.lineno - 3) : node.lineno])

        if not re.search(r"# configuration-invariant:\s+\S", nearby_source):
            self.findings.append(PolicyFinding(self.source_path, node.lineno, policy_field, problem))

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        if node.name in self.declarations:
            for field in node.body:
                if (
                    isinstance(field, ast.AnnAssign) and
                    isinstance(field.target, ast.Name) and
                    (field.target.id in self.declarations[node.name].policy_fields) and
                    (field.value is not None) and
                    _literal(field.value, self.bindings)
                ):
                    self.report(field, field.target.id)

        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        parameters = [*node.args.posonlyargs, *node.args.args]

        defaults = (
            list(zip(parameters[-len(node.args.defaults) :], node.args.defaults, strict=True))
            if node.args.defaults
            else []
        )

        defaults.extend(zip(node.args.kwonlyargs, node.args.kw_defaults, strict=True))

        for (parameter, default) in defaults:
            if (default is not None) and (parameter.arg in self.policy_fields) and _literal(default, self.bindings):
                self.report(default, parameter.arg)

        self.generic_visit(node)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Call(self, node: ast.Call) -> None:
        if _name(node.func) in {"require_positive_number", "require_nonnegative_number"}:
            for argument in node.args:
                argument_name = _name(argument)

                if (argument_name == "seconds") or argument_name.endswith("_seconds"):
                    self.report(argument, argument_name, "runtime duration uses generic numeric admission")

        declaration = self.declarations.get(_name(node.func))

        if declaration is not None:
            for (policy_field, argument) in zip(declaration.positional_fields, node.args):
                if (policy_field in declaration.policy_fields) and _literal(argument, self.bindings):
                    self.report(argument, policy_field)

        for keyword in node.keywords:
            if (keyword.arg in (self.policy_fields | {"limit"})) and _literal(keyword.value, self.bindings):
                self.report(keyword.value, keyword.arg)

        self.generic_visit(node)


def policy_findings(sources: dict[Path, str]) -> list[PolicyFinding]:
    """Discover SDK policy records and inspect their source composition.

    This is a source canary, not universal inference of operational decisions.
    Runtime tests separately vary settings and observe the real consuming owner.
    Wire adapters and upstream contracts stay outside this policy inventory.
    """

    syntax_trees = {
        source_path: ast.parse(source_text, filename=str(source_path))
        for (source_path, source_text) in sources.items()
    }

    declarations = _policy_declarations(syntax_trees)
    findings = []

    for (source_path, syntax_tree) in syntax_trees.items():
        visitor = _ModulePolicyVisitor(source_path, sources[source_path], syntax_tree, declarations)

        visitor.visit(syntax_tree)
        findings.extend(visitor.findings)

    return sorted(set(findings), key=lambda finding: (finding.source_path, finding.line_number, finding.policy_field))
