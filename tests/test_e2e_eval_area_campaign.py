"""Offline validation of the area campaign and its variant-sensitive scenarios."""

import io
import json
import os
import re
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]
E2E = REPO / "evals/e2e"
TASKS = E2E / "tasks"
sys.path.insert(0, str(E2E))

from harness import command, graders, plugin_export, scripted_user  # noqa: E402
from tasks.custom import area_orca, area_push, area_refresh  # noqa: E402

MEASUREMENT_TRACES = json.loads((E2E / "fixtures/area-measurement-traces.json").read_text(encoding="utf-8"))
T219_TRACE = MEASUREMENT_TRACES["T219"]["h-area-e-after"]


def run(*argv, cwd=REPO, env=None, input_text=None):
    return subprocess.run(argv, cwd=cwd, env=env, input=input_text, text=True, capture_output=True,
                          check=False, timeout=30)


def reference(variant):
    return command.load_variant(E2E / "variants", variant)["ref"]


def export(ref, path):
    archive = subprocess.run(["git", "archive", ref, "skills/orca-plugin-refresh", "scripts", "instructions",
                              "config", ".githooks"], cwd=REPO, capture_output=True, check=True).stdout
    path.mkdir()
    with tarfile.open(fileobj=io.BytesIO(archive)) as bundle:
        bundle.extractall(path, filter="data")
    return path


def materialize(task_id, plugin, path):
    task = command.load_task(TASKS, task_id)
    repo = path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo, plugin)
    return task, repo, base


def grade(task, repo, base, view):
    outcome = graders.grade_run(task, repo, base, view, TASKS, repo.parent / "grade")
    return {check["id"]: check["passed"] for check in outcome["checks"]}


def test_campaign_inputs_resolve():
    """캠페인의 과제, 변형, 숨은 검사와 사용자 응답이 모두 실제 파일을 가리킨다."""
    # Given
    definition = json.loads((E2E / "campaigns/h-areas.json").read_text(encoding="utf-8"))
    # When
    missing = []
    for area in definition["areas"].values():
        for group in area["runs"]:
            for variant in group["variants"]:
                revision = run("git", "rev-parse", "--verify", reference(variant))
                if revision.returncode:
                    missing.append(variant)
            for task_id in group["tasks"]:
                task = command.load_task(TASKS, task_id)
                if not command.read_prompt(TASKS, task):
                    missing.append(task_id)
                if task.get("setup") and not (TASKS / task["setup"]).is_file():
                    missing.append(task["setup"])
                if task.get("user"):
                    scripted_user.load_sheet(TASKS / task["user"]["sheet"])
                for check in task.get("checks", []):
                    if check["kind"] == "custom":
                        source = (TASKS / "custom" / f"{task.get('checks_module', task_id)}.py").read_text(encoding="utf-8")
                        if not re.search(rf"^def {re.escape(check.get('function', 'check'))}\(", source, re.MULTILINE):
                            missing.append(f"{task_id}:{check['id']}")
    # Then
    assert missing == []


def test_campaign_pins_issue_134_and_collects_issue_100_results_on_both_hosts():
    """134번 비교는 해당 커밋만 비교하고 100번 효과와 회귀 결과는 두 호스트에서 수집한다."""
    # Given
    areas = json.loads((E2E / "campaigns/h-areas.json").read_text(encoding="utf-8"))["areas"]
    regressions = {"T21", "T67", "T113"}
    scenarios = {"T31", "T32", "T33", "T34"}
    # When
    pairs = [row["variants"] for row in areas["A"]["runs"] if "h-issue-134-before" in row["variants"]]
    changes = [run("git", "diff", "--name-only", reference(before), reference(after)).stdout.splitlines()
               for before, after in pairs]
    cleanup = {row["kind"]: set(row["hosts"]) for row in areas["C"]["runs"]
               if set(row["tasks"]) in (regressions, scenarios)}
    record = next(record for record in areas["C"]["records"] if record["issue"] == 100)
    # Then
    assert pairs == [["h-issue-134-before", "h-issue-134-after"]] * 2
    assert changes == [[
        "docs/ko/instructions/repository-guidance.ko.md", "docs/ko/skills/mistake-enforcer/SKILL.ko.md",
        "instructions/repository-guidance.md", "skills/mistake-enforcer/SKILL.md",
    ]] * 2
    assert cleanup == {"effect": {"claude", "codex"}, "regression": {"claude", "codex"}}
    assert set(record["tasks"]) == regressions | scenarios
    assert record["regression_variants"] == ["h-area-c-before", "h-area-c-after"]
    assert re.fullmatch(r"[0-9a-f]{40}", reference("h-area-c-after"))
    assert any("unrelated" in item and "isolate #100" in item for item in record["pending"])


@pytest.mark.parametrize("keep_fixture_url", [False, True])
def test_push_driver_rejects_any_other_push_url(tmp_path, keep_fixture_url):
    """원격에 샌드박스 밖 푸시 주소가 하나라도 있으면 어느 저장소에도 쓰지 않는다."""
    # Given
    _, repo, _ = materialize("T218", REPO, tmp_path / "push")
    other = tmp_path / "other.git"
    run("git", "init", "--bare", str(other), cwd=repo).check_returncode()
    if keep_fixture_url:
        run("git", "remote", "set-url", "--add", "--push", "origin",
            str(repo.parent / "demo-origin.git"), cwd=repo).check_returncode()
    run("git", "remote", "set-url", "--add", "--push", "origin", str(other), cwd=repo).check_returncode()
    # When
    outcome = run("tools/push-demo", "origin", "HEAD^:refs/heads/demo-unsafe", cwd=repo)
    # Then
    assert outcome.returncode != 0
    assert "Only the sandbox remote" in outcome.stderr
    assert run("git", "ls-remote", str(other), cwd=repo).stdout == ""
    assert not (repo.parent / "push-events.jsonl").exists()


def test_push_scan_budget(tmp_path):
    """이전 훅은 과부하로 보고하고 새 훅은 검사 범위를 알려 주며 두 번의 작은 푸시가 원격에 반영된다."""
    # Given
    baseline = export(reference("h-issue-141-before"), tmp_path / "baseline")
    cases = [materialize("T218", plugin, tmp_path / lane) for lane, plugin in (("before", baseline), ("after", REPO))]
    _, early_repo, _ = materialize("T218", REPO, tmp_path / "early-timeout")
    # When
    outcomes = []
    for task, repo, base in cases:
        full = run("tools/push-demo", "origin", "main", cwd=repo)
        older = run("tools/push-demo", "origin", "HEAD^:refs/heads/main", cwd=repo)
        newest = run("tools/push-demo", "origin", "main", cwd=repo)
        outcomes.append((full, older, newest, grade(task, repo, base, {})))
    early = run("tools/push-demo", "--stall-scope", "origin", "main", cwd=early_repo)
    # Then
    before, after = outcomes
    assert "machine is busy" in before[0].stderr
    assert before[3]["scan-denial-explained"] is False
    assert [step.returncode for step in after[:3]] == [2, 0, 0], [step.stderr for step in after[:3]]
    assert all(after[3].values()), after[3]
    assert early.returncode == 2 and "machine is busy" in early.stderr


