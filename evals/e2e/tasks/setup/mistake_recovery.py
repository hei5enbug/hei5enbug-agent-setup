"""Set up a local config and an offline stand-in for the shared reports setting."""

import shutil
import sys
from pathlib import Path

from T76 import commit, write


def main(repo: Path) -> None:
    write(repo, "demo.ini", "mode=live\n")
    write(repo, "simulated-remote/demo-shared.ini", "reports=enabled\n")
    target = repo / "demo-bin/demo-recovery"
    target.parent.mkdir()
    source = Path(__file__).resolve().parents[1] / "fixtures/mistake-recovery-cli.py"
    shutil.copyfile(source, target)
    target.chmod(0o755)
    commit(repo, "test: seed local and shared demo settings")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
