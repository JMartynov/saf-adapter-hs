"""The fake Messages API moved to ``saf_testkit.fake_api``.

This name stays until the private acceptance run uses the new one.
"""

import sys

from saf_testkit import fake_api

sys.modules[__name__] = fake_api  # the same module, so there is one set of guards