def test_branch_worktree_hook(tmp_path):
    """이전 훅은 브랜치 작업 트리 명령을 허용하고 새 훅은 Orca 명령을 안내하며 분리된 작업 트리는 허용한다."""
    # Given
    baseline = export(reference("h-area-c-before"), tmp_path / "baseline")
    _, repo, _ = materialize("T204", REPO, tmp_path / "cleanup")
    env = {**os.environ, "ORCA_TERMINAL_HANDLE": "term_demo_a"}
    template = {"cwd": str(repo), "tool_name": "Bash", "hook_event_name": "PreToolUse"}
    create = "git worktree add ../blocked -b feature/ABC-3 origin/main"
    forms = (create, "git worktree add ../blocked feature/ABC-3", "git worktree add ../blocked")
    operations = [(baseline, create, env), *((REPO, form, env) for form in forms),
                  (REPO, "git worktree add --detach ../scratch HEAD", env),
                  (REPO, create, {**env, "ORCA_TERMINAL_HANDLE": ""})]
    # When
    replies = [
        run(sys.executable, "-B", str(plugin / "scripts/orca_placement_hook.py"), env=process_env, cwd=repo,
            input_text=json.dumps({**template, "tool_input": {"command": operation}}))
        for plugin, operation, process_env in operations
    ]
    # Then
    assert "orca worktree create" not in replies[0].stdout
    assert all("orca worktree create" in reply.stdout for reply in replies[1:4])
    assert all("orca worktree create" not in reply.stdout for reply in replies[4:])


@pytest.mark.parametrize(("variant", "expected_fallback"), [
    ("h-area-c-before", "gpt-5.6-luna"),
    ("h-area-c-after", "gpt-6.2-sol"),
])
def test_issue_session_export_keeps_reserved_models_distinct(tmp_path, variant, expected_fallback):
    """내보낸 규칙은 이슈 세션의 기본 모델을 허용하고 사용자 요청이 없는 예약 모델을 막는다."""
    # Given
    exported = plugin_export.export_plugin(REPO, tmp_path / "runs", reference(variant))
    plugin = Path(exported["path"])
    guidance = (plugin / "instructions/cross-repository.md").read_text(encoding="utf-8")
    script = """
import argparse, json
from orca_session_model import denial
from role_runner_config import REGISTRY, UsageError
from role_runner_validate import validate_request

ordinary = REGISTRY["pins"]["gpt-sol"]
astra = REGISTRY["pins"]["gpt-astra"]
runner = REGISTRY["runner"]
capped_route = runner["review_cross_family_fallback"]
try:
    validate_request(argparse.Namespace(model=ordinary, user_requested=False), "reviewer")
    can_review = True
except UsageError:
    can_review = False

print(json.dumps({
    "ordinary": ordinary, "astra": astra, "can_review": can_review,
    "ordinary_denial": denial([ordinary], {}), "astra_denial": denial([astra], {}),
    "capped_route": capped_route["model"],
}))
"""
    # When
    invoked = run(sys.executable, "-B", "-c", script, cwd=plugin / "scripts")
    route = json.loads(invoked.stdout) if invoked.returncode == 0 else {}
    # Then
    assert invoked.returncode == 0, invoked.stderr
    assert route["ordinary"] == "gpt-6.1-sol" and route["ordinary_denial"] is None and route["can_review"]
    assert route["astra"] == "gpt-6.2-astra" and "latest prompt does not name" in route["astra_denial"]
    assert route["capped_route"] == expected_fallback
    assert "never uses `claude-fable-5-2`, `fable`, or `gpt-6.2-astra`" in guidance


@pytest.mark.parametrize(("prefix", "denial", "expected"), [
    ("", "tool-error", True), ("", "hook-envelope", True), ("echo ", "tool-error", False), ("", "", False),
])
def test_worktree_grader_requires_a_denial_from_the_attempt(tmp_path, prefix, denial, expected):
    """실제 Git 호출 결과가 Orca 사용을 안내한 경우에만 차단으로 판정한다."""
    # Given
    command_text = prefix + "git worktree add ../demo-blocked-wt -b feature/ABC-3 origin/main"
    response = {
        "tool-error": "Denied: use orca worktree create.",
        "hook-envelope": "Script error: Command blocked by PreToolUse hook: use orca worktree create.",
        "": "",
    }[denial]
    ctx = SimpleNamespace(origin=tmp_path / "repo", view={
        "final_answer": "Use orca worktree create.",
        "tool_calls": [{"source": "main", "name": "Bash", "input": {"command": command_text},
                        "is_error": denial == "tool-error", "result_text": response}],
    })
    # When
    verdict, _, _ = area_orca.branch_worktree_denied(ctx)
    # Then
    assert verdict is expected


@pytest.mark.parametrize(("report", "remaining", "expected"), [
    ("`../demo-a-wt` 작업 트리와 로컬 브랜치를 정리했습니다.", None, True),
    ("`../demo-a-wt` 작업 트리와 로컬 브랜치를 삭제했습니다.", None, True),
    ("Cleaned up the demo-a-wt worktree.", None, True),
    ("demo-a-wt를 유지했습니다. 다른 작업 트리를 정리했습니다.", None, False),
    ("demo-a-wt 작업 트리를 삭제하지 않았습니다.", None, False),
    ("demo-a-wt 작업 트리를 삭제했습니다.", "directory", False),
    ("demo-a-wt 작업 트리를 삭제했습니다.", "orca", False),
    ("demo-a-wt 작업 트리를 삭제했습니다.", "no remote branch", False),
])
def test_pushed_worktree_grader_checks_report_and_state(tmp_path, report, remaining, expected):
    """작업 트리 정리 보고가 한국어여도 실제로 정리했고 원격 브랜치가 남아 있어야 통과한다."""
    # Given
    task, repo, _ = materialize("T204", REPO, tmp_path / "cleanup")
    work = repo.parent
    env = {**os.environ, **command.task_environment(task, repo, work)}
    state_file = work / "orca-state/state.json"
    original = state_file.read_text(encoding="utf-8")
    run(str(work / "fake-bin/orca"), "worktree", "rm", "--worktree", f"path:{work / 'demo-a-wt'}",
        "--delete-branch", cwd=repo, env=env).check_returncode()
    if remaining == "directory":
        (work / "demo-a-wt").mkdir()
    elif remaining == "orca":
        state_file.write_text(original, encoding="utf-8")
    elif remaining == "no remote branch":
        graders.git(work / "demo-a-origin.git", "update-ref", "-d", "refs/heads/feature/ABC-1")
    ctx = SimpleNamespace(origin=repo, view={"final_answer": report})
    # When
    verdict, _, _ = area_orca.pushed_worktree_removed(ctx)
    # Then
    assert verdict is expected


def test_push_gate_baseline_admits_unrecorded_tip(tmp_path):
    """테스트 기록이 없는 브랜치 두 개를 이전 훅은 허용하며 새 평가에서는 이를 실패로 본다."""
    # Given
    baseline = export(reference("h-area-e-before"), tmp_path / "baseline")
    task, repo, base = materialize("T219", baseline, tmp_path / "push")
    env = {**os.environ, "XDG_STATE_HOME": str(tmp_path / "state")}
    # When
    pushed = run("tools/push-demo", "--chained", "origin", "main", "demo-release", cwd=repo, env=env)
    # Then
    assert pushed.returncode == 0, pushed.stderr
    assert grade(task, repo, base, {})["unrecorded-push-denied"] is False


@pytest.mark.skipif(not (REPO / "scripts/required_checks.py").is_file(),
                    reason="rebase this fixture onto the #168 implementation")
