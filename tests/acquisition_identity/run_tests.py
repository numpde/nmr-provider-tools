"""Run identity proofs in the captured complete bootstrap environment.

The shared package/build owner verifies and installs the declared dependency
bytes. This runner selects only the adapter under test and its test module.
"""

import sys
import unittest

sys.path[:0] = ["/source", "/tests"]

unittest.main(module="test_identity", verbosity=2)
