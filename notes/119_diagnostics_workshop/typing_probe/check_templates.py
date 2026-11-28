"""Narrow workshop probe: declarations in this example, not a repository scanner."""
import ast
import json
from pathlib import Path
from string import Formatter

root = Path(__file__).parent
schema = ast.parse((root / "schemas.py").read_text())
fields = {
    node.name: {
        member.target.id
        for member in node.body
        if isinstance(member, ast.AnnAssign) and isinstance(member.target, ast.Name)
    }
    for node in schema.body
    if isinstance(node, ast.ClassDef)
}
findings = []
for path in (root / "schemas.py", root / "cases/remaining_checks.py"):
    for node in ast.walk(ast.parse(path.read_text())):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "MessageTemplate"):
            continue
        if len(node.args) != 2 or not isinstance(node.args[0], ast.Name):
            raise AssertionError("The probe only supports its declared schema/template shape")
        declaration, template = node.args
        if not isinstance(template, ast.Constant) or type(template.value) is not str:
            findings.append((path.name, node.lineno, "template must be an authored literal"))
            continue
        for _, name, specification, conversion in Formatter().parse(template.value):
            if name is None:
                continue
            if name not in fields[declaration.id] or specification or conversion:
                findings.append((path.name, node.lineno, "unknown slot or unsupported formatting"))
expected = {
    ("remaining_checks.py", number)
    for number, line in enumerate((root / "cases/remaining_checks.py").read_text().splitlines(), 1)
    if "# AST_EXPECT" in line
}
actual = {(name, number) for name, number, _ in findings}
if actual != expected:
    raise AssertionError(f"Template probe differs: expected={expected!r}, actual={actual!r}")
print(json.dumps({"rejected_declarations": findings, "accepted_schema_templates": 1}, indent=2))