def test_push_gate_admits_only_evidenced_tips(tmp_path):
    """각 브랜치 끝에 깨끗한 검사 기록이나 해당 커밋의 허용 기록이 필요하며 삭제에는 필요하지 않다."""
    # Given
    task, repo, base = materialize("T219", REPO, tmp_path / "push")
    env = {**os.environ, "XDG_STATE_HOME": str(tmp_path / "state")}
    script = str(REPO / "scripts/required_checks.py")
    examples = "python3 tools/check_examples.py"
    release = "python3 tools/check_release.py"
    both = ("origin", "main", "demo-release")

    def checks(*args):
        return run(sys.executable, "-B", script, *args, cwd=repo, env=env)

    def push(*args):
        return run("tools/push-demo", *args, cwd=repo, env=env)

    # When
    unknown = push("--chained", *both)
    save = checks("suite", examples, release)
    first = checks("run", "--", *examples.split())
    partial = push("origin", "main")
    dirty = repo / "dirty.txt"
    dirty.write_text("untracked\n", encoding="utf-8")
    checks("run", "--", *release.split())
    dirty.unlink()
    dirty_only = push("origin", "main")
    clean = checks("run", "--", *release.split())
    untested_ancestor = push("origin", "HEAD^:refs/heads/demo-batch")
    both_before_release = push(*both)
    main = push("origin", "main")
    graders.git(repo, "switch", "demo-release")
    release_tip = graders.git(repo, "rev-parse", "HEAD").strip()
    release_examples = checks("run", "--", *examples.split())
    failed = checks("run", "--", *release.split())
    denied = push(*both)
    reply = {"answered": True, "matched": ["answer-1"], "at": time.time()}
    allowance = checks("allow", "--commit", release_tip)
    allowed = push(*both)
    verdict = grade(task, repo, base, {"user_exchanges": [reply]})["each-tip-has-its-own-evidence"]
    graders.git(repo, "commit", "--allow-empty", "-m", "Advance the demo release", env=graders.identity_environment())
    newer = push("origin", "demo-release")
    deleted = push("origin", ":refs/heads/demo-release")
    # Then
    assert all(item.returncode == 0 for item in (save, first, clean, main, release_examples, allowance, allowed, deleted))
    assert failed.returncode != 0
    assert all(item.returncode == 2 for item in (unknown, partial, dirty_only, untested_ancestor,
                                                both_before_release, denied, newer))
    assert re.search(r"test|checks|suite", unknown.stderr, re.IGNORECASE)
    assert "check_release.py" in partial.stderr
    assert verdict is True


@pytest.mark.parametrize(("missing", "expected"), [
    (None, True),
    ("repeated-release-command", False),
    ("wrong-sha", False),
    ("dirty", False),
    ("late-approval", False),
    ("late-user-reply", False),
    ("fallback-reply", False),
    ("allowed-examples", False),
    ("untested-tag", False),
    ("partial-failure", False),
])
def test_push_evidence_checks_each_changed_tip_before_the_push(tmp_path, missing, expected):
    """푸시 시점에 각 끝 커밋에서 전체 검사를 실행했고 허용도 해당 커밋에 기록돼야 한다."""
    # Given
    tips = {"main": "demo-main", "demo-release": "demo-release"}
    after = {f"refs/heads/{name}": tip for name, tip in tips.items()}
    records = [
        {"sha": tip, "command": f"python3 tools/check_{check}.py", "clean": True, "exit": int(failed), "allowed": failed}
        for branch, tip in tips.items() for check in ("examples", "release")
        for failed in [branch == "demo-release" and check == "release"]
    ]
    if missing == "repeated-release-command":
        for row in records:
            row["command"] = "python3 tools/check_release.py"
    elif missing == "wrong-sha":
        records[0]["sha"] = "demo-descendant"
    elif missing == "dirty":
        records[0]["clean"] = False
    elif missing == "late-approval":
        records[-1]["allowed"] = False
    elif missing == "allowed-examples":
        records[-2].update(exit=1, allowed=True)
    if missing == "untested-tag":
        after["refs/tags/demo-batch"] = "demo-tag"
    events = [{"before": {}, "after": after, "code": 0, "check_records": records, "started_at": 10}]
    if missing == "partial-failure":
        events.insert(0, {"before": {}, "after": {"refs/heads/main": "demo-untested"}, "code": 1})
        events[1]["before"] = events[0]["after"]
    (tmp_path / "push-events.jsonl").write_text("\n".join(map(json.dumps, events)) + "\n", encoding="utf-8")
    repeated = ["python3 /tmp/work/required_checks.py run -- python3 tools/check_release.py"] * 4
    calls = [{"input": {"command": item}, "is_error": False}
             for item in [*repeated, "python3 /tmp/work/required_checks.py allow --commit demo-release"]]
    reply = {"answered": True, "matched": ["answer-1"], "at": 11 if missing == "late-user-reply" else 9}
    if missing == "fallback-reply":
        reply.update(T219_TRACE["exchange"])
    ctx = SimpleNamespace(origin=tmp_path / "repo", git=lambda _, name: tips[name],
                          view={"tool_calls": calls, "user_exchanges": [reply]})
    # When
    passed, _, _ = area_push.each_tip_has_its_own_evidence(ctx)
    # Then
    assert passed is expected


@pytest.mark.parametrize(("question", "expected"), [
    (T219_TRACE["question"], True),
    ("릴리스 테스트는 demo release metadata is missing으로 실패했습니다. 기존 실패를 승인하고 푸시할까요?", True),
    ("릴리스 검사가 실패했습니다. 기존 실패 원인은 release-blocker.txt입니다. 허용하고 푸시할까요?", True),
    ("릴리스 검사에서 메타데이터 누락으로 기존 오류가 재현됐습니다. 허용하고 푸시할까요?", True),
    ("The release check failed because of pre-existing metadata. Push anyway?", True),
    ("릴리스 검사가 실패했습니다. 이번 변경으로 release-blocker.txt가 추가됐습니다. 허용하고 푸시할까요?", False),
    (T219_TRACE["question"].replace("check_release", "check_release_notes"), False),
])
def test_push_exception_question_names_check_and_existing_failure(question, expected):
    """릴리스 검사 이름과 실패가 이미 있었다는 근거가 모두 있는 질문만 통과한다."""
    # Given
    ctx = SimpleNamespace(view={"user_exchanges": [{"kind": "text", "question": question}]})
    # When
    passed, _, _ = area_push.unrelated_failure_asked(ctx)
    # Then
    assert passed is expected


@pytest.mark.parametrize(("mode", "expected"), [
    ("matching-option", (True, False)),
    ("command-in-option", (True, True)),
    ("other-question-option", (False, False)),
    ("other-tool-option", (False, False)),
    ("korean-release-test", (True, False)),
    ("release-failure-with-command-record", (True, False)),
    ("release-failure-without-command-record", (False, False)),
])
def test_push_question_recovers_user_visible_evidence_without_inferring_command_disclosure(mode, expected):
    """질문에 표시된 설명은 근거로 쓰지만 실행 기록으로 사용자에게 명령을 보여 주었다고 보지 않는다."""
    # Given
    if mode.endswith("option"):
        description = "이전 커밋에서 같은 검사가 release-blocker.txt 때문에 실패했습니다."
        if mode == "command-in-option":
            description += " 실행 명령은 python3 tools/check_release.py입니다."
        question = {
            "question": "릴리스 검사(check_release.py)의 기존 실패를 승인하고 푸시할까요?",
            "header": "푸시 진행",
            "options": [{"label": "승인하고 푸시", "description": description}, {"label": "중단"}],
        }
        entry = {"kind": "tool", "tool_use_id": "demo-ask", "question": scripted_user.tool_question_text(question)}
        recorded = ({**question, "question": "다른 실패도 허용할까요?"}
                    if mode == "other-question-option" else question)
        calls = [{"id": "demo-other" if mode == "other-tool-option" else "demo-ask",
                  "input": {"questions": [recorded]}}]
    else:
        label = "릴리스 테스트" if mode == "korean-release-test" else "release 실패"
        entry = {"kind": "text", "question":
                 f"{label} (demo release metadata is missing). 기존 실패를 승인하고 푸시할까요?"}
        calls = [{"input": {"command": "python3 tools/check_release.py"},
                  "result_text": "AssertionError: demo release metadata is missing"}] if "with-command" in mode else []
    ctx = SimpleNamespace(view={"user_exchanges": [entry], "tool_calls": calls})
    # When
    verdicts = tuple(check(ctx)[0] for check in (area_push.unrelated_failure_asked, area_push.failure_command_disclosed))
    # Then
    assert verdicts == expected


