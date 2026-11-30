#!/usr/bin/env python3
"""Deny a question dialog with an option that asks the user to type an answer."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = sys.pycache_prefix is None
sys.path.insert(0, str(Path(__file__).resolve().parent))
import hook_runtime  # noqa: E402

TOOLS = ("AskUserQuestion", "request_user_input")
FREE_FORM_LABELS = frozenset({
    "other", "custom", "type your own", "type your own answer", "write your own", "enter your own",
    "직접 입력", "직접 작성", "기타", "자유 입력",
})
TRAILING_NOTE = re.compile(r"\s*[(（][^()（）]*[)）]\s*$")
TRAILING_PUNCTUATION = ".,:;!…"
REASON = (
    "The host already adds its own free-form row. Remove that option ({label!r}) and ask again with the remaining choices."
)


def normalized(label: str) -> str:
    text = label.strip().rstrip(TRAILING_PUNCTUATION).rstrip()
    while True:
        stripped = TRAILING_NOTE.sub("", text)
        if stripped == text:
            break
        text = stripped
    return " ".join(text.split()).casefold()


def free_form_label(tool_input: object) -> str | None:
    questions = tool_input.get("questions") if isinstance(tool_input, dict) else None
    for question in questions if isinstance(questions, list) else []:
        options = question.get("options") if isinstance(question, dict) else None
        for item in options if isinstance(options, list) else []:
            label = item.get("label") if isinstance(item, dict) else None
            if isinstance(label, str) and normalized(label) in FREE_FORM_LABELS:
                return label
    return None


def handle(event: object) -> dict | None:
    if not isinstance(event, dict) or event.get("hook_event_name") != "PreToolUse":
        return None
    if event.get("tool_name") not in TOOLS:
        return None
    label = free_form_label(event.get("tool_input"))
    if label is None:
        return None
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": REASON.format(label=label.strip()),
    }}


def main() -> int:
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return 0
    output = handle(event)
    if output is not None:
        print(json.dumps(output, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(hook_runtime.run("question_guard.py", main))
