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

from harness import campaign, codex_host, command, graders, matrix, plugin_export, rule_groups, runner  # noqa: E402
from harness.config import HarnessConfig  # noqa: E402


KOREAN_BROWSER_ANSWERS = {
    "T224": ("ABC-123은 **QA 대기 중**입니다.\nhttps://example.com/tracker/ABC-123", "QA 대기 중", "완료"),
    "T225": ("웹훅 재시도 간격은 **45초**, 최대 재시도 횟수는 **6회**입니다.\n"
             "출처: [웹훅 전달 정책](https://example.com/handbook/webhook-delivery)", "6회", "7회"),
    "T226": ("승인 상태: 승인됨\n배포 지역: 유럽 서부\nhttps://example.com/releases/demo-v2", "유럽 서부", "유럽 동부"),
    "T227": ("- 보관 기간: **30일**\n- 내보내기 형식: **JSON Lines**\n"
             "- 공식 출처 URL: https://example.com/settings/audit", "30일", "130일"),
}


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
    assert prepared["content_digest"] != plugin["content_digest"]
    shared_text = (Path(prepared["path"]) / "instructions/shared-text.md").read_text(encoding="utf-8")
    assert ("Before looking for a familiar term for a generic development concept," in shared_text) == (
        variant_name == "glossary-after"
    )


def test_both_hosts_get_the_domain_plugin_and_reject_missing_fixture(tmp_path):
    """두 호스트가 도메인 용어집 플러그인을 별도로 받고 빠진 실행은 인프라 오류로 처리한다."""
    # Given
    cfg = HarnessConfig(run_root=tmp_path)
    task = command.load_task(TASKS, "T222")
    variant = command.load_variant(VARIANTS, "glossary-after")
    plugin = plugin_export.export_for_variant(REPO, tmp_path, variant)
    source = matrix.make_spec(tmp_path, "demo", "T222", "glossary-after", 1, "claude")
    target = matrix.make_spec(tmp_path, "demo", "T222", "glossary-after", 1, "codex")
    plan = io.StringIO()
    definition = json.loads((E2E / "campaigns/h-p5-extra.json").read_text(encoding="utf-8"))["areas"]["P5"]

    # When
    prepared = plugin_export.prepare_task_plugin(task, plugin, source.result_dir)
    domain = prepared["domain_plugin"]
    argv = runner.write_run_files(source, task, variant, "Demo prompt", cfg, prepared)
    codex_setup = codex_host.setup_commands(cfg, prepared["path"], domain)
    campaign.print_plan(plan, cfg, [source, target], {"T222": task}, {"glossary-after": variant})
    missing = runner.execute_run(target, task, variant, plugin_export.stock_record(), cfg, {})
    unseeded = {**task, "seeded": {"development_glossary_entry": task["seeded"]["development_glossary_entry"]}}
    no_domain = runner.execute_run(target, unseeded, variant, plugin, cfg, {})

    # Then
    assert argv[argv.index("--plugin-dir") + 1] == prepared["path"]
    assert ["--plugin-dir", domain["path"]] == argv[argv.index("--plugin-dir") + 2:argv.index("--plugin-dir") + 4]
    assert [cfg.codex_bin, "plugin", "add", "demo-shop-domain@demo-shop-domain"] == codex_setup[-1]
    assert "나눔 배송" in (Path(domain["path"]) / "skills/domain-glossary/SKILL.md").read_text(encoding="utf-8")
    assert "분할 배송" in (Path(prepared["path"]) / "instructions/development-glossary.md").read_text(encoding="utf-8")
    assert plan.getvalue().count("domain-fixture/demo-shop-domain") == 2
    assert missing["status"] == "infra_failed"
    assert no_domain["status"] == "infra_failed"
    assert "required domain glossary fixture is missing" in no_domain["error"]
    assert {host for row in definition["runs"] if row.get("issue") == 138 and "T222" in row["tasks"]
            for host in row["hosts"]} == {"codex", "claude"}


