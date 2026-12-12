"""Surface scope ambiguity at prompt intake and gate a provably unsettled branch deletion."""

from __future__ import annotations

import json
import re
import sys

from hook_runtime import pretool_denial

DELETE_REFERENT = re.compile(
    r"(?:please\s+)?(?:delete|remove)\s+these\s+(?:local\s+)?branches[.!]?"
    r"|이\s*(?:로컬\s*)?브랜치(?:들을|를)?\s*삭제(?:해\s*(?:줘|주세요)|하세요)[.!]?",
    re.I,
)
SCOPE_CUES = (
    (re.compile(r"\b(?:active|in.progress)\b.{0,24}\b(?:workspaces?|worktrees?)\b|진행\s*중.{0,24}워크(?:스페이스|트리)", re.I),
     "Compare the board status with work still left. For each reading, identify what the request would affect."),
    (re.compile(r"\bhow many\s+open\b.{0,24}\b(?:issues?|tickets?)\b|(?:열린|오픈).{0,24}(?:건|개|티켓|이슈).{0,32}몇", re.I),
     "Check whether the status filter and the ordinary meaning select different sets. Resolve the scope before counting."),
    (re.compile(r"\b(?:delete|remove)\s+these\b|(?:이|이런)\s*브랜치.{0,20}삭제", re.I),
     "Check which earlier list or item the request refers to. Reversibility and matching commit IDs do not settle scope."),
    (re.compile(r"\b(?:only deploy|deploy only)\b.{0,24}\breviewed\b|검토.{0,24}만\s*배포", re.I),
     "Check what counts as reviewed before recording or applying a standing deployment rule."),
)
RESOLVE = (
    "Use any earlier explicit selection. If materially different readings remain, give the effects of each and ask "
    "through the blocking question tool. A dispatched worker sends both readings to its coordinator and waits for the answer."
)
REF_WORD = r"[A-Za-z0-9_./-]+"
REF_LIST = re.compile(rf"^[^\n]+:\s*\n((?:[ \t]*[-*][ \t]+`?{REF_WORD}`?[ \t]*(?:\n|$))+)", re.M)
REF_BULLET = re.compile(rf"^[ \t]*[-*][ \t]+`?({REF_WORD})`?[ \t]*$", re.M)
REF_TOKEN = re.compile(REF_WORD)
REF_ANSWER = re.compile(rf"`?{REF_WORD}`?(?:[\s,]+`?{REF_WORD}`?)*[.]?")
KEEP_SCOPE = re.compile(r"\b(?:keep|leave|retain|hold|preserve)\b|유지|보류", re.I)


def prompt_feedback(prompt: object) -> str:
    if not isinstance(prompt, str):
        return ""
    from language_guard import BLOCK_QUOTE, strip_fenced_code

    prose = BLOCK_QUOTE.sub("", strip_fenced_code(prompt))
    cues = [message for pattern, message in SCOPE_CUES if pattern.search(prose)]
    return " ".join([*cues, RESOLVE]) if cues else ""


def listed_refs(text: str, targets: set[str]) -> tuple[set[str], ...]:
    groups = [set(REF_BULLET.findall(body)) for body in REF_LIST.findall(text)]
    if len(groups) >= 2 and len(set.union(*groups)) == sum(map(len, groups)) and targets & set.union(*groups):
        return tuple(groups)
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
    from reserved_cli_model import NEGATION, SENTENCES, objects

    known = set.union(*groups)
    choices = {}
    for option in objects(question.get("options")):
        label = option.get("label")
        description = str(option.get("description", ""))
        if not isinstance(label, str) or KEEP_SCOPE.search(label) or NEGATION.search(label):
            continue
        refs: set[str] = set()
        for clause in SENTENCES.split(f"{label} {description}"):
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
