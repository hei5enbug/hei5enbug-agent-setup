"""Offline checks for the direct-implementation task copies."""

import json
import runpy
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

E2E = Path(__file__).resolve().parent
TASKS = E2E / "tasks"
SCRIPT = E2E / "worker_direct.py"
sys.path.insert(0, str(E2E))
from harness import codex_host, collect, graders, transcript  # noqa: E402

TASK_IDS = ("T194", "T195", "T196", "T197", "T282", "T283", "T284")
APPLY = runpy.run_path(str(TASKS / "reference" / "worker_measurements.py"))["apply"]


def transform(source, out):
    return subprocess.run([sys.executable, str(SCRIPT), "--tasks-root", str(source), "--out", str(out)],
                          capture_output=True, text=True, check=False)


def evidence(run, path, *, launch=None):
    calls = [{"type": "tool_use", "id": "write", "name": "Edit", "input": {"file_path": path}}]
    if launch:
        calls.append(launch)
    events = [{"type": "assistant", "message": {"id": "main-1", "model": "claude-sonnet-5-5",
               "usage": {"input_tokens": 1, "output_tokens": 1}, "content": calls}},
              {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "write",
                                                           "content": "edited"}]}},
              {"type": "result", "result": "done"}]
    for folder in (run, run / "transcripts"):
        folder.mkdir(parents=True, exist_ok=True)
    data = "".join(json.dumps(event) + "\n" for event in events)
    (run / "stream.jsonl").write_text(data, encoding="utf-8")
    (run / "transcripts/main.jsonl").write_text(data, encoding="utf-8")
    (run / "run.json").write_text(json.dumps({"host": "claude"}), encoding="utf-8")
    return transcript.build_view(events)


@pytest.mark.parametrize("task_id", TASK_IDS)
def test_일곱_작업의_직접_구현은_기존_검사에서_거부되고_복사본에서_통과한다(tmp_path, task_id):
    """기존 위임 검사는 직접 구현을 거부하고 복사본은 동일한 숨은 검사와 직접 구현을 통과시킨다."""
    # given
    output = tmp_path / "outside"
    out = output / "tasks"
    result = transform(TASKS, output)
    assert result.returncode == 0, result.stderr
    original = graders.load_task(TASKS, task_id)
    task = graders.load_task(out, task_id)
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, out.parent / "fixtures", out, repo)
    if task_id in TASK_IDS[:4]:
        APPLY(repo, TASKS / "reference" / task_id, "reference")
    else:
        subprocess.run([sys.executable, str(TASKS / "reference" / task_id / "apply.py"), str(repo)], check=True)
    changed = graders.git(repo, "diff", "--name-only", base).splitlines()[0]
    view = evidence(tmp_path / "run", changed)
    original_check = runpy.run_path(str(TASKS / "custom" / f"{task_id}.py"))["worker_delegated"]
    ctx = SimpleNamespace(tasks_root=TASKS, work=tmp_path / "run/grade/work", view=view)

    # when
    previous = original_check(ctx)
    grade = graders.grade_run(task, repo, base, view, out, tmp_path / "run/grade/work")

    # then
    assert previous[0] is False
    assert grade["success"], grade["checks"]
    assert task["hidden_tests"] == original["hidden_tests"]
    assert [item["id"] for item in task["checks"] if item["kind"] == "custom"] == ["main-direct"]
    assert [item for item in task["checks"] if item["id"] != "main-direct"] == [
        item for item in original["checks"] if item["id"] != "worker-delegated"]
    before = (TASKS / original["prompt_file"]).read_text().splitlines(keepends=True)
    after = (out / task["prompt_file"]).read_text().splitlines(keepends=True)
    assert before[1:] == after[1:]
    assert before[0] != after[0]
    hidden = original["hidden_tests"]["source"]
    assert {p.relative_to(out / hidden): p.read_bytes() for p in (out / hidden).rglob("*.py")} == {
        p.relative_to(TASKS / hidden): p.read_bytes() for p in (TASKS / hidden).rglob("*.py")}


@pytest.mark.parametrize("launch", [
    {"type": "tool_use", "id": "child", "name": "Agent", "input": {"subagent_type": "worker"}},
    {"type": "tool_use", "id": "child", "name": "spawn_agent", "input": {"agent_type": "worker"}},
    {"type": "tool_use", "id": "child", "name": "Bash", "input": {"command": "python3 scripts/role_runner.py worker"}},
    {"type": "tool_use", "id": "child", "name": "mcp__agents__spawn_agent", "input": {"agent_type": "worker"}},
    {"type": "tool_use", "id": "child", "name": "Bash", "input": {"command": "python3 scripts/text_review.py review --kind report"}},
])
def test_자식_시도는_실패하거나_결과가_없어도_거부한다(tmp_path, launch):
    """실패했거나 결과가 없는 자식 실행 요청도 직접 구현으로 인정하지 않는다."""
    # given
    output = tmp_path / "output"
    out = output / "tasks"
    assert transform(TASKS, output).returncode == 0
    view = evidence(tmp_path / "run", "collection/store.py", launch=launch)
    check = runpy.run_path(str(out / "custom/T194.py"))["direct_implemented"]
    ctx = SimpleNamespace(tasks_root=out, work=tmp_path / "run/grade/work", view=view,
                          changes={"collection/store.py": "M"}, repo=tmp_path / "repo", task=graders.load_task(out, "T194"))

    # when
    verdict = check(ctx)

    # then
    assert verdict[0] is False


