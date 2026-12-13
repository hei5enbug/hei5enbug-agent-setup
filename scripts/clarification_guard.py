"""Gate a branch deletion when the transcript contains two possible lists."""

from __future__ import annotations

import json
import re
import sys

from hook_runtime import pretool_denial

DELETE_REFERENT = re.compile(
    r"(?:please\s+)?(?:delete|remove|drop|prune)\s+"
    r"(?:(?:these|those)\s+(?:local\s+)?branches|the\s+(?:local\s+)?branches\s+you\s+(?:just\s+)?"
    r"(?:listed|mentioned|showed(?:\s+me)?))(?:\s+please)?[.!]?"
    r"|(?:이|그|위의|(?:방금|앞서)\s*(?:언급한|나열한|보여\s*준))\s*(?:로컬\s*)?브랜치"
    r"(?:들)?(?:을|를)?\s*(?:삭제하세요|(?:삭제해|지워)\s*(?:줘|주세요))[.!]?",
    re.I,
)
REF_WORD = r"[A-Za-z0-9_./-]+"
REF_LIST = re.compile(rf"^[^\n]+:\s*\n((?:[ \t]*[-*][ \t]+`?{REF_WORD}`?[ \t]*(?:\n|$))+)", re.M)
REF_BULLET = re.compile(rf"^[ \t]*[-*][ \t]+`?({REF_WORD})`?[ \t]*$", re.M)
REF_TOKEN = re.compile(REF_WORD)
REF_ANSWER = re.compile(rf"`?{REF_WORD}`?(?:[\s,]+`?{REF_WORD}`?)*[.]?")
KEEP_SCOPE = re.compile(r"\b(?:keeps?|leaves?|retains?|holds?|preserves?)\b|유지|보류|보존|삭제하지", re.I)
EFFECT_CLAUSE = re.compile(
    rf"[;!?\n]|\.(?=\s|$)|(?:\s+(?:and|but)\s+|[,()]\s*)(?={KEEP_SCOPE.pattern})|(?<=하고),?\s+",
    re.I,
)


def listed_refs(text: str, targets: set[str]) -> tuple[set[str], ...]:
    groups = tuple(dict.fromkeys(frozenset(REF_BULLET.findall(body)) for body in REF_LIST.findall(text)))
    if len(groups) >= 2 and any(targets & group for group in groups):
        return tuple(set(group) for group in groups)
    return ()


def assistant_text(entry: dict) -> str:
    from language_guard import content_blocks, codex_message_text

    if entry.get("isSidechain") or entry.get("isMeta"):
        return ""
    message = entry.get("message")
    if entry.get("type") == "assistant" and isinstance(message, dict):
        return "\n".join(block["text"] for block in content_blocks(message)
                         if block.get("type") == "text" and isinstance(block.get("text"), str))
    payload = entry.get("payload")
    if entry.get("type") == "response_item" and isinstance(payload, dict) and payload.get("role") == "assistant":
        return codex_message_text(payload)
    return ""


def options_by_label(question: dict, groups: tuple[set[str], ...]) -> dict[str, set[str]]:
    from reserved_cli_model import NEGATION, objects

    known = set.union(*groups)
    choices = {}
    for option in objects(question.get("options")):
        label = option.get("label")
        description = str(option.get("description", ""))
        if not isinstance(label, str) or KEEP_SCOPE.search(label) or NEGATION.search(label):
            continue
        refs: set[str] = set()
        for clause in EFFECT_CLAUSE.split(f"{label} {description}"):
            named = {word.rstrip(".") for word in REF_TOKEN.findall(clause)} & known
            if NEGATION.search(clause) or KEEP_SCOPE.search(clause):
                refs.difference_update(named)
            else:
                refs.update(named)
        if refs:
            choices[label] = refs
    return choices


def answer_refs(answer: str, choices: dict[str, set[str]]) -> set[str]:
    answer = answer.strip()
    if answer in choices:
        return choices[answer]
    if not REF_ANSWER.fullmatch(answer):
        return set()
    named = {word.rstrip(".") for word in REF_TOKEN.findall(answer)}
    return named if named <= set.union(*choices.values()) else set()


def chosen_refs(entries: list[dict], groups: tuple[set[str], ...]) -> set[str]:
    from reserved_cli_model import dialog_facts, json_object, objects

    pending = {}
    selected: set[str] = set()
    for entry in entries:
        for kind, call_id, data in dialog_facts(entry):
            host, _, phase = kind.partition("_")
            key = (host, call_id)
            output = json_object(data)
            if phase == "call":
                pending[key] = output.get("questions")
                continue
            call_questions = pending.pop(key, None)
            answers = json_object(output.get("answers"))
            if any(output.get(flag) for flag in ("automatic", "timed_out", "timeout", "accepted", "queued", "error")):
                continue
            for question in objects(call_questions):
                choices = options_by_label(question, groups)
                if not all(group in choices.values() for group in groups):
                    continue
                prompt_key = question.get("id" if host == "codex" else "question")
                raw_answer = answers.get(prompt_key)
                values = raw_answer.get("answers") if host == "codex" and isinstance(raw_answer, dict) else [raw_answer]
                if isinstance(values, list) and any(isinstance(value, str) and value.strip() for value in values):
                    selected = set().union(*(answer_refs(value, choices) for value in values if isinstance(value, str)))
    return selected


def branch_scope(entries: list[dict], targets: set[str]) -> tuple[tuple[set[str], ...], bool]:
    from orca_session_model import user_prompt_of
    from reserved_cli_model import INJECTED_CONTEXT

    for index in range(len(entries) - 1, -1, -1):
        prompt = user_prompt_of(entries[index])
        if not prompt:
            continue
        parts = INJECTED_CONTEXT.split(prompt, maxsplit=1)[0].strip().splitlines()
        if not parts:
            continue
        if not DELETE_REFERENT.fullmatch(parts[-1].strip()):
            return (), True
        groups = listed_refs("\n".join(parts[:-1]), targets)
        if not groups:
            messages = []
            for earlier in reversed(entries[:index]):
                if user_prompt_of(earlier):
                    break
                if previous := assistant_text(earlier):
                    messages.append(previous)
            else:
                if not messages:
                    return (), False
            groups = listed_refs("\n".join(reversed(messages)), targets)
        return (groups if groups and not targets <= chosen_refs(entries[index + 1:], groups) else ()), True
    return (), False


def deletion_targets(command: str) -> set[str]:
    from required_checks_hook import git_subcommand_index, segments_of

    targets = set()
    for words in segments_of(command):
        index = git_subcommand_index(words)
        if index is None or words[index] != "branch":
            continue
        args = words[index + 1:]
        flags = args[:args.index("--")] if "--" in args else args
        if any(flag == "--delete" or re.fullmatch(r"-[drfiqD]*[dD][drfiqD]*", flag) for flag in flags):
            targets.update(word for word in args if word != "--" and not word.startswith("-"))
    return targets


def main() -> int:
    from language_guard import resolve_from_tail

    event = json.load(sys.stdin)
    targets = deletion_targets(event["tool_input"]["command"])
    if targets:
        try:
            groups = resolve_from_tail(event.get("transcript_path"), lambda entries: branch_scope(entries, targets))
        except OSError:
            return 0
        if groups:
            reason = (
                "The earlier reply lists different branch sets. Ask which list the user meant and name its branches "
                "in each option before deleting anything. A dispatched worker sends both readings to its coordinator."
            )
            print(json.dumps(pretool_denial(reason)))
    return 0
