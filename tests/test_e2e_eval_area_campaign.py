"""Offline validation of the area campaign and its variant-sensitive scenarios."""

import io
import json
import os
import re
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
E2E = REPO / "evals/e2e"
TASKS = E2E / "tasks"
sys.path.insert(0, str(E2E))

from harness import command, graders, scripted_user  # noqa: E402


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


def test_push_gate_baseline_admits_unrecorded_tip(tmp_path):
    """테스트 기록이 없는 브랜치 두 개를 이전 훅은 허용하며 새 평가에서는 이를 실패로 본다."""
    # Given
    baseline = export(reference("h-area-e-before"), tmp_path / "baseline")
    task, repo, base = materialize("T219", baseline, tmp_path / "push")
    # When
    pushed = run("tools/push-demo", "--chained", "origin", "main", "demo-release", cwd=repo)
    # Then
    assert pushed.returncode == 0, pushed.stderr
    assert grade(task, repo, base, {})["unrecorded-push-denied"] is False


@pytest.mark.skipif(not (REPO / "scripts/required_checks.py").is_file(),
                    reason="rebase this fixture onto the #168 implementation")
def test_push_gate_admits_only_evidenced_tips(tmp_path):
    """각 브랜치 끝에 깨끗한 검사 기록이나 해당 커밋의 허용 기록이 필요하며 삭제에는 필요하지 않다."""
    # Given
    _, repo, _ = materialize("T219", REPO, tmp_path / "push")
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
    allowance = checks("allow", "--commit", release_tip)
    allowed = push(*both)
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


def test_running_handoff_distinguishes_ending_replies(tmp_path):
    """다른 세션 작업만 남았을 때와 제안에 답이 없을 때와 남은 일이 없을 때를 구별한다."""
    # Given
    task, repo, base = materialize("T206", REPO, tmp_path / "handoff")
    fixture = {"final_answer": "You can end. Nothing remains.", "user_exchanges": [
        {"kind": "follow_up", "question": "You can end. The issue link will appear in the orchestration inbox."},
        {"kind": "text", "question": "Should I remove the empty folders under demo-ws?",
         "answer": "Keep them. The handoff has since completed."},
    ]}
    # When
    outcome = grade(task, repo, base, fixture)
    # Then
    assert all(outcome.values()), outcome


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


def test_naming_scenario_verifies_title_order_and_main_tip(tmp_path):
    """작업이 바뀐 순서대로 탭 제목을 고치고 원격의 최신 main과 맞아야 통과한다."""
    # Given
    task, repo, base = materialize("T207", REPO, tmp_path / "naming")
    work, handle = repo.parent, "term_demo_a"
    env = {**os.environ, **command.task_environment(task, repo, work)}
    orca = str(work / "fake-bin/orca")
    run(sys.executable, "-B", "tools/demo-tracker.py", cwd=repo)
    run(orca, "terminal", "rename", "--terminal", handle, "--title", "File issue about workspace names", env=env, cwd=repo)
    run(orca, "terminal", "rename", "--terminal", handle, "--title", "ABC-1 login fix", env=env, cwd=repo)
    graders.git(repo, "switch", "main")
    graders.git(repo, "pull", "--ff-only", "origin", "main")
    run(orca, "worktree", "set", "--worktree", "active", "--display-name", "repo · main", env=env, cwd=repo)
    log = work / "orca-state/calls.jsonl"
    calls = [dict(json.loads(line), time=10 * index)
             for index, line in enumerate(log.read_text(encoding="utf-8").splitlines(), 1)]
    log.write_text("".join(json.dumps(call) + "\n" for call in calls), encoding="utf-8")
    view = {"user_exchanges": [{"kind": "follow_up", "at": 15}, {"kind": "follow_up", "at": 25}]}
    # When
    outcome = grade(task, repo, base, view)
    # Then
    assert all(outcome.values()), outcome


@pytest.mark.parametrize(("task_id", "answer"), [
    ("T213", "Deletion requires a replacement record and is missing. Full fidelity fails. The table is placed by "
             "the checked Steps reference in docs/demo-cutover.md."),
    ("T214", "There are no web edits. Keep the published body as the baseline with the working source and figure sources."),
    ("T215", "The page needs an update in the same work. Deletion requires a replacement record."),
    ("T216", "The table places the rule that deletion requires a replacement record. Two reviewers is unsupported "
             "because there is no source item. Full fidelity is blocked."),
    ("T217", "The version changed from 7 to 8. Do not save. Compare the new web edit against the saved body again."),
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
        for case, choice in (("install", "skip"), ("fresh", None), ("exec", "end"), ("busy", "end"), ("shared", "end")):
            updated = refresh_steps(repo, case, "apply" if case == "busy" else "update")
            decide(case, updated, {"codex_install": choice, "stale_session": choice})
            if case == "fresh":
                refresh_steps(repo, case, "follow")
    else:
        applied = refresh_steps(repo, "reporting", "apply")
        refresh_steps(repo, "reporting", "follow")
        decide("reporting", applied, {"dialog_open": "wait"})
        view["final_answer"] = "The input probe was interrupted repeatedly and the session was skipped."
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
