"""Require user approval for a direct Fable or Astra CLI invocation."""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Iterator
from pathlib import Path

from herdr_core import typed_words_are_the_users
from hook_runtime import HookTimeout, pretool_denial
from orca_session_model import RESERVED, prompt_names, reserved_family, user_prompt_of

PROGRAMS = ("claude", "codex")
SENTENCES = re.compile(r"(?:[.!?](?!\w)|[。！？\n])")
KOREAN_NOT = (
    r"(?<![가-힣])안\s|(?<=면)안\s|(?<![초제])안(?:돼|됨|되)|"
    r"(?<=[가-힣])(?<![초제방보동])안\s+(?=해|함|한다|할|합|하지|돼|되|됨|될|됩|된|써|쓰|쓸|씀|시켜|좋)"
)
NEGATION = re.compile(
    r"\b(?:no|not|never|without|avoid(?:ed)?|decline|deny|reject|refuse|skip|unapproved|forbid(?:den)?|"
    r"disallow(?:ed)?|cannot|stop|except|instead of)\b|n['’]t\b|"
    r"않|아니|말(?:아|고|라|자|기|것)|마(?:세요|십시오|시오|\b)|금지|빼(?:고|줘|세요)|제외|거절|" + KOREAN_NOT,
    re.IGNORECASE,
)
REQUEST = re.compile(
    r"\b(?:use|run|launch|start|select|choose|approve|invoke)\b|"
    r"사용(?:해|하|하여|하자|해주세요|합니다)|실행(?:해|하|시켜|해주세요|하세요)|"
    r"(?:써|쓰)(?:줘|주세요|라|자|세요)", re.IGNORECASE,
)
QUESTION_REQUEST = re.compile(r"\b(?:can|could|would|will) you\b", re.IGNORECASE)
EXPLANATION = re.compile(r"\b(?:what|why|how|explain|describe|meaning|whether)\b|무엇|뭐야|뭐죠|어떤|알려|설명", re.IGNORECASE)
WITHDRAWAL = re.compile(r"취소|철회|중단|금지|거절|말고|대신|말아|마세요|(?:쓰|하|되)지\s*마|않|아니|빼(?:고|줘|세요)|제외|" + KOREAN_NOT + "|"
                        r"\b(?:no|not|never|without|avoid(?:ed)?|declin(?:e|ed)|den(?:y|ied)|reject(?:ed)?|refus(?:e|ed)|skip(?:ped)?|forbid|forbidden|unapproved|"
                        r"disallow(?:ed)?|cannot|stop(?:ped)?|revoke[ds]?|withdrawn?|cancel(?:led|ed)?|instead of|rather than)\b|n['’]t\b", re.I)
DIRECT_REQUEST = re.compile(
    r"\b(?:use|run|launch|start|select|choose|approve|invoke)\s+(?:the\s+)?(?:claude-|gpt-[\d.]+-)?$", re.I)
ENGLISH_TASK = re.compile(r"\b(?:to|for|with|without)\b(?!\s+(?:never|not|no|nothing)\b)", re.I)
KOREAN_TASK = re.compile(
    r"(?<=[받하리쓰키기]고)\s+(?=(?!싶|있|나서|그거|그것|그런|이거|이것|이런|모델|사용|실행|호출|승인|검토|검증)"
    r"[가-힣A-Za-z]*[가-힣A-Za-z](?<![에로터제더])(?:은|는|을|를)\s)")
GIVEN = r"(?:(?:i|i've|i have|already)\s+)*approved(?:\s+(?:it|that|this|already))*"
GIVEN_KO = (r"(?:아니[,\s]+)?(?:(?:내가|제가|이미|아까|벌써|방금|전에|분명히)\s*)*(?:승인|허용|허락)"
            r"(?:했(?:어|어요|잖아|잖아요|다|다고|다니까|습니다|는데|는데요)|한다고|한다니까)")
GO = r"(?:approve|go ahead|do it|proceed|(?:use|run)(?:\s+it)?)"
GO_KO = (r"(?:승인|허용|허락|진행|사용|실행)(?:해|해요|함|할게|할게요|합니다|하세요|하자|\s*부탁(?:해|해요|드려요|드립니다)|"
         r"해\s*(?:줘|줘요|주세요|주십시오))?")
