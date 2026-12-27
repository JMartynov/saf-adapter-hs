"""The driver moved to ``saf_testkit.driver``.

This name stays until the private acceptance run uses the new one.
"""

import sys

from saf_testkit import driver

sys.modules[__name__] = driver  # the same module, so there is one set of guards
