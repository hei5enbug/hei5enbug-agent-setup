"""End the agent of a Herdr terminal after its turn, with the checks that the Orca exit applies."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import herdr_core
import herdr_marker
import herdr_terminals

REFRESH_SCRIPTS = str(Path(__file__).resolve().parents[1] / "skills" / "orca-plugin-refresh" / "scripts")
IDLE_SECONDS = 30.0
CONFIRM_SECONDS = 15.0
STEP_SECONDS = 0.5
SEND_SECONDS = 10.0
BUSY_TEXT = "esc to interrupt"


def shown_terminal(terminal: str) -> dict | None:
    """The terminal's record. This helper runs detached, so a slow answer on a busy machine must not look like a lost terminal."""
    return herdr_core.read_json("get", terminal, timeout=SEND_SECONDS)


def screen_of(terminal: str) -> list[str]:
    answer = herdr_core.read_json("read", "--lines", "0", terminal, timeout=SEND_SECONDS)
    return str(answer.get("text", "")).splitlines() if answer else []


def ready(shown: dict, lines: list[str]) -> bool:
    """Whether the turn has ended and the agent's input line is empty, with no dialog open."""
    from refresh_dialog import dialog_open
    from refresh_screen import input_state, screen_host

    host = screen_host(lines)
    return (herdr_core.status_of(shown) in (None, "idle", "done") and host is not None and not dialog_open(lines)
            and input_state(host, lines) == "empty" and not any(BUSY_TEXT in line for line in lines))


def owes_background_work(shown: dict) -> bool:
    from refresh_host_record import background_pending

    marker = herdr_marker.read(herdr_marker.identity(shown))
    path = marker.get("transcript_path") if marker else None
    return bool(path) and marker.get("host") == "claude" and background_pending(path) is True


def exit_agent(terminal: str, handoff_owned: bool) -> bool:
    if REFRESH_SCRIPTS not in sys.path:
        sys.path.insert(0, REFRESH_SCRIPTS)
    first = shown_terminal(terminal)
    if first is None:
        return False
    record = {key: first.get(key) for key in herdr_terminals.IDENTITY}
    deadline = time.monotonic() + IDLE_SECONDS
    settled = 0
    while settled < 2:
        shown = shown_terminal(terminal)
        if not herdr_terminals.same_terminal(record, shown) or time.monotonic() > deadline:
            return False
        settled = settled + 1 if ready(shown, screen_of(terminal)) else 0
        time.sleep(STEP_SECONDS)
    if owes_background_work(shown):
        return False
    try:
        # Herdr wraps what an agent's terminal sends to another one in a message tag, and a tagged command is only text.
        env = {key: value for key, value in os.environ.items() if key != "HC_TERMINAL_ID"}
        sent = subprocess.run(["hc", "send", terminal, "/exit"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=SEND_SECONDS, check=False, env=env)
    except (OSError, subprocess.SubprocessError):
        return False
    if sent.returncode:
        return False
    deadline = time.monotonic() + CONFIRM_SECONDS
    while time.monotonic() < deadline:
        shown = shown_terminal(terminal)
        if not herdr_terminals.same_terminal(record, shown):
            return False
        if shown.get("state") == "finished":
            return True
        if herdr_terminals.idle_shell(shown):
            return herdr_terminals.remove(terminal, live=True) if handoff_owned else True
        time.sleep(STEP_SECONDS)
    return False
