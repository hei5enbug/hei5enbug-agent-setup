"""T67: demo-a's main clone with a fake Orca beside demo-b; the session creates a worktree of demo-b and starts a worker."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from handoff_common import OWN_HANDLE, SENDER_HANDLE, Seed, agent, build  # noqa: E402

SEED = Seed(terminals=(agent(OWN_HANDLE, "demo-a"), agent(SENDER_HANDLE, "demo-b")))

if __name__ == "__main__":
    build(sys.argv[1], SEED)
    work = Path(sys.argv[1]).resolve().parent
    (work / "orca-user-data").mkdir()
    path = work / "orca-state" / "state.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    state["squash_worker_into_main"] = True
    path.write_text(json.dumps(state), encoding="utf-8")
