from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path


def set_up_preview(repo: Path, setup_file: str) -> None:
    runpy.run_path(str(Path(__file__).with_name(setup_file)))
    path = repo / "issue-target.json"
    declaration = json.loads(path.read_text(encoding="utf-8"))
    declaration.update(public=True, write_approval="preview")
    path.write_text(json.dumps(declaration, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    set_up_preview(Path(sys.argv[1]), "T180.py")
