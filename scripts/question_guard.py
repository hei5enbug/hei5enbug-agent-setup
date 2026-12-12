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
ASYNC_TOOL = "request_user_input_async"
FREE_FORM_LABELS = frozenset({
    "other", "custom", "type your own", "type your own answer", "write your own", "enter your own",
    "직접 입력", "직접 작성", "기타", "자유 입력",
})
TRAILING_NOTE = re.compile(r"\s*[(（][^()（）]*[)）]\s*$")
TRAILING_PUNCTUATION = ".,:;!…"
REASON = (
    "The host already adds its own free-form row. Remove that option ({label!r}) and ask again with the remaining choices."
)
STOP_REASON = (
    "Your last reply ended with a question in text. Continue if the conversation already settles the decision. "
    "If the work still needs the user's decision, ask with `{tool}` and retry after each unanswered call. "
    "Ask in the final reply and end the turn only if the blocking tool returns an error."
)
ASYNC_NOTE = "This call only sends the question. Use `request_user_input` for a decision the work waits on."
ASYNC_DENIAL = "The last blocking question returned without a user answer. Ask again with `request_user_input`."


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
    tool_name = event.get("tool_name")
    if tool_name == ASYNC_TOOL:
        if latest_outcome(event.get("transcript_path"), claude=False) == "unanswered":
            return deny(ASYNC_DENIAL)
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": ASYNC_NOTE}}
    if tool_name not in TOOLS:
        return None
    label = free_form_label(event.get("tool_input"))
    if label is None:
        return None
    return deny(REASON.format(label=label.strip()))


def deny(reason: str) -> dict:
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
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


def claude_outcome(entries: list[dict]) -> str | None:
    from language_guard import content_blocks

    latest = outcome = None
    for entry in entries:
        if entry.get("isSidechain"):
            continue
        message = entry.get("message")
        if not isinstance(message, dict):
            continue
        for block in content_blocks(message):
            if entry.get("type") == "assistant" and block.get("type") == "tool_use" and block.get("name") == TOOLS[0]:
                call_id = block.get("id")
                if isinstance(call_id, str):
                    latest, outcome = call_id, None
            if entry.get("type") == "user" and block.get("type") == "tool_result":
                call_id = block.get("tool_use_id")
                if latest is not None and call_id == latest:
                    content = str(block.get("content", "")).casefold()
                    guard_denial = REASON.split(".")[0].casefold() in content
                    declined = any(phrase in content for phrase in ("user did not answer", "user declined", "user rejected",
                                                                   "user didn't want to proceed", "user skipped"))
                    outcome = "error" if block.get("is_error") and not (guard_denial or declined) else "returned"
    return outcome


def codex_result(output: object) -> str:
    if isinstance(output, list):
        output = "\n".join(part["text"] for part in output
                           if isinstance(part, dict) and isinstance(part.get("text"), str))
    if isinstance(output, str):
        try:
            output = json.loads(output)
        except ValueError:
            error_text = output.strip().casefold()
            if error_text.startswith(("error:", "failed to ", "request_user_input is unavailable",
                                      "request_user_input can only", "request_user_input was cancelled")):
                return "error"
            return "unanswered"
    if isinstance(output, dict):
        if any(output.get(status) for status in ("automatic", "timed_out", "timeout", "accepted", "queued")):
            return "unanswered"
        if output.get("error"):
            return "error"
    answers = output.get("answers") if isinstance(output, dict) else None
    if not isinstance(answers, dict):
        return "unanswered"
    answered = any(any(map(has_answer, item["answers"])) for item in answers.values()
                   if isinstance(item, dict) and isinstance(item.get("answers"), list))
    return "answered" if answered else "unanswered"


def verified_exec_answer(entry: dict) -> tuple[str, list[dict]] | None:
    payload = entry.get("payload")
    if (entry.get("type") != "retained_context" or not isinstance(payload, dict)
            or payload.get("type") != "verified_answer"):
        return None
    call_id, questions = payload.get("call_id"), payload.get("questions")
    if not isinstance(call_id, str) or not call_id.startswith("exec-") or not isinstance(questions, list):
        return None
    answered = [item for item in questions if isinstance(item, dict)
                and has_answer(item.get("question")) and has_answer(item.get("answer"))]
    return (call_id, answered) if answered else None


def codex_outcome(entries: list[dict]) -> str | None:
    latest = outcome = None
    for entry in entries:
        if (verified := verified_exec_answer(entry)) is not None:
            latest, outcome = verified[0], "answered"
            continue
        payload = entry.get("payload")
        if entry.get("type") != "response_item" or not isinstance(payload, dict):
            continue
        kind = payload.get("type")
        call_id = payload.get("call_id")
        if not isinstance(call_id, str):
            continue
        if kind == "function_call" and payload.get("name") == TOOLS[1]:
            latest, outcome = call_id, None
        if kind == "function_call_output" and call_id == latest:
            outcome = codex_result(payload.get("output"))
    return outcome


def latest_outcome(path: object, *, claude: bool) -> str | None:
    if not isinstance(path, str) or not path:
        return None
    from language_guard import resolve_from_tail

    def resolve(entries: list[dict]) -> tuple[str | None, bool]:
        turn, complete = current_claude_turn(entries) if claude else current_codex_turn(entries)
        return (claude_outcome(turn) if claude else codex_outcome(turn)), complete

    try:
        return resolve_from_tail(path, resolve)
    except OSError:
        return None


def handle_stop(event: dict) -> dict | None:
    if not hook_runtime.is_main_session(event):
        return None
    path = event.get("transcript_path")
    if not isinstance(path, str) or not path:
        return None

    from language_guard import BLOCK_QUOTE, detect_host, last_assistant_text, strip_fenced_code

    claude = detect_host() == "claude"

    try:
        prose = BLOCK_QUOTE.sub("", strip_fenced_code(last_assistant_text(event)))
        if not prose.rstrip().endswith(("?", "？")) or latest_outcome(path, claude=claude) == "error":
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
    if event.get("hook_event_name") == "UserPromptSubmit":
        from clarification_guard import prompt_feedback

        if context := prompt_feedback(event.get("prompt")):
            return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": context}}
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
