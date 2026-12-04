#!/usr/bin/env python3
"""Check dialog options and recover decisions asked in a final reply."""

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
STOP_MARK = "Your last reply ended with a question in text."
STOP_REASON = (
    f"{STOP_MARK} Continue if the conversation already settles the decision. "
    "If the work still needs the user's decision, ask with `{tool}`. "
    "If the tool cannot be called or two asks return no answer from the user, ask in the final reply and end the turn."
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


def handle_pre_tool_use(event: dict) -> dict | None:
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


def has_answer(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def current_claude_turn(entries: list[dict]) -> tuple[list[dict], bool]:
    from orca_status_hook import is_real_prompt

    for index in range(len(entries) - 1, -1, -1):
        entry = entries[index]
        message = entry.get("message")
        if entry.get("type") == "user" and isinstance(message, dict) and is_real_prompt(entry, message):
            return entries[index + 1:], True
    return entries, False


def codex_input_text(payload: dict) -> str:
    from language_guard import content_blocks

    return "\n".join(block["text"] for block in content_blocks(payload)
                     if block.get("type") == "input_text" and isinstance(block.get("text"), str)).lstrip()


def current_codex_turn(entries: list[dict]) -> tuple[list[dict], bool]:
    from orca_status_hook import NOT_A_PROMPT

    last_prompt = None
    for index in range(len(entries) - 1, -1, -1):
        entry = entries[index]
        payload = entry.get("payload")
        if not isinstance(payload, dict):
            continue
        if entry.get("type") == "event_msg" and payload.get("type") == "task_started":
            return entries[index + 1:], True
        if (last_prompt is None and entry.get("type") == "response_item"
                and payload.get("type") == "message" and payload.get("role") == "user"):
            text = codex_input_text(payload)
            if text and not text.startswith((*NOT_A_PROMPT, "<hook_prompt")):
                last_prompt = index
    return (entries[last_prompt + 1:], True) if last_prompt is not None else (entries, False)


def claude_result_answered(entry: dict, result: dict) -> bool:
    if result.get("is_error"):
        return False
    tool_result = entry.get("toolUseResult")
    answers = tool_result.get("answers") if isinstance(tool_result, dict) else None
    if isinstance(answers, dict):
        return any(map(has_answer, answers.values()))
    content = result.get("content")
    return isinstance(content, str) and content.startswith(("Your questions have been answered:", "The user answered:"))


def claude_stop_facts(entries: list[dict]) -> bool:
    from language_guard import content_blocks

    attempts = set()
    outcomes = {}
    for entry in entries:
        if entry.get("isSidechain"):
            continue
        attachment = entry.get("attachment")
        if (entry.get("type") == "attachment" and isinstance(attachment, dict)
                and attachment.get("type") == "hook_additional_context" and attachment.get("hookEvent") == "Stop"):
            feedback = attachment.get("content")
            if isinstance(feedback, list) and any(STOP_MARK in text for text in feedback if isinstance(text, str)):
                return True
        message = entry.get("message")
        if not isinstance(message, dict):
            continue
        for block in content_blocks(message):
            if entry.get("type") == "assistant" and block.get("type") == "tool_use" and block.get("name") == TOOLS[0]:
                call_id = block.get("id")
                if isinstance(call_id, str):
                    attempts.add(call_id)
            if entry.get("type") == "user" and block.get("type") == "tool_result":
                call_id = block.get("tool_use_id")
                if isinstance(call_id, str) and call_id in attempts:
                    outcomes[call_id] = outcomes.get(call_id, False) or claude_result_answered(entry, block)
    return sum(answered is False for answered in outcomes.values()) >= 2


def codex_result_answered(output: object) -> bool:
    if isinstance(output, list):
        output = "\n".join(part["text"] for part in output
                           if isinstance(part, dict) and isinstance(part.get("text"), str))
    if isinstance(output, str):
        try:
            output = json.loads(output)
        except ValueError:
            return False
    answers = output.get("answers") if isinstance(output, dict) else None
    if not isinstance(answers, dict):
        return False
    return any(any(map(has_answer, item["answers"])) for item in answers.values()
               if isinstance(item, dict) and isinstance(item.get("answers"), list))


def codex_stop_facts(entries: list[dict]) -> bool:
    attempts = set()
    outcomes = {}
    for entry in entries:
        payload = entry.get("payload")
        if entry.get("type") != "response_item" or not isinstance(payload, dict):
            continue
        kind = payload.get("type")
        if kind == "message" and payload.get("role") == "user":
            text = codex_input_text(payload)
            if text.startswith('<hook_prompt hook_run_id="stop:') and STOP_MARK in text:
                return True
        call_id = payload.get("call_id")
        if not isinstance(call_id, str):
            continue
        if kind == "function_call" and payload.get("name") == TOOLS[1]:
            attempts.add(call_id)
        if kind == "function_call_output" and call_id in attempts:
            outcomes[call_id] = outcomes.get(call_id, False) or codex_result_answered(payload.get("output"))
    return sum(answered is False for answered in outcomes.values()) >= 2


def handle_stop(event: dict) -> dict | None:
    if not hook_runtime.is_main_session(event):
        return None
    path = event.get("transcript_path")
    if not isinstance(path, str) or not path:
        return None

    from language_guard import BLOCK_QUOTE, detect_host, last_assistant_text, resolve_from_tail, strip_fenced_code

    claude = detect_host() == "claude"

    def resolve(entries: list[dict]) -> tuple[bool, bool]:
        turn, complete = current_claude_turn(entries) if claude else current_codex_turn(entries)
        return (claude_stop_facts(turn) if claude else codex_stop_facts(turn)), complete

    try:
        prose = BLOCK_QUOTE.sub("", strip_fenced_code(last_assistant_text(event)))
        if not prose.rstrip().endswith(("?", "？")) or resolve_from_tail(path, resolve):
            return None
    except OSError:
        return None
    reason = STOP_REASON.format(tool=TOOLS[0] if claude else TOOLS[1])
    if claude:
        return {"hookSpecificOutput": {"hookEventName": "Stop", "additionalContext": reason}}
    return {"decision": "block", "reason": reason}


def handle(event: object) -> dict | None:
    if not isinstance(event, dict):
        return None
    if event.get("hook_event_name") == "PreToolUse":
        return handle_pre_tool_use(event)
    if event.get("hook_event_name") == "Stop":
        return handle_stop(event)
    return None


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
