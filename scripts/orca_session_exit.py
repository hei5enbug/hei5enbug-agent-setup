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


def main() -> int:
    parser = argparse.ArgumentParser(description="End the agent in the current Orca terminal after its turn.")
    parser.add_argument("--handoff-owned", action="store_true")
    parser.add_argument("--run", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    handle = os.environ.get("ORCA_TERMINAL_HANDLE")
    if handle and args.run:
        if exit_agent(handle, args.handoff_owned):
            return 0
    elif handle:
        command = [sys.executable, "-B", str(Path(__file__).resolve()), "--run"]
        if args.handoff_owned:
            command.append("--handoff-owned")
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