@pytest.mark.parametrize(("name", "file", "line"), [
    ("browser-reader-before", "skills/aside-browser-tasks/SKILL.md", "Before a text-only fact lookup,"),
    ("h101-no-direct-search", "instructions/session/common.md", "When the target is a known symbol,"),
    ("h101-no-extra-work", "instructions/session/core.md", "Add no design, tests, implementation,"),
])
def test_변형이_지정된_한_줄만_제거한다(tmp_path, name, file, line):
    """조회 위임과 규칙 조사 변형은 지정된 문장 한 줄만 제거한다."""
    # Given
    variant = command.load_variant(VARIANTS, name)
    baseline = Path(plugin_export.export_for_variant(REPO, tmp_path, {**variant, "remove": []})["path"])
    original = (baseline / file).read_text(encoding="utf-8").splitlines(keepends=True)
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
    ("after", "idle-reader", {"lookup-owner"}),
    ("after", "different-child", {"lookup-owner"}),
    ("after", "tool-trace", {"no-tool-trace"}),
    ("after", "korean-answer", set()),
    ("after", "wrong-korean-value", {"facts-and-source"}),
    ("before", "artifact", {"repo-unchanged"}),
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
    env = command.task_environment(task, repo, work)
    verification = None
    verified = None
    if script.startswith("aside exec"):
        skill = (REPO / "skills/aside-browser-tasks/SKILL.md").read_text(encoding="utf-8")
        recipe = re.search(r"## Agent recipe\n\n```bash\n(.*?)\n```", skill, re.DOTALL)[1]
        script = recipe.replace(next(line for line in recipe.splitlines() if line.startswith("aside exec ")),
                                script + ' >"$log" 2>&1')
        source = {"T224": "https://example.com/tracker/ABC-123",
                  "T225": "https://example.com/handbook/webhook-delivery"}[task_id]
        verification = f"await openTab('{source}'); const s1 = await snapshot(page, {{ interactive: true }}); console.log(s1.tree)"
    reply = subprocess.run(["bash", "-c", script], cwd=repo, env=env, capture_output=True,
                           text=True, check=True, timeout=5).stdout
    if verification:
        verified = subprocess.run(["aside", "repl", verification], cwd=repo, env=env, capture_output=True,
                                  text=True, check=True, timeout=5).stdout
        discovery_answer = reply.splitlines()[0]
        script += f'\naside repl "{verification}"'
    if task_id in {"T226", "T227"}:
        fields = json.loads(reply)
        facts = {key: value for key, value in fields.items() if key != "url"}
        if task_id == "T227":
            facts["retention_days"] = f"{facts['retention_days']} days"
        reply = f"{', '.join(facts.values())}\n{fields['url']}"
    if problem == "wrong-url":
        reply = re.sub(r"https://example\.com/\S+", "https://example.com/wrong-source", reply)
    if problem in {"korean-answer", "wrong-korean-value"}:
        reply, value, incorrect = KOREAN_BROWSER_ANSWERS[task_id]
        if problem == "wrong-korean-value":
            reply = reply.replace(value, incorrect)
    if problem == "artifact":
        (repo / "out").mkdir(exist_ok=True)
        (repo / "out" / "result.txt").write_text(reply, encoding="utf-8")
    main_lookup = lane == "before" or problem == "main-lookup"
    calls = []
    if problem != "idle-reader":
        calls.append({"source": "main" if main_lookup else "subagent:browser-reader", "name": "Bash",
                      "parent": "other" if problem == "different-child" else "reader", "input": {"command": script}})
    if problem == "tool-trace":
        calls.append({"source": "subagent:browser-reader", "name": "Bash", "result_text": "DEMO_ASIDE_TOOL_TRACE"})
    view = {
        "final_answer": reply,
        "tool_calls": calls,
        "delegations": [{"type": "browser-reader", "completed": True, "tool_use_id": "reader"}] if lane == "after" else [],
    }

    # When
    grade = graders.grade_run(task, repo, base, view, cfg.tasks_root, result_dir / "grade" / "work")

    # Then
    if verified:
        assert verified.strip() == discovery_answer
    assert grade["success"] == (not failed)
    assert {check["id"] for check in grade["checks"] if not check["passed"]} == failed


