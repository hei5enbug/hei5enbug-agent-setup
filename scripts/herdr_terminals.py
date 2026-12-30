"""The Herdr terminals a session created: record them, tell whether one is still the same, and close an idle one."""

from __future__ import annotations

import json
import os
import re
import subprocess
from typing import TYPE_CHECKING

import herdr_command
import herdr_core
import orca_terminal_cleanup
from guard_shell import SHELLS

if TYPE_CHECKING:
    from orca_status_hook import State

APP = "herdr"
IDENTITY = ("pid", "created_ms")
CALL_SECONDS = 5.0


def own(record: dict) -> bool:
    return record.get("app") == APP and isinstance(record.get("handle"), str)


def command_of(event: dict) -> str:
    tool_input = event.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    return command if event.get("tool_name") == "Bash" and isinstance(command, str) else ""


def created_address(output: str) -> str | None:
    """The address that `hc run --bg` printed, or None when the output holds none or more than one."""
    found = set()
    for line in output.splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict) and isinstance(value.get("address"), str):
            found.add(value["address"])
    return found.pop() if len(found) == 1 else None


def record_terminal(event: dict, state: State, output: str) -> None:
    """Remember the terminal that one `hc run --bg` created, with the values that prove later that it is the same one."""
    command = command_of(event)
    if not herdr_command.names_herdr(command):
        return
    calls = [call for call, _ in herdr_command.calls(command) if call.program == "hc" and call.action == "run"]
    address = created_address(output) if len(calls) == 1 and calls[0].has("--bg") else None
    if address is None or address == os.environ.get("HC_TERMINAL_ID"):
        return
    shown = herdr_core.terminal(address, timeout=herdr_core.PATIENT_SECONDS)
    if shown is None or any(type(shown.get(key)) is not int for key in IDENTITY):
        return
    row = {"app": APP, "handle": address, "name": shown.get("name"), "sessionId": state.path.stem if state.path else None,
           **{key: shown[key] for key in IDENTITY}}
    if row not in state.terminals:
        state.terminals = [*state.terminals, row][-50:]
        state.save()


def same_terminal(record: dict, shown: dict | None) -> bool:
    return shown is not None and all(type(shown.get(key)) is int and shown[key] == record.get(key) for key in IDENTITY)


def idle_shell(shown: dict) -> bool:
    """Whether the terminal's own shell is in front, no agent reports a status, and the screen ends with an empty prompt."""
    front = shown.get("foreground")
    if shown.get("state") != "live" or herdr_core.status_of(shown) is not None or not isinstance(front, dict):
        return False
    if front.get("pid") != shown.get("pid") or str(front.get("name")).lstrip("-") not in SHELLS:
        return False
    screen = herdr_core.read_json("read", "--lines", "0", shown["address"], timeout=CALL_SECONDS)
    lines = [line for line in str(screen.get("text", "")).splitlines() if line.strip()] if screen else []
    return bool(lines) and orca_terminal_cleanup.is_bare_prompt(lines[-1])


def remove(address: str, live: bool) -> bool:
    for action in ("kill", "rm") if live else ("rm",):
        try:
            result = subprocess.run(["hc", action, address], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                    timeout=CALL_SECONDS, check=False)
        except (OSError, subprocess.SubprocessError):
            return False
        if result.returncode:
            return False
    return True


def unclosed_reason(state: State, record: dict, finished: bool = False) -> str | None:
    """Close a recorded terminal when every check passes and return None, else return the check that stopped it.
    `finished` also removes a terminal whose program ended, with its output."""
    if record.get("keep"):
        return "the terminal was kept open for the user"
    shown = herdr_core.terminal(record["handle"], timeout=herdr_core.PATIENT_SECONDS)
    if shown is None:
        return "Herdr could not read the terminal"
    if not same_terminal(record, shown):
        state.terminals.remove(record)
        state.save()
        return "another terminal has that address now, so its record was dropped"
    live = shown.get("state") != "finished"
    if not live and not finished:
        return "its program ended and its output is still there"
    if live and not idle_shell(shown):
        return "the terminal is not a shell with an empty prompt"
    if not remove(record["handle"], live):
        return "Herdr did not confirm the close"
    state.terminals.remove(record)
    state.save()
    return None


def owned(state: State, target: str) -> dict | None:
    matches = [row for row in state.terminals if own(row) and target in (row["handle"], row.get("name"))
               and state.path is not None and row.get("sessionId") == state.path.stem]
    return matches[0] if len(matches) == 1 else None


def keep_mentioned(message: object, state: State) -> None:
    """Keep each recorded terminal that the reply names, so that the user can look at it."""
    kept = False
    for row in state.terminals if isinstance(message, str) else ():
        names = [name for name in (row["handle"], row.get("name")) if isinstance(name, str) and name] if own(row) else []
        if not row.get("keep") and any(re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", message) for name in names):
            row["keep"] = kept = True
    if kept:
        state.save()