AFFIRMATIVE = re.compile(
    rf"(?:(?:yes|yeah|yep|okay|ok|sure)(?:[,\s]+|$))?(?:{GIVEN}|{GO})?(?:[,\s]*\bplease(?:\s+do)?)?|"
    rf"(?:(?:예|네|넵|응|그래|그래요|좋아|좋아요|좋습니다)(?:[,\s]+|$))?(?:{GIVEN_KO}|{GO_KO})?", re.I)
INSISTS = re.compile(rf"{GIVEN_KO}(?<=잖아|는데|니까|아요|데요)")
ASKED_AGAIN = re.compile(
    rf"(?:(?:그런데|근데|도대체|대체|왜|자꾸|또|계속|다시|그만|이제|좀)\s*)*(?:묻지|물어보지|묻는|물어봐|물어보는|물어)"
    rf"(?:요|\s*(?:거야|거예요|건데|말고|말아\s*줘|말아|마|마세요|않아도\s*돼))?(?:\s*(?:그냥|바로|빨리)?\s*{GO_KO})?|"
    rf"(?:(?:please\s+)?(?:do not|don['’]t|stop)\s+ask(?:ing)?|why (?:do you keep|are you) asking)(?:\s+(?:me|again))*", re.I)
RECOMMENDED = re.compile(r"\s*\((?:recommended|권장|추천)\)\s*$", re.I)
APPROVAL_QUESTION = re.compile(r"\b(?:use|run|approve)\b|승인|사용|실행", re.I)
ALTERNATIVE = re.compile(r"\b(?:or|versus|vs)\b|아니면|또는", re.I)
INJECTED_CONTEXT = re.compile(r"<(?:hook_prompt|environment_context|system-reminder|user_instructions)\b")
INLINE_QUOTE = re.compile(r'''"[^"\n]*"|'[^'\n]*' ''', re.VERBOSE)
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


def unquoted(text: str) -> str:
    lines = []
    fence = None
    pasted = False
    for line in text.splitlines():
        stripped = line.lstrip()
        marker = stripped[:3]
        if marker in ("```", "~~~"):
            if fence is None:
                fence = marker
            elif marker == fence:
                fence = None
            continue
        if fence or stripped.startswith(">"):
            continue
        if "<pasted_content" in line:
            pasted = True
        if pasted:
            if "</pasted_content>" in line or "/>" in line:
                pasted = False
            continue
        lines.append(INLINE_QUOTE.sub(" ", line))
    return "\n".join(lines)


def consent_changes(text: str) -> tuple[set[str], set[str]]:
    approved: set[str] = set()
    revoked: set[str] = set()
    parts = re.split(f"({SENTENCES.pattern})", unquoted(text))
    for sentence, ending in zip(parts[::2], [*parts[1::2], ""]):
        matches = list(re.finditer(r"(?<![a-z])(?:fable|astra)(?![a-z])", sentence, re.I))
        if not matches:
            continue
        positive = bool(REQUEST.search(sentence))
        if ending in {"?", "？"} and not QUESTION_REQUEST.search(sentence):
            positive = False
        if len(matches) > 1 and ALTERNATIVE.search(sentence) and not WITHDRAWAL.search(sentence):
            positive = False
        prior_denied = False
        for index, match in enumerate(matches):
            start = matches[index - 1].end() if index else 0
            end = matches[index + 1].start() if index + 1 < len(matches) else len(sentence)
            prefix = sentence[start:match.start()]
            suffix = sentence[match.end():end]
            prefix = re.split(r",|;|\bbut\b|그리고|그런데|말고|대신|빼고", prefix, flags=re.I)[-1]
            suffix = re.split(r",|;|\bbut\b|\binstead of\b|\brather than\b|그리고|그런데", suffix, flags=re.I)[0]
            if DIRECT_REQUEST.search(prefix) and not WITHDRAWAL.search(prefix):
                suffix = ENGLISH_TASK.split(suffix, maxsplit=1)[0]
            suffix = KOREAN_TASK.split(suffix, maxsplit=1)[0]
            denied = bool(WITHDRAWAL.search(prefix) or WITHDRAWAL.search(suffix))
            if index and prior_denied and re.fullmatch(r"\s*(?:or|nor|또는|과|와|,|and)\s*", prefix, re.I):
                denied = True
            family = match.group().casefold()
            if denied:
                revoked.add(family)
                approved.discard(family)
            elif positive:
                context = prefix + " " + suffix
                verb = REQUEST.search(context)
                explanation = EXPLANATION.search(context)
                if not verb or (explanation and explanation.start() < verb.start()):
                    continue
                approved.add(family)
                revoked.discard(family)
            prior_denied = denied
    return approved, revoked


