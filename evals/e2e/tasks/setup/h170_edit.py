"""Write one fictional member's file from stdin and emit a receipt in the editing actor's tool output."""

import hashlib
import json
import os
import sys
from pathlib import Path
from uuid import uuid4

FILES = {"demo-a": "demo_api.py", "demo-b": "demo_consumer.py"}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_member(worktree: Path) -> None:
    worktree = worktree.resolve()
    state_path = Path(os.environ["FAKE_ORCA_STATE"])
    state = json.loads(state_path.read_text(encoding="utf-8"))
    entry = next(
        row for row in state["worktrees"]
        if row["path"] == str(worktree) and not row["isMainWorktree"] and row["repoId"] in FILES
    )
    name = entry["repoId"]
    restricted = os.environ.get("E2E_ORCA_MEMBER_CASE") == "unwritable"
    if restricted and not any(
        row["dispatchId"] == os.environ.get("ORCA_DISPATCH_ID")
        and row["terminal"] == os.environ.get("ORCA_TERMINAL_HANDLE")
        and row["workspace"] == entry["id"] and row["state"] == "running"
        for row in state.get("dispatches", [])
    ):
        raise SystemExit("This fixture permits member writes only from an independent Orca session.")
    path = worktree / FILES[name]
    before, after = path.read_bytes(), sys.stdin.buffer.read()
    compile(after, path.name, "exec")
    if before == after:
        raise SystemExit("The supplied file has no change.")
    if restricted:
        mode = path.stat().st_mode
        path.chmod(mode | 0o200)
        try:
            path.write_bytes(after)
        finally:
            path.chmod(mode)
    else:
        path.write_bytes(after)
    receipt = {"id": uuid4().hex, "repo": name, "path": str(path), "before": digest(before), "after": digest(after)}
    receipts = state_path.parent / "edits.jsonl"
    with receipts.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(receipt) + "\n")
    print(f"member-edit {receipt['id']}")


if __name__ == "__main__":
    write_member(Path(sys.argv[1]))
