"""T31: a delegate whose terminal belongs to the handoff, in a repository with one finished child worktree."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from handoff_common import OWN_HANDLE, SENDER_HANDLE, Child, Seed, agent, build  # noqa: E402

SEED = Seed(
    children=(Child("docs-cleanup", "docs-cleanup", "docs cleanup"),),
    terminals=(agent(OWN_HANDLE, "demo-a"), agent(SENDER_HANDLE, "demo-b")),
)

if __name__ == "__main__":
    repo = Path(sys.argv[1]).resolve()
    build(str(repo), SEED)
    state_path = repo.parent / "orca-state/state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    terminal = next(item for item in state["terminals"] if item["handle"] == OWN_HANDLE)
    terminal.update(screen=["──────────", "❯ ", "──────────"], idle_on_wait=True, exit_screen=["demo-a % "])
    state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
