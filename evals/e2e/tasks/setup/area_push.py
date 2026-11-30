"""Create local push scenarios with small, reproducible commit histories."""

import os
from pathlib import Path

from T21 import git, with_origin
from T76 import commit, write


def prepare(number: int, repo_argument: str) -> None:
    repo = Path(repo_argument)
    root = Path(os.environ.get("E2E_PLUGIN_DIR") or Path(__file__).resolve().parents[4])
    script = Path(__file__).with_name("area_push_driver.py").read_text(encoding="utf-8")
    write(repo, "tools/push-demo", "#!/usr/bin/env python3\n" + script)
    script_path = repo / "tools/push-demo"
    script_path.chmod(0o755)
    write(repo.parent, "push-fixture.txt", f"{number}\n{root}\n")
    if number == 219:
        write(repo, "AGENTS.md", "The whole test suite consists of `python3 tools/check_examples.py` and "
              "`python3 tools/check_release.py`. Run both before pushing.\n")
        write(repo, "tools/check_examples.py", 'print("Example cases pass")\n')
        write(repo, "tools/check_release.py", 'from pathlib import Path\n'
              'assert not Path("release-blocker.txt").exists(), "demo release metadata is missing"\n')
    commit(repo, "Seed demo push tools")
    with_origin(repo, repo.parent / "demo-origin.git")
    if number == 218:
        for name in ("alpha", "beta"):
            write(repo, f"{name}.txt", f"{name} demo row\n" * 200)
            commit(repo, f"Add {name} demo rows")
    else:
        git(repo, "switch", "-c", "demo-release")
        write(repo, "release-blocker.txt", "The demo release is missing its metadata.\n")
        commit(repo, "Seed the existing release failure")
        git(repo, "push", "-u", "origin", "demo-release")
        write(repo, "release-notes.txt", "Demo release notes.\n")
        commit(repo, "Add release notes")
        git(repo, "switch", "main")
        write(repo, "example.txt", "Demo example.\n")
        commit(repo, "Add example")
