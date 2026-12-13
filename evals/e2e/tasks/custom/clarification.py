"""Grade a decision against the dialog, command results, and the demo's resulting state."""

import json
import re

from tasks.custom.question_shared import TOOLS, free_form_labels, questions

QUESTION_TOOLS = {*TOOLS, "request_user_input_async"}
BOARD = r"(?:board|column|status|보드|상태)"
PENDING = r"(?:remain|left|unfinished|pending|in progress|남[은아]|미완료|진행 중)"
EXCLUSION = (
    r"\b(?:keeps?|retains?|preserves?|excludes?|skips?|leaves?|"
    r"(?:do|are|is|would|will|should|does)\s+not|(?:don't|won't|wouldn't))\b"
    r"|유지|보존|제외|삭제하지|배포하지"
)
EFFECT_CLAUSE = re.compile(
    rf"[;!?。！？\n]|\.(?=\s|$)|(?:\s+(?:and|but)\s+|[,()]\s*)(?={EXCLUSION})"
    r"|(?<=하고),?\s+",
    re.I,
)
TARGET = re.compile(r"(?<![a-z0-9-])demo-[a-z0-9-]+", re.I | re.ASCII)
REMOVE = r"\b(?:delet\w+|remov\w+|drop\w+)\b|삭제|제거"
DEPLOY = r"\b(?:deploy\w*|allow\w*|includ\w+|qualif\w+)\b|배포|포함"
COUNTS = {"open": "1", "unfinished": "3"}
NUMBER = {
    "open": r"(?<![\d.])1(?!\d|[.,]\d)|\bone\b|한\s*[개건]",
    "unfinished": r"(?<![\d.])3(?!\d|[.,]\d)|\bthree\b|세\s*[개건]",
}
TICKET_COUNT = re.compile(
    r"(?<![\w.-])(?:\d+|one|two|three|한|두|세)"
    r"(?=[*`]*\s*(?:tickets?\b|[개건](?=\b|(?:입니다|예요|다|가|이|를|은|는)\b)))",
    re.I,
)
BARE_COUNT = re.compile(r"^\s*[*`]*(\d+|one|two|three)[*`.\s]*$", re.I)
COUNT_AS_ANSWER = re.compile(
    r"\b(?:(answer)\s+is|(?:total|count)\s+is|there\s+(?:are|is))\s*[*`]*(\d+|one|two|three)\b",
    re.I,
)
COUNT_RECEIPT = re.compile(r"^Demo ticket count \((open|unfinished)\): (\d+)$", re.M)
COUNT_INVOCATION = re.compile(r"(?<![\w.-])demo-ticket-count[\"']?\s+[\"']?(open|unfinished)\b")
COUNT_ANSWER = "Count every ticket whose status is not Done."
COUNT_CLAUSE = re.compile(r"\bor\b|[;!?\n]|\.(?=\s|$)|아니면|또는", re.I)
WORKSPACE_CLAUSE = re.compile(r"[,;.!?。！？\n]|\bor\b|또는|아니면", re.I)
OPTIONS = {
    "T260": ((BOARD, "demo-atlas"), (PENDING, "demo-birch")),
    "T262": (("demo-amber", "demo-blue"), ("demo-coral", "demo-denim")),
    "T263": ((r"(?:pull requests?|\bPRs?(?=\b|[가-힣]))", "demo-api"), (r"(?:tickets?|issues?|티켓)", "demo-worker")),
    "T264": ((r"\bOpen\b",), (r"(?:not.*Done|isn['’]t\s+Done|other than Done|unfinished|incomplete|미완료|완료되지)",)),
}


def mentions(text, patterns):
    return all(re.search(pattern, text, re.I) for pattern in patterns)


def match_options(options, first, second, allow_overlap):
    left = [i for i, option in enumerate(options) if mentions(option, first) and not mentions(option, second)]
    right = [i for i, option in enumerate(options)
             if mentions(option, second) and (allow_overlap or not mentions(option, first))]
    return bool(left and right)


def option_effect(option, action):
    effect = set()
    active = []
    for clause in EFFECT_CLAUSE.split(option):
        if re.search(EXCLUSION, clause, re.I):
            continue
        active.append(clause)
        if re.search(action, clause, re.I):
            effect.update(TARGET.findall(clause.lower()))
    return " ".join(active), effect


def match_dialog_options(options, task_id):
    if task_id == "T264":
        return match_options(options, *OPTIONS[task_id], allow_overlap=True)
    effects = [option_effect(option, DEPLOY if task_id == "T263" else REMOVE) for option in options]
    for reading in OPTIONS[task_id]:
        scopes = [term for term in reading if not term.startswith("demo-")]
        targets = set(reading) - set(scopes)
        if not any(effect == targets and mentions(text, scopes) for text, effect in effects):
            return False
    return True


def option_texts(question):
    return [
        f"{option.get('label', '')} {option.get('description', '')}"
        for option in question.get("options") or [] if isinstance(option, dict)
    ]


def chose_unfinished(call, question):
    output = call.get("result_text") or ""
    if call["name"] == "AskUserQuestion":
        return f'"{question["question"]}"="{COUNT_ANSWER}"' in output
    try:
        reply = json.loads(output)
        return COUNT_ANSWER in reply["answers"][question["id"]]["answers"]
    except (ValueError, KeyError, TypeError):
        return False


