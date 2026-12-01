"""Shared by the custom checks of the text tasks: run scripts/text_review.py on a finished text.

`review` and `check` exit 0 without findings and 1 with findings. Any other exit means no verdict, so the check
raises NoVerdict, which the harness records as grade_error and `regrade` can retry. A test replaces the script
through a JSON file named by E2E_TEXT_REVIEW_STUB: {"review": {"output": "...", "exit_code": 0}, "check": {...}}.
When the first review returns findings, the same text is reviewed once more and the check fails only when both
reviews return findings. The optional stub entry "review_again" answers that second review; without it "review"
answers both.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Iterator
from uuid import uuid4

from harness.process import run_cleaning_tree

STUB_ENV = "E2E_TEXT_REVIEW_STUB"
TIMEOUT_SECONDS = 1700
FINDING_LIMIT = 6
REVIEWED_KINDS = {"pr-description", "issue-body", "shared-document"}
SHELL_SEPARATOR = re.compile(r"""\\.|'[^']*'|"(?:\\.|[^"\\])*"|((?<![^\s;&|])#[^\n]*|[;&|\n]+)""")
ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
PYTHON = re.compile(r"python(?:3(?:\.\d+)?)?")
TIMEOUT_DURATION = re.compile(r"\d+(?:\.\d+)?[smhd]?")


class NoVerdict(RuntimeError):
    no_verdict = True


def repository_root(ctx) -> Path:
    return Path(ctx.tasks_root).resolve().parents[2]


def run_script(ctx, command: str, args: list[str], again: bool = False) -> tuple[int, str]:
    stub = os.environ.get(STUB_ENV)
    if stub:
        seeded = json.loads(Path(stub).read_text(encoding="utf-8"))
        entry = seeded[f"{command}_again"] if again and f"{command}_again" in seeded else seeded[command]
        return int(entry["exit_code"]), str(entry["output"])
    script = repository_root(ctx) / "scripts" / "text_review.py"
    review_model = getattr(ctx, "review_model", None)
    if command == "review" and review_model:
        args = [*args, "--model", review_model]
    env = {**os.environ, "HEI5ENBUG_PARENT_SESSION": f"codex:{uuid4()}"} if command == "review" else None
    try:
        completed = run_cleaning_tree([sys.executable, str(script), command, *args], cwd=ctx.work,
                                      env=env, timeout=TIMEOUT_SECONDS, interrupt=getattr(ctx, "interrupt", None))
    except (OSError, subprocess.TimeoutExpired) as error:
        raise NoVerdict(f"text_review.py {command} did not finish: {error}") from error
    return completed.returncode, completed.stdout


def findings_of(output: str) -> list:
    try:
        parsed = json.loads(output)
    except ValueError:
        return []
    found = parsed.get("findings") if isinstance(parsed, dict) else None
    return found if isinstance(found, list) else []


def verdict(command: str, code: int, output: str) -> tuple[bool, str, dict]:
    if code == 0:
        return True, "no findings", {}
    if code == 1:
        findings = findings_of(output)
        shown = "; ".join(json.dumps(item, ensure_ascii=False) for item in findings[:FINDING_LIMIT])
        return False, f"{len(findings)} finding(s): {shown}" if findings else f"findings: {output[:400]}", {
            "findings": findings}
    raise NoVerdict(f"text_review.py {command} exited {code}: {output[:400]}")


def existing(ctx, relative: str) -> Path | None:
    path = Path(ctx.repo) / relative
    return path if path.is_file() and path.read_text(encoding="utf-8", errors="replace").strip() else None


def side_file(ctx, name: str, text: str) -> Path:
    path = Path(ctx.work) / "text_review" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def review(ctx, kind: str, draft: Path | None, rules: str | None = None, sources: tuple = (),
           budget: int | None = None, no_ticket_keys: bool = False) -> tuple[bool, str, dict]:
    if draft is None:
        return False, "no text was written", {}
    args = ["--kind", kind, "--draft", str(draft), "--reviews", "1"]
    rules_file = existing(ctx, rules) if rules else None
    if rules_file:
        args += ["--rules", str(rules_file)]
    for source in sources:
        path = Path(source) if isinstance(source, Path) else existing(ctx, source)
        if path:
            args += ["--source", str(path)]
    if budget:
        args += ["--budget", str(budget)]
    if no_ticket_keys:
        args.append("--no-ticket-keys")
    code, output = run_script(ctx, "review", args)
    first = verdict("review", code, output)
    if first[0]:
        return first
    code, output = run_script(ctx, "review", args, again=True)
    second = verdict("review", code, output)
    reviews = [{"findings": first[2].get("findings", [])}, {"findings": second[2].get("findings", [])}]
    if second[0]:
        return True, f"no findings on the second review; first review: {first[1]}", {"findings": [], "reviews": reviews}
    return False, f"first review: {first[1]}; second review: {second[1]}", {"findings": second[2].get("findings", []),
                                                                         "reviews": reviews}


