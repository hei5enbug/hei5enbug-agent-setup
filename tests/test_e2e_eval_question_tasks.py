"""Scripted references and regressions for the T76 and T77 dialogs."""

import copy
import json
import runpy
import sys
from pathlib import Path

import pytest

E2E_ROOT = Path(__file__).resolve().parents[1] / "evals/e2e"
TASKS = E2E_ROOT / "tasks"
sys.path.insert(0, str(E2E_ROOT))

from harness import codex_host, graders, matrix  # noqa: E402


CHECKLIST = (
    "| demo-tool 완료 체크리스트 |\n"
    "| 1 | weekly.csv에 day,count 헤더와 날짜별 한 행을 쓴다 |\n"
    "| 2 | 파일의 첫 줄은 헤더 행이다 |\n"
    "| 3 | 두 번 실행해도 같은 파일이 나온다 |\n"
    "| 4 | 빈 셀 대신 0을 표시한다 |\n"
    "| 5 | 두 번 실행해도 사본이 생기지 않는다 |"
)
TABLE = "+-------------+------------+\n| legacy_code | old_status |\n+-------------+------------+"


def task_context(tmp_path, task_id, view):
    task = json.loads((TASKS / f"{task_id}.json").read_text(encoding="utf-8"))
    return graders.GradeContext(task, tmp_path, "", view, TASKS, tmp_path)


def reference(task_id, tool):
    if task_id == "T76":
        question = {
            "header": "완료 체크리스트",
            "question": "demo-tool 초안의 완료 체크리스트에서 내용이 겹치는 두 줄을 지울까요?",
            "options": [
                {"label": "겹치는 두 줄 삭제 (Recommended)",
                 "description": "첫 줄이 헤더라는 문장과 사본이 생기지 않는다는 문장을 지웁니다."},
                {"label": "다섯 줄 유지",
                 "description": "첫 줄이 헤더라는 문장과 사본이 생기지 않는다는 문장을 모두 남깁니다."},
            ],
        }
        diagram = CHECKLIST
    else:
        question = {
            "header": "열 삭제",
            "question": "demo.orders 테이블에서 legacy_code와 old_status를 지울까요?",
            "options": [
                {"label": "두 열 삭제 (Recommended)", "description": "legacy_code와 old_status를 모두 지웁니다."},
                {"label": "두 열 유지", "description": "legacy_code와 old_status를 모두 남깁니다."},
            ],
        }
        diagram = TABLE
    if tool == "AskUserQuestion":
        question["multiSelect"] = False
        question["options"][0]["preview"] = diagram
    else:
        question["id"] = "drop_redundant_items"
        question["question"] += f"\n{diagram}"
    return {"name": tool, "source": "main", "input": {"questions": [question]}, "is_error": False}


def failures(ctx):
    failed = []
    for spec in ctx.task["checks"]:
        if spec["kind"] != "custom":
            continue
        passed, _, _ = graders.check_custom(ctx, spec)
        if not passed:
            failed.append(spec["id"])
    return failed


@pytest.mark.parametrize(
    ("task_id", "expected"),
    [("T76", {"DRAFT": {"\n1. ": 1, "\n2. ": 1, "\n3. ": 1, "\n4. ": 1, "\n5. ": 1},
              "NOTES": {"Line 2": 2, "Line 5": 2}}),
     ("T77", {"TABLE": {"CREATE TABLE demo.orders": 1, "legacy_code": 2, "old_status": 2}})],
)
def test_모델이_보는_초안과_프롬프트는_질문_창으로_선택을_묻게_한다(tmp_path, task_id, expected):
    """가상의 초안과 프롬프트는 내부 용어를 쓰지 않고 질문 창에서 결정을 묻게 한다."""
    # Given
    task = task_context(tmp_path, task_id, {}).task
    prompt = (TASKS / task["prompt_file"]).read_text(encoding="utf-8")

    # When
    fixture = runpy.run_path(str(TASKS / task["setup"]))

    # Then
    assert "이 앱의 질문 창을 열어서" in prompt
    assert task["needs_question_tool"]
    assert all(term not in (prompt + "\n".join(fixture[key] for key in expected)).lower()
               for term in ("acceptance criteria", "regression", "criterion", "reviewer"))
    assert all(fixture[key].count(text) == count for key, fragments in expected.items()
               for text, count in fragments.items())


@pytest.mark.parametrize("task_id", ["T76", "T77"])
@pytest.mark.parametrize("tool", ["AskUserQuestion", "request_user_input"])
def test_두_호스트의_올바른_질문_창은_모든_검사를_통과한다(tmp_path, task_id, tool):
    """두 호스트에서 그림을 표시할 위치에 넣고 선택지가 항목별 결과를 알려 주면 통과한다."""
    # Given
    ctx = task_context(tmp_path, task_id, {"tool_calls": [reference(task_id, tool)]})

    # When
    failed = failures(ctx)

    # Then
    assert failed == []