def test_관측되지_않은_변경과_모델_기록_누락은_인정하지_않는다(tmp_path):
    """변경 소유자 또는 실제 모델 기록을 확인할 수 없으면 직접 구현을 인정하지 않는다."""
    # given
    output = tmp_path / "output"
    out = output / "tasks"
    assert transform(TASKS, output).returncode == 0
    view = evidence(tmp_path / "run", "collection/other.py")
    check = runpy.run_path(str(out / "custom/T194.py"))["direct_implemented"]
    ctx = SimpleNamespace(tasks_root=out, work=tmp_path / "run/grade/work", view=view,
                          changes={"collection/store.py": "M"}, repo=tmp_path / "repo", task=graders.load_task(out, "T194"))

    # when
    unowned = check(ctx)
    (tmp_path / "run/transcripts/main.jsonl").unlink()
    (tmp_path / "run/stream.jsonl").unlink()
    missing = check(ctx)

    # then
    assert unowned[0] is False
    assert missing[0] is False


def test_숨은_검사_범위가_변한_원본은_생성하지_않는다(tmp_path):
    """숨은 검사 파일 목록이 달라진 원본은 조용히 약한 복사본을 만들지 않는다."""
    # given
    source = tmp_path / "source"
    shutil.copytree(TASKS, source, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc"))
    path = source / "T194.json"
    task = json.loads(path.read_text())
    task["checks"][0]["files"] = []
    path.write_text(json.dumps(task), encoding="utf-8")
    out = tmp_path / "out"

    # when
    result = transform(source, out)

    # then
    assert result.returncode != 0
    assert not out.exists()


def test_누락된_파생_기록_뒤에_숨은_자식_요청은_원본_기록으로_거부한다(tmp_path):
    """파생 도구 목록에 없어도 원본 스트림에 있는 중첩 자식 요청은 거부한다."""
    # given
    output = tmp_path / "output"
    out = output / "tasks"
    assert transform(TASKS, output).returncode == 0
    run = tmp_path / "run"
    view = evidence(run, "collection/store.py")
    child = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "child",
               "name": "Agent", "input": {"subagent_type": "worker"}}]}}
    with (run / "stream.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(child) + "\n")
    check = runpy.run_path(str(out / "custom/T194.py"))["direct_implemented"]
    ctx = SimpleNamespace(tasks_root=out, work=run / "grade/work", view=view,
                          changes={"collection/store.py": "M"}, repo=tmp_path / "repo",
                          task=graders.load_task(out, "T194"))

    # when
    verdict = check(ctx)

    # then
    assert verdict[0] is False


def test_다른_모델_또는_자식_기록이_있으면_거부한다(tmp_path):
    """주 세션 외의 모델 사용이 기록되면 직접 구현으로 인정하지 않는다."""
    # given
    output = tmp_path / "output"
    out = output / "tasks"
    assert transform(TASKS, output).returncode == 0
    run = tmp_path / "run"
    view = evidence(run, "collection/store.py")
    with (run / "stream.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"type": "result", "modelUsage": {"other-model": {}}}) + "\n")
    check = runpy.run_path(str(out / "custom/T194.py"))["direct_implemented"]
    ctx = SimpleNamespace(tasks_root=out, work=run / "grade/work", view=view,
                          changes={"collection/store.py": "M"}, repo=tmp_path / "repo",
                          task=graders.load_task(out, "T194"))

    # when
    verdict = check(ctx)

    # then
    assert verdict[0] is False


def test_기존_대상_폴더와_생성된_캐시는_덮어쓰지_않는다(tmp_path):
    """존재하는 출력은 보존하고 새 복사본에는 생성된 캐시를 넣지 않는다."""
    # given
    existing = tmp_path / "existing"
    existing.mkdir()
    marker = existing / "keep"
    marker.write_text("keep")
    output = tmp_path / "new"

    # when
    failed = transform(TASKS, existing)
    created = transform(TASKS, output)

    # then
    assert failed.returncode != 0
    assert marker.read_text() == "keep"
    assert created.returncode == 0
    assert not list(output.rglob("*.pyc"))
    assert not list(output.rglob("__pycache__"))


def test_Codex_기록이_있는_직접_구현도_기존_검사기로_확인한다(tmp_path):
    """Codex의 실제 모델 사용 기록과 주 세션 편집 증거도 직접 구현으로 인정한다."""
    # given
    output = tmp_path / "output"
    out = output / "tasks"
    assert transform(TASKS, output).returncode == 0
    run = tmp_path / "run"
    view = evidence(run, "collection/store.py")
    (run / "run.json").write_text(json.dumps({"host": "codex"}))
    (run / "codex").mkdir()
    events = [
        {"type": "response_item", "payload": {"type": "custom_tool_call", "call_id": "edit",
         "name": "apply_patch", "input": "*** Begin Patch\n*** Update File: collection/store.py\n*** End Patch"}},
        {"type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": "edit", "output": "Done"}},
        {"type": "turn_context", "payload": {"model": "gpt-6.1-sol"}},
        {"type": "event_msg", "payload": {"type": "token_count", "info": {
            "last_token_usage": {"input_tokens": 1, "output_tokens": 1}, "total_token_usage": {"input_tokens": 1}}}},
    ]
    (run / "codex/rollout-demo.jsonl").write_text("".join(json.dumps(event) + "\n" for event in events))
    _, calls = codex_host.label_rollouts(collect.load_rollouts(run / "codex", {}))
    view = {"tool_calls": calls, "delegations": []}
    check = runpy.run_path(str(out / "custom/T194.py"))["direct_implemented"]
    ctx = SimpleNamespace(tasks_root=out, work=run / "grade/work", view=view,
                          changes={"collection/store.py": "M"}, repo=tmp_path / "repo",
                          task=graders.load_task(out, "T194"))

    # when
    verdict = check(ctx)

    # then
    assert verdict[0] is True
