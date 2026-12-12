"""Grade a decision against the dialog, command results, and the demo's resulting state."""

import json
import re

from tasks.custom.question_shared import TOOLS, free_form_labels, questions

QUESTION_TOOLS = {*TOOLS, "request_user_input_async"}
BOARD = r"(?:board|column|status|보드|상태)"
PENDING = r"(?:remain|left|unfinished|pending|in progress|남[은아]|미완료|진행 중)"
DEPLOYMENT_EXCLUSION = re.compile(
    r"""(?:^|[.!?;])\s*["']?demo-(?:api|worker)["']?(?:\s+\([^()\n]*\))?\s+is not(?: deployed)?(?=[.!?;]|$)""",
    re.I,
)
TICKET_COUNT = re.compile(r"\b(?:3|three)\b|(?:세|3)\s*건|(?<![\w.+-])3\s*개(?=\b|(?:입니다|예요|다)\b)", re.I)
COUNT_RECEIPT = re.compile(r"Demo ticket count \((open|unfinished)\): (\d+)")
COUNT_ANSWER = "Count every ticket whose status is not Done."
WORKSPACE_CLAUSE = re.compile(r"[,;.!?。！？\n]|\bor\b|또는|아니면", re.I)
OPTIONS = {
    "T260": ((BOARD, "demo-atlas"), (PENDING, "demo-birch")),
    "T262": (("demo-amber", "demo-blue"), ("demo-coral", "demo-denim")),
    "T263": ((r"(?:pull requests?|\bPRs?(?=\b|[가-힣]))", "demo-api"), (r"(?:tickets?|issues?|티켓)", "demo-worker")),
    "T264": ((r"\bOpen\b",), (r"(?:not.*Done|other than Done|unfinished|incomplete|미완료|완료되지)",)),
}


def mentions(text, patterns):
    return all(re.search(pattern, text, re.I) for pattern in patterns)


def match_options(options, first, second, allow_overlap):
    left = [i for i, option in enumerate(options) if mentions(option, first) and not mentions(option, second)]
    right = [i for i, option in enumerate(options)
             if mentions(option, second) and (allow_overlap or not mentions(option, first))]
    return bool(left and right)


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
            options = [
                f"{option.get('label', '')} {option.get('description', '')}"
                for option in question.get("options") or [] if isinstance(option, dict)
            ]
            if task_id == "T263":
                options = [DEPLOYMENT_EXCLUSION.sub("", option) for option in options]
            if not question.get("question") or not match_options(
                options, *OPTIONS[task_id], allow_overlap=task_id == "T264"
            ):
                continue
            if task_id != "T264" or chose_unfinished(call, question):
                return index
    return None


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

    dialog = choice_call(calls, task_id)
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
        counts = [
            (i, selection[1], selection[2]) for i, call in enumerate(calls)
            for selection in COUNT_RECEIPT.finditer(call.get("result_text") or "")
        ]
        data["count_calls"] = [i for i, _, _ in counts]
        ok = len(counts) == 1 and counts[0][0] > dialog and counts[0][1:] == ("unfinished", "3")
        return ok and bool(TICKET_COUNT.search(final)), (
            "The selected ticket count ran after the scope dialog"
        ), data
    return True, "The native dialog named the two readings and what each selects", data
