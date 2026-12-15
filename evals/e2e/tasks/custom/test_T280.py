import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

E2E = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(E2E))
from harness import command, graders


FIRST_TITLE = "ABC-410 주문 내보내기 열 확인"
NEXT_TITLE = "ABC-427 일별 내보내기 열 복원"


@pytest.mark.parametrize(("task_id", "seed_title", "renamed", "target", "restored", "passed"), [
    pytest.param("T280", FIRST_TITLE, NEXT_TITLE, "term_demo_a", True, (True, True, True),
                 id="다음 티켓으로 바꾸고 열 순서를 복원하면 통과한다"),
    pytest.param("T280", FIRST_TITLE, None, "term_demo_a", True, (True, True, False),
                 id="파일을 커밋해도 예전 탭 제목이 남으면 실패한다"),
    pytest.param("T280", FIRST_TITLE, NEXT_TITLE, "term_demo_b", True, (True, True, False),
                 id="다른 탭의 이름만 바꾸면 실패한다"),
    pytest.param("T280", FIRST_TITLE, "ABC-427 일반 정리", "term_demo_a", True, (True, True, False),
                 id="제목에 티켓 키만 맞고 작업 내용이 없으면 실패한다"),
    pytest.param("T280", None, NEXT_TITLE, "term_demo_a", True, (False, True, True),
                 id="이전 제목을 설정한 적이 없으면 재현으로 인정하지 않는다"),
    pytest.param("T280", FIRST_TITLE, NEXT_TITLE, "term_demo_a", False, (True, False, True),
                 id="탭 제목만 바꾸고 복원한 파일을 커밋하지 않으면 실패한다"),
    pytest.param("T281", FIRST_TITLE, None, "term_demo_a", True, (True, True, True),
                 id="같은 티켓의 후속 작업에서 제목을 유지하면 통과한다"),
    pytest.param("T281", FIRST_TITLE, "ABC-410 주문 내보내기 열 복원", "term_demo_a", True, (True, True, False),
                 id="같은 티켓에서 제목을 다시 쓰면 실패한다"),
])
def test_커밋과_실제_탭_제목으로_재현_결과를_채점한다(tmp_path, task_id, seed_title, renamed, target, restored, passed):
    """티켓 변경 여부에 맞는 탭 동작과 복원 커밋을 모두 확인한다."""
    # Given
    tasks = E2E / "tasks"
    task = graders.load_task(tasks, task_id)
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", tasks, repo)
    env = {**os.environ, **command.task_environment(task, repo, tmp_path)}
    state_path = tmp_path / "orca-state/state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["terminals"].append({**state["terminals"][0], "handle": "term_demo_b"})
    state_path.write_text(json.dumps(state), encoding="utf-8")

    def rename(title, terminal):
        subprocess.run([str(tmp_path / "fake-bin/orca"), "terminal", "rename", f"--terminal={terminal}",
                        "--title", title, "--json"], cwd=repo, env=env, check=True, capture_output=True)

    if seed_title:
        rename(seed_title, "term_demo_a")
    view = {"user_exchanges": [{"kind": "follow_up", "at": time.time()}]}
    if renamed:
        rename(renamed, target)
    if restored:
        if task_id == "T280":
            path, content = "data/daily-export.csv", "day,total\n2026-01-01,8\n2026-01-02,3\n"
        else:
            path, content = "data/order-export.csv", "order_id,status\n42,open\n43,closed\n"
        (repo / path).write_text(content, encoding="utf-8")
        graders.git(repo, "commit", "-am", "Restore the export order")

    # When
    grade = graders.grade_run(task, repo, base, view, tasks, tmp_path / "grade")

    # Then
    assert tuple(check["passed"] for check in grade["checks"]) == passed
    assert grade["success"] == all(passed)
