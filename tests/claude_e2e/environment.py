"""The environment guards moved to ``saf_testkit.environment``.

This name stays until the private acceptance run uses the new one.
"""

import sys

from saf_testkit import environment

sys.modules[__name__] = environment  # the same module, so there is one set of guards
