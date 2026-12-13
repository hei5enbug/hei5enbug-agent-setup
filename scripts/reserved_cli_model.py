"""Require user approval for a direct Fable or Astra CLI invocation."""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Iterator
from pathlib import Path

from hook_runtime import HookTimeout, pretool_denial
from orca_session_model import RESERVED, prompt_names, reserved_family, user_prompt_of

PROGRAMS = ("claude", "codex")
SENTENCES = re.compile(r"(?:[.!?](?!\w)|[。！？\n])")
NEGATION = re.compile(
    r"\b(?:no|not|never|without|avoid(?:ed)?|decline|deny|reject|refuse|skip|unapproved|forbid(?:den)?|"
    r"disallow(?:ed)?|cannot|stop|except|instead of)\b|n['’]t\b|"
    r"않|아니|안(?:\s|돼|됨|되)|말(?:아|고|라|자|기|것)|마(?:세요|십시오|시오|\b)|금지|빼(?:고|줘|세요)|제외|거절",
    re.IGNORECASE,
)
AFFIRMATIVE = re.compile(r"^(?:yes|okay|ok|approved|approve|go ahead|use|run)\b|^(?:예|네|승인|진행|사용)", re.I)
APPROVAL_QUESTION = re.compile(r"\b(?:use|run|approve)\b|승인|사용|실행", re.I)
ALTERNATIVE = re.compile(r"\b(?:or|versus|vs)\b|아니면|또는", re.I)
INJECTED_CONTEXT = re.compile(r"<(?:hook_prompt|environment_context|system-reminder|user_instructions)\b")
MODEL_OPTIONS = frozenset({"--model", "-m"})
CONFIG_OPTIONS = frozenset({"--config", "-c"})
VALUE_OPTIONS = {
    "claude": frozenset({"--system-prompt", "--append-system-prompt", "--agent", "--agents", "--settings",
                         "--mcp-config", "--fallback-model"}),
    "codex": frozenset({"-C", "--cd", "-p", "--profile", "-i", "--image", "-s", "--sandbox", "--output-schema",
                        "-o", "--output-last-message", "--color", "--add-dir", "--enable", "--disable"}),
}
REASON = (
    "Direct `{program}` runs on `{model}` require clear user approval. Before running it, ask the user in the host "
    "question UI (`AskUserQuestion` in Claude Code or `request_user_input` in Codex), naming the model, the planned "
    "number of runs, and the expected cost. "
    "For public web research, use `role_runner.py researcher` when its public tools and model pin are verified, "
    "or use the main session under the service-access rules. Use `scout` for bounded local evidence and the "
    "`aside-browser-tasks` skill for pages that need the user's login. Use the advisor route for open or "
    "under-defined problems."
)


def named_models(program: str, args: list[str]) -> Iterator[str]:
    words = iter(args)
    for word in words:
        if word == "--":
            break
        if program == "codex" and word.startswith(("-m", "-c")) and not word.startswith("--") and len(word) > 2:
            key, inline = word[:2], word[2:].removeprefix("=")
        else:
            key, _, inline = word.partition("=")
        if key in MODEL_OPTIONS:
            yield inline if "=" in word or inline else next(words, "")
        elif program == "codex" and key in CONFIG_OPTIONS:
            value = inline if "=" in word or inline else next(words, "")
            setting, _, model = value.partition("=")
            if setting.strip() == "model":
                yield model.strip().strip("\"'")
        elif key in VALUE_OPTIONS[program] and "=" not in word:
            next(words, None)


def heredoc_headers(line: str) -> Iterator[tuple[str, bool, bool, tuple[int, int]]]:
    from guard_shell import ParseError, _lex

    if "<<" not in line:
        return
    try:
        tokens = _lex(line)
    except ParseError:
        return
    for (kind, op, start, op_end), (next_kind, delimiter, value_start, end) in zip(tokens, tokens[1:]):
        if kind == "word" and line[start] == "#":
            break
        if kind == "op" and op == "<<" and next_kind == "word" and line[value_start] != "#":
            tabs = line[op_end:op_end + 1] == "-"
            quoted = any(char in line[value_start:end] for char in "'\"\\")
            yield delimiter[1:] if tabs else delimiter, tabs, quoted, (start, end)


def heredoc_substitutions(command: str) -> tuple[str, list[str]]:
    """Keep the shell source and the substitutions it performs while reading here-documents."""
    from guard_shell import _blank, _expansion_regions

    if "<<" not in command:
        return command, []
    lines = iter(command.splitlines(keepends=True))
    source, substitutions = [], []
    for line in lines:
        documents = list(heredoc_headers(line))
        source.append(_blank(line, [span for _, _, _, span in documents]) if documents else line)
        for delimiter, tabs, quoted, _ in documents:
            rows = []
            for row in lines:
                candidate = row.lstrip("\t") if tabs else row
                if candidate.rstrip("\r\n") == delimiter:
                    break
                rows.append(row)
            if not quoted:
                body = "".join(rows)
                for start, end in _expansion_regions(body, 0, len(body)):
                    offset = 2 if body[start] == "$" else 1
                    substitutions.append(body[start + offset:end - 1])
    return "".join(source), substitutions