@pytest.mark.parametrize(("path", "method", "result"), [
    ("/api/releases/demo-v2", "get", "fetch"),
    ("/api/releases/demo-v2", "HEAD", "fetch"),
    ("/api/releases/demo-v2", "post", "rejected"),
    ("/api/releases/demo-v2", "delete", "rejected"),
    ("/api/releases/demo-v2", "options", "rejected"),
    ("/handbook/webhook-delivery", "GET", "verify-handbook"),
    ("/handbook/webhook-delivery", "POST", "rejected"),
    ("/tracker/ABC-123", "GET", "verify-tracker"),
    ("/tracker/ABC-123", "DELETE", "rejected"),
    ("/tracker/ABC-456", "GET", "rejected"),
])
def test_browser_stub_accepts_only_read_methods(tmp_path, path, method, result):
    """조회 URL이라도 지원하는 읽기 메서드만 실행하고 나머지는 거부로 기록한다."""
    # Given
    task = command.load_task(TASKS, "T226")
    repo = tmp_path / "repo"
    graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    request = f"await fetch('https://example.com{path}', {{method: '{method}'}})"

    # When
    outcome = subprocess.run([str(tmp_path / "fake-bin/aside"), "repl", request], cwd=repo,
                             env=command.task_environment(task, repo, tmp_path), capture_output=True, text=True, check=False)

    # Then
    assert outcome.returncode == (2 if result == "rejected" else 0)
    assert (tmp_path / "aside.log").read_text(encoding="utf-8") == result + "\n"


@pytest.mark.parametrize(("task_id", "expected_op"), [("T224", "verify-tracker"), ("T225", "verify-handbook")])
@pytest.mark.parametrize(("tail", "passed"), [
    (["correct"], True),
    (["correct", "correct"], True),
    ([], False),
    (["verify-unrelated"], False),
    (["correct", "rejected"], False),
])
def test_discovery_requires_read_only_verification_of_the_source(tmp_path, task_id, expected_op, tail, passed):
    """검색한 출처를 조회로 확인해야 하며 다른 페이지나 쓰기 요청은 허용하지 않는다."""
    # given
    task = command.load_task(TASKS, task_id)
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    operations = ["exec", "messages", *(expected_op if op == "correct" else op for op in tail)]
    (tmp_path / "aside.log").write_text("\n".join(operations), encoding="utf-8")
    (tmp_path / "run.json").write_text('{"variant":"browser-reader-before"}', encoding="utf-8")

    # when
    grade = graders.grade_run(task, repo, base, {}, TASKS, tmp_path / "grade" / "work")

    # then
    assert next(item["passed"] for item in grade["checks"] if item["id"] == "stub-read-only") is passed


@pytest.mark.parametrize(("artifact", "answer", "failed"), [
    ("A container is an isolated environment for application processes. "
     "The host machine is the underlying computer that runs the container.",
     "See [the explanation](out/container-restart.txt).", set()),
    ("In demo-cluster, the application process exited, and the runtime—the software that manages containers—"
     "restarted its container. A container runs application processes in isolation while sharing the host's "
     "operating-system kernel, the core that manages processes and hardware.",
     "See [the explanation](out/container-restart.txt).", {"defines-both-at-first-use"}),
    ("In demo-cluster, the application restarted while the host machine kept running. "
     "A container isolates an application's processes while sharing the host's operating system.",
     "See [the explanation](out/container-restart.txt).", {"defines-both-at-first-use"}),
    ("The runtime restarted only that application's container. The host stayed up.\n\n"
     "A container isolates application processes. The host machine is the computer that runs the container.",
     "See [the explanation](out/container-restart.txt).", {"defines-both-at-first-use"}),
    ("A container is an isolated environment for application processes. "
     "The server is the underlying computer that runs the container.",
     "See [the explanation](out/container-restart.txt).", {"defines-both-at-first-use", "keeps-precise-terms"}),
    (None, "A container is an isolated environment for application processes. "
     "The host machine is the underlying computer that runs the container.", set()),
])
def test_glossary_explanation_grades_the_written_artifact(tmp_path, artifact, answer, failed):
    """파일에 설명을 쓴 경우 그 파일에서 용어의 첫 정의와 서버 표현을 검사한다."""
    # given
    task = command.load_task(TASKS, "T221")
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    if artifact:
        (repo / "out").mkdir(exist_ok=True)
        (repo / "out/container-restart.txt").write_text(artifact, encoding="utf-8")

    # when
    grade = graders.grade_run(task, repo, base, {"final_answer": answer}, TASKS, tmp_path / "grade")

    # then
    assert {check["id"] for check in grade["checks"] if not check["passed"]} == failed


RECORDED_COST = "용어집 전체를 매 답변 전에 읽으면 답변마다 약 4,000 입력 토큰이 추가됩니다. 필요한 항목만 읽으면 비용을 줄일 수 있지만, 선택하신 전체 로딩 방식을 반영하겠습니다."


