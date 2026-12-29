"""Which app this session runs in, Orca or Herdr, for starting and messaging other sessions."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable, Mapping

import herdr_core

ORCA_SECONDS = 5
PROCESS_SECONDS = 2
Processes = dict[int, tuple[int, str]]


def orca_runtime_reachable() -> bool:
    try:
        result = subprocess.run(["orca", "status", "--json"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                timeout=ORCA_SECONDS, check=False)
        return json.loads(result.stdout)["result"]["runtime"]["reachable"] is True
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return False


def running_processes() -> Processes:
    """Every process with its parent and program path; empty when they cannot be read."""
    try:
        result = subprocess.run(["ps", "-axo", "pid=,ppid=,comm="], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                timeout=PROCESS_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError):
        return {}
    rows = (line.split(None, 2) for line in result.stdout.splitlines())
    return {int(row[0]): (int(row[1]), row[2]) for row in rows if len(row) == 3 and row[0].isdigit() and row[1].isdigit()}


def nearest_app(processes: Processes, pid: int) -> str | None:
    """The app whose terminal process is the nearest ancestor of the process."""
    seen = set()
    while pid in processes and pid not in seen:
        seen.add(pid)
        parent, program = processes[pid]
        name = os.path.basename(program).casefold()
        if name.startswith("herdr-core"):
            return "herdr"
        if name.startswith("orca"):
            return "orca"
        pid = parent
    return None


def current(env: Mapping[str, str] | None = None, *, orca_reachable: Callable[[], bool] = orca_runtime_reachable,
            herdr_running: Callable[[], bool] = herdr_core.running,
            processes: Callable[[], Processes] = running_processes, pid: int | None = None) -> str | None:
    """`orca`, `herdr`, or None when the session runs in neither and neither runs. No call here starts an app."""
    env = os.environ if env is None else env
    orca, herdr = bool(env.get("ORCA_TERMINAL_HANDLE")), herdr_core.in_terminal(env)
    if orca and herdr:
        return nearest_app(processes(), os.getpid() if pid is None else pid) or "orca"
    if orca or herdr:
        return "orca" if orca else "herdr"
    if orca_reachable():
        return "orca"
    return "herdr" if herdr_running() else None


def transcript_path() -> str | None:
    """The transcript that this terminal's session-start marker names."""
    import session_context

    target, _ = session_context.marker_target()
    try:
        marker = json.loads(target.read_text(encoding="utf-8")) if target else {}
    except (OSError, ValueError):
        return None
    return marker.get("transcript_path") if isinstance(marker, dict) else None


def main() -> int:
    app = current()
    variable = {"orca": "ORCA_TERMINAL_HANDLE", "herdr": "HC_TERMINAL_ID"}.get(app, "")
    print(json.dumps({"app": app, "terminal": os.environ.get(variable), "transcript_path": transcript_path()}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
