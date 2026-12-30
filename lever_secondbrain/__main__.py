"""Allow `python3 -m lever_secondbrain ...` invocation."""

from __future__ import annotations

import sys

from lever_secondbrain.cli import main

if __name__ == "__main__":
    sys.exit(main())
