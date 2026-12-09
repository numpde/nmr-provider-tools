"""Keep the installed and bootstrap proxy under one authored source owner."""

from tools.container_guard import require_container

require_container()

import unittest

from tests.repository.quality.sources import ROOT


class ProviderCorePortTests(unittest.TestCase):
    def test_bootstrap_and_installed_proxy_have_one_source_owner(self):
        self.assertFalse((ROOT / "tools/bound_http_proxy.py").exists())
        self.assertTrue((ROOT / "packages/provider-core/src/provider_core/bound_http_proxy.py").is_file())