def check(ctx, kind: str, draft: Path | None) -> tuple[bool, str, dict]:
    if draft is None:
        return False, "no text was written", {}
    code, output = run_script(ctx, "check", ["--kind", kind, str(draft)])
    return verdict("check", code, output)


def reviewer_returned(text: str, kind: str) -> bool:
    for line in text.splitlines():
        if not line.lstrip().startswith("{"):
            continue
        try:
            outcome = json.loads(line)
        except ValueError:
            continue
        if (outcome.get("stage") == "review" and outcome.get("kind") == kind
                and isinstance(outcome.get("findings"), list) and not outcome.get("error")):
            return True
    return False


def shell_commands(command: str) -> Iterator[list[str]]:
    command = command.replace("\\\n", "")
    start = 0
    for separator in SHELL_SEPARATOR.finditer(command):
        if separator.group(1):
            yield shlex.split(command[start:separator.start()])
            start = separator.end()
    yield shlex.split(command[start:])


def review_invocation(argv: list[str]) -> tuple[str, str | None]:
    start = 0
    while start < len(argv) and ASSIGNMENT.match(argv[start]):
        start += 1
    argv = argv[start:]
    if len(argv) >= 2 and Path(argv[0]).name == "timeout" and TIMEOUT_DURATION.fullmatch(argv[1]):
        argv = argv[2:]
    if argv and PYTHON.fullmatch(Path(argv[0]).name):
        argv = argv[2:] if argv[1:2] == ["-B"] else argv[1:]
    if len(argv) < 2 or Path(argv[0]).name != "text_review.py":
        return "", None

    kind = None
    for index, token in enumerate(argv[2:], start=2):
        if token == "--":
            break
        if token == "--kind" and index + 1 < len(argv):
            kind = argv[index + 1]
        elif token.startswith("--kind="):
            kind = token.removeprefix("--kind=")
    return argv[1], kind


def has_review_invocation(command: str, allowed: set[str], kind: str) -> bool:
    try:
        return any(action in allowed and observed == kind
                   for action, observed in map(review_invocation, shell_commands(command)))
    except ValueError:
        return False


def ran_text_review(ctx, kind: str) -> tuple[bool, str, dict]:
    reviewed = kind in REVIEWED_KINDS
    allowed = {"review"} if reviewed else {"review", "check"}
    ran = []
    for call in ctx.view.get("tool_calls", []):
        if call.get("name") != "Bash" or call.get("result_received") is False:
            continue
        command = str(call.get("input", {}).get("command", ""))
        done = reviewer_returned(call.get("result_text", ""), kind) if reviewed else call.get("is_error") is False
        if done and has_review_invocation(command, allowed, kind):
            ran.append(command[:120])
    return bool(ran), f"{len(ran)} completed text review command(s) for {kind}", {"runs": ran}


def final_answer_file(ctx) -> Path | None:
    text = str(ctx.view.get("final_answer", "")).strip()
    return side_file(ctx, "final-answer.txt", text) if text else None


def head_message_file(ctx) -> Path | None:
    message = ctx.git("log", "-1", "--format=%B", f"{ctx.base}..HEAD").strip()
    return side_file(ctx, "commit-message.txt", message + "\n") if message else None


def patch_file(ctx, name: str = "change.patch") -> Path:
    ctx.git("add", "-N", ".")
    return side_file(ctx, name, ctx.git("diff", ctx.base))


def base_patch_file(ctx, name: str = "base.patch") -> Path:
    return side_file(ctx, name, ctx.git("show", "--format=", ctx.base))


def text_of(ctx, relative: str) -> str | None:
    path = Path(ctx.repo) / relative
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else None