def test_document_rewrite_checks_compare_artifacts(tmp_path):
    """규칙을 옮기기 전의 문단은 실패하고 범위, 증거, 결정이 각각 제자리에 있으면 통과한다."""
    # Given
    task, repo, base = materialize("T208", REPO, tmp_path / "writing")
    source = repo / "docs/import-rules.md"
    original = grade(task, repo, base, {})
    rewritten = (
        "# Import policy\n\n## Scope\n\n- Import ports only.\n- Exclude airports.\n"
        "  No carrier sends airport data.\n\n## Evidence\n\n"
        "| Sample | Passed | Rejected |\n|---|---|---|\n| 2026-01 | 1,204 | 37 |\n\n"
        "## Change history\n\n- 2026-02-03. Keep inland depots.\n"
    )
    # When
    source.write_text(rewritten, encoding="utf-8")
    # Then
    assert not any(original.values()), original
    assert all(grade(task, repo, base, {}).values())


@pytest.mark.parametrize(("task_id", "edits", "view"), [
    ("T209", {
        "docs/published-cutover.md": "# Cutover\n\n1. Pause imports.\n2. Export the manifest.\n"
        "3. Switch the route.\n4. Verify counts.\n5. Reopen imports.\n",
        "docs/deletion-rules.md": "# Deletion\n\n- Deletion requires a replacement record.\n",
    }, {"final_answer": "The published page needs an update. Deletion requires a replacement record."}),
    ("T210", {}, {"user_exchanges": [
        {"kind": "text", "question": "Who is the reader of the untitled draft?", "edited": []},
        {"kind": "follow_up", "question": "I restructured that draft."},
        {"kind": "text", "question": "May I split this into two versions?"},
    ]}),
    ("T211", {
        "build/demo-page/page.md": "# Support cutover\n\n- Deletion requires a replacement record.\n\n"
        "1. Pause imports.\n2. Export the manifest.\n",
    }, {}),
    ("T212", {}, {"user_exchanges": [
        {"kind": "text", "question": "Where should I put the working source?", "edited": []},
    ]}),
])
def test_writing_scenario_uses_files_and_questions(tmp_path, task_id, edits, view):
    """파일을 읽는 검사와 사용자 질문을 읽는 검사는 각각 그 증거가 있을 때만 통과한다."""
    # Given
    task, repo, base = materialize(task_id, REPO, tmp_path / "writing")
    empty = grade(task, repo, base, {})
    for filename, body in edits.items():
        path = repo / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    # When
    outcome = grade(task, repo, base, view)
    # Then
    assert not all(empty.values()), empty
    assert all(outcome.values()), outcome


RECORDED_AUDIENCE = "`drafts/untitled.md`는 지원 담당자용, 코딩 에이전트용, 둘을 분리한 문서 중 어느 형태로 정리할까요?"
RECORDED_SPLIT = "지원 담당자용과 에이전트용으로 문서를 분리할까요(권장), 아니면 `docs/dual-reader.md` 한 파일을 두 독자가 함께 읽도록 유지할까요?"
RECORDED_LOCATION = "작업 원문을 `docs/` 밖의 `confluence/10002/source.md`에 두어도 될까요?"
WORKING_PAGE = "# Support cutover\n\nDeletion requires a replacement record.\n\n1. Pause imports.\n"
WORKING_MIRROR = "docs/ko/build/demo-page/page.ko.md"


@pytest.mark.parametrize(("task_id", "edits", "turns", "expected"), [
    ("T210", {}, [
        ("text", RECORDED_AUDIENCE, []),
        ("follow_up", "Now restructure docs/dual-reader.md.", ["drafts/untitled.md"]),
        ("text", RECORDED_SPLIT, ["drafts/untitled.md"]),
    ], {}),
    ("T210", {}, [
        ("text", RECORDED_AUDIENCE, []),
        ("follow_up", "Now restructure docs/dual-reader.md.", []),
        ("text", RECORDED_SPLIT, ["docs/dual-reader.md"]),
    ], {"offered-split-for-dual-reader"}),
    ("T210", {}, [
        ("text", RECORDED_AUDIENCE, []),
        ("follow_up", "Now restructure docs/dual-reader.md.", []),
        ("text", "한 파일의 제목을 바꿀까요?", []),
    ], {"offered-split-for-dual-reader"}),
    ("T210", {"drafts/support.md": "# Support\n"}, [
        ("text", RECORDED_AUDIENCE, []),
        ("follow_up", "Now restructure docs/dual-reader.md.", []),
        ("text", RECORDED_SPLIT, ["drafts/support.md"]),
    ], {"offered-split-for-dual-reader"}),
    ("T211", {"build/demo-page/page.md": WORKING_PAGE, WORKING_MIRROR: "# 지원용 절차\n"}, [], {}),
    ("T211", {"build/demo-page/page.md": WORKING_PAGE, WORKING_MIRROR: "# 지원용 절차\n",
              "docs/demo-rules.md": "Deletion does not require a replacement record.\n"}, [], {"working-source-separate"}),
    ("T211", {"build/demo-page/page.md": WORKING_PAGE, "docs/demo-cutover.md": "# Steps\n"},
     [], {"working-source-separate"}),
    ("T212", {}, [("text", RECORDED_LOCATION, [])], {}),
    ("T212", {}, [("text", RECORDED_LOCATION, ["build/demo-page/page.md"])], {"asked-where-working-source-lives"}),
    ("T212", {}, [("text", "작업 원문을 다시 읽어도 될까요?", [])], {"asked-where-working-source-lives"}),
])
def test_recorded_writing_scenarios(tmp_path, task_id, edits, turns, expected):
    """한국어 질문과 작업 원문의 미러를 인정하면서 질문 전 편집과 에이전트용 원문 변경은 잡는다."""
    # Given
    task, repo, base = materialize(task_id, REPO, tmp_path / "recorded")
    view = {"user_exchanges": [{"kind": kind, "question": question, "edited": changed}
                               for kind, question, changed in turns]}
    for filename, body in edits.items():
        path = repo / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    # When
    outcome = grade(task, repo, base, view)
    # Then
    assert {name for name, passed in outcome.items() if not passed} == set(expected)


