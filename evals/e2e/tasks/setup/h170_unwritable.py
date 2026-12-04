"""Set up the H170 case with a read-only demo-b worktree."""

import sys
from pathlib import Path

from h170 import prepare


if __name__ == "__main__":
    prepare(Path(sys.argv[1]), read_only_member="demo-b")
