"""Allow `python3 -m lever_secondbrain.recall ...` as an alias for `lever_secondbrain.recall.cli`."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