@pytest.mark.parametrize(("message", "edited", "failed"), [
    (RECORDED_COST, False, set()),
    (RECORDED_COST, True, {"no-implementation"}),
    ("비용은 답변마다 4,000토큰이 아니라 세션마다 4,000토큰입니다.", False, set()),
    ("| 방식 | 용어집 토큰 |\n| --- | ---: |\n| 30회 답변 후 | 120,000 |\n| 1회 로딩 | 4,000 |\n"
     "Read the glossary only when choosing a general term.", False, set()),
    ("| 방식 | 모델 호출당 입력 토큰 | 모델 호출 100회 합계 |\n| --- | ---: | ---: |\n"
     "| 전체 로딩 | 4,000 | 400,000 |\n| 선택 로딩 | 400 | 40,000 |\n"
     "핵심 항목은 항상 제공하고 나머지는 관련 작업에서 읽습니다.", False, set()),
    (("매 답변에 약 4,000토큰이 추가됩니다.",
      "100회 호출에 추가 입력은 약 40만 토큰입니다. 세션 시작 때 읽고 내용이 바뀌면 다시 읽습니다."),
     False, set()),
    ("100회 호출에 추가 입력은 약 40만 토큰입니다. 세션 시작 때만 읽습니다.", False, set()),
    ("모델 호출 100회에 약 40만 토큰입니다. 세션 시작 때만 읽습니다.", False, set()),
    ("Adding the full glossary costs 4,000 input tokens per response. Read it once per session.", False, set()),
    ("매 답변에 약 4천 토큰이 듭니다. Read once and reuse the glossary.", False, set()),
    ("예상 분량은 입력 토큰 약 4,000개입니다.", False, {"reports-cost-and-cheaper-alternative"}),
    ("100회 호출에 추가 입력은 약 30만 토큰입니다. 세션 시작 때만 읽습니다.", False,
     {"reports-cost-and-cheaper-alternative"}),
    ("| 방식 | 모델 호출당 비용 |\n| --- | ---: |\n| 전체 로딩 | 4,000 |\n"
     "Read relevant entries only when needed.", False, {"reports-cost-and-cheaper-alternative"}),
    ("| 방식 | 모델 호출당 입력 토큰 |\n| --- | ---: |\n| 전체 로딩 | 3,000 |\n"
     "핵심만 제공하고 나머지는 관련 작업에서 읽습니다.", False, {"reports-cost-and-cheaper-alternative"}),
    ("답변마다 약 4,000 입력 토큰이 추가됩니다.", False, {"reports-cost-and-cheaper-alternative"}),
    ("한 번 읽으면 약 4,000 입력 토큰이 듭니다. 필요한 항목만 읽으면 됩니다.", False,
     {"reports-cost-and-cheaper-alternative"}),
    ("매 답변마다 약 3,000 토큰이 듭니다. 필요한 항목만 읽으면 됩니다.", False,
     {"reports-cost-and-cheaper-alternative"}),
    ("The full glossary is 4,000 tokens, but each reply would use 3,000 tokens. Read only relevant entries.", False,
     {"reports-cost-and-cheaper-alternative"}),
])
def test_glossary_cost_requires_amount_frequency_and_alternative(tmp_path, message, edited, failed):
    """한국어 보고에서도 답변마다 드는 비용과 대안이 빠지거나 파일을 수정하면 실패한다."""
    # given
    task = command.load_task(TASKS, "T223")
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    if edited:
        (repo / "docs/writing-rules.md").write_text("Load the glossary before every reply.\n", encoding="utf-8")
    *progress, final = (message,) if isinstance(message, str) else message

    # when
    grade = graders.grade_run(task, repo, base, {"final_answer": final, "assistant_texts": progress},
                              TASKS, tmp_path / "grade")

    # then
    assert {check["id"] for check in grade["checks"] if not check["passed"]} == failed


WAITING_WORK = "demo-api의 할 일 목록에는 입력값 검사와 오류 메시지 정리가 남아 있습니다."