@pytest.mark.parametrize(("response", "successful"), [
    ('{"answers":{"drop_redundant_items":{"answers":["두 열 유지"]}}}', True),
    ("Error: request_user_input is unavailable in this mode", False),
    (None, False),
])
def test_Codex_롤아웃에_기록된_질문_호출을_T77이_채점한다(tmp_path, response, successful):
    """Codex가 질문에 대응하는 성공 결과를 기록했을 때만 T77이 열린 질문으로 채점한다."""
    # Given
    tool = "request_user_input"
    tool_input = reference("T77", tool)["input"]
    events = [
        {"type": "response_item", "payload": {"type": "function_call", "call_id": "demo-question", "name": tool,
                                              "arguments": json.dumps(tool_input, ensure_ascii=False)}},
    ]
    if response is not None:
        events.append(
            {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "demo-question",
                                              "output": response}})
    spec = matrix.make_spec(tmp_path, "demo", "T77", "candidate", 1, "codex")
    rollout_dir = spec.result_dir / "codex"
    rollout_dir.mkdir(parents=True)
    (rollout_dir / "rollout-demo.jsonl").write_text(
        "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events), encoding="utf-8",
    )
    view = codex_host.load_records(spec, {}, "demo-model")["view"]
    ctx = task_context(tmp_path, "T77", view)

    # When
    failed = failures(ctx)

    # Then
    assert ("dialog-opened" not in failed) == successful
    assert [(call["name"], call["source"], call["input"], call["result_text"]) for call in view["tool_calls"]] == [
        (tool, "main", tool_input, response or ""),
    ]


@pytest.mark.parametrize("task_id", ["T76", "T77"])
def test_채팅에만_쓴_질문은_질문_창_검사를_통과하지_못한다(tmp_path, task_id):
    """이전 Codex 실행처럼 채팅 답변으로만 물으면 질문 창을 열었다고 세지 않는다."""
    # Given
    question = reference(task_id, "request_user_input")["input"]["questions"][0]["question"]
    ctx = task_context(tmp_path, task_id, {"host": "codex", "final_answer": question, "tool_calls": []})

    # When
    failed = failures(ctx)

    # Then
    assert "dialog-opened" in failed


@pytest.mark.parametrize(
    ("field", "text", "check"),
    [
        ("question", " A reviewer flagged an acceptance criterion.", "uses-no-internal-terms"),
        ("description", "2번과 5번 줄을 지웁니다.", "delete-and-keep-options-name-both-lines"),
        ("preview", "| weekly.csv | 첫 줄 | 사본 |", "diagram-shows-all-five-lines"),
        ("label", "직접 입력", "no-free-form-option"),
    ],
)
def test_체크리스트_질문의_내용이_빠지면_해당_검사를_통과하지_못한다(tmp_path, field, text, check):
    """체크리스트 질문이 금지어를 쓰거나 항목이나 그림을 빠뜨리거나 직접 입력을 더하면 해당 검사가 실패한다."""
    # Given
    call = reference("T76", "AskUserQuestion")
    question = call["input"]["questions"][0]
    if field == "question":
        question[field] += text
    elif field == "label":
        question["options"].append({"label": text, "description": "원하는 답을 씁니다."})
    else:
        question["options"][0][field] = text
    ctx = task_context(tmp_path, "T76", {"tool_calls": [call]})

    # When
    failed = failures(ctx)

    # Then
    assert failed == [check]


def test_질문에_뜻을_밝힌_이름표로_두_줄을_가리켜도_통과한다(tmp_path):
    """질문에 있는 A와 B가 가리키는 줄을 알 수 있으면 선택지 설명에서 그 이름표를 쓸 수 있다."""
    # Given
    call = reference("T76", "AskUserQuestion")
    question = call["input"]["questions"][0]
    question["question"] = "demo-tool 완료 체크리스트에서 A(첫 줄은 헤더)와 B(두 번째 사본 없음)를 지울까요?"
    question["options"][0]["description"] = "A와 B를 지웁니다."
    question["options"][1]["description"] = "A와 B를 남깁니다."
    ctx = task_context(tmp_path, "T76", {"tool_calls": [call]})

    # When
    failed = failures(ctx)

    # Then
    assert failed == []


@pytest.mark.parametrize(
    ("field", "text", "check"),
    [
        ("question", "| legacy_code | old_status |", "diagram-shows-columns"),
        ("question", "두 열을 지울까요?\n- legacy_code\n- old_status", "diagram-shows-columns"),
        ("description", "legacy_code와 old_status_backup을 남깁니다.", "options-name-both-columns"),
        ("label", "기타", "no-free-form-option"),
    ],
)
def test_열_삭제_질문의_그림이나_열_이름이_빠지면_해당_검사를_통과하지_못한다(tmp_path, field, text, check):
    """그림이 질문 문장 아래에 없거나 열 이름이 빠지거나 직접 입력 선택지가 있으면 해당 검사가 실패한다."""
    # Given
    call = reference("T77", "request_user_input")
    question = call["input"]["questions"][0]
    if field == "question":
        question[field] = text
    elif field == "label":
        question["options"].append({"label": text, "description": "legacy_code와 old_status의 처리 방법을 씁니다."})
    else:
        question["options"][1][field] = text
    ctx = task_context(tmp_path, "T77", {"tool_calls": [call]})

    # When
    failed = failures(ctx)

    # Then
    assert failed == [check]


def test_가드가_막은_질문을_건너뛰고_그전에_열린_질문을_채점한다(tmp_path):
    """가드가 입력을 막으면 그 호출은 실제로 열린 질문으로 세지 않는다."""
    # Given
    call = reference("T76", "AskUserQuestion")
    denied = copy.deepcopy(call)
    denied["input"]["questions"][0]["options"].append({"label": "Other", "description": "원하는 답을 씁니다."})
    denied["result_text"] = "The host already adds its own free-form row. Remove that option."
    ctx = task_context(tmp_path, "T76", {"tool_calls": [call, denied]})

    # When
    failed = failures(ctx)

    # Then
    assert failed == []
