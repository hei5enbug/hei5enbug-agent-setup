"""Send a message to an agent in a Herdr terminal without answering its prompt or submitting text a person typed.

`python3 herdr_message.py <terminal> [--input-line-checked]` reads the message on stdin and prints one JSON object.
Herdr queues nothing: an undelivered message comes back in the result.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import herdr_core

REFRESH_SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orca-plugin-refresh" / "scripts"
BLOCKED_EXIT = 9
DEFAULT_DRAFT_WAIT = 60.0
LONGEST_SEND = 30.0
SHORTEST_SEND = 1.0
SETTLE_SECONDS = 0.5
READ_SECONDS = 10.0
WAITING = frozenset({"blocked", "error"})
NEXT = {
    "blocked": "The agent waits for a person. Tell the user which terminal waits and what it asks.",
    "unsent_text": "Text is typed in the input line. Leave it, and tell the user which terminal has it.",
    "dialog": "A dialog is open. Leave it to the user, and tell them which terminal has it.",
    "input_line_unreadable": "The input line was not recognized. Read the screen with `hc read --lines 0 <terminal>`, and "
                             "repeat with `--input-line-checked` only when its input line is empty.",
    "not_found": "No such terminal answers. Find it with `hc ls`.",
    "stopped": "The send was stopped before Herdr could submit it with text the user types, and the screen does not show it.",
    "unknown": "The send was stopped and the screen cannot be read, so the message may have arrived. Read the terminal first.",
    "failed": "Herdr refused the send.",
}


def screen(terminal: str, lines: int = 0) -> list[str] | None:
    answer = herdr_core.read_json("read", "--lines", str(lines), terminal, timeout=READ_SECONDS)
    text = answer.get("text") if answer else None
    return text.splitlines() if isinstance(text, str) else None


def input_line(lines: list[str], record: dict | None = None) -> str:
    """`empty`, `unsent_text`, `dialog`, or `input_line_unreadable` for the screen of a Claude Code or Codex session. The dim
    suggestion that the session's own input record names counts as empty."""
    sys.path.insert(0, str(REFRESH_SCRIPTS))
    try:
        from refresh_dialog import dialog_open
        from refresh_screen import claude_composer_text, input_state, screen_host

        host = screen_host(lines)
        if host is None:
            return "dialog" if dialog_open(lines) else "input_line_unreadable"
        state = input_state(host, lines)
        if state == "text" and host == "claude" and record is not None:
            from refresh_herdr import handle_for, suggestion_only

            handle = handle_for(record)
            state = "empty" if handle and suggestion_only(handle, claude_composer_text(lines)) else state
    finally:
        sys.path.remove(str(REFRESH_SCRIPTS))
    return {"empty": "empty", "text": "unsent_text"}.get(state, "input_line_unreadable")


def send_seconds() -> float:
    """How long a send may run: less than the time Herdr holds it after a key, so text typed meanwhile stays unsubmitted."""
    held = herdr_core.settings().get("draft_wait", DEFAULT_DRAFT_WAIT)
    held = float(held) if isinstance(held, (int, float)) and not isinstance(held, bool) else DEFAULT_DRAFT_WAIT
    return min(LONGEST_SEND, max(SHORTEST_SEND, held * 0.7))


def shows(lines: list[str], message: str) -> bool:
    """Whether the screen holds the message; a terminal wraps lines anywhere, so blanks are left out."""
    return "".join(message.split()) in "".join("".join(lines).split())


def tagged(message: str) -> str:
    """Herdr tags only what the terminal of an agent that reports a status sends. Any other sender marks its words itself, so that the recipient does
    not read them as the user's."""
    sender = os.environ.get("HC_TERMINAL_ID")
    own = herdr_core.terminal(sender, timeout=herdr_core.PATIENT_SECONDS) if sender and herdr_core.settings().get("notes") is not False else None
    if own is not None and herdr_core.status_of(own) is not None:
        return message
    return f'<hc from="another agent session">{message}</hc>'


def result(terminal: str, message: str, reason: str | None) -> dict:
    if reason is None:
        return {"delivered": True, "terminal": terminal}
    return {"delivered": None if reason == "unknown" else False, "terminal": terminal, "reason": reason, "next": NEXT[reason],
            "message": message}


def send(terminal: str, message: str, input_line_checked: bool = False) -> dict:
    record = herdr_core.read_json("get", terminal, timeout=READ_SECONDS)
    if record is None:
        return result(terminal, message, "not_found")
    if herdr_core.status_of(record) in WAITING:
        return result(terminal, message, "blocked")
    lines = screen(terminal)
    state = input_line(lines, record) if lines is not None else "input_line_unreadable"
    if state != "empty" and not (state == "input_line_unreadable" and input_line_checked):
        return result(terminal, message, state)
    typed = tagged(message)
    try:
        sent = subprocess.run(["hc", "send", terminal, typed], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=send_seconds(), check=False)
    except subprocess.TimeoutExpired:
        time.sleep(SETTLE_SECONDS)
        after = screen(terminal, lines=200)
        reason = "unknown" if after is None else None if shows(after, message) else "stopped"
        return result(terminal, message, reason)
    if sent.returncode == 0:
        return result(terminal, message, None)
    return result(terminal, message, "blocked" if sent.returncode == BLOCKED_EXIT else "failed")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("terminal")
    parser.add_argument("--input-line-checked", action="store_true")
    options = parser.parse_args()
    message = sys.stdin.read().strip()
    if not message:
        parser.error("the message on stdin is empty")
    answer = send(options.terminal, message, options.input_line_checked)
    print(json.dumps(answer, ensure_ascii=False))
    return 0 if answer["delivered"] else 1


if __name__ == "__main__":
    sys.exit(main())
