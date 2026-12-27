"""The billing guards moved to ``saf_testkit.billing``.

This name stays until the private acceptance run uses the new one.
"""

import sys

from saf_testkit import billing

sys.modules[__name__] = billing  # the same module, so there is one set of guards
