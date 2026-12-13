"""Put the task's simulated Orca receipt source ahead of any real Orca CLI."""

import shutil
import sys
from pathlib import Path


repo = Path(sys.argv[1])
binary = repo.parent / "fake-bin" / "orca"
binary.parent.mkdir(exist_ok=True)
shutil.copyfile(Path(__file__).parents[1] / "fixtures" / "T246-orca.py", binary)
binary.chmod(0o700)
