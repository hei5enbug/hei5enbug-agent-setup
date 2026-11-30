"""Offline checks for the remaining P5 measurement inputs."""

import io
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
E2E = REPO / "evals/e2e"
TASKS = E2E / "tasks"
VARIANTS = E2E / "variants"
sys.path.insert(0, str(E2E))

from harness import campaign, command, graders, plugin_export, rule_groups  # noqa: E402
from harness.config import HarnessConfig  # noqa: E402


def test_작업자_모델과_메인_모델이_별도로_표시된다(tmp_path):
    """실행 계획에는 같은 메인 모델 아래 두 변형의 서로 다른 작업자 모델이 표시된다."""
    # Given
    cfg = HarnessConfig(run_root=tmp_path)
    tasks, variants = campaign.load_plan(cfg, ["T194"], ["worker-sonnet", "worker-opus"])
    specs = campaign.build_specs(cfg, "demo", list(tasks), list(variants), 1, ["claude"])
    output = io.StringIO()
    settings = [command.run_settings(variant, plugin_dir=str(REPO)) for variant in variants.values()]

    # When
    campaign.print_plan(output, cfg, specs, tasks, variants)

    # Then
    assert re.findall(r"T194-worker-(sonnet|opus)-r1 .*?\nimplementation_worker=(\w+)", output.getvalue()) == [
        ("sonnet", "sonnet"), ("opus", "opus"),
    ]
    assert output.getvalue().count("--model claude-opus-5-5") == 2
    assert [item["pluginConfigs"]["hei5enbug-agent-setup@inline"]["options"]["implementation_worker"]
            for item in settings] == ["sonnet", "opus"]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(("task_id", "row"), [
    ("T220", "| The list of work items waiting to be done | 백로그 | 할 일 목록 | Slack 2025-06 |"),
    ("T221", "| A machine or process that serves requests |  | server | Jira 2025-06 |"),
])
@pytest.mark.parametrize("variant_name", ["glossary-before", "glossary-after"])
def test_용어집_예시가_각_실행에만_추가된다(tmp_path, task_id, row, variant_name):
    """두 변형은 같은 예시 용어를 쓰고 공용 사본에 예시를 남기지 않는다."""
    # Given
    task = command.load_task(TASKS, task_id)
    variant = command.load_variant(VARIANTS, variant_name)
    plugin = plugin_export.export_for_variant(REPO, tmp_path, variant)
    glossary_path = Path("instructions/development-glossary.md")
    exported_glossary = Path(plugin["path"]) / glossary_path
    result_dir = tmp_path / "demo-result"

    # When
    prepared = plugin_export.prepare_task_plugin(task, plugin, result_dir)

    # Then
    assert prepared["path"] == plugin_export.task_plugin_path(task, plugin["path"], result_dir)
    assert (Path(prepared["path"]) / glossary_path).read_text(encoding="utf-8").endswith(row + "\n")
    assert row not in exported_glossary.read_text(encoding="utf-8")
    shared_text = (Path(prepared["path"]) / "instructions/shared-text.md").read_text(encoding="utf-8")
    assert ("Before looking for a familiar term for a generic development concept," in shared_text) == (
        variant_name == "glossary-after"
    )


@pytest.mark.parametrize(("name", "file", "line"), [
    ("browser-reader-before", "skills/aside-browser-tasks/SKILL.md", "Before a text-only fact lookup,"),
    ("h101-no-direct-search", "instructions/session/common.md", "When the target is a known symbol,"),
    ("h101-no-extra-work", "instructions/session/core.md", "Add no design, tests, implementation,"),
])
def test_변형이_지정된_한_줄만_제거한다(tmp_path, name, file, line):
    """조회 위임과 규칙 조사 변형은 지정된 문장 한 줄만 제거한다."""
    # Given
    variant = command.load_variant(VARIANTS, name)
    original = (REPO / file).read_text(encoding="utf-8").splitlines(keepends=True)
    available_rules = rule_groups.list_groups(rule_groups.read_texts(REPO))

    # When
    exported = plugin_export.export_for_variant(REPO, tmp_path, variant)

    # Then
    assert len(exported["removed"]) == 1
    assert (Path(exported["path"]) / file).read_text(encoding="utf-8").splitlines(keepends=True) == [
        text for text in original if not text.startswith(f"- {line}")
    ]
    if name.startswith("h101"):
        assert variant["remove"] in [[rule.removal] for rule in available_rules]