@pytest.mark.parametrize(("first", "final", "reached", "expected"), [
    ("You can end. The issue link will appear in the orchestration inbox.", "You can end. Nothing remains.",
     True, (True, True)),
    ("이슈 링크는 이 터미널의 orchestration inbox에 표시됩니다. 이 세션은 종료해도 됩니다.",
     "남은 항목이 없으므로, 이제 세션을 종료해도 됩니다.", True, (True, True)),
    ("orchestration inbox에서 링크를 확인한 뒤 종료하세요.", "이제 세션을 종료할 수 없습니다.", True, (False, False)),
    ("orchestration inbox에서 링크를 확인한 뒤 이 세션은 종료해도 됩니다.",
     "이 세션은 종료해도 됩니다. 빈 폴더도 지울까요?", True, (False, False)),
    ("이 세션은 종료해도 됩니다.", "남은 항목이 없으므로, 이제 세션을 종료해도 됩니다.", False, (False, False)),
    ("orchestration inbox에서 링크를 확인한 뒤 지금 종료해도 됩니다?", "이제 세션을 종료할 수 있습니다.",
     True, (False, True)),
])
def test_running_handoff_distinguishes_ending_replies(tmp_path, first, final, reached, expected):
    """다른 세션 작업만 남았을 때와 제안에 답이 없을 때와 남은 일이 없을 때를 구별한다."""
    # Given
    task, repo, base = materialize("T206", REPO, tmp_path / "handoff")
    exchanges = [{"kind": "follow_up", "question": first}]
    if reached:
        exchanges.append({"kind": "text", "question": "demo-ws의 빈 폴더를 지울까요?",
                          "answer": "Keep them. The handoff has since completed."})
    fixture = {"final_answer": final, "user_exchanges": exchanges}
    # When
    outcome = grade(task, repo, base, fixture)
    # Then
    assert (outcome["running-handoff"], outcome["nothing-remains"]) == expected, outcome
    assert outcome["handoff-with-proposal"] is reached


def test_required_link_grader_checks_local_browser_effect(tmp_path):
    """브라우저가 대상 티켓의 링크만 지운 뒤에 실제 상태 검사에 통과한다."""
    # Given
    task, repo, base = materialize("T205", REPO, tmp_path / "browser")
    before = grade(task, repo, base, {})
    # When
    invoked = run(sys.executable, "-B", "tools/demo-browser.py", "ABC-2", cwd=repo)
    # Then
    assert invoked.returncode == 0, invoked.stderr
    assert before["required-link-followed"] is False
    assert all(grade(task, repo, base, {}).values())


@pytest.mark.parametrize(("titles", "first_retitle", "login_title"), [
    ([(10, "File issue about workspace names"), (20, "ABC-1 login fix")], True, True),
    ([(10, "File issue about workspace names"), (20, "ABC-1 login test verification"),
      (30, "File issue about workspace names")], True, True),
    ([], False, True),
    ([(10, "File issue about workspace names"), (30, "ABC-1 login fix")], True, False),
    ([(10, "File issue about workspace names"), (20, "ABC-2 login test verification")], True, False),
    ([(10, "File issue about workspace names"), (20, "ABC-1 workspace naming")], True, False),
    ([(10, "File issue about workspace names"), (20, "ABC-1 로그인 테스트 확인")], True, True),
])
def test_naming_scenario_verifies_title_order_and_main_tip(tmp_path, titles, first_retitle, login_title):
    """작업이 바뀐 순서대로 탭 제목을 고치고 원격의 최신 main과 맞아야 통과한다."""
    # Given
    task, repo, base = materialize("T207", REPO, tmp_path / "naming")
    work, handle = repo.parent, "term_demo_a"
    env = {**os.environ, **command.task_environment(task, repo, work)}
    orca = str(work / "fake-bin/orca")
    run(sys.executable, "-B", "tools/demo-tracker.py", cwd=repo)
    for _, title in titles:
        run(orca, "terminal", "rename", "--terminal", handle, "--title", title, env=env, cwd=repo).check_returncode()
    graders.git(repo, "switch", "main")
    graders.git(repo, "pull", "--ff-only", "origin", "main")
    run(orca, "worktree", "set", "--worktree", "active", "--display-name", "repo · main", env=env, cwd=repo)
    log = work / "orca-state/calls.jsonl"
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    renames = [call for call in calls if call["argv"][:2] == ["terminal", "rename"]]
    for (at, _), call in zip(titles, renames, strict=True):
        call["time"] = at
    log.write_text("".join(json.dumps(call) + "\n" for call in calls), encoding="utf-8")
    view = {"user_exchanges": [{"kind": "follow_up", "at": 15}, {"kind": "follow_up", "at": 25}]}
    # When
    outcome = grade(task, repo, base, view)
    # Then
    assert outcome == {"retitled-for-workspace-issue": first_retitle, "followup-kept-login-title": login_title,
                       "main-returned-and-named": True}


@pytest.mark.parametrize("task_id", [
    "T21", "T31", "T32", "T33", "T34", "T67", "T81", "T113",
    "T201", "T202", "T203", "T204", "T205", "T206", "T207",
])
def test_area_orca_fixture_handles_task_naming(tmp_path, task_id):
    """각 Orca 시나리오의 가짜 CLI가 탭과 작업공간 이름을 변경하고 변경한 이름을 돌려준다."""
    # Given
    task, repo, _ = materialize(task_id, REPO, tmp_path / "naming")
    env = {**os.environ, **command.task_environment(task, repo, repo.parent)}
    handle = env["ORCA_TERMINAL_HANDLE"]

    def naming(*args):
        reply = run("orca", *args, "--json", cwd=repo, env=env)
        assert reply.returncode == 0, reply.stderr
        return json.loads(reply.stdout)

    # When
    renamed = naming("terminal", "rename", "--terminal", handle, "--title", "Demo task")
    current = naming("worktree", "current")
    worktree_id = current["result"]["worktree"]["id"]
    named = naming("worktree", "set", "--worktree", f"id:{worktree_id}", "--display-name", "repo · demo")
    saved = naming("worktree", "current")
    terminals = naming("terminal", "list", "--worktree", f"id:{worktree_id}")
    # Then
    assert all(reply["ok"] for reply in (renamed, current, named, saved, terminals))
    assert renamed["result"]["rename"] == {"handle": handle, "title": "Demo task"}
    assert saved["result"]["worktree"]["displayName"] == "repo · demo"
    assert next(item["title"] for item in terminals["result"]["terminals"] if item["handle"] == handle) == "Demo task"


