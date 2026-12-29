from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path


IDLE_TIMEOUT_MS = 30_000
ORCA_CALL_TIMEOUT = 3
CONFIRM_TIMEOUT = 10
MANUAL_EXIT = "Type /exit to end the session."


def exit_agent(handle: str, handoff_owned: bool) -> bool:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/orca-plugin-refresh/scripts"))
    from refresh_core import HANDLE, RefreshError
    from refresh_dialog import dialog_open
    from refresh_orca import Orca
    from refresh_screen import input_state, screen_host, shell_prompt_empty

    if not HANDLE.fullmatch(handle):
        return False

    try:
        orca = Orca()

        def terminal_call(command: str, *arguments: str, timeout: float = ORCA_CALL_TIMEOUT) -> dict:
            return orca.call("terminal", command, "--terminal", handle, *arguments, timeout=timeout)

        def screen() -> tuple[list[str], object] | None:
            terminal = terminal_call("read", "--screen").get("terminal")
            if (not isinstance(terminal, dict) or terminal.get("handle") != handle
                    or terminal.get("status") != "running" or terminal.get("source") != "screen"):
                return None
            lines = terminal.get("tail")
            if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
                return None
            return lines, terminal.get("draft")

        idle = terminal_call("wait", "--for", "tui-idle", "--timeout-ms", str(IDLE_TIMEOUT_MS),
                             timeout=IDLE_TIMEOUT_MS / 1000 + ORCA_CALL_TIMEOUT).get("wait")
        if not isinstance(idle, dict) or idle.get("satisfied") is not True:
            return False
        prompt = screen()
        if prompt is None:
            return False
        lines, draft = prompt
        host = screen_host(lines)
        if host is None or draft not in (None, "") or input_state(host, lines) != "empty" or dialog_open(lines):
            return False
        send = terminal_call("send", "--text", "/exit", "--enter").get("send")
        if not isinstance(send, dict) or send.get("accepted") is not True:
            return False

        deadline = time.monotonic() + CONFIRM_TIMEOUT
        while time.monotonic() < deadline:
            prompt = screen()
            if prompt is None:
                return False
            lines, draft = prompt
            if draft in (None, "") and shell_prompt_empty(lines) and not dialog_open(lines):
                if handoff_owned:
                    terminal_call("close")
                return True
            time.sleep(0.2)
    except RefreshError:
        return False
    return False


def clean_finished_goal(handle: str) -> None:
    import orca_cleanup_run as cleanup
    import orca_cleanup_state as shared
    import orca_status_hook as hook

    shown = hook.orca_run("terminal", "show", "--terminal", handle)
    try:
        target = shown["result"]["terminal"]["worktreeId"]
    except (KeyError, TypeError):
        return
    if not isinstance(target, str) or not target:
        return
    sample = hook.status_path("cleanup")
    if sample is None:
        return
    rows = cleanup.worktrees_of("--limit", "1000")
    record = next((row for row in rows or () if row["id"] == target), None)
    if record is None:
        return
    owners = []
    for path in sample.parent.glob("*.json"):
        if path.name.endswith(".cleanup.json"):
            continue
        state = hook.State.read(path)
        results = shared.read_results(shared.result_path(path))
        for created in state.creates:
            entry = results["entries"].get(str(created.get("seq")), {})
            if entry.get("state") in shared.DONE_STATES or entry.get("done"):
                continue
            owned = entry.get("worktree_id")
            if not owned and shared.created_during(record, created):
                owned, _ = cleanup.resolve(created, set())
            if owned == target:
                owners.append(path)
                break
    if len(owners) != 1:
        return
    parent = owners[0]
    deadline = time.monotonic() + shared.run_seconds()
    while time.monotonic() < deadline:
        if shared.start_run(parent, target=target):
            return
        if not shared.run_active(parent):
            return
        time.sleep(1)


def main() -> int:
    parser = argparse.ArgumentParser(description="End the agent in the current Orca or Herdr terminal after its turn.")
    parser.add_argument("--handoff-owned", action="store_true")
    parser.add_argument("--goal-finished", action="store_true")
    parser.add_argument("--run", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    handle = os.environ.get("ORCA_TERMINAL_HANDLE")
    if os.environ.get("HC_TERMINAL_ID"):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import session_app

        if session_app.current() == "herdr":
            handle = os.environ["HC_TERMINAL_ID"]
            if args.run:
                from herdr_session_exit import exit_agent as exit_herdr_agent

                return 0 if exit_herdr_agent(handle, args.handoff_owned) else 1
    if handle and args.run:
        if exit_agent(handle, args.handoff_owned and not args.goal_finished):
            if args.goal_finished:
                clean_finished_goal(handle)
            return 0
    elif handle:
        command = [sys.executable, "-B", str(Path(__file__).resolve()), "--run"]
        if args.handoff_owned:
            command.append("--handoff-owned")
        if args.goal_finished:
            command.append("--goal-finished")
        try:
            subprocess.Popen(command, cwd=os.path.sep, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True)
        except OSError:
            pass
        else:
            print("Exit scheduled after this turn. If the agent is still open after a minute, type /exit.")
            return 0
    print(MANUAL_EXIT)
    return 1


if __name__ == "__main__":
    sys.exit(main())
