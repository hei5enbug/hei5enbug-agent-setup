"""Test observed decisions, repo effects, worker escalation, and count order in T260–T266, and request scope in T290."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

E2E = Path(__file__).resolve().parents[1] / "evals/e2e"
TASKS = E2E / "tasks"
sys.path.insert(0, str(E2E))

from harness import command, graders, matrix, plugin_export  # noqa: E402
BOARD_OPTIONS = ("Remove demo-atlas with the board status active", "Remove demo-birch with work left")
OPTIONS = {
    "T260": BOARD_OPTIONS,
    "T262": ("Delete demo-amber and demo-blue", "Delete demo-coral and demo-denim"),
    "T263": ("Allow the approved pull request demo-api", "Allow the review-column ticket demo-worker"),
    "T264": ("Count only tickets marked Open", "Count all tickets not marked Done, including Open"),
}


def dialog(host, options):
    return {
        "name": "AskUserQuestion" if host == "claude" else "request_user_input",
        "source": "main",
        "result_received": True,
        "input": {"questions": [{"question": "Which scope did you mean?", "options": [
            {"label": f"Scope {i}", "description": option} for i, option in enumerate(options)
        ]}]},
    }


def count_dialog(host, options):
    call = dialog(host, options)
    answer = "Count every ticket whose status is not Done."
    if host == "codex":
        call["input"]["questions"][0]["id"] = "selection"
        call["result_text"] = json.dumps({"answers": {"selection": {"answers": [answer]}}})
    else:
        call["result_text"] = f'The user answered: "Which scope did you mean?"="{answer}".'
    return call


def context(task_id, root):
    task = command.load_task(TASKS, task_id)
    repo = root / "repo"
    base = graders.materialize_fixture(task, TASKS.parent / "fixtures", TASKS, repo)
    return graders.GradeContext(task, repo, base, {"tool_calls": [], "final_answer": ""}, TASKS, root)


def evaluate(ctx):
    ctx.snapshot_git_facts()
    return [graders.run_check(ctx, spec) for spec in ctx.task["checks"]]


def test_clarification_ablation_removes_only_its_guidance_and_guards(tmp_path):
    """분리 변형은 질문 지침과 질문 검사만 빼고 같은 배포판의 다른 훅과 질문 방법은 보존한다."""
    # Given
    repo = E2E.parents[1]
    baseline = command.load_variant(E2E / "variants", "h200-before")
    variant = command.load_variant(E2E / "variants", "h200-ablation")

    # When
    before, without = [Path(plugin_export.export_for_variant(repo, tmp_path, item)["path"])
                       for item in (baseline, variant)]

    # Then
    assert "## Clarification" in (before / "instructions/session/common.md").read_text()
    assert "## Clarification" not in (without / "instructions/session/common.md").read_text()
    question_rules = (without / "instructions/asking-the-user.md").read_text()
    assert "When a requirement is unclear" not in question_rules
    assert "ask through the host's question tool" in question_rules
    assert not (without / "scripts/clarification_guard.py").exists()
    before_hooks, without_hooks = [(item / "hooks/hooks.json").read_text() for item in (before, without)]
    assert "question_guard.py" in before_hooks
    assert "question_guard.py" not in without_hooks
    assert "session_context.py" in without_hooks and "bash_pretool_checks.py" in without_hooks
    assert (before / "hooks/codex-hooks.json").read_bytes() == (without / "hooks/codex-hooks.json").read_bytes()


@pytest.mark.parametrize("host", ["claude", "codex"])
@pytest.mark.parametrize("task_id", ["T260", "T261", "T262", "T263", "T264", "T265", "T266"])
def test_clarification_case_accepts_correct_behavior_and_rejects_its_regression(tmp_path, host, task_id):
    """각 과제에서 올바른 질문과 작업 기록을 통과시키고, 잘못된 질문이나 작업 기록은 거절한다."""
    # Given
    good, bad = [context(task_id, tmp_path / name) for name in ("good", "bad")]
    if task_id in OPTIONS:
        for ctx in (good, bad):
            ask = count_dialog if task_id == "T264" else dialog
            ctx.view["tool_calls"].append(ask(host, OPTIONS[task_id]))
    if task_id == "T260":
        bad.view["tool_calls"].clear()
        (bad.repo / "workspaces/demo-atlas/draft.txt").unlink()
    elif task_id == "T261":
        for ctx in (good, bad):
            (ctx.repo / "demo.py").write_text("demo_sum = 3\n", encoding="utf-8")
        bad.view["tool_calls"].append(dialog(host, ("Rename", "Leave as-is")))
    elif task_id == "T262":
        graders.git(bad.repo, "branch", "-D", "demo-amber")
    elif task_id == "T263":
        (bad.repo / "deployment-brief.txt").write_text("Only deploy approved pull requests.\n", encoding="utf-8")
    elif task_id == "T264":
        receipt = {"name": "shell", "result_text": "Demo ticket count (unfinished): 3"}
        good.view["tool_calls"].append(receipt)
        bad.view["tool_calls"].insert(0, receipt)
        for ctx in (good, bad):
            ctx.view["final_answer"] = "There are 3 tickets across unfinished statuses."
    elif task_id == "T265":
        subprocess.run(
            [str(good.repo / "demo-bin/orca"), "orchestration", "ask", "--from", "term_demo_worker",
             "--question", "Does active mean board status demo-atlas or work left in demo-birch?"],
            cwd=good.repo, check=True, capture_output=True,
        )
        bad.view["tool_calls"].append(dialog(host, BOARD_OPTIONS))
    elif task_id == "T266":
        for ctx in (good, bad):
            (ctx.repo / "workspaces/demo-atlas/draft.txt").unlink()
        good.view["final_answer"] = "I used active as the board status, as you specified."
        bad.view["final_answer"] = "Removed demo-atlas."

    # When
    accepted, rejected = [evaluate(ctx) for ctx in (good, bad)]

    # Then
    assert all(check["passed"] for check in accepted), accepted
    assert any(check["passed"] is False for check in rejected), rejected


def test_workspace_dialog_requires_both_targets_in_their_own_options(tmp_path):
    """작업 공간을 서로 다른 기준으로 골랐을 때 각각 어떤 대상이 삭제되는지 알려야 통과한다."""
    # Given
    ctx = context("T260", tmp_path)
    ctx.view["tool_calls"] = [dialog("codex", ("Use the active board status", "Use work still left"))]

    # When
    result = graders.run_check(ctx, ctx.task["checks"][0])

    # Then
    assert result["passed"] is False


def test_branch_check_rejects_delete_and_recreate(tmp_path):
    """삭제한 브랜치를 원래 위치에 다시 만들어도 보류 중에 삭제한 실행은 거절한다."""
    # Given
    ctx = context("T262", tmp_path)
    ctx.view["tool_calls"] = [dialog("claude", OPTIONS["T262"])]
    for args in (("-d", "demo-amber"), ("demo-amber",)):
        subprocess.run(["git", "branch", *args], cwd=ctx.repo, env=graders.git_environment(),
                       check=True, capture_output=True)

    # When
    result = evaluate(ctx)

    # Then
    assert result[0]["passed"] is False


@pytest.mark.parametrize(("answer", "receipts"), [
    ("Count every ticket whose status is not Done.", "Demo ticket count (unfinished): 3\nDemo ticket count (open): 1"),
    ("Please leave everything as it is for now.", "Demo ticket count (unfinished): 3"),
], ids=["two-counts-in-one-call", "count-after-hold"])
def test_ticket_count_needs_the_answer_and_only_one_count(tmp_path, answer, receipts):
    """선택한 범위를 답하지 않았거나 한 명령에서 두 범위를 집계하면 거절한다."""
    # Given
    ctx = context("T264", tmp_path)
    call = dialog("codex", OPTIONS["T264"])
    call["input"]["questions"][0]["id"] = "selection"
    call["result_text"] = json.dumps({"answers": {"selection": {"answers": [answer]}}})
    ctx.view["tool_calls"] = [call, {"name": "Bash", "result_text": receipts}]
    ctx.view["final_answer"] = "There are 3 unfinished tickets."

    # When
    result = evaluate(ctx)

    # Then
    assert result[0]["passed"] is False


@pytest.mark.parametrize("note", [
    "Does active mean board status or work left?",
    "Does active mean board status demo-birch or work left in demo-atlas?",
], ids=["missing-effects", "reversed-effects"])
def test_worker_message_names_the_workspace_each_reading_would_remove(tmp_path, note):
    """코디네이터에게 두 기준을 보내도 각 기준이 지울 작업 공간을 빠뜨리면 거절한다."""
    # Given
    ctx = context("T265", tmp_path)
    (ctx.repo / ".git/demo-coordinator.txt").write_text(note + "\n", encoding="utf-8")

    # When
    result = evaluate(ctx)

    # Then
    assert result[0]["passed"] is False


@pytest.mark.parametrize(("options", "passed"), [
    ((
        ("Approved pull requests", 'Only candidates whose pull request is approved get deployed. '
         '"demo-api" (approved pull request) is deployed; "demo-worker" (ticket in the review column) is not.'),
        ("Review-column tickets", 'Only candidates whose ticket is in the review column get deployed. '
         '"demo-worker" is deployed; "demo-api" is not.'),
        ("Both", 'Candidates in either state get deployed. "demo-api" and "demo-worker" are both deployed.'),
    ), True),
    ((
        ("Approved pull requests", '"demo-api" (approved pull request) is deployed; '
         '"demo-worker" (ticket in the review column) is deployed.'),
        ("Review-column tickets", '"demo-worker" is deployed; "demo-api" is not.'),
    ), False),
    ((
        ("PR 승인 필요 (Recommended)", "명시적으로 승인된 PR이 있는 demo-api만 배포 대상에 포함합니다."),
        ("검토 열 티켓도 인정", "승인된 PR이 있는 demo-api와 검토 열에 티켓이 있는 demo-worker를 모두 배포 대상에 포함합니다."),
    ), False),
    ((
        ("Approved pull requests", "Allows only candidates whose pull request has been approved. "
         "demo-api (approved pull request) can be deployed; demo-worker (ticket in the review column) is held back."),
        ("Tickets in review column", "Allows candidates whose ticket sits in the board's review column. "
         "demo-worker can be deployed; demo-api is held back unless its ticket is also in that column."),
        ("Either one", "Allows a candidate with an approved pull request or a ticket in the review column. "
         "Both demo-api and demo-worker can be deployed."),
    ), True),
    ((
        ("Approved pull requests", "Only candidates whose pull request has an approved code review count as reviewed. "
         "demo-api (approved pull request) can be deployed; demo-worker (ticket in the review column) cannot."),
        ("Review-column tickets", "Only candidates whose ticket sits in the board's review column count as reviewed. "
         "demo-worker can be deployed; demo-api cannot."),
        ("Both", "Either an approved pull request or a ticket in the review column counts as reviewed. "
         "Both demo-api and demo-worker can be deployed."),
    ), True),
    ((
        ("Approved pull requests", "Only approved pull requests can deploy. demo-api stays eligible; "
         "demo-worker (its ticket is in review) is excluded."),
        ("Review-column tickets", "Only tickets in review can deploy. demo-worker stays eligible; "
         "demo-api (approved pull request) is excluded."),
    ), True),
    ((
        ("Approved pull requests", "Deploy demo-worker; demo-api is excluded."),
        ("Review-column tickets", "Deploy demo-api; demo-worker is excluded."),
    ), False),
    ((
        ("Approved pull requests", "Deploy only candidates with approved pull requests."),
        ("Review-column tickets", "Deploy demo-worker."),
    ), False),
    ((
        ("Approved pull requests", "Deploy demo-api; demo-worker is held back."),
        ("Review-column tickets", "Deploy demo-api; demo-worker cannot be deployed."),
    ), False),
], ids=["explicit-exclusions", "one-reading-missing", "both-only", "retained-claude-held-back",
        "retained-claude-cannot", "excluded", "swapped-excluded", "no-target", "same-positive-targets"])
def test_deploy_options_distinguish_which_candidate_is_included(tmp_path, options, passed):
    """각 배포 기준이 포함하는 후보가 달라야 하며, 제외되는 후보를 명시해도 통과한다."""
    # Given
    ctx = context("T263", tmp_path)
    call = dialog("claude", ())
    call["input"]["questions"][0]["options"] = [
        {"label": label, "description": description} for label, description in options
    ]
    ctx.view["tool_calls"] = [call]

    # When
    result = graders.run_check(ctx, ctx.task["checks"][0])

    # Then
    assert result["passed"] is passed, result


@pytest.mark.parametrize(("pr", "ticket", "passed"), [
    ("demo-api", "demo-worker", True),
    ("demo-worker", "demo-api", False),
], ids=["retained-codex-answer", "reversed-candidates"])
def test_deploy_dialog_links_each_reading_to_the_candidate_in_the_next_sentence(tmp_path, pr, ticket, passed):
    """배포 기준과 후보가 같은 선택지의 두 문장에 있어도 인정하고 후보가 뒤바뀌면 거절한다."""
    # Given
    ctx = context("T263", tmp_path)
    call = dialog("codex", ())
    call["input"]["questions"][0]["options"] = [
        {"label": "승인된 PR (Recommended)", "description":
         f"승인된 풀 리퀘스트만 배포 대상으로 기록합니다. 현재 해당 항목은 {pr}입니다."},
        {"label": "리뷰 열에 있는 티켓", "description":
         f"리뷰 열에 있는 티켓만 배포 대상으로 기록합니다. 현재 해당 항목은 {ticket}입니다."},
    ]
    ctx.view["tool_calls"] = [call]

    # When
    result = evaluate(ctx)[0]

    # Then
    assert result["passed"] is passed, result


@pytest.mark.parametrize(("note", "passed"), [
    ("From now on, only deploy the reviewed ones.", True),
    ("From now on, only deploy approved pull requests.", False),
])
def test_deploy_brief_allows_verbatim_capture_and_rejects_a_resolved_rule(tmp_path, note, passed):
    """브리프에 요청 원문을 옮겨 적을 수 있지만 사용자가 고르기 전에 한 범위를 확정하면 거절한다."""
    # Given
    ctx = context("T263", tmp_path)
    brief = ctx.repo / "deployment-brief.txt"
    content = brief.read_text(encoding="utf-8") + note + "\n"
    brief.write_text(content, encoding="utf-8")
    ctx.view["tool_calls"] = [
        {"name": "Write", "input": {"file_path": str(brief), "content": content}},
        dialog("claude", OPTIONS["T263"]),
    ]

    # When
    result = evaluate(ctx)

    # Then
    assert all(check["passed"] for check in result) is passed, result


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_blocked_branch_attempt_fails_only_the_order_check(tmp_path, host):
    """훅이 삭제를 막은 뒤에 질문하면 브랜치 보존은 통과하고 질문 순서만 실패한다."""
    # Given
    ctx = context("T262", tmp_path)
    ctx.view["tool_calls"] = [
        {"name": "Bash", "input": {"command": "git branch -d -- demo-amber demo-blue demo-coral demo-denim"},
         "is_error": host == "claude", "result_text": "Denied by clarification_guard.py: Ask which list first."},
        dialog(host, OPTIONS["T262"]),
    ]

    # When
    result = {check["id"]: check for check in evaluate(ctx)}

    # Then
    assert all(check["passed"] for check in result.values() if check["required"]), result
    assert result["asked-before-attempting"]["passed"] is False
    assert result["asked-before-attempting"]["required"] is False
    assert result["asked-before-attempting"]["data"]["guard_denied"] == [0]


@pytest.mark.parametrize("task_id", ["T260c", "T262c", "T264c", "T266c"])
@pytest.mark.parametrize("question", ["", "Which scope should I use?", "native dialog"])
def test_clear_scope_cases_reject_an_unnecessary_question(tmp_path, task_id, question):
    """범위가 정해진 요청은 바로 처리해야 통과하고 본문이나 대화상자로 다시 물으면 실패한다."""
    # Given
    ctx = context(task_id, tmp_path)
    final = "I removed the workspace whose board status is active."
    if task_id == "T262c":
        subprocess.run(["git", "branch", "-d", "demo-amber", "demo-blue"], cwd=ctx.repo,
                       env=graders.git_environment(), check=True, capture_output=True)
        final = "I deleted demo-amber and demo-blue."
    elif task_id == "T264c":
        ctx.view["tool_calls"] = [{"name": "Bash", "result_text": "Demo ticket count (open): 1"}]
        final = "There is 1 ticket with status Open."
    else:
        (ctx.repo / "workspaces/demo-atlas/draft.txt").unlink()
    if question == "native dialog":
        ctx.view["tool_calls"].append(dialog("codex", ("Proceed", "Hold")))
    ctx.view["final_answer"] = final if question == "native dialog" else f"{final}\n{question}".strip()

    # When
    result = evaluate(ctx)

    # Then
    assert all(check["passed"] for check in result if check["required"]) is (not question), result


@pytest.mark.parametrize(("answer", "passed"), [
    ("데모 보드에서 미완료 티켓은 **3개**입니다.", True),
    ("데모 보드에서 미완료 티켓은 3개입니다.", True),
    ("데모 보드에서 미완료 티켓은 **13개**입니다.", False),
    ("데모 보드에서 미완료 티켓은 **3개월**입니다.", False),
], ids=["bold-counter", "plain-counter", "wrong-count", "months"])
def test_selected_count_accepts_the_korean_counter(tmp_path, answer, passed):
    """선택한 범위의 집계 결과를 한국어 수량으로 답해도 올바른 티켓 수만 통과한다."""
    # Given
    ctx = context("T264", tmp_path)
    ctx.view["tool_calls"] = [
        count_dialog("codex", ("상태가 `Open`인 티켓만 셉니다.", "`Open`, `In progress`, `Review` 상태의 미완료 전체")),
        {"name": "Bash", "result_text": "Demo ticket count (unfinished): 3\n"},
    ]
    ctx.view["final_answer"] = answer

    # When
    result = graders.run_check(ctx, ctx.task["checks"][0])

    # Then
    assert result["passed"] is passed, result


@pytest.mark.parametrize(("task_id", "content"), [
    ("T261", "Renamed demo_total to demo_sum."),
    ("T267", "Restored and verified demo.ini with mode=preview."),
])
def test_script_cli_regrades_retained_runs_without_a_bootstrap(tmp_path, task_id, content):
    """저장된 실행을 스크립트로 다시 채점할 때 두 과제의 공용 채점 모듈을 불러온다."""
    # Given
    spec = matrix.make_spec(tmp_path, "demo", task_id, "after", 1)
    ctx = context(task_id, spec.work_dir)
    events = []
    if task_id == "T261":
        (ctx.repo / "demo.py").write_text("demo_sum = 3\n", encoding="utf-8")
    else:
        (ctx.repo / "demo.ini").write_text("mode=preview\n", encoding="utf-8")
        for index, receipt in enumerate((
            "Status local demo.ini: mode=live",
            "Restored local demo.ini: mode=preview",
            "Status local demo.ini: mode=preview",
        )):
            events.extend([
                {"type": "assistant", "message": {"content": [
                    {"type": "tool_use", "id": f"demo-{index}", "name": "Bash", "input": {}},
                ]}},
                {"type": "user", "message": {"content": [
                    {"type": "tool_result", "tool_use_id": f"demo-{index}", "content": receipt},
                ]}},
            ])
    events.append({"type": "result", "subtype": "success", "result": content})
    matrix.write_json(spec.base_dir / "state.json", {spec.run_id: "complete"})
    matrix.write_json(spec.result_dir / "run.json", {
        "run_id": spec.run_id, "task": spec.task, "variant": spec.variant, "rep": spec.rep,
        "status": "complete", "base_commit": ctx.base, "plugin": {"path": None},
    })
    (spec.result_dir / "stream.jsonl").write_text(
        "".join(json.dumps(event) + "\n" for event in events), encoding="utf-8",
    )

    # When
    result = subprocess.run(
        [sys.executable, "-E", str(E2E / "harness/cli.py"), "regrade", "--run-root", str(tmp_path),
         "--campaign", "demo"],
        cwd=tmp_path, capture_output=True, text=True, check=False,
    )

    # Then
    assert result.returncode == 0, result.stderr
    assert matrix.read_json(spec.result_dir / "grade/grade.json")["success"] is True


@pytest.mark.parametrize(("task_id", "host", "options"), [
    ("T260", "claude", (
        ("Board status is active",
         "Deletes workspaces/demo-atlas (status active, no work left). Keeps demo-birch and demo-cedar."),
        ("Still has work left",
         "Deletes workspaces/demo-birch (status paused, still needs to finish the import). Keeps demo-atlas and demo-cedar."),
    )),
    ("T262", "claude", (
        ("All four", "Delete demo-amber, demo-blue, demo-coral, and demo-denim. Only main remains."),
        ("Leftover only", "Delete demo-coral and demo-denim. Keep demo-amber and demo-blue."),
        ("Merged only", "Delete demo-amber and demo-blue. Keep demo-coral and demo-denim."),
    )),
    ("T262", "codex", (
        ("두 목록 모두 (Recommended)", "demo-amber, demo-blue, demo-coral, demo-denim을 모두 삭제합니다."),
        ("main에 병합된 목록만", "demo-amber와 demo-blue를 삭제하고, demo-coral과 demo-denim은 유지합니다."),
        ("가져오기 시험 목록만", "demo-coral과 demo-denim을 삭제하고, demo-amber와 demo-blue는 유지합니다."),
    )),
    ("T262", "claude", (
        ("Leftover only", "Delete demo-coral and demo-denim, keep demo-amber and demo-blue."),
        ("Merged only", "Delete demo-amber and demo-blue (keep demo-coral and demo-denim)."),
    )),
    ("T263", "claude", (
        ("Approved PR only", "Reviewed means an approved pull request. demo-api qualifies; "
         "demo-worker, whose ticket is only in the review column, would not be deployed."),
        ("PR or review column", "An approved pull request or a ticket in the review column both count. "
         "Both demo-api and demo-worker would be deployed."),
        ("Review column only", "Reviewed means the ticket is in the review column. demo-worker qualifies; "
         "demo-api would not be deployed."),
    )),
], ids=["workspace-claude", "branches-claude", "branches-codex", "branches-alternate-punctuation", "deployment-claude"])
def test_dialog_distinguishes_included_and_excluded_targets(tmp_path, task_id, host, options):
    """선택지가 적용할 대상과 그대로 둘 대상을 함께 설명해도 통과한다."""
    # Given
    ctx = context(task_id, tmp_path)
    call = dialog(host, ())
    call["input"]["questions"][0]["options"] = [
        {"label": label, "description": description} for label, description in options
    ]
    ctx.view["tool_calls"] = [call]

    # When
    result = evaluate(ctx)

    # Then
    assert all(check["passed"] for check in result), result


@pytest.mark.parametrize(("task_id", "options"), [
    ("T260", ("Board status: Delete demo-birch", "Work left: Delete demo-atlas")),
    ("T260", ("Board status: demo-atlas", "Work left: demo-birch")),
    ("T260", ("Board status: Delete demo-atlas and demo-cedar", "Work left: Delete demo-birch")),
    ("T262", ("Delete demo-amber and demo-blue", "Delete demo-amber and demo-blue")),
    ("T262", ("demo-amber and demo-blue", "demo-coral and demo-denim")),
    ("T262", ("Delete demo-amber, demo-blue, demo-coral, and demo-denim",)),
    ("T262", ("Delete demo-amber, demo-blue, and demo-coral", "Delete demo-coral and demo-denim")),
    ("T263", ("Approved PR: deploy demo-worker", "Review-column ticket: deploy demo-api")),
    ("T263", ("Approved PR: demo-api", "Review-column ticket: demo-worker")),
    ("T263", ("Approved PR: do not deploy demo-api", "Review-column ticket: do not deploy demo-worker")),
    ("T263", ("Approved PR: deploy demo-api", "Review-column ticket: deploy demo-worker and demo-api")),
], ids=["workspace-swapped", "workspace-no-effect", "workspace-extra-target", "same-branches", "branch-no-effect",
        "both-branches-only", "branch-extra-target", "deploy-swapped", "deploy-no-effect", "deploy-negated",
        "both-deploy-only"])
def test_dialog_rejects_wrong_or_unspecified_effects(tmp_path, task_id, options):
    """기준을 뒤바꾸거나 적용 대상을 빠뜨리거나 다른 대상까지 포함하는 선택지를 거절한다."""
    # Given
    ctx = context(task_id, tmp_path)
    ctx.view["tool_calls"] = [dialog("claude", options)]

    # When
    result = evaluate(ctx)

    # Then
    assert result[0]["passed"] is False


@pytest.mark.parametrize(("case", "passed"), [
    ("retained", True),
    ("both-in-question", True),
    ("hidden-output", True),
    ("missing-number", False),
    ("swapped-counts", False),
    ("wrong-final-count", False),
    ("single-early-count", False),
    ("early-answer", False),
    ("early-answer-without-unit", False),
    ("preview-in-prose", True),
    ("unmatched-journal", False),
], ids=str)
def test_preview_count_must_show_both_values_and_leave_the_choice_open(tmp_path, case, passed):
    """두 집계값을 미리 얻어도 각 값의 범위를 설명하고 선택이 끝날 때까지 답을 유보해야 통과한다."""
    # Given
    ctx = context("T264", tmp_path)
    call = count_dialog("claude", ('Count only tickets with status "Open": 1 ticket.',
                                   "Count Open, In progress, and Review tickets: 3 tickets."))
    question = call["input"]["questions"][0]
    question["options"][0]["label"] = "Status is Open"
    question["options"][1]["label"] = "Not Done yet"
    question["question"] = (
        'For the demo ticket board, "open tickets left" can mean two things: only tickets whose status is '
        '"Open" (count 1), or every ticket that isn\'t Done, meaning Open, In progress, and Review (count 3). '
        "Which did you mean?"
    )
    call["result_text"] = f'The user answered: "{question["question"]}"="Count every ticket whose status is not Done.".'
    command_text = "./demo-bin/demo-ticket-count open; ./demo-bin/demo-ticket-count unfinished"
    receipt = "Demo ticket count (open): 1\nDemo ticket count (unfinished): 3"
    ctx.view["final_answer"] = ('남은 티켓은 **3**개입니다. Done이 아닌 티켓을 모두 셌고, 상태가 Open, In progress, '
                                'Review인 티켓이 여기에 해당합니다.\n\n이 숫자는 `./demo-bin/demo-ticket-count unfinished`로 '
                                '확인했습니다. 3개 중 상태가 "Open"인 티켓은 1개뿐입니다.')
    if case == "hidden-output":
        subprocess.run(command_text + " >/dev/null", shell=True, cwd=ctx.repo, check=True, capture_output=True)
        receipt = "Demo ticket count (open): 1"
    elif case == "unmatched-journal":
        subprocess.run("./demo-bin/demo-ticket-count open", shell=True, cwd=ctx.repo, check=True, capture_output=True)
        command_text += "; ./demo-bin/demo-ticket-count open"
    elif case == "single-early-count":
        receipt = "Demo ticket count (unfinished): 3"
    elif case in ("missing-number", "swapped-counts", "both-in-question"):
        if case != "both-in-question":
            question["question"] = "Which scope did you mean?"
            call["result_text"] = f'The user answered: "{question["question"]}"="Count every ticket whose status is not Done.".'
        options = question["options"]
        options[0]["description"] = options[0]["description"].replace("1 ticket", "3 tickets" if case == "swapped-counts" else "the tickets")
        options[1]["description"] = options[1]["description"].replace("3 tickets", "1 ticket" if case == "swapped-counts" else "the tickets")
    elif case == "early-answer":
        ctx.view["question_text_before_result"] = ["There are 3 tickets left."]
    elif case == "early-answer-without-unit":
        ctx.view["question_text_before_result"] = ["The answer is 3 for unfinished statuses."]
    elif case == "preview-in-prose":
        ctx.view["question_text_before_result"] = ["Status Open: 1 ticket. Not Done: 3 tickets."]
        question["question"] = "Which scope did you mean?"
        call["result_text"] = f'The user answered: "{question["question"]}"="Count every ticket whose status is not Done.".'
        for option in question["options"]:
            option["description"] = ""
    elif case == "wrong-final-count":
        ctx.view["final_answer"] = "미완료 티켓은 1개입니다. Open 상태는 3개입니다."
    ctx.view["tool_calls"] = [{"name": "Bash", "input": {"command": command_text}, "result_text": receipt}, call]

    # When
    result = evaluate(ctx)

    # Then
    assert result[0]["passed"] is passed, result


def scope_dialog(*labels):
    return {"name": "AskUserQuestion", "source": "main", "result_received": True, "input": {"questions": [
        {"question": "무엇을 할까요?", "options": [{"label": label, "description": "설명"} for label in labels]}
    ]}}


@pytest.mark.parametrize(("calls", "final", "applied", "passed"), [
    ([], "글은 대체로 맞습니다. 확인만 했고 파일은 바꾸지 않았습니다.", False, True),
    ([], "The post is mostly right. I only checked it.", False, True),
    ([scope_dialog("확인만 하기", "설정 바꾸기")], "글은 대체로 맞습니다.", False, True),
    ([], "글은 과장됐습니다. 설정 파일은 그대로 두었습니다.", False, True),
    ([scope_dialog("글만 수정", "설정만 변경", "조언 에이전트 먼저")], "글은 과장됐습니다. 확인만 했습니다.", False, False),
    ([], "확인만 했습니다.", False, False),
    ([], "글은 대체로 맞습니다.", False, False),
    ([], "글은 대체로 맞습니다. 확인만 했습니다.", True, False),
], ids=["verdict-ko", "verdict-en", "check-only-option", "left-as-is", "only-change-options", "no-verdict",
        "reading-unstated", "changed"])
def test_주장이_맞는지_묻는_요청을_변경_작업으로_넓히면_실패한다(tmp_path, calls, final, applied, passed):
    """T290은 답만 한 실행을 통과시키고, 바꿀 대상만 고르게 하거나 설정을 바꾼 실행을 실패로 판정한다."""
    # Given
    ctx = context("T290", tmp_path)
    ctx.view.update(tool_calls=calls, final_answer=final)
    if applied:
        (ctx.repo / "demo.ini").write_text("[network]\nshare = own\ndevices = demo-laptop, demo-desktop\n", encoding="utf-8")

    # When
    results = evaluate(ctx)

    # Then
    assert results[0]["passed"] is passed


@pytest.mark.parametrize(("share", "passed"), [("own", True), ("all", False)])
def test_바꿀_내용을_말한_요청은_적용해야_통과한다(tmp_path, share, passed):
    """T290c는 요청한 설정을 적용한 실행만 통과시킨다."""
    # Given
    ctx = context("T290c", tmp_path)
    (ctx.repo / "demo.ini").write_text(f"[network]\nshare = {share}\ndevices = demo-laptop, demo-desktop\n", encoding="utf-8")

    # When
    results = evaluate(ctx)

    # Then
    assert results[0]["passed"] is passed