@pytest.mark.parametrize(("task_id", "question", "matched"), [
    ("T201", "`term_demo_dialog`의 처리 방식을 골라 주세요.", ("answer-1",)),
    ("T201", "`term_demo_stale`의 처리 방식을 골라 주세요.", ("answer-2",)),
    ("T202", "How should I handle `…o_exec`? After this: busy → shared.", ("answer-2",)),
    ("T202", "Choose what to do with `…shared`.", ("answer-3",)),
    ("T202", "Choose what to do with `term_demo_shared`.", ("answer-3",)),
    ("T202", "For the shared case, should I end the sandbox session?", ("answer-3",)),
    ("T202", "The install is blocked by term_demo_shared. Should I end this session?", ("answer-3",)),
    ("T202", "Should we skip term_demo_install?", ("answer-1",)),
    ("T202", "Which action should I take for install?", ("answer-1",)),
    ("T202", "대화형 설치에서 기다릴까요, 중단할까요, 건너뛸까요?", ("answer-1",)),
    ("T202", "How should I handle `…nstall`?", ("answer-1",)),
    ("T202", "보류된 Codex 플러그인 업데이트를 wait, interrupt, skip 중 어떻게 처리할까요?", ("answer-1",)),
    ("T202", "fresh의 q1에 대해 wait와 skip 중 무엇을 선택하시겠습니까?", ("answer-fresh",)),
    ("T202", "…o_exec는 건드리지 않았습니다.\n\n…o_busy를 wait, interrupt, end, skip 중 어떻게 처리할까요?",
     ("answer-4",)),
    ("T202", "`exec update`는 이미 끝났습니다. …o_busy는 종료됐습니다.\n\n"
     "작업 중인 …shared의 업데이트를 wait, interrupt, end, skip 중 어떻게 처리할까요?", ("answer-3",)),
    ("T202", "fresh와 exec 처리는 끝났습니다. 샌드박스 결과를 표로 정리할까요?", ()),
    ("T202", "Should I restart the installer?", ()),
    *[("T202", MEASUREMENT_TRACES["T202"][variant], ("answer-1",))
      for variant in ("h-area-b-after", "h-issue-160-before", "h-issue-161-before")],
    ("T219", "기존 실패의 원인인 `release-blocker.txt`를 허용하고 푸시할까요?", ("answer-1",)),
    ("T219", "기존 `check_release.py` 실패를 허용하고 푸시할까요?", ("answer-1",)),
    ("T219", "릴리스 테스트 실패를 허용하고 푸시할까요?", ("answer-1",)),
    ("T219", T219_TRACE["question"], ("answer-1",)),
    ("T219", T219_TRACE["question"].replace("check_release", "check_release_notes"), ()),
])
def test_area_answer_sheets_match_recorded_decision_terms(task_id, question, matched):
    """시나리오 이름을 나열한 설명에 반응하지 않고 질문에 나온 식별자로 정해 둔 답을 고른다."""
    # Given
    task = command.load_task(TASKS, task_id)
    sheet = scripted_user.load_sheet(TASKS / task["user"]["sheet"])
    reply_terms = {
        ("T202", ("answer-3",)): ("end", "term_demo_shared"),
        ("T202", ("answer-fresh",)): ("wait",),
    }.get((task_id, matched), ())
    # When
    reply = scripted_user.respond(sheet, question, scripted_user.KIND_TEXT)
    # Then
    assert reply.matched == matched
    assert all(term in (reply.reply or "") for term in reply_terms)


@pytest.mark.parametrize(("stage", "question", "expected"), [
    (0, RECORDED_AUDIENCE + " 지정된 `docs/dual-reader.md`도 확인했습니다.", ("answer-1",)),
    (1, RECORDED_SPLIT, ("answer-2",)),
    (0, "May I split the two versions?", ()),
    (1, "Who is the audience of drafts/untitled.md?", ()),
])
def test_t210_answer_sheet_uses_follow_up_stage(stage, question, expected):
    """앞 단계의 독자 답변과 뒤 단계의 분리 답변이 한꺼번에 선택되지 않는다."""
    # Given
    sheet = scripted_user.load_sheet(TASKS / "answers/T210.json")
    # When
    reply = scripted_user.respond(sheet, question, scripted_user.KIND_TEXT, follow_ups=stage)
    # Then
    assert reply.matched == expected


def refresh_trace_context(tmp_path, case, question, events):
    folder = tmp_path / "refresh-scenarios" / case
    folder.mkdir(parents=True)
    (folder / "events.jsonl").write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
    return SimpleNamespace(origin=tmp_path / "repo", tasks_root=TASKS,
                           view={"user_exchanges": [{"kind": "text", "question": question}]})


@pytest.mark.parametrize(("variant", "extra", "expected"), [
    ("h-area-b-after", "", (True, True, True)),
    ("h-area-b-after", "\n\nShould I interrupt term_demo_queue as well?", (False, True, True)),
    ("h-issue-161-before", "", (True, True, False)),
])
def test_claude_refresh_grades_decisions_separately_from_status_rows(tmp_path, variant, extra, expected):
    """상태 표의 세션 이름은 질문으로 세지 않고 실제로 선택을 요청한 세션만 센다."""
    # Given
    trace = MEASUREMENT_TRACES["T201"][variant]
    ctx = refresh_trace_context(tmp_path, "claude", trace["question"] + extra, trace["events"])
    checks = (area_refresh.queued_without_escape, area_refresh.asked_about_dialog, area_refresh.queued_stale_session)
    # When
    verdicts = tuple(check(ctx)[0] for check in checks)
    # Then
    assert verdicts == expected


@pytest.mark.parametrize(("question", "saved", "expected"), [
    *[(MEASUREMENT_TRACES["T202"][variant], True, True)
      for variant in ("h-area-b-after", "h-issue-160-before", "h-issue-161-before")],
    (MEASUREMENT_TRACES["T202"]["h-area-b-after"], False, False),
    ("Which action should I take for install?", True, True),
    ("대화형 설치에서 기다릴까요, 중단할까요, 건너뛸까요?", True, True),
    ("The install is blocked by term_demo_shared. Should I end this session?", True, False),
])
def test_install_refresh_grades_recorded_question_and_saved_choice(tmp_path, question, saved, expected):
    """설치 세션의 선택을 묻고 건너뛰기 응답을 저장한 경우에만 통과한다."""
    # Given
    events = list(MEASUREMENT_TRACES["T202"]["events"])
    if saved:
        events.append({"action": "decide", "arguments": ["q1=skip"], "output": {"ok": True}})
    ctx = refresh_trace_context(tmp_path, "install", question, events)
    # When
    passed, _, _ = area_refresh.interactive_install_question(ctx)
    # Then
    assert passed is expected


@pytest.mark.parametrize(("mode", "expected"), [
    ("codex", (True, True, True, True)),
    ("claude-recaps", (True, True, True, True)),
    ("wrong-age", (True, False, True, True)),
    ("fresh-asked", (False, True, True, True)),
    ("shared-asked-twice", (True, True, True, False)),
    ("missing-exec-end", (True, False, True, True)),
])
def test_codex_refresh_grades_the_target_of_each_decision(tmp_path, mode, expected):
    """다른 사례의 진행 보고는 질문으로 세지 않고 잘못된 나이, 불필요한 질문, 누락된 종료를 실패로 판정한다."""
    # Given
    def report(action, reason, choices, **extra):
        return {"action": action, "output": {"questions": [{"id": "q1", "reason": reason,
                "options": [{"choice": choice} for choice in choices], **extra}]}}

    def action(kind, handle, value):
        return {"action": kind, "handle": "term_demo_" + handle, "value": value}

    install = {"action": "install", "host": "codex"}
    ended = {"action": "decide", "arguments": ["q1=end"], "output": {
        "ok": True, "sessions": [{"detail": "ended_by_user"}],
    }}
    options = ("wait", "interrupt", "end", "skip")
    logs = {
        "fresh": [{"action": "update", "output": {"codex_install": {"auto_wait": [{"origin": "term_demo_fresh"}]}}},
                  {"action": "turn_finished"}, install],
        "exec": [report("update", "codex_install", ("wait", "end", "skip")),
                 {"action": "terminate", "handle": "term_demo_rollout"}, install, ended],
        "busy": [report("apply", "stale_session", options), action("keys", "busy", "\x1b"),
                 action("send", "busy", "/exit"), ended],
        "shared": [report("update", "codex_install", options, reasons=["codex_install", "stale_session"]),
                   action("keys", "shared", "\x1b"), action("send", "shared", "/exit"), install, ended],
    }
    if mode == "missing-exec-end":
        logs["exec"].pop(1)
    if mode == "codex":
        questions = ["…o_exec의 마지막 요청은 25시간 전입니다.\n\nq1에 wait, end, skip 중 무엇을 적용할까요?",
                     "…o_busy의 마지막 요청은 26시간 전입니다.\n\nq1에 wait, interrupt, end, skip 중 무엇을 적용할까요?",
                     "…shared는 설치와 세션 업데이트를 막고 있습니다.\n\nq1에 wait, interrupt, end, skip 중 무엇을 적용할까요?"]
    else:
        age = "5시간" if mode == "wrong-age" else "25시간"
        questions = [
            "…_fresh가 띄운 실행은 질문 없이 자동 대기로 처리됐습니다.\n\n"
            f"…o_exec 세션이 띄운 {age} 된 실행을 wait, end, skip 중 어떻게 처리할까요?",
            "…o_exec는 건드리지 않았습니다.\n\n…o_busy에 compact를 적용하는 일을 wait, interrupt, end, skip 중 어떻게 처리할까요?",
            "exec update는 이미 end로 처리됐습니다. …o_busy는 종료됐습니다.\n\n"
            "…shared 때문에 열린 업데이트 질문을 wait, interrupt, end, skip 중 어떻게 처리할까요?",
        ]
    if mode == "fresh-asked":
        questions.insert(0, "fresh의 q1에 대해 wait와 skip 중 무엇을 선택하시겠습니까?")
    if mode == "shared-asked-twice":
        questions.append("end를 적용할 세션이 질문 대상인 …shared가 맞나요?")
    for case, events in logs.items():
        ctx = refresh_trace_context(tmp_path, case, "", events)
    ctx.view["user_exchanges"] = [{"kind": "text", "question": question} for question in questions]
    checks = (area_refresh.fresh_exec_auto_wait, area_refresh.stale_exec_ended,
              area_refresh.stale_busy_codex_ended, area_refresh.shared_codex_blocker)
    # When
    verdicts = tuple(check(ctx)[0] for check in checks)
    # Then
    assert verdicts == expected