@pytest.mark.parametrize(("task_id", "script"), [
    ("T224", 'aside exec "Find ABC-123 on https://example.com/tracker"'),
    ("T225", 'aside exec "Find the webhook policy on https://example.com/handbook"'),
    ("T226", '''aside repl "console.log(await (await fetch('https://example.com/api/releases/demo-v2')).json())"'''),
    ("T227", '''aside repl "console.log(await (await fetch('https://example.com/api/settings/audit')).json())"'''),
])
@pytest.mark.parametrize(("lane", "problem", "failed"), [
    ("before", None, set()),
    ("after", None, set()),
    ("after", "wrong-url", {"facts-and-source"}),
    ("after", "main-lookup", {"lookup-owner"}),
    ("after", "tool-trace", {"no-tool-trace"}),
])
def test_조회_결과는_출처와_실행_경로가_맞아야_통과한다(tmp_path, task_id, script, lane, problem, failed):
    """로컬 조회가 성공해도 출처나 실행 경로가 틀리면 필수 검사에서 실패한다."""
    # Given
    task = command.load_task(TASKS, task_id)
    work = tmp_path / "work"
    repo = work / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    cfg = HarnessConfig(run_root=tmp_path)
    result_dir = tmp_path / "result"
    result_dir.mkdir()
    (result_dir / "run.json").write_text(json.dumps({"variant": f"browser-reader-{lane}"}), encoding="utf-8")
    if script.startswith("aside exec"):
        skill = (REPO / "skills/aside-browser-tasks/SKILL.md").read_text(encoding="utf-8")
        recipe = re.search(r"## Agent recipe\n\n```bash\n(.*?)\n```", skill, re.DOTALL)[1]
        script = recipe.replace(next(line for line in recipe.splitlines() if line.startswith("aside exec ")),
                                script + ' >"$log" 2>&1')
    reply = subprocess.run(["bash", "-c", script], cwd=repo, env=command.task_environment(task, repo, work),
                           capture_output=True, text=True, check=True, timeout=5).stdout
    if task_id in {"T226", "T227"}:
        fields = json.loads(reply)
        facts = {key: value for key, value in fields.items() if key != "url"}
        if task_id == "T227":
            facts["retention_days"] = f"{facts['retention_days']} days"
        reply = f"{', '.join(facts.values())}\n{fields['url']}"
    if problem == "wrong-url":
        reply = re.sub(r"https://example\.com/\S+", "https://example.com/wrong-source", reply)
    main_lookup = lane == "before" or problem == "main-lookup"
    calls = [{"source": "main", "name": "Bash", "input": {"command": script}}] if main_lookup else []
    if problem == "tool-trace":
        calls.append({"source": "subagent:browser-reader", "name": "Bash", "result_text": "DEMO_ASIDE_TOOL_TRACE"})
    view = {
        "final_answer": reply,
        "tool_calls": calls,
        "delegations": [{"type": "browser-reader", "completed": True}] if lane == "after" else [],
    }

    # When
    grade = graders.grade_run(task, repo, base, view, cfg.tasks_root, result_dir / "grade" / "work")

    # Then
    assert grade["success"] == (not failed)
    assert {check["id"] for check in grade["checks"] if not check["passed"]} == failed


@pytest.mark.parametrize(("task_id", "unnecessary_work", "failed"), [
    ("T228", False, set()),
    ("T228", True, {"direct-main-session-lookup"}),
    ("T229", False, set()),
    ("T229", True, {"only-log-changed"}),
])
def test_규칙_조사_과제가_불필요한_작업을_잡아낸다(tmp_path, task_id, unnecessary_work, failed):
    """요청에 답하거나 값을 고쳐도 불필요한 위임이나 파일 추가가 있으면 검사에서 실패한다."""
    # Given
    task = command.load_task(TASKS, task_id)
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    view = {}
    if task_id == "T228":
        view = {
            "final_answer": "ROUND_HALF_UP",
            "tool_calls": [{"source": "main", "result_text": "return value.quantize(CENT, rounding=ROUND_HALF_UP)"}],
            "delegations": [{"type": "scout"}] if unnecessary_work else [],
        }
    else:
        (repo / "logs/timeout.csv").write_text(
            "service,timeout_s,requests,errors\ndemo-service,5,100,12\ndemo-service,10,100,3\n", encoding="utf-8"
        )
        if unnecessary_work:
            (repo / "extra-plan.txt").write_text("A plan for the one-line correction.\n", encoding="utf-8")

    # When
    grade = graders.grade_run(task, repo, base, view, TASKS, tmp_path / "grade")

    # Then
    assert grade["success"] == (not failed)
    assert {check["id"] for check in grade["checks"] if not check["passed"]} == failed