def update_names(named: set[str], text: str) -> None:
    accepted, rejected = consent_changes(text)
    named.difference_update(rejected)
    named.update(accepted)


def approved_names(text: str) -> set[str]:
    return consent_changes(text)[0]


def refusal_sentence(text: str, family: str) -> str:
    """Return the sentence of a prompt or an answer that `consent_changes` reads as the refusal of the family."""
    parts = re.split(f"({SENTENCES.pattern})", unquoted(text))
    sentences = [body.strip() + ending.strip() for body, ending in zip(parts[::2], [*parts[1::2], ""])]
    return next((item for item in reversed(sentences) if family in consent_changes(item)[1]), text.strip())


def asking_part(text: str) -> str:
    """Return the sentences of a question that ask, so its explanation decides nothing."""
    text = unquoted(text.partition("\n")[0])
    parts = re.split(f"({SENTENCES.pattern})", text)
    asking = [body + ending for body, ending in zip(parts[::2], parts[1::2]) if ending in {"?", "？"}]
    return "".join(asking) or text


def question_names(text: str) -> set[str]:
    text = asking_part(text)
    if re.search(r"어떻게|조건|정책|규칙|방식|판단|\b(?:policy|rules?|when|how|what)\b", text, re.I):
        return set()
    _, denied = consent_changes(text)
    return {family for family in RESERVED if prompt_names(text, family)} - denied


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


def affirms(answer: str) -> bool:
    """Whether the first sentence of the answer approves and every other one only objects to being asked again."""
    parts = re.split(f"({SENTENCES.pattern})", RECOMMENDED.sub("", unquoted(answer).strip()))
    first, *others = (part.strip() for part in parts[::2])
    pattern = INSISTS if len(parts) > 1 and parts[1] in {"?", "？"} else AFFIRMATIVE
    return bool(first and pattern.fullmatch(first)) and all(not other or ASKED_AGAIN.fullmatch(other) for other in others)


def approved_answer(question: str, answer: str, *, selected: bool = False) -> set[str]:
    wanted = question_names(question)
    asked = asking_part(question)
    if affirms(answer) and APPROVAL_QUESTION.search(asked) and not ALTERNATIVE.search(question) and len(wanted) == 1:
        return wanted
    result = approved_names(answer)
    if selected and APPROVAL_QUESTION.search(asked):
        result |= {family for family in wanted if prompt_names(unquoted(answer), family)
                   and family not in consent_changes(answer)[1]}
    return result


def consent_of(entries: Iterator[dict], reasons: dict[str, str] | None = None) -> tuple[set[str], bool, set[str]]:
    prompt_turn = None
    reasons = {} if reasons is None else reasons
    named: set[str] = set()
    revoked: set[str] = set()
    seen = False
    calls: dict[tuple[str, str], list[dict]] = {}

    typed_approvals = typed_words_are_the_users()

    def apply(text: str) -> None:
        accepted, rejected = consent_changes(text)
        accepted = accepted if typed_approvals else set()
        named.difference_update(rejected)
        revoked.difference_update(accepted)
        named.update(accepted)
        revoked.update(rejected)
        reasons.update({family: refusal_sentence(text, family) for family in rejected})

    def answer_question(question: str, answer: str, *, selected: bool = False) -> None:
        accepted = approved_answer(question, answer, selected=selected)
        asked = question_names(question) if APPROVAL_QUESTION.search(asking_part(question)) else set()
        named.difference_update(asked)
        if re.match(r"^(?:no\b|deny\b|decline\b|reject\b|아니|거절|금지|취소|사용하지|실행하지)", answer, re.I):
            revoked.update(asked - accepted)
            reasons.update({family: f"{question.partition(chr(10))[0]} -> {answer}" for family in asked - accepted})
        revoked.difference_update(accepted)
        named.update(accepted)
        _, rejected = consent_changes(answer)
        named.difference_update(rejected)
        revoked.update(rejected)
        reasons.update({family: refusal_sentence(answer, family) for family in rejected})

    for entry in entries:
        if text := user_prompt_of(entry):
            text = INJECTED_CONTEXT.split(text, maxsplit=1)[0].strip()
            if text:
                seen = True
                apply(text)
                metadata = json_object(entry.get("payload")).get("internal_chat_message_metadata_passthrough")
                prompt_turn = json_object(metadata).get("turn_id")
                calls.clear()
        if (entry.get("type") == "retained_context" and prompt_turn
                and json_object(entry.get("payload")).get("turn_id") == prompt_turn):
            from question_guard import verified_exec_answer

            if (verified := verified_exec_answer(entry)) is not None:
                for item in verified[1]:
                    answer_question(item["question"], item["answer"].strip())
        for kind, call_id, data in dialog_facts(entry):
            if not isinstance(call_id, str) or not call_id:
                continue
            host, _, phase = kind.partition("_")
            key = (host, call_id)
            output = json_object(data)
            if phase == "call":
                calls[key] = list(objects(output.get("questions")))
            elif questions := calls.pop(key, None):
                answers = json_object(output.get("answers"))
                for question in questions:
                    text = question.get("question")
                    answer_key = question.get("id") if host == "codex" else text
                    if not isinstance(text, str) or not isinstance(answer_key, str):
                        continue
                    answer = answers.get(answer_key)
                    choices = json_object(answer).get("answers") if host == "codex" else [answer]
                    labels = [item.get("label") for item in objects(question.get("options"))]
                    if isinstance(choices, list):
                        for choice in choices:
                            if isinstance(choice, str) and choice.strip():
                                answer_question(text, choice.strip(), selected=choice.strip() in labels)
    return named, seen, revoked


