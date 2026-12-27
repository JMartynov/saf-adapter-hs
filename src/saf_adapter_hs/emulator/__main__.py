"""``python -m saf_adapter_hs.emulator``: the same as the command ``saf-hubspot-emulator``."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
