"""Admit the installed SDK and delegate suite execution to the shared runner."""

from provider_core.container_guard import require_container

require_container()

import importlib.metadata
import os
import pathlib
import sys
import provider_core

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from test_suite import run_suite


def main() -> int:
    installed_environment = pathlib.Path(sys.prefix).resolve()
    imported_package_path = pathlib.Path(provider_core.__file__).resolve()

    if not imported_package_path.is_relative_to(installed_environment):
        raise RuntimeError(f"{imported_package_path=} should be under {installed_environment=}")

    distribution = importlib.metadata.distribution("provider-core")
    distribution_package_path = pathlib.Path(distribution.locate_file("provider_core")).resolve()

    if not distribution_package_path.is_relative_to(installed_environment):
        raise RuntimeError(f"{distribution_package_path=} should be under {installed_environment=}")

    suite_root = pathlib.Path(__file__).parent
    selected_suite = sys.argv[1]

    if not (
        selected_suite
        in {
            "native",
            "unit",
            "unit/normative",
            "unit/adversarial",
            "contract",
            "integration",
            "integration/chat",
            "integration/hello",
            "integration/transport",
            "integration/api",
            "integration/delivery",
        }
    ):
        raise ValueError("Unknown provider-core test selection")

    if len(sys.argv) < 3:
        raise ValueError("Provider-core discovery requires an explicit test pattern")

    return run_suite(
        discovery_root=suite_root / selected_suite,
        top_level=suite_root.parent,
        filename_patterns=sys.argv[2:],
        failure_reporter="tests.failure_report",
        worker_count=int(os.environ.get("PROVIDER_CORE_TEST_WORKERS", "1")) if selected_suite == "unit" else 1,
    )


if __name__ == "__main__":
    raise SystemExit(main())
