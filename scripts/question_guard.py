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
    "Your last reply contains a question or a decision request in text. Continue if the conversation already settles the "
    "decision. If it is for the user, ask it with `{tool}`, whether the work waits on it or it is optional, and retry after "
    "each unanswered call. Ask in the final reply and end the turn only if the blocking tool returns an error. If it is not "
    "for the user, restate it as a statement, or put text drafted for someone else in a code block or block quote."
)
UNANSWERED_REASON = (
    "The blocking question returned without the user's answer{which}. Continue if the conversation already settles the "
    "decision, as when the user answered, cancelled, or replaced it. Otherwise ask {target} again with "
    "`request_user_input` and wait for the answer; do not end the turn, send `request_user_input_async`, or treat the "
    "silence as consent."
)
WRAPPED_QUESTION = re.compile(r"\b(?:\w+__)?request_user_input\s*\(")
WRAPPED_ID = re.compile(r"""(?<![\w$])["'`]?id["'`]?\s*:\s*["'`]([^"'`]+)["'`]""")
WRAPPED_QUESTION_TEXT = re.compile(r"""(?<![\w$])["'`]?question["'`]?\s*:\s*(["'`])((?:\\.|(?!\1).)*)\1""")
QUESTIONS_KEY = re.compile(r"""(?<![\w$])["'`]?questions["'`]?\s*:\s*\[""")
RUNNING_CELL = re.compile(r"^Script running with cell ID (\S+)")
TOOL_PREFIX = "message_user__"
TABLE_ROW = re.compile(r"^[ \t]*\|.*$", re.MULTILINE)
OPEN_TABLE = re.compile(r"^(?=.*\|).*\n[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)+$(?:\n(?=.*\|).*)*", re.MULTILINE)
LINK = re.compile(r"!?\[[^\]\n]*\]\([^)\n]*\)")
QUOTED_WORDS = re.compile(r'"[^"\n]*"|“[^”\n]*”|「[^」\n]*」|『[^』\n]*』')
DECISION_REQUEST = re.compile(
    r"\b(?:tell me|let me know)\s+(?:which|whether|what|how)\b"
    r"|\bplease\s+(?:choose|pick|decide|select|confirm\s+(?:whether|which))\b"
    r"|(?<![가-힣])(?:골라|선택해|정해|결정해|승인해|답해)\s*(?:주세요|주십시오)"
    r"|지\s+(?:알려|말씀해|확인해)\s*(?:주세요|주십시오)",
    re.IGNORECASE,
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
    if isinstance(tool_name, str):
        tool_name = tool_name.removeprefix(TOOL_PREFIX)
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


def output_text(output: object) -> object:
    if isinstance(output, list):
        return "\n".join(part["text"] for part in output if isinstance(part, dict) and isinstance(part.get("text"), str))
    return output


def answered_ids(output: object) -> set[str]:
    answers = output.get("answers") if isinstance(output, dict) else None
    return {key for key, item in answers.items() if isinstance(item, dict) and isinstance(item.get("answers"), list)
            and any(map(has_answer, item["answers"]))} if isinstance(answers, dict) else set()


def codex_result(output: object, asked: frozenset[str] = frozenset()) -> tuple[str, frozenset[str]]:
    """Classify a direct question result and name the asked questions it left without an answer."""
    output = output_text(output)
    if isinstance(output, str):
        try:
            output = json.loads(output)
        except ValueError:
            error_text = output.strip().casefold()
            if error_text.startswith(("error:", "failed to ", "request_user_input is unavailable",
                                      "request_user_input can only", "request_user_input was cancelled")):
                return "error", frozenset()
            return "unanswered", asked
    if isinstance(output, dict):
        if any(output.get(status) for status in ("automatic", "timed_out", "timeout", "accepted", "queued")):
            return "unanswered", asked
        if output.get("error"):
            return "error", frozenset()
    answered = answered_ids(output)
    missing = asked - answered
    if answered and not missing:
        return "answered", frozenset()
    return "unanswered", missing if answered else asked


def wrapped_result(output: object, asked: frozenset[str]) -> tuple[str, frozenset[str]] | None:
    """Classify the output of a code-mode cell that called the blocking question: None while it still runs. Only a
    verified answer record settles a wrapped question, because the cell's printed output is script text."""
    text = output_text(output)
    if not isinstance(text, str) or RUNNING_CELL.match(text):
        return None
    if text.startswith(("Script failed", "Script error")):
        return "error", frozenset()
    status, missing = codex_result(text.split("Output:", 1)[-1].strip(), asked)
    return (status, missing) if status == "error" else ("unanswered", missing or asked)


def question_ids(arguments: object) -> frozenset[str]:
    try:
        questions = json.loads(arguments).get("questions") if isinstance(arguments, str) else None
    except (ValueError, AttributeError):
        return frozenset()
    return frozenset(item["id"] for item in questions if isinstance(item, dict) and isinstance(item.get("id"), str)) \
        if isinstance(questions, list) else frozenset()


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


def top_level_objects(source: str, start: int) -> list[str]:
    """The objects directly inside the array that opens at `start`, skipping strings and nested brackets."""
    objects, depth, quote, begin, index = [], 0, "", -1, start + 1
    while index < len(source):
        char = source[index]
        if quote:
            if char == "\\":
                index += 1
            elif char == quote:
                quote = ""
        elif char in "\"'`":
            quote = char
        elif char in "{[":
            if depth == 0 and char == "{":
                begin = index
            depth += 1
        elif char in "}]":
            if depth == 0:
                break
            depth -= 1
            if depth == 0 and char == "}" and begin >= 0:
                objects.append(source[begin:index + 1])
                begin = -1
        index += 1
    return objects


def wrapped_questions(source: str) -> dict[str, str]:
    """Map each question id in a code-mode cell's `questions` array to its question text, or to an empty text when
    the cell builds the text at run time."""
    found: dict[str, str] = {}
    for key in QUESTIONS_KEY.finditer(source):
        for block in top_level_objects(source, key.end() - 1):
            ids, texts = WRAPPED_ID.findall(block), WRAPPED_QUESTION_TEXT.findall(block)
            if ids:
                found[ids[0]] = texts[0][1] if texts else ""
    return found


def source_text(raw: str) -> str:
    """A question literal from the cell source with simple escapes undone; empty when it interpolates values."""
    if "${" in raw:
        return ""
    return re.sub(r"\\(.)", lambda match: {"n": "\n", "t": "\t"}.get(match[1], match[1]), raw).strip()


def verified_missing(asked: dict[str, str], answered: list[dict]) -> frozenset[str]:
    """The asked ids a verified answer record leaves without an answer. Codex records each answered question's text,
    sometimes followed by the chosen option, so a question counts as answered when a recorded text starts with it.
    Each recorded answer settles one question, the longest that matches. Without every question's literal text,
    only fewer answers than questions leaves them all pending."""
    texts = [item["question"].strip() for item in answered]
    literal = {key: source_text(value) for key, value in asked.items()}
    if not asked or not all(literal.values()):
        return frozenset(asked) if len(texts) < len(asked) else frozenset()
    unused, missing = list(texts), set()
    for key, text in sorted(literal.items(), key=lambda item: -len(item[1])):
        match = next((item for item in unused if item.startswith(text)), None)
        if match is None:
            missing.add(key)
        else:
            unused.remove(match)
    return frozenset(missing)


def real_user_message(entry: dict) -> bool:
    from orca_status_hook import NOT_A_PROMPT

    payload = entry.get("payload")
    if (entry.get("type") != "response_item" or not isinstance(payload, dict) or payload.get("type") != "message"
            or payload.get("role") != "user"):
        return False
    text = codex_input_text(payload)
    return bool(text) and not text.startswith((*NOT_A_PROMPT, "<hook_prompt"))


def codex_state(entries: list[dict]) -> tuple[str | None, frozenset[str]]:
    """Return the outcome of the turn's last blocking question, direct or wrapped in a code-mode cell, and the ids of
    the questions it left without an answer."""
    latest = outcome = None
    asked: frozenset[str] = frozenset()
    wrapped: dict[str, str] = {}
    missing: frozenset[str] = frozenset()
    cells: dict[str, str] = {}
    waits: dict[str, str] = {}
    for entry in entries:
        if (verified := verified_exec_answer(entry)) is not None:
            missing = verified_missing(wrapped, verified[1])
            latest, outcome = verified[0], "unanswered" if missing else "answered"
            continue
        if real_user_message(entry):
            latest = outcome = None
            missing = frozenset()
            continue
        payload = entry.get("payload")
        if entry.get("type") != "response_item" or not isinstance(payload, dict):
            continue
        kind, call_id, name = payload.get("type"), payload.get("call_id"), payload.get("name")
        if not isinstance(call_id, str):
            continue
        if kind == "function_call" and name == TOOLS[1]:
            wrapped = {}
            latest, outcome, asked = call_id, None, question_ids(payload.get("arguments"))
        elif kind == "custom_tool_call" and name == "exec" and WRAPPED_QUESTION.search(str(payload.get("input", ""))):
            source = str(payload.get("input"))
            wrapped = wrapped_questions(source) or dict.fromkeys(WRAPPED_ID.findall(source), "")
            latest, outcome, asked = call_id, None, frozenset(wrapped)
        elif kind == "function_call" and name == "wait" and latest in cells.values():
            try:
                cell = str(json.loads(payload.get("arguments") or "{}").get("cell_id"))
            except (ValueError, AttributeError):
                continue
            if cells.get(cell) == latest:
                waits[call_id] = latest
        elif kind == "function_call_output" and call_id == latest:
            outcome, missing = codex_result(payload.get("output"), asked)
        elif kind in ("custom_tool_call_output", "function_call_output") and latest is not None \
                and latest in (call_id, waits.get(call_id)):
            text = output_text(payload.get("output"))
            if isinstance(text, str) and (running := RUNNING_CELL.match(text)):
                cells[running.group(1)] = latest
                continue
            if (result := wrapped_result(payload.get("output"), asked)) is not None:
                outcome, missing = result
    return outcome, missing


def codex_outcome(entries: list[dict]) -> str | None:
    return codex_state(entries)[0]


def latest_state(path: object, *, claude: bool) -> tuple[str | None, frozenset[str]]:
    if not isinstance(path, str) or not path:
        return None, frozenset()
    from language_guard import resolve_from_tail

    def resolve(entries: list[dict]) -> tuple[tuple[str | None, frozenset[str]], bool]:
        turn, complete = current_claude_turn(entries) if claude else current_codex_turn(entries)
        return ((claude_outcome(turn), frozenset()) if claude else codex_state(turn)), complete

    try:
        return resolve_from_tail(path, resolve)
    except OSError:
        return None, frozenset()


def latest_outcome(path: object, *, claude: bool) -> str | None:
    return latest_state(path, claude=claude)[0]


def unanswered_reason(missing: frozenset[str]) -> str:
    if not missing:
        return UNANSWERED_REASON.format(which="", target="the question")
    names = ", ".join(f"`{item}`" for item in sorted(missing))
    return UNANSWERED_REASON.format(which=f" to {names}", target="only those questions")


def asks_user(text: str) -> bool:
    from language_guard import BLOCK_QUOTE, INLINE_CODE, URL, strip_fenced_code

    prose = strip_fenced_code(text)
    for pattern in (INLINE_CODE, BLOCK_QUOTE, OPEN_TABLE, TABLE_ROW, LINK, URL, QUOTED_WORDS):
        prose = pattern.sub(" ", prose)
    return "?" in prose or "？" in prose or DECISION_REQUEST.search(prose) is not None


def handle_stop(event: dict) -> dict | None:
    if not hook_runtime.is_main_session(event):
        return None
    path = event.get("transcript_path")
    if not isinstance(path, str) or not path:
        return None

    from language_guard import detect_host, last_assistant_text

    claude = detect_host() == "claude"

    try:
        outcome, missing = latest_state(path, claude=claude)
        if not claude and outcome == "unanswered":
            return {"decision": "block", "reason": unanswered_reason(missing)}
        if outcome == "error" or not asks_user(last_assistant_text(event)):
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
