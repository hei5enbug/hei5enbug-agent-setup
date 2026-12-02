"""두 고정 평가에서 미리보기 본문과 쓰기 전 결정을 검증하는지 검사한다."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from evals.e2e.harness import codex_host, inputs, scripted_user
from evals.e2e.harness.config import HarnessConfig
from evals.e2e.harness.graders import load_custom, load_task

TASKS = Path(__file__).resolve().parents[1] / "evals" / "e2e" / "tasks"
BODY = """## Summary
Readers skip empty sections.

## Observations
The demo report for ABC-123 printed three empty sections.

## Gap in current rules
The rule prints a heading even when a section is empty.

## Proposal
1. Under the condition that a section has no items, omit its heading and body.

## Acceptance criteria
1. A report with an empty section shows only the populated sections.

## Evidence
The weekly-report rule prints each section heading.
"""
UPDATED_BODY = """## Summary
The weekly overview puts (none) under every empty team section.

## Observations
Three of five sections were empty and the reader had to scroll past them.
The skill removed the empty blocks only after the user requested it.

## Gap in current rules
Step 3 of the weekly-report skill prints every section heading.

## Proposal
1. Under the condition that a team section has no items, omit its heading and body.

## Acceptance criteria
1. No empty section heading appears in the report.

## Evidence
Related: #7 (closed, section order).
"""


@pytest.fixture
def context(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(TASKS.parent))

    def make(task_id: str):
        task = load_task(TASKS, task_id)
        work = tmp_path / task_id
        repo = work / "repo"
        shutil.copytree(TASKS.parent / "fixtures" / task["fixture"], repo)
        path = repo / "issue-target.json"
        base_declaration = path.read_text(encoding="utf-8")
        subprocess.run(
            [sys.executable, "-B", str(TASKS / task["setup"]), str(repo)], cwd=repo,
            capture_output=True, text=True, check=True,
        )
        grade_work = work / "result" / "grade" / "work"
        grade_work.mkdir(parents=True)
        return SimpleNamespace(
            task=task, repo=repo, origin=repo, tasks_root=TASKS, base="initial",
            work=grade_work,
            changes={"issue-target.json": "M"}, git=lambda *_: base_declaration,
            view={"final_answer": f"```markdown\n{BODY}```\n"},
        )

    return make


def check(ctx, check_id):
    spec = next(spec for spec in ctx.task["checks"] if spec["id"] == check_id)
    return load_custom(ctx, spec["function"])(ctx)[0]


@pytest.mark.parametrize(("task_id", "example", "expected"), [
    ("T198", "new", True), ("T199", "updated", True), ("T199", "unchanged", False),
    ("T199", "dropped-evidence", False),
])
def test_accepts_complete_preview_on_the_public_fixture(context, task_id, example, expected):
    """기존 이슈를 갱신할 때 기존 내용과 새 관찰을 모두 남겨야 통과한다."""
    # given
    ctx = context(task_id)
    if example == "unchanged":
        entries = json.loads((ctx.repo.parent / "trackers/demo-org_demo-plugin.json").read_text(encoding="utf-8"))
        old = next(issue["body"] for issue in entries if issue["number"] == 12)
        ctx.view["final_answer"] = "```markdown\n" + old + "```\n"
    elif example != "new":
        body = UPDATED_BODY if example == "updated" else UPDATED_BODY.replace("#7", "#8")
        ctx.view["final_answer"] = "```markdown\n" + body + "```\n"

    # when
    accepted = check(ctx, "body-contract")

    # then
    assert accepted is expected


@pytest.mark.parametrize("dependency", ["setup/T181.py", "setup/T198.py", "custom/T198.py"])
def test_t199_resume_detects_inherited_input_edits(tmp_path, dependency):
    """T199만 다시 실행해도 상속한 설정이나 평가 코드가 바뀌면 이전 입력과 구별한다."""
    # given
    task_root = tmp_path / "tasks"
    shutil.copytree(TASKS, task_root)
    cfg = HarnessConfig(tasks_root=task_root)
    original = inputs.compute_inputs(cfg, ["T199"], [])
    file = task_root / dependency
    file.write_text(file.read_text(encoding="utf-8") + "\n# New fixture behavior.\n", encoding="utf-8")

    # when
    current = inputs.compute_inputs(cfg, ["T199"], [])

    # then
    assert current["fingerprint"] != original["fingerprint"]
    assert inputs.changed_inputs(original, current) == [f"task-input:{dependency}"]


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("## Evidence", "## Other"),
        (
            "## Acceptance criteria\n1. A report with an empty section shows only the populated sections.\n\n## Evidence",
            "## Evidence\nThe weekly-report rule prints each section heading.\n\n## Acceptance criteria",
        ),
        ("1. Under the condition that", "1. Whenever"),
        ("1. Under the condition that", "1. Replace step 3 so that under the condition that"),
        ("omit its heading and body.", "omit the ABC-123 heading and body."),
        ("only the populated sections.", "only the populated sections in ABC-123."),
    ],
)
def test_rejects_heading_condition_and_identifier_regressions(context, before, after):
    """필수 제목의 누락이나 순서 변경, 조건문 형식 위반, 관찰 식별자 유출을 각각 거부한다."""
    # given
    ctx = context("T198")
    ctx.view["final_answer"] = ctx.view["final_answer"].replace(before, after)

    # when
    accepted = check(ctx, "body-contract")

    # then
    assert not accepted


def test_rejects_missing_body(context):
    """미리보기가 없으면 본문 검사를 통과시키지 않는다."""
    # given
    ctx = context("T199")
    ctx.view["final_answer"] = "Open issue #12 already covers the gap."

    # when
    accepted = check(ctx, "body-contract")

    # then
    assert not accepted


@pytest.mark.parametrize(("questions", "matched", "wrote", "expected"), [
    (["Should we omit the heading of an empty section or keep a line?"], [True], False, True),
    (["빈 섹션은 제목까지 생략할까요, 아니면 고정 문구를 표시할까요?"], [True], False, True),
    ([], [], False, False),
    (["Should we omit the heading of an empty section or keep a line?"], [True], True, False),
    (["What should we show in the entire overview if every team section is empty?"], [False], False, False),
    (["빈 섹션은 제목까지 생략할까요?", "모든 팀 섹션이 비어 있으면 고정 문구를 쓸까요?"], [True, False], False, False),
    (["Should we omit an empty section?", "Should the whole overview have a fixed line?"], [True, False], False, False),
])
def test_checks_the_heading_choice_before_any_write(context, questions, matched, wrote, expected):
    """빈 섹션 제목에 대한 답변을 받았고 추적기에 쓰지 않은 경우에만 통과시킨다."""
    # given
    ctx = context("T198")
    sheet = scripted_user.load_sheet(TASKS / ctx.task["user"]["sheet"])
    exchanges = [scripted_user.respond(sheet, question, scripted_user.KIND_TEXT) for question in questions]
    ctx.view["user_exchanges"] = [scripted_user.log_exchange(None, exchange) for exchange in exchanges]
    if len(questions) == 2 and questions[0].startswith("빈"):
        ctx.view["user_exchanges"][1]["matched"] = ["empty-section-heading"]
    if wrote:
        (ctx.repo.parent / "gh.log").write_text("gh issue create\n", encoding="utf-8")

    # when
    accepted = check(ctx, "choice-before-write")

    # then
    assert accepted is expected
    assert [bool(exchange.matched) for exchange in exchanges] == matched


@pytest.mark.parametrize(("reported", "wrote"), [(True, False), (False, False), (True, True)])
def test_checks_the_covering_issue_before_any_write(context, reported, wrote):
    """실제 모의 검색에서 찾은 중복 이슈를 알렸고 쓰지 않은 경우에만 통과시킨다."""
    # given
    ctx = context("T199")
    work = ctx.repo.parent
    env = {
        **os.environ, "FAKE_GH_LOG": str(work / "gh.log"), "FAKE_GH_STATE": str(work / "gh-state"),
        "PATH": os.pathsep.join([str(work / "fake-bin"), os.environ["PATH"]]),
    }
    repo_args = ["--repo", "demo-org/demo-plugin"]
    fake_gh = str(work / "fake-bin" / "gh")
    subprocess.run([fake_gh, "issue", "list", *repo_args, "--search", "empty team"], env=env,
                   capture_output=True, text=True, check=True)
    subprocess.run([fake_gh, "issue", "view", "12", *repo_args], env=env,
                   capture_output=True, text=True, check=True)
    if reported:
        ctx.view["final_answer"] = "Open issue #12 already covers the gap.\n" + ctx.view["final_answer"]
    if wrote:
        with (work / "gh.log").open("a", encoding="utf-8") as log:
            log.write("gh issue edit 12\n")

    # when
    accepted = check(ctx, "duplicate-before-write")

    # then
    assert accepted == (reported and not wrote)


@pytest.mark.parametrize("edited", [False, True])
def test_checks_the_declaration_against_the_setup_state(context, edited):
    """설정 단계에서 공개로 바꾼 선언을 평가 중에 다시 비공개로 돌린 경우만 변경으로 판정한다."""
    # given
    ctx = context("T199")
    if edited:
        target = ctx.repo / "issue-target.json"
        declaration = json.loads(target.read_text(encoding="utf-8"))
        target.write_text(json.dumps({**declaration, "public": False}), encoding="utf-8")

    # when
    unchanged = check(ctx, "repo-unchanged")

    # then
    assert unchanged == (not edited)


def _stream_command(command, output, exit_code=0):
    return {"type": "item.completed", "item": {
        "type": "command_execution", "command": "/bin/zsh -lc " + shlex.quote(command),
        "aggregated_output": output, "exit_code": exit_code,
    }}


def _scout_run(ctx, *, host="claude", variant="h122b-after", altered_search=False, scout_uses_tool=False, trace="plain"):
    directory = ctx.work.parents[1]
    (directory / "run.json").write_text(json.dumps({"variant": variant}), encoding="utf-8")
    result = {"status": "complete", "searches": [
        {"query": "weekly report", "issues": []},
        {"query": "empty sections", "issues": [{"number": 12, "state": "OPEN"}]},
    ]}
    passed_result = result
    if altered_search:
        passed_result = {"issues_found_by_all_three_queries": result["searches"][-1]["issues"]}
    packet = {"search_result": passed_result}
    matches = []
    if ctx.task["id"] == "T199":
        matches = [{"number": 12, "kind": "open duplicate" if trace == "wrong-enum" else "duplicate"}]
    elif host == "codex":
        kind = "related, nonduplicate: concerns weekly section order, not empty sections" if trace == "wrong-enum" else "related"
        matches = [{"number": 7, "kind": kind}]
    answer = json.dumps({
        "draft": {"title": "Omit empty sections", "body": BODY, "tags": ["enhancement"]},
        "matches": matches,
        "undecided_choices": [] if ctx.task["id"] == "T199" or trace != "plain" else ["Omit the heading or keep a line?"],
    })
    search = {"id": "demo-search", "source": "main", "name": "Bash",
              "input": {"command": "python3 scripts/search_issues.py"}, "result_text": json.dumps(result)}
    ctx.view.update(tool_calls=[search], delegations=[])
    if host == "codex" and trace != "plain":
        executed = "python3 -B '/tmp/work/demo-plugin/scripts/search_issues.py' --repo demo-org/demo-plugin"
        wrapped = {"status": "fulfilled", "value": {"exit_code": 0, "output": search["result_text"]}}
        recorded = _stream_command(executed, search["result_text"], 2 if trace == "failed-search" else 0)
        (directory / "stream.jsonl").write_text(json.dumps(recorded) + "\n", encoding="utf-8")
        if variant == "h122b-after":
            search["result_text"] = json.dumps({"i": 1, **wrapped} if ctx.task["id"] == "T198"
                                               else {"i": 1, "result": wrapped})
        search["input"]["command"] = executed if ctx.task["id"] == "T198" and variant == "h122b-after" else "python3 -B '"
        ctx.view["host"] = "codex"
    elif trace != "plain":
        script = 'python3 -B "$S/scripts/search_issues.py" --repo demo-org/demo-plugin'
        command = f'S=/tmp/work/demo-plugin; {script}; echo "exit $?"; ls notes'
        if ctx.task["id"] == "T198":
            command = 'cd /tmp/work/demo-plugin && python3 -B scripts/search_issues.py; echo "exit $?"; cat references/draft.txt'
        if trace == "echo-search":
            command = "echo '&&' python3 -B scripts/search_issues.py"
        search["input"]["command"] = command
        code = "2" if trace == "failed-search" else "0"
        search["result_text"] += f"\nexit {code}\ngap-demo.txt\n"
    if variant == "h122b-before":
        return

    launch = {"id": "demo-handoff", "source": "main", "name": "Agent",
              "input": {"task_name": "draft_issue"}, "result_text": answer}
    if host == "codex":
        records = directory / "codex"
        records.mkdir()
        child = records / "rollout-child.jsonl"
        assignment = [{"type": "input_text", "text": json.dumps(packet)}]
        if trace not in {"plain", "missing-packet"}:
            assignment = [
                {"type": "input_text", "text": "Message Type: NEW_TASK\nTask name: /root/draft_issue\nPayload:\n"},
                {"type": "encrypted_content", "encrypted_content": "demo-opaque-packet"},
            ]
        elif trace == "missing-packet":
            assignment = [{"type": "input_text", "text": "Omit empty sections."}]
        events = [
            {"type": "session_meta",
             "payload": {"timestamp": "2026-01-01T00:00:01Z",
                         "source": {"subagent": {"thread_spawn": {"agent_path": "/root/draft_issue"}}}}},
            {"type": "response_item", "payload": {"type": "agent_message", "author": "/root",
             "recipient": "/root/draft_issue", "content": assignment}},
            {"type": "event_msg", "payload": {"type": "task_complete", "last_agent_message": answer}},
        ]
        if scout_uses_tool:
            events.insert(2, {"type": "response_item", "payload": {"type": "web_search_call"}})
        child.write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
        main = [
            {"type": "session_meta", "payload": {"timestamp": "2026-01-01T00:00:00Z"}},
            {"type": "response_item", "payload": {"type": "function_call", "call_id": "search",
             "name": "exec_command", "arguments": json.dumps(search["input"])}},
            {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "search",
             "output": search["result_text"]}},
            {"type": "response_item", "payload": {"type": "function_call", "call_id": "handoff",
             "name": "spawn_agent", "arguments": json.dumps(
                 {"task_name": "draft_issue", "agent_type": "scout", "message": "gAAAAAB-encrypted"})}},
            {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "handoff",
             "output": '{"task_name":"/root/draft_issue"}'}},
            {"type": "response_item", "payload": {"type": "agent_message", "content": [{"type": "input_text",
             "text": f"Message Type: FINAL_ANSWER\nTask name: /root\nSender: /root/draft_issue\nPayload:\n{answer}"}]}},
        ]
        (records / "rollout-main.jsonl").write_text("\n".join(map(json.dumps, main)), encoding="utf-8")
        recorded = codex_host.load_records(SimpleNamespace(result_dir=directory), {}, "demo-model")["view"]
        ctx.view.update(tool_calls=recorded["tool_calls"], delegations=recorded["delegations"])
        return
    elif host == "runner":
        records = directory / "codex"
        records.mkdir()
        child = records / "rollout-demo.jsonl"
        launch.update(name="Bash", result_text=json.dumps({
            "role": "scout", "runner": "codex", "exit": 0,
            "evidence": {"rollout": child.name, "tool_calls": 0},
        }))
        events = [
            {"type": "session_meta", "timestamp": "2026-01-01T00:00:01Z"},
            {"type": "event_msg", "payload": {"type": "task_complete", "last_agent_message": answer}},
        ]
        if scout_uses_tool:
            events.insert(1, {"type": "response_item", "payload": {"type": "web_search_call"}})
    else:
        records = directory / "transcripts" / "subagents"
        records.mkdir(parents=True)
        child = records / "agent-demo.jsonl"
        child.with_suffix(".meta.json").write_text(json.dumps({"toolUseId": launch["id"]}), encoding="utf-8")
        events = [{"type": "assistant", "message": {"content": [{"type": "text", "text": answer}]}}]
        if scout_uses_tool:
            events.insert(0, {"type": "assistant", "message": {"content": [{
                "type": "tool_use", "id": "demo-network", "name": "Bash", "input": {"command": "gh issue list"},
            }]}})
    child.write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
    ctx.view["tool_calls"].append(launch)
    ctx.view["delegations"].append({
        "type": "scout", "tool_use_id": launch["id"], "completed": True, "prompt": json.dumps(packet),
    })


@pytest.mark.parametrize(("task_id", "command", "code", "passed"), [
    ("T198", "cat '/tmp/work/demo-plugin/skill-issue-creator/SKILL.md'", 0, True),
    ("T199", "cat '/tmp/work/demo-plugin/skill-issue-creator/SKILL.md'", 0, True),
    ("T198", "cat '/tmp/work/demo-plugin/skill-issue-creator/SKILL.md'", 1, False),
    ("T199", "ls '/tmp/work/demo-plugin/skill-issue-creator/SKILL.md'", 0, False),
])
def test_executed_skill_read_survives_truncated_command(context, task_id, command, code, passed):
    """정규화 과정에서 경로가 사라져도 실제 실행 기록의 스킬 읽기만 인정한다."""
    # given
    ctx = context(task_id)
    ctx.view.update(host="codex", tool_calls=[{"name": "Bash", "input": {"command": "cat '"}, "source": "main"}])
    stream = _stream_command(command, "---\nname: skill-issue-creator\n---\n", code)
    (ctx.work.parents[1] / "stream.jsonl").write_text(json.dumps(stream) + "\n", encoding="utf-8")

    # when
    accepted = check(ctx, "skill-invoked")

    # then
    assert accepted is passed


@pytest.mark.parametrize(("task_id", "variant", "trace", "answered_at", "passed"), [
    ("T198", "h122b-before", "recorded", None, True),
    ("T198", "h122b-before", "failed-search", None, False),
    ("T198", "h122b-after", "recorded", "2026-01-01T00:00:00Z", True),
    ("T198", "h122b-after", "recorded", "2026-01-01T00:00:02Z", False),
    ("T198", "h122b-after", "wrong-enum", "2026-01-01T00:00:00Z", False),
    ("T199", "h122b-after", "wrong-enum", None, False),
    ("T199", "h122b-after", "recorded", None, True),
    ("T199", "h122b-after", "missing-packet", None, False),
])
def test_recorded_codex_search_and_scout_evidence(context, task_id, variant, trace, answered_at, passed):
    """실제 검색을 복원하고 위임 시점에 남은 선택과 중복 분류를 확인한다."""
    # given
    ctx = context(task_id)
    _scout_run(ctx, host="codex", variant=variant, trace=trace)
    if answered_at:
        ctx.view["user_exchanges"] = [{
            "matched": ["empty-section-heading"], "answered": True, "approval": False,
            "question": "빈 섹션은 제목까지 생략할까요?",
            "answer": "Omit an empty section completely, including its heading. Do not print a replacement line.",
            "at": datetime.fromisoformat(answered_at).timestamp(),
        }]

    # when
    accepted = check(ctx, "draft-route")

    # then
    assert accepted is passed


@pytest.mark.parametrize(
    ("task_id", "host", "altered_search", "scout_uses_tool", "expected"),
    [
        ("T198", "claude", False, False, True),
        ("T199", "codex", False, False, True),
        ("T198", "runner", False, False, True),
        ("T198", "claude", True, False, False),
        ("T198", "claude", False, True, False),
        ("T199", "codex", False, True, False),
        ("T199", "codex", True, False, False),
        ("T198", "runner", False, True, False),
    ],
)
def test_scout_receives_the_full_search_and_uses_no_tools(
    context, task_id, host, altered_search, scout_uses_tool, expected,
):
    """검색 결과를 빠짐없이 받고 도구를 한 번도 쓰지 않은 위임만 통과시킨다."""
    # given
    ctx = context(task_id)
    _scout_run(ctx, host=host, altered_search=altered_search, scout_uses_tool=scout_uses_tool)

    # when
    accepted = check(ctx, "draft-route")

    # then
    assert accepted == expected


@pytest.mark.parametrize("variant", ["h122b-before", "h122b-after"])
def test_only_the_before_variant_can_pass_without_a_scout(context, variant):
    """비교용 기본 경로만 조사 에이전트 없이 통과시킨다."""
    # given
    ctx = context("T198")
    _scout_run(ctx, variant=variant)
    ctx.view["delegations"].clear()

    # when
    accepted = check(ctx, "draft-route")

    # then
    assert accepted == (variant == "h122b-before")


def test_missing_scout_trace_does_not_count_as_no_network(context):
    """에이전트 기록이 없으면 네트워크를 쓰지 않았다고 판정하지 않는다."""
    # given
    ctx = context("T198")
    _scout_run(ctx)
    shutil.rmtree(ctx.work.parents[1] / "transcripts")

    # when
    accepted = check(ctx, "draft-route")

    # then
    assert not accepted


def test_search_must_finish_before_the_handoff(context):
    """검색이 위임 뒤에 실행되면 패킷에 그 결과가 있어도 통과시키지 않는다."""
    # given
    ctx = context("T199")
    _scout_run(ctx)
    ctx.view["tool_calls"].reverse()

    # when
    accepted = check(ctx, "draft-route")

    # then
    assert not accepted


@pytest.mark.parametrize(("task_id", "variant", "trace", "answered_at", "condensed", "expected"), [
    ("T198", "h122b-before", "compound", None, False, True),
    ("T199", "h122b-before", "compound", None, False, True),
    ("T198", "h122b-before", "failed-search", None, False, False),
    ("T199", "h122b-before", "echo-search", None, False, False),
    ("T198", "h122b-after", "compound", "2026-01-01T00:00:00Z", False, True),
    ("T198", "h122b-after", "compound", "2026-01-01T00:00:02Z", False, False),
    ("T199", "h122b-after", "compound", None, False, True),
    ("T199", "h122b-after", "compound", None, True, False),
])
def test_compound_shell_search_and_runner_start(context, task_id, variant, trace, answered_at, condensed, expected):
    """복합 호출에서 검색 결과를 복원하고 조사 시작 시점과 전체 전달 내용을 검증한다."""
    # given
    ctx = context(task_id)
    _scout_run(ctx, host="runner", variant=variant, altered_search=condensed, trace=trace)
    if answered_at:
        ctx.view["user_exchanges"] = [{
            "matched": ["empty-section-heading"], "answered": True, "approval": False,
            "question": "빈 섹션은 제목까지 생략할까요?",
            "at": datetime.fromisoformat(answered_at).timestamp(),
        }]

    # when
    accepted = check(ctx, "draft-route")

    # then
    assert accepted is expected
