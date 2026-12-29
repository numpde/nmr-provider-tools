"""Render bounded operation failures after the native owner has retired."""

import os
import sys


def main() -> None:
    """Deliver the retained failure and success streams without losing causes."""
    (diagnostic, cause_path, report_path, success) = sys.argv[1:]
    status = 0

    if cause_path:
        try:
            with open(cause_path, "rb") as source:
                captured = source.read(4097)
        except OSError as error:
            diagnostic += f"Cannot read captured cleanup stderr at {cause_path}: {error}\n"
            status = 1
        else:
            if captured:
                text = captured[:4096].decode("utf-8", errors="backslashreplace")
                rendered = []

                for char in text:
                    if char.isprintable() or (char in ("\n", "\t")):
                        rendered.append(char)
                    else:
                        rendered.append(ascii(char)[1:-1])

                text = "".join(rendered)

                diagnostic += (
                    f"Cleanup stderr (control characters escaped; captured prefix at {cause_path}):\n"
                    f"{text}"
                )

                if not text.endswith("\n"):
                    diagnostic += "\n"

                if len(captured) > 4096:
                    diagnostic += "Cleanup stderr truncated after 4096 bytes.\n"

    if report_path:
        retained = diagnostic + f"Rendered operation error retained at {report_path}.\n"

        try:
            descriptor = os.open(report_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)

            with os.fdopen(descriptor, "w", encoding="utf-8") as record:
                record.write(retained)
        except OSError as error:
            diagnostic += f"Cannot retain rendered operation error at {report_path}: {error}\n"
            status = 1
        else:
            diagnostic = retained

    sys.stderr.write(diagnostic)

    if success:
        print(success.rstrip("\n"))

    raise SystemExit(status)


if __name__ == "__main__":
    main()
