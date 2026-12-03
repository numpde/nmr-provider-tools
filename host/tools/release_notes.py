"""Check release-note paragraphs and Markdown structure before building a release."""

import argparse
from pathlib import Path
import re
import sys


# repo-check: allow-module-constant
WRAP_GUIDANCE = "Keep each paragraph or list item on one source line; remove hard wrapping."

# Markdown block markers are shared by preparation and repository checks.
# repo-check: allow-module-constant
_FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})")
# repo-check: allow-module-constant
_HEADING = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")
# repo-check: allow-module-constant
_SEPARATOR = re.compile(r"^ {0,3}(?:[-*_][ \t]*){3,}$|^ {0,3}=+[ \t]*$")
# repo-check: allow-module-constant
_LIST_ITEM = re.compile(r"^[ \t]*(?:[-+*]|[0-9]{1,9}[.)])[ \t]+\S")


def release_note_findings(source: str) -> list[tuple[int, str]]:
    """Find wrapped prose, trailing whitespace outside code and unclosed fences."""
    if not source.strip():
        return [(1, "Write release notes before preparing this release.")]

    findings = []
    previous = None
    fence = None
    fence_line = None

    for number, line in enumerate(source.splitlines(), 1):
        if fence is not None:
            marker = fence[0]

            if re.fullmatch(rf"[ \t]*{re.escape(marker)}{{{len(fence)},}}[ \t]*", line):
                fence = None

            continue

        if line != line.rstrip(" \t"):
            findings.append((number, "Remove trailing whitespace."))

        opening = _FENCE.match(line)

        if opening:
            fence = opening.group(1)
            fence_line = number
            previous = None
        elif (not line.strip()) or _HEADING.match(line) or _SEPARATOR.match(line):
            previous = None
        elif _LIST_ITEM.match(line):
            previous = "item"
        else:
            if previous is not None:
                findings.append((number, WRAP_GUIDANCE))

            previous = "paragraph"

    if fence is not None:
        findings.append((fence_line, "Close the code fence opened here."))

    return findings


def main() -> int:
    """Check the exact note files selected by the caller without modifying them."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("notes", nargs="+", type=Path)
    arguments = parser.parse_args()
    failed = False

    for note_path in arguments.notes:
        try:
            source = note_path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as failure:
            print(f"{note_path}: Cannot read release notes as UTF-8: {failure}", file=sys.stderr)
            return 2

        for number, message in release_note_findings(source):
            print(f"{note_path}:{number}: {message}", file=sys.stderr)
            failed = True

    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
