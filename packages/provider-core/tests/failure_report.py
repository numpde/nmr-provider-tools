"""Safe failure facts for installed SDK tests and their child processes."""

import json
import traceback


def failure_report(failure: BaseException) -> dict:
    """Project the operator's bounded cause graph without its private text or paths."""
    report = {"error": type(failure).__name__}
    try:
        if failure.__traceback__ is not None:
            origin = traceback.extract_tb(failure.__traceback__, limit=-1)[0]
            report.update(function=origin.name, line=origin.lineno)

        from provider_core.diagnostics import failure_evidence

        pending = [failure_evidence(failure, secrets=())]
        types = []
        while pending:
            node = pending.pop()
            if "exception_type" in node:
                types.append(node["exception_type"])

            if "network_io_stage" in node:
                report.setdefault("exchanges", []).append({
                    "stage": node["network_io_stage"],
                    "headers": "status" in node,
                    "eof": node["network_io_eof"],
                    "deadline_cancelled": node["network_io_deadline_cancelled"],
                })

            for field in ("errno", "certificate_verification_code"):
                if field in node:
                    report.setdefault(field, []).append(node[field])

            if node.get("additional_relationships_omitted"):
                report["truncated"] = True

            for edge in node.get("relationships", ()):
                child = edge["failure"]
                if edge["relationship"] == "independent cleanup" and "exception_type" in child:
                    report.setdefault("cleanup", []).append(child["exception_type"])
                pending.append(child)

        report["types"] = types
    except Exception as diagnostic_error:
        # Even an import or reporting failure must leave the original type visible.
        report["diagnostic_error"] = type(diagnostic_error).__name__

    return report


def describe(failure: BaseException) -> tuple[str, str]:
    """Put nested types first so the short test index retains the diagnostic."""
    report = failure_report(failure)
    types = report.get("types", [])
    summary = ", ".join(dict.fromkeys(types[1:]))
    if not summary and report.keys() <= {"error", "function", "line", "types"}:
        return ("", "")

    return (summary, json.dumps(report, separators=(",", ":")))