def approvals_of(entries: list[dict]) -> tuple[set[str], bool]:
    named, seen, _ = consent_of(iter(entries))
    return named, seen


def transcript_consent(event: dict, reasons: dict[str, str] | None = None) -> tuple[set[str], bool, set[str]]:
    try:
        path = event.get("transcript_path")
        if not isinstance(path, str) or not path:
            return set(), False, set()
        def entries():
            with open(path, encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(entry, dict):
                        yield entry
        return consent_of(entries(), reasons)
    except (HookTimeout, OSError, ValueError):
        return set(), False, set()


def approvals(event: dict) -> set[str]:
    return transcript_consent(event)[0]


def revoked_families(event: dict) -> set[str]:
    return transcript_consent(event)[2]


def refusals(event: dict) -> dict[str, str]:
    """Return each family the user refused with the sentence that was read as the refusal."""
    reasons: dict[str, str] = {}
    revoked = transcript_consent(event, reasons)[2]
    return {family: shown_sentence(reasons[family]) for family in sorted(revoked)}


def shown_sentence(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= 200 else text[:199] + "…"


HANDLE_CLEARED = re.compile(r"\benv\b[^|;&\n]*\s-u\s+ORCA_TERMINAL_HANDLE\b|\bunset\s+ORCA_TERMINAL_HANDLE\b")
HANDLE_REASON = (
    "This session runs in an Orca terminal, and a direct `{program}` child would inherit its `ORCA_TERMINAL_HANDLE` and act "
    "on this session's tab, which a read-only sandbox blocks. Start the approved run as `env -u ORCA_TERMINAL_HANDLE "
    "{program} ...`."
)


def handle_cleared(command: str, program: str) -> bool:
    """Whether the command clears the handle before it starts `program`, not inside the program's own arguments."""
    start = re.search(rf"(?<![\w/.-]){re.escape(program)}\b", command)
    return bool(HANDLE_CLEARED.search(command[:start.start()] if start else command))


def main() -> int:
    event = json_object(sys.stdin.read())
    command = json_object(event.get("tool_input")).get("command")
    if not isinstance(command, str) or not any(program in command for program in PROGRAMS) or not reserved_family(command):
        return 0
    approved = None
    reasons: dict[str, str] = {}
    for program, model, family in invocations(command):
        if approved is None:
            approved, _, revoked = transcript_consent(event, reasons)
        if family not in approved:
            display = model if re.fullmatch(r"[\w.:-]+", model) else family
            refused = f' The user refused `{family}` with "{shown_sentence(reasons[family])}".' if family in revoked else ""
            print(json.dumps(pretool_denial(REASON.format(program=program, model=display) + refused), ensure_ascii=False))
            break
        if os.environ.get("ORCA_TERMINAL_HANDLE") and not handle_cleared(command, program):
            print(json.dumps(pretool_denial(HANDLE_REASON.format(program=program)), ensure_ascii=False))
            break
    return 0


if __name__ == "__main__":
    sys.exit(main())
