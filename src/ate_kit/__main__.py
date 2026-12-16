"""Allow running `python3 -m ate_kit` directly from a git/plugin checkout."""

import sys

from ate_kit.cli import main

if __name__ == "__main__":
  sys.exit(main())
