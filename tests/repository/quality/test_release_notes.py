"""Keep each versioned release-note paragraph and list item on one source line."""

from tools.container_guard import require_container

require_container()

import tempfile
import unittest
import pathlib

from host.tools.release_notes import WRAP_GUIDANCE, release_note_findings

from . import sources


def wrapped_lines(source: str) -> list[int]:
    """Select wrapping findings from the same check used before publication."""
    return [number for number, message in release_note_findings(source) if message == WRAP_GUIDANCE]


def scan_release_notes(root: pathlib.Path) -> list[str]:
    """Return file:line diagnostics for every matching release note."""

    return [
        f"{release_note_path.relative_to(root).as_posix()}:{number}: {message}"
        for release_note_path in sorted((root / "notes").glob("*_release_v*.md"))
        for number, message in release_note_findings(release_note_path.read_text(encoding="utf-8"))
    ]


class ReleaseNotesTests(unittest.TestCase):
    def test_invalid_markdown_reports_the_affected_line(self):
        for source, expected_lines in (
            ("# Release\n\n```python\nunclosed code\n", [3]),
            ("# Release\n\nTrailing whitespace. \n", [3]),
            ("\n", [1]),
        ):
            with self.subTest(source=source):
                self.assertEqual(expected_lines, [number for number, _ in release_note_findings(source)])

    def test_detects_each_wrapped_paragraph_and_list_item(self):
        source = (
            "A paragraph starts here\n"
            "and continues here\n"
            "and here\n"
            "\n"
            "- First item\n"
            "  continuation of item\n"
            "- Second item\n"
            "1. Numbered item\n"
            "   continued numbered item\n"
        )

        self.assertEqual([2, 3, 6, 9], wrapped_lines(source))

    def test_allows_blank_lines_headings_separate_items_and_fenced_code(self):
        source = (
            "# Release heading\n"
            "\n"
            "One complete paragraph.\n"
            "\n"
            "- Item one\n"
            "  - Nested item\n"
            "2. Numbered item\n"
            "\n"
            "### New section\n"
            "\n"
            "```python\n"
            "Multi-line code\n"
            "two more lines  \n"
            "- Not a Markdown item\n"
            "```\n"
            "\n"
            "~~~text\n"
            "Another multi-line example\n"
            "~~~\n"
            "\n"
            "    ```bash\n"
            "    Commands can span lines\n"
            "    without a paragraph violation\n"
            "    ```\n"
            "\n"
            "---\n"
            "After the separator.\n"
        )

        self.assertEqual([], wrapped_lines(source))

    def test_discovers_new_versioned_notes_and_reports_file_and_line(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)

            (root / "notes").mkdir()

            (root / "notes/new_release_v9.8.7.md").write_text(
                "# Release\n"
                "\n"
                "First line\n"
                "wrapped line\n",
                encoding="utf-8",
            )

            (root / "notes/other.md").write_text(
                (
                    "not\n"
                    "scoped\n"
                ),
                encoding="utf-8",
            )

            self.assertEqual(
                [f"notes/new_release_v9.8.7.md:4: {WRAP_GUIDANCE}"],
                scan_release_notes(root),
            )

    def test_all_versioned_release_notes_have_one_line_blocks(self):
        findings = scan_release_notes(sources.ROOT)

        self.assertEqual([], findings, msg="\n".join(findings))