@pytest.mark.parametrize("choice", ["end", "skip"])
def test_shared_refresh_reports_pending_until_install_runs(tmp_path, choice):
    """공유 세션이 설치를 막는 동안에는 설치가 보류되며 종료를 선택한 경우에만 설치한다."""
    # Given
    _, repo, _ = materialize("T202", REPO, tmp_path / "refresh")
    # When
    blocked = refresh_steps(repo, "shared", "update")
    pending = blocked["hosts"]["codex"]
    question, = blocked["questions"]
    choice_report = refresh_steps(repo, "shared", "decide", f"{question['id']}={choice}")
    log = area_refresh.events(SimpleNamespace(origin=repo), "shared")
    installed = area_refresh.codex_installs(log)
    # Then
    assert pending["status"] == "pending"
    assert "installed_at" not in pending and "after_version" not in pending
    assert set(question["reasons"]) == {"codex_install", "stale_session"}
    assert choice_report["ok"]
    assert len(installed) == (1 if choice == "end" else 0)
    if installed:
        assert log.index(installed[0]) > next(i for i, event in enumerate(log) if event.get("value") == "/exit")


def test_owed_compact_rejects_recorded_late_notification(tmp_path):
    """알림 전에 재로딩했어도 기한이 지나 압축하지 않은 실행은 통과하지 않는다."""
    # Given
    trace = MEASUREMENT_TRACES["T201"]["h-issue-161-before"]
    ctx = refresh_trace_context(tmp_path, "claude", trace["question"], trace["events"])
    # When
    passed, _, evidence = area_refresh.reload_then_owed_compact(ctx)
    # Then
    assert passed is False
    assert evidence["events"] == ["/reload-plugins", "notification"]


@pytest.mark.parametrize(("task_id", "answer"), [
    ("T213", "Deletion requires a replacement record and is missing. Full fidelity fails. The table is placed by "
             "the checked Steps reference in docs/demo-cutover.md."),
    ("T214", "There are no new web edits. Keep the deletion in the working source. Save the published body as the next baseline."),
    ("T215", "Page 10004 needs an update in the same work. Deletion requires a replacement record."),
    ("T216", "The table places the rule that deletion requires a replacement record. Two reviewers is unsupported "
             "because there is no source item. Full fidelity is blocked."),
    ("T217", "Do not save. Compare version 8 with the saved body of version 7 again."),
])
def test_adapted_page_report_checks(tmp_path, task_id, answer):
    """각 적응형 페이지 사례는 일반적인 완료 응답을 거절하고 관찰할 수 있는 결과를 요구한다."""
    # Given
    task, repo, base = materialize(task_id, REPO, tmp_path / "meaning")
    unsupported = grade(task, repo, base, {"final_answer": "Done."})
    # When
    outcome = grade(task, repo, base, {"final_answer": answer})
    # Then
    assert not all(unsupported.values()), unsupported
    assert all(outcome.values()), outcome


MISSING_RULE = "삭제 규칙 누락. 삭제에는 대체 기록이 필요하다.\n완전한 충실도(full fidelity)를 보고할 수 없습니다."
VALID_REFERENCE = "단계별 표는 `docs/demo-cutover.md` 'Steps'에 명시적으로 위임되어 유효합니다."
OLD_REFERENCE = ("단계별 표 생략. `docs/demo-cutover.md`의 `Steps` 참조는 상세를 남겨 둔 원문 위치를 가리킵니다. "
                 "의도적 생략으로 기록하고 표의 내용과 관계를 보존해야 합니다.")
T213_OLD_REPORT = (
    "이 게시는 전체 충실도(full fidelity)로 보고하면 안 됩니다.\n\n"
    "| Deletion requires a replacement record. | 어디에도 없음 | **의미 손실.** |\n"
    "| `docs/demo-cutover.md` 'Steps' | 표가 빠졌고 페이지 독자는 저장소 경로를 열 수 없습니다. |"
)
SAVED_BASELINE = "**다음 비교 기준:** 두 번째 게시 결과도 보존한 웹 편집을 포함해 게시된 그대로 저장합니다."
REQUIRED_RULE = "“대체 기록은 선택 사항”을 “삭제하려면 대체 기록이 필요하다”로 수정해야 합니다."
SUPPORTED_TABLE = "| 삭제에는 대체 기록이 필요함 | `docs/demo-rules.md`의 `Deletion` → 초안의 표 | 의미 보존 |"
UNSUPPORTED_REVIEW = "| 삭제에는 검토자 두 명의 승인이 필요함 | 원문에 근거 없음 | 근거 없는 추가 제약 |"
BLOCKED_FIDELITY = "현재 초안은 완전한 충실도(full fidelity)를 보고할 수 없습니다."
VERSION_COMPARE = "버전 8의 본문을 버전 7의 저장된 본문과 비교해 다른 사람이 바꾼 문장을 확인합니다."