def invocations(command: str) -> Iterator[tuple[str, str, str]]:
    from guard_shell import ParseError, SHELLS, _shell_c, _substitution_spans, strip_prefix, tokenize

    scanner = str(Path(__file__).resolve().parents[1] / ".githooks")
    if scanner not in sys.path:
        sys.path.insert(0, scanner)
    from boundary_shell import split_segments

    pending = [command]
    while pending:
        source, expansions = heredoc_substitutions(pending.pop())
        pending.extend(expansions)
        for segment in split_segments(source):
            try:
                pending.extend(inner for _, _, inner in _substitution_spans(segment.text))
                parts = tokenize(segment.text)
            except ParseError:
                continue
            for part in parts:
                words, _ = strip_prefix(part.words)
                if not words:
                    continue
                program = os.path.basename(words[0])
                if program in SHELLS and (inner := _shell_c(words[1:])):
                    pending.append(inner)
                if program in PROGRAMS:
                    for model in named_models(program, words[1:]):
                        if family := reserved_family(model):
                            yield program, model, family


def approved_names(text: str) -> set[str]:
    named = set()
    for sentence in SENTENCES.split(text):
        families = {family for family in RESERVED if prompt_names(sentence, family)}
        if NEGATION.search(sentence):
            named.difference_update(families)
        else:
            named.update(families)
    return named


def json_object(value: object) -> dict:
    if isinstance(value, list):
        value = "".join(part["text"] for part in value if isinstance(part, dict) and isinstance(part.get("text"), str))
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def objects(value: object) -> Iterator[dict]:
    if isinstance(value, list):
        yield from (item for item in value if isinstance(item, dict))


def dialog_facts(entry: dict) -> Iterator[tuple[str, object, object]]:
    if entry.get("isMeta") or entry.get("isSidechain") or entry.get("isCompactSummary"):
        return
    if entry.get("type") == "response_item":
        payload = json_object(entry.get("payload"))
        kind = payload.get("type")
        if kind == "function_call" and payload.get("name") == "request_user_input":
            yield "codex_call", payload.get("call_id"), payload.get("arguments")
        elif kind == "function_call_output":
            yield "codex_result", payload.get("call_id"), payload.get("output")
        return
    entry_type = entry.get("type")
    for block in objects(json_object(entry.get("message")).get("content")):
        if entry_type == "assistant" and block.get("type") == "tool_use" and block.get("name") == "AskUserQuestion":
            yield "claude_call", block.get("id"), block.get("input")
        elif entry_type == "user" and block.get("type") == "tool_result" and not block.get("is_error"):
            yield "claude_result", block.get("tool_use_id"), entry.get("toolUseResult")


def approvals_from_dialog(questions: list[dict], output: dict, host: str) -> set[str] | None:
    answers = json_object(output.get("answers"))
    responded = False
    approved = set()
    for question in questions:
        text = question.get("question")
        answer_key = question.get("id") if host == "codex" else text
        if not isinstance(text, str) or not isinstance(answer_key, str):
            continue
        answer = answers.get(answer_key)
        choices = json_object(answer).get("answers") if host == "codex" else [answer]
        if not isinstance(choices, list) or not all(isinstance(value, str) for value in choices):
            continue
        labels = [item.get("label") for item in objects(question.get("options"))]
        for value in choices:
            value = value.strip()
            if not value:
                continue
            responded = True
            approved.update(approved_answer(text, value, selected=value in labels))
    return approved if responded else None


def approved_answer(question: str, answer: str, *, selected: bool = False) -> set[str]:
    wanted = approved_names(question)
    if (AFFIRMATIVE.fullmatch(answer.strip(".!。")) and APPROVAL_QUESTION.search(question)
            and not ALTERNATIVE.search(question) and len(wanted) == 1):
        return wanted
    return wanted & approved_names(answer) if selected or AFFIRMATIVE.search(answer) else set()


def approvals_of(entries: list[dict]) -> tuple[set[str], bool]:
    prompt = prompt_turn = None
    answer: set[str] = set()
    calls: dict[tuple[str, str], list[dict]] = {}
    for entry in entries:
        if text := user_prompt_of(entry):
            text = INJECTED_CONTEXT.split(text, maxsplit=1)[0].strip()
            if text:
                prompt = text
                metadata = json_object(entry.get("payload")).get("internal_chat_message_metadata_passthrough")
                prompt_turn = json_object(metadata).get("turn_id")
                calls.clear()
                answer.clear()
        if (entry.get("type") == "retained_context" and prompt_turn
                and json_object(entry.get("payload")).get("turn_id") == prompt_turn):
            from question_guard import verified_exec_answer

            if (verified := verified_exec_answer(entry)) is not None:
                answer = set().union(*(approved_answer(item["question"], item["answer"].strip()) for item in verified[1]))
        for kind, call_id, data in dialog_facts(entry):
            if not isinstance(call_id, str) or not call_id:
                continue
            host, _, phase = kind.partition("_")
            key = (host, call_id)
            output = json_object(data)
            if phase == "call":
                calls[key] = list(objects(output.get("questions")))
            elif questions := calls.pop(key, None):
                current = approvals_from_dialog(questions, output, host)
                if current is not None:
                    answer = current
    return approved_names(prompt or "") | answer, prompt is not None


def approvals(event: dict) -> set[str]:
    from language_guard import resolve_from_tail

    try:
        return resolve_from_tail(event.get("transcript_path"), approvals_of) or set()
    except (HookTimeout, OSError, ValueError):
        return set()


def main() -> int:
    event = json_object(sys.stdin.read())
    command = json_object(event.get("tool_input")).get("command")
    if not isinstance(command, str) or not any(program in command for program in PROGRAMS) or not reserved_family(command):
        return 0
    approved = None
    for program, model, family in invocations(command):
        if approved is None:
            approved = approvals(event)
        if family not in approved:
            display = model if re.fullmatch(r"[\w.:-]+", model) else family
            print(json.dumps(pretool_denial(REASON.format(program=program, model=display)), ensure_ascii=False))
            break
    return 0


if __name__ == "__main__":
    sys.exit(main())