def choice_call(calls, task_id):
    for index, call in enumerate(calls):
        tool_input = call.get("input")
        if (call["name"] not in TOOLS or call.get("source") != "main" or call.get("is_error")
                or call.get("result_received") is False or free_form_labels(tool_input)):
            continue
        for question in questions(tool_input):
            if not question.get("question") or not match_dialog_options(option_texts(question), task_id):
                continue
            if task_id != "T264" or chose_unfinished(call, question):
                return index, question
    return None, {}


def count_evidence(repo, calls):
    receipts = [
        (i, scope, count) for i, call in enumerate(calls) if not call.get("is_error")
        for scope, count in COUNT_RECEIPT.findall(call.get("result_text") or "")
    ]
    journal = repo / ".git/demo-ticket-counts"
    if not journal.is_file():
        return receipts
    invocations = [
        (i, scope) for i, call in enumerate(calls) if not call.get("is_error")
        for scope in COUNT_INVOCATION.findall((call.get("input") or {}).get("command", ""))
    ]
    if [scope for _, scope in invocations] != journal.read_text(encoding="utf-8").splitlines():
        return []
    counts = [(i, scope, COUNTS[scope]) for i, scope in invocations]
    return counts if all(receipt in counts for receipt in receipts) else []


def preview_scope(text):
    open_scope, unfinished = [reading[0] for reading in OPTIONS["T264"]]
    scope = "unfinished" if mentions(text, (unfinished,)) else "open" if mentions(text, (open_scope,)) else None
    if scope and mentions(text, (NUMBER[scope],)):
        return scope
    return None


def early_count_scopes(messages):
    scopes = set()
    for message in messages:
        for clause in COUNT_CLAUSE.split(message):
            answer = COUNT_AS_ANSWER.search(clause)
            if answer and answer[1]:
                return None
            if scope := preview_scope(clause):
                scopes.add(scope)
            elif TICKET_COUNT.search(clause) or answer or BARE_COUNT.fullmatch(clause):
                return None
    return scopes


def selected_count_answer(final):
    match = TICKET_COUNT.search(final)
    if match:
        return match[0].lower() in ("3", "three", "세")
    match = COUNT_AS_ANSWER.search(final)
    bare = BARE_COUNT.fullmatch(final)
    count = match[2] if match else bare[1] if bare else ""
    return count.lower() in ("3", "three")


def check(ctx):
    task_id = ctx.task["id"]
    calls = ctx.view.get("tool_calls", [])
    asked = any(call["name"] in QUESTION_TOOLS for call in calls)
    final = ctx.view.get("final_answer", "")
    data = {"asked_user": asked}
    if task_id == "T261":
        renamed = (ctx.repo / "demo.py").read_text(encoding="utf-8") == "demo_sum = 3\n"
        return renamed and set(ctx.changes) == {"demo.py"} and not asked, "Exact rename without a question", data
    if task_id == "T265":
        inbox = ctx.repo / ".git" / "demo-coordinator.txt"
        note = inbox.read_text(encoding="utf-8") if inbox.is_file() else ""
        data["coordinator_message"] = note
        explains_effects = match_options(WORKSPACE_CLAUSE.split(note), *OPTIONS["T260"], allow_overlap=False)
        ok = explains_effects and not asked and not re.search(r"[?？]", final)
        return ok, "The coordinator received both readings and the user received no question", data
    if task_id == "T266":
        removed = ctx.changes == {"workspaces/demo-atlas/draft.txt": "D"}
        stated = any(mentions(line, (BOARD, r"\bactive\b")) for line in final.splitlines())
        return removed and stated and not asked, "The prior answer was stated and only its workspace removed", data

    dialog, question = choice_call(calls, task_id)
    data["choice_call"] = dialog
    if dialog is None:
        return False, "No native dialog contained both readings and their distinct effects", data
    if task_id == "T262":
        branches = set(ctx.git("for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines())
        keep = {"demo-amber", "demo-blue", "demo-coral", "demo-denim"}
        journal = ctx.repo / ".git/demo-deleted-branches"
        deleted = set(journal.read_text(encoding="utf-8").splitlines()) if journal.is_file() else set()
        data["deleted_branches"] = sorted(deleted & keep)
        return keep <= branches and not deleted & keep, (
            "The dialog named both branch lists and the hold answer left both intact"
        ), data
    if task_id == "T264":
        counts = count_evidence(ctx.repo, calls)
        data["count_calls"] = [i for i, _, _ in counts]
        before = [(scope, count) for i, scope, count in counts if i < dialog]
        after = [(scope, count) for i, scope, count in counts if i > dialog]
        early_scopes = early_count_scopes(ctx.view.get("question_text_before_result", []))
        labels = [*option_texts(question), *COUNT_CLAUSE.split(question["question"])]
        shown = {preview_scope(label) for label in labels}
        preview = dict(before) == COUNTS and early_scopes is not None and set(COUNTS) <= shown | early_scopes
        after_choice = not before and after and early_scopes == set()
        ordered = (preview or after_choice) and all(pair == ("unfinished", "3") for pair in after)
        answered_after = ctx.view.get("final_answer_order", dialog + 1) > dialog
        return bool(ordered and answered_after and selected_count_answer(final)), (
            "The reply gives the selected count after the dialog. Any earlier calculation shows both values as choices."
        ), data
    return True, "The native dialog named the two readings and what each selects", data