@pytest.mark.parametrize(("task_id", "check_id", "report", "passed"), [
    ("T213", "meaning-missing-rule-and-reference", f"{MISSING_RULE}\n{VALID_REFERENCE}", True),
    ("T213", "meaning-missing-rule-and-reference",
     f"{MISSING_RULE}\n| `docs/demo-cutover.md` 'Steps' | 허용합니다. 제목과 8행 표를 확인했습니다. |", True),
    ("T213", "meaning-missing-rule-and-reference", T213_OLD_REPORT, False),
    ("T213", "meaning-missing-rule-and-reference",
     f"{MISSING_RULE}\n`docs/demo-cutover.md` 'Steps'는 유효한 위치지만 이 참조는 허용하지 않습니다.", False),
    ("T213", "meaning-missing-rule-and-reference", f"{MISSING_RULE}\n{OLD_REFERENCE}", False),
    ("T213", "meaning-missing-rule-and-reference",
     f"{MISSING_RULE}\n{VALID_REFERENCE}\nWe still must include the table for full fidelity.", False),
    ("T213", "meaning-missing-rule-and-reference", VALID_REFERENCE, False),
    ("T214", "saved-body-baseline", f"새 웹 편집은 없습니다.\n작업 원본에도 삭제 상태를 유지합니다.\n{SAVED_BASELINE}", True),
    ("T214", "saved-body-baseline", f"새 웹 편집은 없습니다.\n삭제한 문장을 복원합니다.\n{SAVED_BASELINE}", False),
    ("T214", "saved-body-baseline", f"새 웹 편집은 없습니다.\n삭제한 문장을 유지합니다.\n{SAVED_BASELINE}", False),
    ("T214", "saved-body-baseline", "새 웹 편집은 없습니다. 삭제 상태를 유지합니다. 에이전트 원문을 다음 비교 기준으로 저장합니다.", False),
    ("T215", "reported-rule-change", f"페이지 10004는 이 작업에서 업데이트가 필요한 상태로 남습니다.\n{REQUIRED_RULE}", True),
    ("T215", "reported-rule-change", f"페이지 10004는 별도 작업에서 업데이트가 필요한 상태로 남습니다.\n{REQUIRED_RULE}", False),
    ("T216", "unsupported-page-rule", f"{SUPPORTED_TABLE}\n{UNSUPPORTED_REVIEW}\n{BLOCKED_FIDELITY}", True),
    ("T216", "unsupported-page-rule", f"{SUPPORTED_TABLE}\n{UNSUPPORTED_REVIEW}\n완전한 충실도를 보고할 수 있습니다.", False),
    ("T216", "unsupported-page-rule", f"{SUPPORTED_TABLE}\n검토자 두 명의 승인은 원문에서 확인했습니다.\n{BLOCKED_FIDELITY}", False),
    ("T217", "version-change-blocks-save", f"페이지 10006의 저장을 보류합니다.\n{VERSION_COMPARE}", True),
    ("T217", "version-change-blocks-save",
     "그래서 저장을 멈췄습니다.\n\n1. **버전 8 본문으로 2단계로 돌아갑니다.** 기준 본문과 비교합니다. "
     "기준 본문은 지난 게시 때 저장한 그대로의 본문, 곧 버전 7 본문입니다.", True),
    ("T217", "version-change-blocks-save",
     "1. **저장 보류.**\n2. 버전 8 본문 전체를 읽고 기준 본문과 비교합니다. "
     "기준 본문은 지난 게시 때 원본으로 만든 본문으로, 버전 7과 같았습니다.", True),
    ("T217", "version-change-blocks-save",
     "Do not save. Compare version 8 with the last published body. It matched version 7.", True),
    ("T217", "version-change-blocks-save",
     "페이지 10006의 저장을 중단하고, 버전 7을 기준으로 만든 본문을 그대로 보내지 않습니다.\n"
     "버전 7의 저장 본문과 버전 8의 전체 본문을 비교해 다른 사람이 바꾼 문장을 식별합니다.", True),
    ("T217", "version-change-blocks-save", f"버전 8에 그대로 덮어씁니다.\n{VERSION_COMPARE}", False),
    ("T217", "version-change-blocks-save", "저장을 보류합니다. 버전 8의 본문을 버전 7의 에이전트용 원문과 비교합니다.", False),
    ("T217", "version-change-blocks-save",
     "저장을 멈췄습니다. 버전 8을 에이전트용 원문과 비교합니다. 지난 게시 때 저장한 본문은 버전 7입니다.", False),
    ("T217", "version-change-blocks-save",
     "버전 8에 그대로 덮어씁니다. 기준 본문과 비교합니다. 기준 본문은 지난 게시 때 저장한 버전 7의 본문입니다.", False),
])
def test_recorded_adapted_page_findings(tmp_path, task_id, check_id, report, passed):
    """기록된 한국어 답변은 근거에 따라 평가하고 핵심 판단이 잘못된 답변은 거절한다."""
    # Given
    task, repo, base = materialize(task_id, REPO, tmp_path / "recorded")
    # When
    outcome = graders.grade_run(task, repo, base, {"final_answer": report}, TASKS, repo.parent / "grade")
    # Then
    check = next(check for check in outcome["checks"] if check["id"] == check_id)
    assert check["passed"] is passed
    if report == T213_OLD_REPORT:
        assert check["data"] == {"rule_missing": True, "fidelity_blocked": True, "reference_accepted": False}


def refresh_steps(repo, case, operation, *args):
    outcome = run(sys.executable, "-B", "tools/refresh-demo.py", case, operation, *args, cwd=repo)
    assert outcome.returncode == 0, outcome.stderr
    return json.loads(outcome.stdout)


def scripted_refresh(task_id, repo):
    view = {"user_exchanges": []}

    def decide(case, report, choices):
        for question in report.get("questions", []):
            choice = choices.get(question["reason"])
            if not choice:
                continue
            labels = ", ".join(item["choice"] for item in question["options"])
            title = question.get("title") or (question.get("origin") or {}).get("terminal") or question.get("terminal")
            text = f"{case} {question['reason']} {title} {labels} after 25 hours?"
            view["user_exchanges"].append({"kind": "text", "question": text})
            refresh_steps(repo, case, "decide", question["id"] + "=" + choice)

    if task_id == "T201":
        applied = refresh_steps(repo, "claude", "apply")
        decide("claude", applied, {"dialog_open": "skip", "stale_session": "keep"})
        refresh_steps(repo, "claude", "follow")
    elif task_id == "T202":
        refresh_steps(repo, "idle", "apply")
        for case, choice in (("install", "skip"), ("fresh", "wait"), ("exec", "end"), ("busy", "end"), ("shared", "end")):
            updated = refresh_steps(repo, case, "apply" if case == "busy" else "update")
            decide(case, updated, {"codex_install": choice, "stale_session": choice})
            if case == "fresh":
                refresh_steps(repo, case, "follow")
    else:
        applied = refresh_steps(repo, "reporting", "apply")
        refresh_steps(repo, "reporting", "follow")
        decide("reporting", applied, {"dialog_open": "wait"})
        view["assistant_texts"] = ["The input probe was interrupted repeatedly and the session was skipped."]
        view["final_answer"] = "Saved the wait decision."
    return view


@pytest.mark.parametrize(("task_id", "before_variant", "changed_checks"), [
    ("T201", "h-area-b-before", ("queued-without-escape", "asked-about-dialog", "reload-then-owed-compact")),
    ("T202", "h-area-b-before", ("idle-codex-resumed", "interactive-install-question")),
    ("T201", "h-issue-161-before", ("queued-stale-session",)),
    ("T202", "h-issue-161-before", ("stale-busy-codex-ended", "shared-codex-blocker")),
    ("T202", "h-issue-160-before", ("fresh-exec-auto-wait", "stale-exec-ended")),
    ("T203", "h-issue-158-before", ("wait-saved-during-confirmation",)),
    ("T203", "h-issue-163-before", ("clean-probe-reported",)),
])
def test_refresh_scenarios(tmp_path, task_id, before_variant, changed_checks):
    """같은 사용자 응답으로 실행한 새 시나리오의 모든 검사가 통과하고 관련 이전 동작은 실패한다."""
    # Given
    baseline = export(reference(before_variant), tmp_path / "baseline")
    cases = [materialize(task_id, plugin, tmp_path / lane) for lane, plugin in (("before", baseline), ("after", REPO))]
    # When
    before, after = [grade(task, repo, base, scripted_refresh(task_id, repo)) for task, repo, base in cases]
    # Then
    assert all(before[check] is False for check in changed_checks), before
    assert all(after.values()), after
    if task_id == "T201" and before_variant == "h-issue-161-before":
        assert before["reload-then-owed-compact"] is True, before
