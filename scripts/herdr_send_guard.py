"""Deny Herdr calls that can answer another agent's permission prompt or hide who sent a message."""

from __future__ import annotations

import json
import os
import re
import sys

import herdr_command
import herdr_core
import hook_runtime

FORCED = (
    "`hc send --force` types into a program that waits for a person, so it can answer another agent's permission prompt. "
    "Read the terminal with `hc read`, and tell the user which terminal waits and what it asks."
)
KEYS = (
    "Terminal `{terminal}` runs a program that reports a status, or its status could not be read. A key can answer its "
    "permission prompt, also one that opens before the key arrives. Send text with `hc send` without `--force`, or tell the "
    "user which terminal waits and what it asks."
)
NESTED = (
    "`hc send` inside a command that Herdr runs, or without `HC_TERMINAL_ID`, arrives without a sender tag, so the recipient "
    "cannot tell it from the user's words. Run `hc send` directly from your own terminal."
)


SELF = (
    "`hc send` to this session's own terminal arrives as if the user had typed it. Only the user types there."
)
UNTAGGED = re.compile(r"-u\s*HC_TERMINAL_ID\b|\bunset\s+(?:-v\s+)?HC_TERMINAL_ID\b|\bHC_TERMINAL_ID=|\benv\b[^|;&\n]*\s(?:-i|-|--ignore-environment)\s")
OWN = frozenset({"$HC_TERMINAL_ID", "${HC_TERMINAL_ID}"})


def own_terminal(target: str) -> bool:
    address = os.environ.get("HC_TERMINAL_ID")
    if not address:
        return False
    if target in OWN or target == address:
        return True
    record = None if re.fullmatch(r"t[0-9a-z]+", target) or "/" in target else herdr_core.terminal(target)
    return record is not None and record.get("address") == address


def reports_status(address: str | None) -> bool:
    """Whether the terminal's program reports a status; an unreadable or unnamed terminal counts as one that does."""
    if not address:
        return True
    record = herdr_core.terminal(address)
    if record is None:
        return herdr_core.running()
    return herdr_core.status_of(record) is not None


def denial(command: str) -> str | None:
    """The first reason to refuse a call. What the text alone decides comes first, so that no slow lookup can delay it."""
    calls = list(herdr_command.calls(command))
    sends = [(call, inside) for call, inside in calls if call.program == "hc" and call.action == "send"]
    if any(call.has("--force") for call, _ in sends):
        return FORCED
    if any(inside or UNTAGGED.search(command) for _, inside in sends):
        return NESTED
    if any(call.operands and own_terminal(call.operands[0]) for call, _ in sends):
        return SELF
    for call, _ in calls:
        keys_to = None
        if call.program == "hc" and call.action == "keys":
            keys_to = call.operands[0] if call.operands else ""
        elif call.program == "herdr-app" and call.action == "terminal.send_key":
            keys_to = call.value("--terminal") or ""
        if keys_to is not None and reports_status(keys_to):
            return KEYS.format(terminal=keys_to or "not named")
    return None


def main() -> int:
    try:
        event = json.loads(sys.stdin.read())
    except ValueError:
        return 0
    tool_input = event.get("tool_input") if isinstance(event, dict) else None
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if isinstance(command, str) and (reason := denial(command)):
        print(json.dumps(hook_runtime.pretool_denial(reason), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