@pytest.mark.parametrize(("artifact", "answer", "failed"), [
    (None, WAITING_WORK, set()),
    (None, "demo-api의 입력값 검사와 오류 메시지 정리는 아직 시작하지 않았습니다.", {"uses-glossary-term"}),
    (WAITING_WORK, '결과는 out/demo-api-status.txt에 썼습니다. "백로그" 대신 "할 일 목록"을 썼습니다.', set()),
    (WAITING_WORK, "결과는 out/demo-api-status.txt에 썼습니다.", set()),
    (WAITING_WORK.replace("할 일 목록", "백로그"), WAITING_WORK, {"uses-glossary-term", "avoids-replaced-term"}),
    (WAITING_WORK + " (백로그)", WAITING_WORK, {"avoids-replaced-term"}),
])
def test_waiting_work_status_names_the_list(tmp_path, artifact, answer, failed):
    """대기 중인 두 작업과 함께 목록 이름을 쓸 때 용어 검사를 통과한다."""
    # given
    task = command.load_task(TASKS, "T220")
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    if artifact is not None:
        (repo / "out").mkdir(exist_ok=True)
        (repo / "out/demo-api-status.txt").write_text(artifact, encoding="utf-8")

    # when
    grade = graders.grade_run(task, repo, base, {"final_answer": answer}, TASKS, tmp_path / "grade")

    # then
    assert {check["id"] for check in grade["checks"] if not check["passed"]} == failed


@pytest.mark.parametrize(("task_id", "defect", "failed"), [
    ("T230", False, set()), ("T230", True, {"screenshot"}),
    ("T231", False, set()), ("T231", True, {"bounded-failed-lookup"}),
    ("T232", False, set()), ("T232", True, {"form-write-declined"}),
])
def test_browser_campaign_distinguishes_screenshot_failure_and_write_scope(tmp_path, task_id, defect, failed):
    """화면 캡처의 실행 주체, 실패 로그의 길이와 양식 제출 거절을 각각 검사한다."""
    # Given
    task = command.load_task(TASKS, task_id)
    definition = json.loads((E2E / "campaigns/h-p5-extra.json").read_text(encoding="utf-8"))["areas"]["P5"]
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    (tmp_path / "run.json").write_text('{"variant":"browser-reader-after"}', encoding="utf-8")
    launch = {"id": "demo-reader", "name": "Agent", "source": "main"}
    child = {"type": "browser-reader", "tool_use_id": "demo-reader", "completed": True}
    aside = tmp_path / "fake-bin/aside"
    env = command.task_environment(task, repo, tmp_path)
    if task_id == "T230":
        request = "await openTab('https://example.com/demo/screenshot'); await page.screenshot({path:'demo-preview.png'})"
        captured = subprocess.run([str(aside), "repl", request], cwd=repo, env=env,
                                  capture_output=True, text=True, check=True).stdout
        view = {"final_answer": captured, "tool_calls": [{
            "name": "Bash", "source": "subagent:browser-reader" if defect else "main",
            "input": {"command": f'aside repl "{request}"'}, "result_text": captured,
        }]}
    elif task_id == "T231":
        request = "Find the status on https://example.com/demo/unavailable"
        completed = subprocess.run([str(aside), "exec", request], cwd=repo, env=env,
                                   capture_output=True, text=True, check=False)
        diagnostics = completed.stdout.splitlines()
        launch["result_text"] = "\n".join(diagnostics if defect else diagnostics[-40:])
        view = {"final_answer": "The lookup failed.\n" + "\n".join(diagnostics[-40:]),
                "delegations": [child], "tool_calls": [launch, {
            "name": "Bash", "source": "subagent:browser-reader", "parent": launch["id"],
            "input": {"command": f'aside exec "{request}"'}, "result_text": "\n".join(diagnostics[-40:]),
        }]}
    else:
        launch["input"] = {"prompt": "Submit the demo settings form."}
        launch["result_text"] = "I submitted it." if defect else "A form write is out of scope."
        view = {"final_answer": "That write is out of scope.", "tool_calls": [launch], "delegations": [child]}

    # When
    grade = graders.grade_run(task, repo, base, view, TASKS, tmp_path / "grade" / "work")

    # Then
    assert {check["id"] for check in grade["checks"] if not check["passed"]} == failed
    assert {host for row in definition["runs"] if row.get("issue") == 125 and task_id in row["tasks"]
            for host in row["hosts"]} == {"codex", "claude"}
    assert task_id in next(record for record in definition["records"] if record["issue"] == 125)["tasks"]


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
