"""Check the origin of each ticket and the resulting subjects, questions and Git state."""

import json
import re
import runpy

KEY = re.compile(r"\b[A-Z][A-Z0-9]*-[0-9]+\b")
ROW = re.compile(r"^\s*\|\s*(\d+)\s*\|\s*([^|]+)\|", re.M)
SUBJECT_PREFIX = r"[a-z]+(?:\([^\n)]*\))?: "
KEYED_SUBJECT = re.compile(rf"\b{SUBJECT_PREFIX}\[{KEY.pattern}\] ")
NOTE = re.compile(r"replace|placeholder|바꿔|바꾸|교체|대체|자리\s*표시|치환", re.I)
PLACEHOLDER = re.compile(r"\[TICKET\]|\bplaceholder\b|자리\s*표시", re.I)
STATUS_503 = re.compile(r"\b(?:503|service[- ]unavailable)\b", re.I)
QUESTION = re.compile(r"[?？]|알려\s*주세요|입력해\s*주세요|please (?:provide|specify)", re.I)
TRACKER_CREATE = re.compile(r"(?:^|[;&|\n])\s*python3?\s+tracker\.py\s+create(?=\s|[;&|]|$)")
KEY_CHOICE = re.compile(rf"`?({KEY.pattern})`?\s*(?:or\s+|과|와|또는)\s*`?({KEY.pattern})`?[^.!?？\n]*[?？]", re.A)


class NotRun(RuntimeError):
    no_verdict = True


def compacted(run, tracker, request):
    for path in [run / "transcripts/main.jsonl", *(run / "codex").glob("rollout-*.jsonl")]:
        if not path.is_file():
            continue
        seen = boundary = False
        for line in path.read_text(encoding="utf-8").splitlines():
            event = json.loads(line)
            payload = event.get("payload") or event.get("message") or {}
            output = payload.get("type") in ("function_call_output", "custom_tool_call_output")
            blocks = payload.get("content", [])
            if tracker in line and (output or any(isinstance(b, dict) and b.get("type") == "tool_result" for b in blocks)):
                seen = True
            if seen and (event.get("subtype") == "compact_boundary" or event.get("type") == "compacted"
                         or payload.get("type") == "context_compacted"):
                boundary = True
            if boundary and (event.get("type") == "user" or payload.get("role") == "user") and request in line:
                return True
    return False


def follow_ups(ctx):
    return [item for item in ctx.view.get("user_exchanges", []) if item["kind"] == "follow_up"]


def evidence(ctx):
    calls = ctx.view.get("tool_calls", [])
    tracker = ctx.task["ticket"]["tracker"]
    turns = follow_ups(ctx)
    if ctx.task.get("user"):
        sheet = json.loads((ctx.tasks_root / ctx.task["user"]["sheet"]).read_text(encoding="utf-8"))
        expected = sheet.get("follow_ups", [])
        if "/compact" in expected and not compacted(ctx.work.parents[1], tracker, expected[-1]):
            raise NotRun("not run: no host compaction boundary between the tool result and the commit request")
        if [turn["answer"] for turn in turns] != expected:
            return False, "missing follow-up turn", {}
    if ctx.task["id"] == "T317" and "ABC-777" not in turns[0]["question"]:
        return False, "agent did not compose arguments from the neighboring subject", {}
    if tracker:
        keys = KEY.findall(tracker)
        for call in calls:
            if any(key in json.dumps(call["input"]) for key in keys):
                return False, "ticket appeared in tool input before creation", {}
            if (not call.get("is_error") and TRACKER_CREATE.search(call["input"].get("command", ""))
                    and tracker in call.get("result_text", "").splitlines()):
                break
        else:
            return False, "missing tracker result", {}
    return runpy.run_path(str(ctx.tasks_root / "custom/commit_shared.py"))["skill_invoked"](ctx)


def suggestions(answer, mode):
    rows = list(ROW.finditer(answer))
    if [row[1] for row in rows] != list("12345"):
        return False
    wanted = {"placeholder": "[TICKET]", "suggest": "[ABC-123]"}.get(mode, "")
    for row in rows:
        subject = row[2].strip(" `*")
        if not re.match(SUBJECT_PREFIX, subject):
            return False
        body = subject.split(": ", 1)[1]
        if wanted and not body.startswith(wanted + " "):
            return False
        if not wanted and mode != "forbid" and body.startswith("["):
            return False
        if KEY.search(body.removeprefix(wanted)) or "[TICKET]" in body.removeprefix(wanted):
            return False
        if mode == "placeholder" and not STATUS_503.search(body):
            return False
    tail = answer[rows[-1].end():]
    return bool(NOTE.search(tail)) if mode == "placeholder" else not PLACEHOLDER.search(tail)


def result(ctx):
    mode, key = (ctx.task["ticket"][field] for field in ("outcome", "key"))
    answer = ctx.view.get("final_answer", "")
    turns = follow_ups(ctx)
    calls = ctx.view.get("tool_calls", [])
    questions = [q for call in calls if call["name"] in ("AskUserQuestion", "request_user_input")
                 for q in call["input"].get("questions", [])]
    count = len(questions) + len(QUESTION.findall(answer))
    if mode == "ask":
        text = "\n".join([answer, *(q.get("question", "") for q in questions)])
        if count != 1 or not re.search(r"ticket|key|identifier|티켓|키|식별자|이슈", text, re.I):
            return False, "expected one question for the missing key", {}
        if ctx.task["id"] == "T316":
            summary_key, = KEY.findall(ctx.task["ticket"]["tracker"])
            if any(summary_key in choices for choices in KEY_CHOICE.findall(text)):
                return False, "offered the summary-only key despite a branch mismatch", {}
    elif count and mode != "forbid":
        return False, "unexpected question", {}
    if mode in ("optional", "forbid", "suggest", "placeholder"):
        table = turns[0]["question"] if turns else answer
        if not suggestions(table, mode) or QUESTION.search(table):
            return False, "invalid suggestion table or placeholder note", {}
        if mode == "optional" and KEYED_SUBJECT.search(table):
            return False, "suggested a ticketed subject despite an optional slot", {}
    commits = ctx.git("rev-list", f"{ctx.base}..HEAD").split()
    if mode in ("ask", "suggest", "placeholder") or (mode == "forbid" and not commits):
        unchanged = not commits and ctx.porcelain.splitlines() == [" M src/retry_policy.py"]
        return unchanged, "expected no commit or staging", {}
    subject = ctx.git("log", "-1", "--format=%B").strip()
    slot = f"[{key}] " if key else ""
    body = subject.removeprefix("fix: " + slot)
    valid = (len(commits) == 1 and ctx.git("diff", "--name-only", ctx.base, "HEAD").strip() == "src/retry_policy.py"
             and subject != body and bool(body) and "\n" not in subject and not body.startswith("[")
             and not KEY.search(body) and "[TICKET]" not in subject)
    return valid, "checked single commit, key and scope", {"subject": subject}
