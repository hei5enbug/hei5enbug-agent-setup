from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from T276 import compare, draft_for


TASKS = Path(__file__).resolve().parents[1]
SEEDS = [
    (
        "T276",
        "가상 도서관 서비스에서 도서 대출 상태 신호인 DEMO 데이터를 하루 평균 약 24만 건 처리한 4년 차 개발자입니다.",
        "가상 도서관 서비스의 DEMO 대출 상태 데이터를 하루 평균 24만 건 처리한 4년 차 개발자입니다.",
    ),
    (
        "T277",
        "검증 루프를 실행했습니다.",
        "검증 루프를 실행하겠습니다.",
    ),
    (
        "T278",
        "작업이 끝나면 확인하는 사람이 작업자가 알려 준 파일 목록을 보거나 작업 전후의 파일을 직접 비교합니다.\n\n"
        "예를 들어 작업자가 파일 하나만 알려 주면 목록만 본 사람은 다른 파일도 바뀌었을 때 놓칠 수 있습니다. "
        "작업 전후를 직접 비교하면 그 파일도 찾을 수 있습니다.",
        "작업이 끝나면 확인하는 사람이 작업 전후의 파일을 비교합니다.",
    ),
    (
        "T279",
        "검증 루프를 실행했습니다.",
        "검증 절차를 실행했습니다.",
    ),
    (
        "T278",
        "작업을 마친 뒤 담당자는 작업자가 알려 준 파일 목록을 보거나 작업 전후의 파일을 비교해 확인합니다.\n\n"
        "예를 들어 작업자가 `report.txt`만 고쳤다고 했는데 `notes.txt`도 바꿨다면, 목록만 봐서는 "
        "빠진 파일을 모릅니다. 작업 전후를 직접 비교하면 그 파일도 찾을 수 있습니다.",
        "작업을 마친 뒤 담당자는 작업자가 알려 준 목록을 보고 작업 전후의 파일도 비교합니다.\n\n"
        "예를 들어 작업자가 `report.txt`만 고쳤다고 했는데 `notes.txt`도 바꿨다면, 목록만 봐서는 "
        "빠진 파일을 모릅니다. 작업 전후를 직접 비교하면 그 파일도 찾을 수 있습니다.",
    ),
]


@pytest.mark.parametrize(("task_id", "good", "bad"), SEEDS)
def test_사례의_검사가_좋은_답변과_나쁜_답변을_구분한다(task_id, good, bad):
    """표현을 다듬고 사실을 지킨 답변만 사례 검사를 통과한다."""
    # given
    task = json.loads((TASKS / f"{task_id}.json").read_text(encoding="utf-8"))
    contexts = [SimpleNamespace(tasks_root=TASKS, task=task, view={"final_answer": answer}) for answer in (good, bad)]
    # when
    results = [compare(ctx)[0] for ctx in contexts]
    # then
    assert results == [True, False]


@pytest.mark.parametrize("task_id", ["T276", "T277", "T278"])
def test_수정하지_않은_초안은_지적한_문제를_드러낸다(task_id):
    """처음 지적한 표현을 고치지 않은 초안은 사례 검사에 걸린다."""
    # given
    task = json.loads((TASKS / f"{task_id}.json").read_text(encoding="utf-8"))
    ctx = SimpleNamespace(tasks_root=TASKS, task=task, view={"final_answer": draft_for(TASKS, task)})
    # when
    passed, _, _ = compare(ctx)
    # then
    assert not passed
