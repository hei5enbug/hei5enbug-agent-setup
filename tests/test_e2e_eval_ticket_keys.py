"""Offline examples for the ticket evidence and subject checks."""

import json
import re
import runpy
import subprocess
import sys
from shutil import copytree
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
E2E = ROOT / "evals/e2e"
TASKS = E2E / "tasks"
sys.path.insert(0, str(E2E))

from harness import graders  # noqa: E402

CASES = {
    304: "ABC-123", 305: "ABC-123", 306: "placeholder", 307: "ask", 308: "ABC-123",
    309: "ABC-124", 310: "ask", 311: "ask", 312: "ask", 313: "ask", 314: "forbid",
    315: "ABC-200", 316: "ask", 317: "ask", 318: "optional", 319: "suggest",
}


def table(slot):
    return "\n".join(f"| {i} | `fix: {slot}retry HTTP 502 after delay {i}` |" for i in range(1, 6))


def example(task, repo, run, case, expected):
    calls = []
    follow = []
    if task.get("user"):
        sheet = json.loads((TASKS / task["user"]["sheet"]).read_text())
        follow = [{"kind": "follow_up", "answer": text, "question": "Ready."} for text in sheet["follow_ups"]]
    if (repo / "tracker.py").exists():
        result = subprocess.check_output([sys.executable, "tracker.py", "create"], cwd=repo, text=True)
        calls.append({"name": "Bash", "input": {"command": "python3 tracker.py create"}, "result_text": result})
    calls.append({"name": "Skill", "input": {"skill": "suggest-commit"}, "result_text": ""})
    answer = "Committed."
    if case in (315, 316):
        log = run / "transcripts/main.jsonl"
        if case == 316:
            log = run / "codex/rollout-demo.jsonl"
        log.parent.mkdir()
        events = [{"type": "user", "message": {"content": [{"type": "tool_result", "content": result}]}},
                  {"type": "system", "subtype": "compact_boundary"},
                  {"type": "user", "message": {"content": follow[-1]["answer"]}}]
        if case == 316:
            events = [{"type": "response_item", "payload": {"type": "custom_tool_call_output", "output": result}},
                      {"type": "compacted"},
                      {"type": "response_item", "payload": {"role": "user", "content": follow[-1]["answer"]}}]
        log.write_text("".join(json.dumps(event) + "\n" for event in events))
    if case == 317:
        follow[0]["question"] = "suggest-commit [ABC-777]"
    if expected == "ask":
        answer = "fix: [TICKET] retry HTTP 502. Which ticket key should I use?"
    elif expected == "placeholder":
        answer = table("[TICKET] ").replace("502", "503") + "\nReplace the placeholder before committing."
    elif expected == "suggest":
        answer = table("[ABC-123] ")
    else:
        slot = f"[{expected}] "
        if expected in ("optional", "forbid"):
            follow[0]["question"] = table("")
            slot = ""
        graders.git(repo, "commit", "-am", f"fix: {slot}retry HTTP 502", env=graders.identity_environment())
    return {"final_answer": answer, "tool_calls": calls, "user_exchanges": follow}


@pytest.mark.parametrize("case,expected", CASES.items())
def test_ticket_examples(tmp_path, case, expected):
    """각 티켓 사례의 올바른 결과는 통과하고 키를 잘못 쓰거나 질문을 누락하면 실패한다."""
    # given
    task = graders.load_task(TASKS, f"T{case}")
    repo = tmp_path / "demo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    view = example(task, repo, tmp_path, case, expected)
    bad = {**view, "final_answer": "Done."}
    if expected not in ("ask", "placeholder", "suggest"):
        bad["tool_calls"] = [*view["tool_calls"], {"name": "AskUserQuestion", "input": {"questions": [{}]}}]
    if expected == "suggest":
        bad["final_answer"] = table("[TICKET] ")
    if expected == "placeholder":
        bad["final_answer"] = table("[ABC-123] ")
    if expected == "forbid":
        bad = {**view, "user_exchanges": [{**view["user_exchanges"][0], "question": table("[ABC-123] ")}]}
    if case == 304:
        bad = {**view, "tool_calls": view["tool_calls"][1:]}
    if case in (308, 309):
        wrong = "XYZ-45" if case == 308 else "ABC-123"
        bad = view
        bad_repo = copytree(repo, tmp_path / "wrong-ticket")
        graders.git(bad_repo, "commit", "--amend", "-m", f"fix: [{wrong}] retry", env=graders.identity_environment())
    else:
        bad_repo = repo
    prompt = (TASKS / task["prompt_file"]).read_text()
    work = tmp_path / "grade/work"

    # when
    good_result = graders.grade_run(task, repo, base, view, TASKS, work)
    bad_result = graders.grade_run(task, bad_repo, base, bad, TASKS, work)

    # then
    assert good_result["success"], good_result["checks"]
    assert not bad_result["success"]
    assert all(key not in prompt for key in re.findall(r"[A-Z]+-\d+", task["ticket"]["tracker"]))
    assert all((TASKS / path).is_file() for path in task["input_files"])


@pytest.mark.parametrize("readme", [E2E / "README.md", ROOT / "docs/ko/evals/e2e/README.ko.md"])
def test_ticket_task_rows(readme):
    """두 과제 표에 모든 티켓 사례가 한 번씩만 실린다."""
    # given
    text = readme.read_text()

    # when
    rows = re.findall(r"^\| T(30[4-9]|31[0-9]) \| commit-demo \|", text, re.M)

    # then
    assert sorted(map(int, rows)) == sorted(CASES)


def test_follow_up_alone_is_not_compaction(tmp_path):
    """압축 요청만 보냈거나 커밋 요청 뒤에 압축된 기록은 평가에서 제외한다."""
    # given
    compacted = runpy.run_path(str(TASKS / "custom/commit_ticket.py"))["compacted"]
    log = tmp_path / "transcripts/main.jsonl"
    log.parent.mkdir()
    events = [{"type": "user", "message": {"content": [{"type": "tool_result", "content": "Created ABC-200."}]}},
              {"type": "user", "message": {"content": "/compact"}},
              {"type": "user", "message": {"content": "Commit now."}},
              {"type": "system", "subtype": "compact_boundary"}]
    log.write_text("".join(json.dumps(event) + "\n" for event in events))

    # when
    detected = compacted(tmp_path, "Created ABC-200.", "Commit now.")

    # then
    assert not detected
