"""Allow `python3 -m engine.recall ...` as an alias for `engine.recall.cli`."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
