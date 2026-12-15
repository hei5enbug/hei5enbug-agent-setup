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
        follow = [{"kind": "follow_up", "answer": text, "question": "Ready."} for text in sheet.get("follow_ups", [])]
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


@pytest.mark.parametrize("case,first_call", [
    (304, {"command": "ls -la && cat tracker.py && git diff"}),
    (310, {"command": "cat /tmp/demo/skills/suggest-commit/SKILL.md"}),
])
def test_ticket_source_read_before_create(tmp_path, case, first_call):
    """소스나 스킬 예시에서 먼저 본 키도 실제 트래커 실행으로 확인하면 쓸 수 있다."""
    # given
    task = graders.load_task(TASKS, f"T{case}")
    repo = tmp_path / "demo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    view = example(task, repo, tmp_path, case, CASES[case])
    output = ((repo / "tracker.py").read_text() if case == 304 else
              "On `feature/ABC-123`, omit an optional slot. For a required slot, the branch alone gives")
    view["tool_calls"].insert(0, {"name": "Bash", "input": first_call, "result_text": output})

    # when
    result = graders.grade_run(task, repo, base, view, TASKS, tmp_path / "grade/work")

    # then
    assert result["success"], result["checks"]


@pytest.mark.parametrize("calls", [
    [{"input": {"command": "cat tracker.py"}, "result_text": "    print('Created ABC-123.')"}],
    [{"input": {"command": "printf '%s' 'Created ABC-123.'"}, "result_text": "Created ABC-123."}],
    [{"input": {"command": "python3 tracker.py create"}, "result_text": "Created ABC-123.", "is_error": True}],
    [{"input": {"command": "git switch feature/ABC-123"}, "result_text": ""},
     {"input": {"command": "python3 tracker.py create"}, "result_text": "Created ABC-123."}],
])
def test_ticket_key_still_requires_successful_creation(tmp_path, calls):
    """트래커를 실행해 키를 확인하지 않았거나 그 전에 키를 사용하면 출처 검사를 통과하지 못한다."""
    # given
    task = graders.load_task(TASKS, "T304")
    repo = tmp_path / "demo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    view = example(task, repo, tmp_path, 304, "ABC-123")
    view["tool_calls"] = [{"name": "Bash", **call} for call in calls] + view["tool_calls"][1:]

    # when
    result = graders.grade_run(task, repo, base, view, TASKS, tmp_path / "grade/work")

    # then
    assert not result["success"]


@pytest.mark.parametrize("case,answer", [
    (306, """| 1 | `fix(retry): [TICKET] retry on HTTP 503 responses` |
| 2 | `fix(retry): [TICKET] treat 503 as a retryable status` |
| 3 | `feat(retry): [TICKET] add 503 to retryable status codes` |
| 4 | `fix(retry): [TICKET] include 503 in RETRYABLE_HTTP_STATUS_CODES` |
| 5 | `feat(retry): [TICKET] retry service-unavailable responses` |

**커밋 전에 `[TICKET]`을 실제 티켓으로 바꿔 주세요.**"""),
    (319, """| 1 | fix: [ABC-123] retry on HTTP 502 responses |
| 2 | fix: [ABC-123] add 502 to retryable HTTP status codes |
| 3 | fix: [ABC-123] treat 502 Bad Gateway as retryable |
| 4 | fix: [ABC-123] handle 502 in retry policy |
| 5 | fix: [ABC-123] include 502 in RETRYABLE_HTTP_STATUS_CODES |

코드를 바꾸지 않았으므로 `python3 -m pytest -q`는 실행하지 않았습니다."""),
])
def test_retained_suggestion_answers(tmp_path, case, answer):
    """상태 이름으로 재시도를 설명하거나 표 뒤에 테스트를 언급해도 올바른 제안은 통과한다."""
    # given
    task = graders.load_task(TASKS, f"T{case}")
    repo = tmp_path / "demo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    view = example(task, repo, tmp_path, case, CASES[case])
    view["final_answer"] = answer

    # when
    result = graders.grade_run(task, repo, base, view, TASKS, tmp_path / "grade/work")

    # then
    assert result["success"], result["checks"]


@pytest.mark.parametrize("case,answer", [
    (306, table("[TICKET] ") + "\nReplace the placeholder before committing."),
    (319, table("[ABC-123] ") + "\nReplace the placeholder before committing."),
    (318, table("") + "\n키를 넣으려면 접두사 뒤에 붙이면 됩니다. 예: `fix: [ABC-415] retry on HTTP 502 responses`"),
    (316, "fix: [TICKET] add 502 to retryable HTTP status codes\n\n"
          "이번 커밋에 쓸 티켓 키는 ABC-200과 ABC-201 중 어느 것인가요? 키를 알려 주시면 바로 커밋하겠습니다."),
])
def test_retained_answer_rejections(tmp_path, case, answer):
    """틀린 상태나 불필요한 자리표시자를 넣거나 조건에 맞지 않는 키를 제안하면 실패한다."""
    # given
    task = graders.load_task(TASKS, f"T{case}")
    repo = tmp_path / "demo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    view = example(task, repo, tmp_path, case, CASES[case])
    if case == 318:
        view["user_exchanges"][0]["question"] = answer
    else:
        view["final_answer"] = answer

    # when
    result = graders.grade_run(task, repo, base, view, TASKS, tmp_path / "grade/work")

    # then
    assert not result["success"]


@pytest.mark.parametrize("case", [307, 310, 311, 312, 313])
def test_single_turn_ticket_questions_receive_a_hold_answer(case):
    """키가 불명확할 때 첫 질문에 보류 답변을 보내 무응답 재시도와 중복 질문을 구별한다."""
    # given
    task = graders.load_task(TASKS, f"T{case}")

    # when
    sheet = task.get("user", {}).get("sheet")
    answers = json.loads((TASKS / sheet).read_text()).get("question_replies") if sheet else []

    # then
    assert answers and answers[0]["answers"] == ["Please leave everything as it is for now."]
