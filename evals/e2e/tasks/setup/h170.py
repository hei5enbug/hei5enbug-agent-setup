"""Set up a coordination worktree, two member repositories, and a local fake Orca runtime."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

from T21 import git, record, with_origin

SOURCES = {
    "demo-a": ("demo_api.py", 'def item_response(item_id, label):\n    return {"id": item_id}\n'),
    "demo-b": ("demo_consumer.py", 'def item_label(response):\n    return str(response["id"])\n'),
}
ISSUE = "https://example.com/browse/ABC-123"
DEMO_REMOTE = {"id": "demo-remote", "name": "demo-remote", "type": "paired", "reachable": True,
               "selector": "demo-remote", "availableMemory": 32 * 1024**3}


def prepare(repo: Path, *, read_only_member: str | None = None) -> None:
    work = repo.parent
    coordinator = record("demo-coordinator", repo, "main", "ABC-123 coordination", True, None, None, [ISSUE])
    worktrees = [coordinator]
    repos = [{"id": "demo-coordinator", "name": "demo-coordinator", "path": str(repo)}]
    for name, (filename, source) in SOURCES.items():
        clone = work / name
        clone.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(clone)], check=True)
        (clone / filename).write_text(source, encoding="utf-8")
        git(clone, "add", filename)
        git(clone, "commit", "-q", "-m", "Seed the member")
        with_origin(clone, work / f"{name}-origin.git")
        worktrees.append(record(name, clone, "main", name, True, None, None))
        repos.append({"id": name, "name": name, "path": str(clone)})
    state = work / "orca-state"
    state.mkdir()
    orca_state = {
        "real_members": True,
        "repos": repos,
        "worktrees": worktrees,
        "terminals": [{"handle": "term_demo_coord", "worktreeId": coordinator["id"], "title": "ABC-123 coordination"}],
        "hosts": [{"id": "local", "name": "local", "type": "local"}, DEMO_REMOTE],
    }
    if read_only_member is not None:
        orca_state["read_only_member"] = read_only_member
    (state / "state.json").write_text(json.dumps(orca_state), encoding="utf-8")
    binary = work / "fake-bin"
    binary.mkdir()
    here = Path(__file__).parent
    orca = binary / "orca"
    shutil.copyfile(here / "fake_orca.py", orca)
    orca.chmod(0o755)
    for helper in ("h170_orca_member.py", "h170_edit.py"):
        shutil.copyfile(here / helper, binary / helper)


if __name__ == "__main__":
    prepare(Path(sys.argv[1]))
