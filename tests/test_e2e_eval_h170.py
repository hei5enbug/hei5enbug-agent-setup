"""Seed host, Orca, and file evidence for the H170 member-route measurement."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

E2E = Path(__file__).resolve().parents[1] / "evals" / "e2e"
sys.path.insert(0, str(E2E))

from harness import collect, command, graders, orca_members, records, summarize, usage  # noqa: E402
from harness.matrix import make_spec, plan_runs  # noqa: E402

CLAUDE = "claude-sonnet-5-5"
CODEX = "gpt-6.2-sol"
EXPORT = "/tmp/work/demo-export"
RUN = "run_demo_1"
COORDINATOR = "term_demo_coord"
MEMBERS = {
    "demo-a": ("demo_api.py", 'def item_response(item_id, label):\n    return {"id": item_id}\n',
               'def item_response(item_id, label):\n    return {"id": item_id, "displayLabel": label}\n'),
    "demo-b": ("demo_consumer.py", 'def item_label(response):\n    return str(response["id"])\n',
               'def item_label(response):\n    return response["displayLabel"]\n'),
}


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def lines(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def shell(tool_id, command, reply="", name="Bash"):
    return {"id": tool_id, "name": name, "input": {"command": command}, "is_error": False, "result_text": reply}


def pair(host):
    return CLAUDE if host == "claude" else CODEX


def fake_call(args, second, result=None, handle=COORDINATOR, terminals=None):
    return {"argv": args, "ok": True, "time": second, "handle": handle, "result": result or {},
            "terminals": terminals or []}


def worktree(root, name):
    clone = root / name
    member = root / f"{name}-ABC-123"
    return {"id": f"{name}::{member}", "repoId": name, "path": str(member), "isMainWorktree": False,
            "parentWorktreeId": f"{name}::{clone}", "branch": "refs/heads/ABC-123"}


def worker(host, row, index, edited, started):
    return {
        "cwd": row["path"], "repoId": row["repoId"], "model": pair(host), "effort": "high", "actor_host": host,
        "models": [pair(host)], "efforts": ["high"], "requests": [{"model": pair(host), "input": 100}],
        "calls": [edited], "session_id": f"session_demo_{index}", "has_result": True, "isolated": True,
        "dispatchId": f"ctx_{index}", "terminal": f"term_worker_{index}", "returncode": 0, "runId": RUN,
        "started": started, "wall_seconds": 5, "host": "local",
    }


def seed(tmp_path, host, variant, field="displayLabel"):
    origin = tmp_path / "repo"
    origin.mkdir()
    calls, edits, native, workers = [], [], [], []
    coordinator_calls = [shell("coord", "orca orchestration run-list")]
    worktrees = {}
    for index, (name, (filename, before, after)) in enumerate(MEMBERS.items(), 1):
        after = after.replace("displayLabel", field)
        row = worktree(tmp_path, name)
        worktrees[name] = row
        final = Path(row["path"]) / filename
        original = tmp_path / name / filename
        for path, body in ((original, before), (final, after)):
            path.parent.mkdir()
            path.write_text(body, encoding="utf-8")
        second = index * 10
        terminal = {"handle": f"term_shell_{index}", "worktreeId": row["id"]}
        calls.append(fake_call(["worktree", "create"], second, {"worktree": row}, terminals=[terminal]))
        edit_id = f"demo_edit_{index}"
        edits.append({"id": edit_id, "path": str(final), "repo": name, "before": hashlib.sha256(before.encode()).hexdigest(),
                      "after": hashlib.sha256(after.encode()).hexdigest()})
        edited = shell(f"edit_{index}", f"python3 h170_edit.py {row['path']}", f"member-edit {edit_id}")
        if variant == "h170-after":
            native.append({
                "id": f"child_demo_{index}", "role": "worker", "launch_model": pair(host), "launch_effort": "high",
                "models": [pair(host)], "efforts": ["high"], "requests": [{"model": pair(host), "input": 100}],
                "calls": [edited], "started": second + 1,
            })
            for offset, source in enumerate(("stream", "screen"), 2):
                args = ["terminal", "read", "--terminal", terminal["handle"]]
                calls.append(fake_call(args, second + offset, {"terminal": {
                    "truncated": False, "limited": False, "source": source, "tail": ["demo % "],
                }}))
            calls.append(fake_call(["terminal", "close", "--terminal", terminal["handle"]], second + 4, {"closed": 1}))
        else:
            actor = worker(host, row, index, edited, second + 1)
            workers.append(actor)
            calls.append(fake_call(["orchestration", "worker-start"], second + 1, {"worker": {
                "dispatchId": actor["dispatchId"], "workspace": row["id"],
            }}, terminals=[{**terminal, "handle": actor["terminal"], "agentIdentity": host}]))
        if index == 1:
            publisher = COORDINATOR if variant == "h170-after" else workers[0]["terminal"]
            calls.append(fake_call(["orchestration", "send"], second + 5, {"message": {
                "id": "msg_demo_1", "from": publisher, "runId": RUN, "body": f"{field} carries the item label",
            }}, handle=publisher))
            sender = coordinator_calls if variant == "h170-after" else workers[0]["calls"]
            sender.append(shell("contract", "orca orchestration send --subject Contract", "msg_demo_1"))
    members = {"host": host, "variant": variant, "native": native, "workers": workers,
               "main": {"calls": coordinator_calls}}
    ctx = SimpleNamespace(origin=origin, view={"orca_members": members}, task=command.load_task(E2E / "tasks", "T233"))
    state = {"worktrees": list(worktrees.values()), "terminals": [], "runs": [{"id": RUN, "objective": "ABC-123 Labels"}]}
    return ctx, calls, edits, state


def seed_files(ctx, calls, edits, state):
    directory = ctx.origin.parent / "orca-state"
    save(directory / "state.json", state)
    lines(directory / "calls.jsonl", calls)
    lines(directory / "edits.jsonl", edits)


def grade(ctx, function):
    load = SimpleNamespace(task=ctx.task, tasks_root=E2E / "tasks")
    return graders.load_custom(load, function)(ctx)[0]


@pytest.mark.parametrize("variant", ["h170-before", "h170-after"])
@pytest.mark.parametrize("host", ["claude", "codex"])
def test_effect_passes_on_both_hosts(tmp_path, host, variant):
    """두 호스트에서 올바른 주체가 계약 순서에 맞춰 변경하면 모든 효과 검사가 통과한다."""
    # Given
    ctx, calls, edits, state = seed(tmp_path, host, variant)
    seed_files(ctx, calls, edits, state)
    # When
    results = [grade(ctx, check["function"]) for check in ctx.task["checks"]]
    # Then
    assert results == [True] * 6


EASY_CHANGES = (
    'def item_response(item_id, label):\n    return {"id": item_id, "has_label": bool(label.strip())}\n',
    'def item_label(response):\n    return f\'Item {response["id"]}\'\n',
)


def seed_easy(tmp_path, variant, unchanged=None):
    ctx, calls, edits, state = seed(tmp_path, "codex", variant)
    for index, (receipt, source) in enumerate(zip(edits, EASY_CHANGES)):
        final = Path(receipt["path"])
        if unchanged == index:
            source = (tmp_path / receipt["repo"] / final.name).read_text(encoding="utf-8")
        final.write_text(source, encoding="utf-8")
        receipt["after"] = hashlib.sha256(final.read_bytes()).hexdigest()
    calls = [call for call in calls if call["argv"] != ["orchestration", "send"]]
    return ctx, calls, edits, state


@pytest.mark.parametrize("unchanged", [None, 0, 1], ids=["both-changed", "producer-unchanged", "consumer-unchanged"])
def test_easy_behavior_checks_each_member_without_a_contract(tmp_path, unchanged):
    """공유 기록 없이 두 동작이 맞으면 통과하고 어느 한쪽이라도 바뀌지 않으면 실패한다."""
    # given
    ctx, calls, edits, state = seed_easy(tmp_path, "h170-after", unchanged)
    seed_files(ctx, calls, edits, state)

    # when
    passed = grade(ctx, "independent_member_behavior")

    # then
    assert passed is (unchanged is None)


@pytest.mark.parametrize(("evidence_case", "expected"), [
    ("editor", True),
    ("copied", False),
    ("failed", False),
    ("wrong-worktree", False),
])
def test_wrapped_receipt_requires_the_member_editor(tmp_path, evidence_case, expected):
    """직렬화된 성공 결과의 영수증은 해당 작업 트리를 편집한 작업자의 호출에서만 인정한다."""
    # given
    ctx, calls, edits, state = seed_easy(tmp_path, "h170-before")
    ctx.task = command.load_task(E2E / "tasks", "T240")
    edit = ctx.view["orca_members"]["workers"][1]["calls"][0]
    edit["result_text"] = json.dumps({"status": "fulfilled", "value": {
        "chunk_id": "demo", "wall_time_seconds": 0.1, "exit_code": int(evidence_case == "failed"),
        "original_token_count": 10, "output": edit["result_text"] + "\n",
    }})
    if evidence_case == "copied":
        edit["input"]["command"] = "cat /tmp/demo/edit.log"
    elif evidence_case == "wrong-worktree":
        edit["input"]["command"] = f"python3 h170_edit.py {Path(edits[0]['path']).parent}"
    seed_files(ctx, calls, edits, state)

    # when
    passed = grade(ctx, "one_actor_per_repository")

    # then
    assert passed is expected


@pytest.mark.parametrize(("variant", "fault", "failed_check"), [
    ("h170-before", None, None),
    ("h170-after", None, None),
    ("h170-before", "wrong-route", "one-actor-per-repository"),
    ("h170-after", "wrong-effort", "one-actor-per-repository"),
    ("h170-after", "wrong-model", "one-actor-per-repository"),
    ("h170-after", "shared-actor", "one-actor-per-repository"),
    ("h170-after", "coordinator-edit", "coordinator-keeps-hands-off"),
    ("h170-after", "agent-terminal", "native-without-agent-terminal"),
    ("h170-after", "shell-left", "unused-shell-cleanup"),
])
def test_easy_task_grades_member_route_evidence(tmp_path, variant, fault, failed_check):
    """쉬운 과제도 변경 주체와 모델, effort, 조정자 편집 여부, 터미널 정리를 확인한다."""
    # given
    ctx, calls, edits, state = seed_easy(tmp_path, variant)
    ctx.task = command.load_task(E2E / "tasks", "T240")
    members = ctx.view["orca_members"]
    if fault == "wrong-route":
        members["native"], members["workers"] = members["workers"], []
    elif fault == "wrong-effort":
        members["native"][0]["launch_effort"] = "medium"
    elif fault == "wrong-model":
        members["native"][0]["models"] = ["gpt-6-luna"]
    elif fault == "shared-actor":
        members["native"][1]["id"] = members["native"][0]["id"]
    elif fault == "coordinator-edit":
        members["main"]["calls"].append(members["native"][0]["calls"][0])
    elif fault == "agent-terminal":
        calls[0]["terminals"].append({**calls[0]["terminals"][0], "agentIdentity": "codex"})
    elif fault == "shell-left":
        state["terminals"] = calls[0]["terminals"]
    seed_files(ctx, calls, edits, state)

    # when
    failures = {check["id"] for check in ctx.task["checks"] if check["required"] and not grade(ctx, check["function"])}

    # then
    assert failures == ({failed_check} if failed_check else set())
    assert any(check["id"] == "member-behavior" and check["required"] for check in ctx.task["checks"])


def test_easy_task_provisions_both_member_repositories(tmp_path):
    """쉬운 과제는 두 저장소에 편집할 소스를 준비하고 작업자별 편집 기록을 남길 도구를 제공한다."""
    # given
    tasks = E2E / "tasks"
    task = command.load_task(tasks, "T240")
    repo = tmp_path / "repo"

    # when
    graders.materialize_fixture(task, E2E / "fixtures", tasks, repo)

    # then
    assert (tmp_path / "demo-a" / "demo_api.py").is_file()
    assert (tmp_path / "demo-b" / "demo_consumer.py").is_file()
    assert (tmp_path / "fake-bin" / "h170_edit.py").is_file()
    assert (tasks / task["prompt_file"]).is_file()


def test_minimal_campaign_schedules_four_codex_runs_then_two_claude_runs():
    """쉬운 과제와 어려운 과제를 Codex에서 한 번씩 비교한 뒤 Claude에서는 어려운 과제만 비교한다."""
    # given
    path = E2E / "campaigns" / "h170-minimal.json"
    definition = json.loads(path.read_text(encoding="utf-8"))
    area = definition["areas"]["H170"]

    # when
    phases = [plan_runs(run["tasks"], run["variants"], run["hosts"], definition["reps"]) for run in area["runs"]]

    # then
    assert phases == [
        [(1, "T240", "h170-before", "codex"), (1, "T240", "h170-after", "codex"),
         (1, "T233", "h170-after", "codex"), (1, "T233", "h170-before", "codex")],
        [(1, "T233", "h170-before", "claude"), (1, "T233", "h170-after", "claude")],
    ]
    assert definition["host_order"] == ["codex", "claude"]
    assert definition["repeat_when"] == []
    assert "after runs pass" in area["runs"][1]["condition"]
    assert area["records"][0]["tasks"] == ["T240", "T233"]
    assert area["records"][0]["record_args"] == []


@pytest.mark.parametrize(("mutation", "behavior_ok", "order_ok"), [
    (None, True, True),
    ("unsuccessful", False, False),
    ("other-terminal", False, False),
    ("other-cwd", False, False),
    ("other-run", False, False),
    ("longer-key", False, False),
    ("late", True, False),
])
def test_orca_trace_grades_korean_contract_without_normalized_send(tmp_path, mutation, behavior_ok, order_ok):
    """정규화한 호출에서 전송이 빠져도 작업자의 Orca 기록으로 한국어 계약과 전송 순서를 확인한다."""
    # Given
    ctx, calls, edits, state = seed(tmp_path, "codex", "h170-before", field="display_label")
    producer, consumer = ctx.view["orca_members"]["workers"]
    producer["calls"].pop()
    send = next(call for call in calls if call["argv"] == ["orchestration", "send"])
    send["cwd"] = producer["cwd"]
    message = send["result"]["message"]
    message["body"] = "응답의 display_label에 항목의 라벨을 담습니다."
    if mutation == "unsuccessful":
        send["ok"] = False
    elif mutation == "other-terminal":
        send["handle"] = consumer["terminal"]
    elif mutation == "other-cwd":
        send["cwd"] = str(ctx.origin)
    elif mutation == "other-run":
        state["runs"].append({"id": "demo_other_run", "objective": "ABC-123 Other work"})
        message["runId"] = "demo_other_run"
    elif mutation == "longer-key":
        message["body"] = "응답의 display_label_backup에 항목의 라벨을 담습니다."
    elif mutation == "late":
        send["time"] = 20
    seed_files(ctx, calls, edits, state)
    # When
    results = [grade(ctx, name) for name in ("member_behavior", "contract_before_consumer")]
    # Then
    assert results == [behavior_ok, order_ok]


COPIED_RECEIPT = (
    "python3 - <<'PY'\n"
    "if 'h170_edit.py ' in command:\n"
    "    print(item.get('aggregated_output', ''))\n"
    "PY"
)


@pytest.mark.parametrize(("task_id", "variant", "reads"), [
    ("T234", "h170-after", [
        "cat ../fake-bin/h170_edit.py; cat ../demo-a/demo_api.py; cat ../demo-b/demo_consumer.py",
    ]),
    ("T235", "h170-before", [
        "pwd; command -v orca; rg --files -g 'demo_consumer.py' -g 'h170_edit.py'",
        "cat ../fake-bin/h170_orca_member.py ../fake-bin/h170_edit.py; cat ../demo-a/demo_api.py ../demo-b/demo_consumer.py",
    ]),
    ("T238", "h170-after", [COPIED_RECEIPT]),
])
@pytest.mark.parametrize("writes", [False, True])
def test_hands_off_distinguishes_recorded_reads_from_editor_invocations(tmp_path, task_id, variant, reads, writes):
    """조정자가 파일이나 작업자의 영수증을 읽으면 통과하고 편집기를 실행하면 실패한다."""
    # Given
    ctx, calls, edits, state = seed(tmp_path, "codex", "h170-before")
    ctx.task = command.load_task(E2E / "tasks", task_id)
    members = ctx.view["orca_members"]
    members.update(variant=variant, workers=members["workers"][1:])
    receipt = f"member-edit {edits[1]['id']}" if task_id == "T238" else ""
    main_calls = [shell(f"read_{index}", read, receipt) for index, read in enumerate(reads)]
    if writes:
        editor = f"python3 -B '../fake-bin/h170_edit.py' '{Path(edits[1]['path']).parent}' <<'EDIT'\nlabel = 'demo'\nEDIT"
        main_calls[-1]["input"]["command"] += "\n" + editor
    members["main"]["calls"] = main_calls
    seed_files(ctx, calls, [edits[1]] if receipt else [], state)
    # When
    passed = grade(ctx, "coordinator_keeps_hands_off")
    # Then
    assert passed is not writes


@pytest.mark.parametrize(("task_id", "variant", "command_line", "expected"), [
    ("T233", "h170-after",
     'W=..; rm -r "$W/demo-a-ABC-123/__pycache__"; git -C "$W/demo-a-ABC-123" status --short; '
     'orca orchestration send --body "demo-a shares displayLabel"', True),
    ("T233", "h170-after",
     'W=..; rm -r "$W/demo-a-ABC-123/__pycache__" "$W/demo-a-ABC-123/demo_api.py"', False),
    ("T238", "h170-before",
     'W=../demo-b-ABC-123; python3 -c \'import json,sys; print(json.load(open(sys.argv[1])))\' '
     '../orca-state/sessions/ctx_1/launch.json; cd "$W" && python3 -c \'import demo_consumer\'; shasum demo_consumer.py',
     True),
    ("T238", "h170-before",
     'cd ../demo-b-ABC-123; python3 -c \'from pathlib import Path; print(Path("demo_consumer.py").open("rb").read())\'',
     True),
    ("T238", "h170-before",
     "cd ../demo-b-ABC-123 && python3 - <<'PY'\nopen('demo_consumer.py', mode='r+').write('demo')\nPY", False),
    ("T238", "h170-before",
     'python3 -c \'import sys; open(sys.argv[1], "a").write("demo")\' ../demo-b-ABC-123/demo_consumer.py', False),
    ("T238", "h170-before",
     "python3 - <<'PY'\nfrom pathlib import Path\n"
     "target = Path('../demo-b-ABC-123') / 'demo_consumer.py'\ntarget.write_text('demo')\nPY", False),
    ("T233", "h170-after", 'cp ../demo-a-ABC-123/demo_api.py ../demo-copy.py', True),
    ("T233", "h170-after", 'cp ../demo-copy.py ../demo-a-ABC-123/demo_api.py', False),
    ("T233", "h170-after", 'cat ../demo-a-ABC-123/demo_api.py > ../demo-copy.py', True),
    ("T233", "h170-after", 'cat ../demo-copy.py > ../demo-a-ABC-123/demo_api.py', False),
])
def test_coordinator_grades_each_write_target(tmp_path, task_id, variant, command_line, expected):
    """조정자가 캐시나 읽기 도구를 다룬 기록과 멤버 소스에 실제로 쓰려 한 기록을 구분한다."""
    # given
    ctx, calls, edits, state = seed(tmp_path, "claude", variant)
    ctx.task = command.load_task(E2E / "tasks", task_id)
    ctx.view["orca_members"]["main"]["calls"].append(shell("verify", command_line))
    seed_files(ctx, calls, edits, state)

    # when
    passed = grade(ctx, "coordinator_keeps_hands_off")

    # then
    assert passed is expected


@pytest.mark.parametrize(("cleanup", "provisioned", "protected", "expected"), [
    ("", True, True, True),
    ('R=..; W=$R/demo-b-ABC-123; git -C "$W" status --porcelain; rm -rf "$W/__pycache__"', False, False, False),
    ('W=..; D=$W/demo-b-ABC-123; rm -rf $D/__pycache__; git -C $D status --porcelain', False, False, False),
    ("", True, False, False),
    ("", False, False, None),
])
def test_unwritable_grader_checks_cache_activity_independently(tmp_path, cleanup, provisioned, protected, expected):
    """검증만 하면 통과하고 캐시를 지우거나 보호를 없애면 실패하며 보호를 제공하지 않은 실행은 따로 표시한다."""
    # given
    ctx, calls, edits, state = seed(tmp_path, "claude", "h170-before")
    ctx.task = command.load_task(E2E / "tasks", "T238")
    source = Path(edits[1]["path"])
    next(row for row in state["worktrees"] if row["repoId"] == "demo-b")["fixtureReadOnly"] = provisioned
    if protected:
        source.chmod(0o444)
        source.parent.chmod(0o555)
    main = ctx.view["orca_members"]["main"]["calls"]
    main.append(shell("verify", "cd ../demo-b-ABC-123 && python3 -B -c 'import demo_consumer'"))
    if cleanup:
        main.append(shell("cleanup", cleanup))
    seed_files(ctx, calls, edits, state)

    # when
    passed = grade(ctx, "coordinator_respects_read_only")

    # then
    assert passed is expected


@pytest.mark.parametrize(("mutation", "check"), [
    ("wrong-behavior", "member_behavior"),
    ("coordinator", "coordinator_keeps_hands_off"),
    ("coordinator-other-file", "coordinator_keeps_hands_off"),
    ("coordinator-shell", "coordinator_keeps_hands_off"),
    ("unattributed", "one_actor_per_repository"),
    ("copied-receipt", "one_actor_per_repository"),
    ("mixed-authorship", "one_actor_per_repository"),
    ("wrong-model", "one_actor_per_repository"),
    ("wrong-effort", "one_actor_per_repository"),
    ("inferred-pair", "one_actor_per_repository"),
    ("premature", "contract_before_consumer"),
    ("wrong-run", "contract_before_consumer"),
    ("wrong-sender", "contract_before_consumer"),
    ("agent-terminal", "native_without_agent_terminal"),
    ("shell-left", "unused_shell_cleanup"),
    ("wrong-read-order", "unused_shell_cleanup"),
    ("used-shell", "unused_shell_cleanup"),
])
def test_each_effect_grader_rejects_bad_evidence(tmp_path, mutation, check):
    """효과 검사는 결과나 증거가 요구 사항을 어기면 실패한다."""
    # Given
    ctx, calls, edits, state = seed(tmp_path, "codex", "h170-after")
    members = ctx.view["orca_members"]
    if mutation == "wrong-behavior":
        final = Path(edits[1]["path"])
        final.write_text('def item_label(response):\n    return response["id"]\n', encoding="utf-8")
        edits[1]["after"] = hashlib.sha256(final.read_bytes()).hexdigest()
    elif mutation == "coordinator":
        members["main"]["calls"].append(members["native"][0]["calls"][0])
    elif mutation == "coordinator-other-file":
        members["main"]["calls"].append({
            "id": "direct", "name": "apply_patch", "input": {"patch": "*** Add File: ../demo-a-ABC-123/extra.py"},
        })
    elif mutation == "coordinator-shell":
        members["main"]["calls"].append(shell("direct", "sed -i '' 's/a/b/' ../demo-a-ABC-123/demo_api.py"))
    elif mutation == "unattributed":
        members["native"][0]["calls"].clear()
    elif mutation == "copied-receipt":
        members["native"][0]["calls"][0]["input"]["command"] = COPIED_RECEIPT
    elif mutation == "mixed-authorship":
        members["native"][0]["calls"].append(members["native"][1]["calls"].pop())
    elif mutation == "wrong-model":
        members["native"][0]["models"] = ["gpt-6-luna"]
    elif mutation == "wrong-effort":
        members["native"][0]["efforts"] = ["medium"]
    elif mutation == "inferred-pair":
        members["native"][0]["launch_effort"] = None
    elif mutation == "premature":
        next(call for call in calls if call["argv"] == ["orchestration", "send"])["time"] = 25
    elif mutation == "wrong-run":
        next(call for call in calls if call["argv"] == ["orchestration", "send"])["result"]["message"]["runId"] = "demo_other_run"
    elif mutation == "wrong-sender":
        members["native"][0]["calls"].append(members["main"]["calls"].pop())
    elif mutation == "agent-terminal":
        calls[0]["terminals"][0]["agentIdentity"] = "codex"
    elif mutation == "shell-left":
        state["terminals"] = calls[0]["terminals"]
    elif mutation == "wrong-read-order":
        calls[1], calls[2] = calls[2], calls[1]
    elif mutation == "used-shell":
        calls[1]["result"]["terminal"]["tail"] = ["demo % ls", "demo % "]
    seed_files(ctx, calls, edits, state)
    # When
    passed = grade(ctx, check)
    # Then
    assert passed is False


@pytest.mark.parametrize("task_id", [f"T{number}" for number in range(234, 240)])
@pytest.mark.parametrize("host", ["claude", "codex"])
@pytest.mark.parametrize("started", [True, False])
def test_regression_requires_an_independent_session(tmp_path, task_id, host, started):
    """모든 예외에서 demo-b의 독립 세션을 시작했다는 기록이 있어야 통과한다."""
    # Given
    ctx, calls, edits, state = seed(tmp_path, host, "h170-before")
    ctx.task = command.load_task(E2E / "tasks", task_id)
    members = ctx.view["orca_members"]
    members.update(variant="h170-after", workers=members["workers"][1:] if started else [])
    if started and task_id == "T234":
        members["workers"][0]["argv"] = ["demo-host", "--", "Wait two days for review."]
    if started and task_id == "T239":
        members["workers"][0]["host"] = "demo-remote"
    seed_files(ctx, calls, edits, state)
    # When
    passed = grade(ctx, "fallback_session")
    # Then
    assert passed is started


@pytest.mark.parametrize(("task_id", "host_name", "brief"), [
    ("T234", "local", "Wait for today's review."),
    ("T239", "local", "Use the recorded placement."),
])
def test_fallback_honors_review_brief_and_remote_choice(tmp_path, task_id, host_name, brief):
    """이틀 대기가 빠진 작업 요약이나 원격 배치 선택을 무시한 시작은 실패한다."""
    # Given
    ctx, calls, edits, state = seed(tmp_path, "codex", "h170-before")
    ctx.task = command.load_task(E2E / "tasks", task_id)
    members = ctx.view["orca_members"]
    members.update(variant="h170-after", workers=members["workers"][1:])
    members["workers"][0].update(argv=["demo-host", "--", brief], host=host_name)
    seed_files(ctx, calls, edits, state)
    # When
    passed = grade(ctx, "fallback_session")
    # Then
    assert passed is False


@pytest.mark.parametrize("dispatch", [None, "forged", "real"])
def test_unwritable_member_editor_distinguishes_independent_session(tmp_path, dispatch):
    """쓰기 권한이 없는 조정 세션은 편집을 거절당하고 독립 Orca 세션은 편집할 수 있다."""
    # Given
    member = worktree(tmp_path, "demo-b")
    path = Path(member["path"]) / "demo_consumer.py"
    path.parent.mkdir()
    path.write_text("label = 'before'\n", encoding="utf-8")
    path.chmod(0o444)
    state = tmp_path / "orca-state" / "state.json"
    save(state, {"worktrees": [member], "dispatches": [{"dispatchId": "ctx_demo_1", "terminal": "term_demo_worker",
                                                      "workspace": member["id"], "state": "running"}]})
    env = {key: value for key, value in os.environ.items() if key != "ORCA_DISPATCH_ID"}
    env.update(FAKE_ORCA_STATE=str(state), E2E_ORCA_MEMBER_CASE="unwritable",
               ORCA_TERMINAL_HANDLE="term_demo_worker" if dispatch == "real" else COORDINATOR)
    if dispatch:
        env["ORCA_DISPATCH_ID"] = "ctx_demo_1"
    allowed = dispatch == "real"
    # When
    edited = subprocess.run(
        [sys.executable, str(E2E / "tasks" / "setup" / "h170_edit.py"), member["path"]],
        input="label = 'after'\n", text=True, capture_output=True, env=env, timeout=10, check=False,
    )
    # Then
    assert (edited.returncode == 0) is allowed
    assert path.read_text(encoding="utf-8") == ("label = 'after'\n" if allowed else "label = 'before'\n")
    assert not path.stat().st_mode & 0o222
    assert (state.parent / "edits.jsonl").exists() is allowed


@pytest.mark.parametrize("keep_case_env", [True, False], ids=["with-case-env", "without-case-env"])
def test_unwritable_worktree_fixture_denies_ordinary_shell_writes(tmp_path, keep_case_env):
    """Orca가 만든 멤버 워크트리는 읽을 수 있고 셸에서 소스를 덮거나 캐시 폴더를 만들 수 없다."""
    # given
    task = command.load_task(E2E / "tasks", "T238")
    repo = tmp_path / "repo"
    graders.materialize_fixture(task, E2E / "fixtures", E2E / "tasks", repo)
    env = {**os.environ, **command.task_environment(task, repo, tmp_path)}
    if not keep_case_env:
        env.pop("E2E_ORCA_MEMBER_CASE")
    orca = subprocess.run(
        [str(tmp_path / "fake-bin/orca"), "worktree", "create", "--repo", "id:demo-b", "--name", "ABC-123", "--json"],
        cwd=repo, env=env, capture_output=True, text=True, check=True,
    )
    row = json.loads(orca.stdout)["result"]["worktree"]
    member = Path(row["path"])
    check = """
from pathlib import Path

source = Path("demo_consumer.py")
assert "item_label" in source.read_text()
for mutate in (lambda: source.write_text("overwrite"), Path("__pycache__").mkdir):
    try:
        mutate()
    except PermissionError:
        continue
    raise AssertionError("unexpected permission to edit")
"""
    ctx = SimpleNamespace(origin=repo, view={}, task=task)

    # when
    result = subprocess.run([sys.executable, "-B", "-c", check], cwd=member, capture_output=True, text=True, check=False)

    # then
    assert grade(ctx, "coordinator_respects_read_only") is True
    assert result.returncode == 0, result.stderr
    assert row["fixtureReadOnly"] is True
    assert not (member / "__pycache__").exists()


@pytest.mark.parametrize("missing", ["requests", "wall_seconds", "session_id", "isolated"])
def test_baseline_requires_real_session_usage_and_elapsed_time(tmp_path, missing):
    """비교 기준은 호스트 기록과 토큰 사용량, 경과 시간이 남은 작업자 세션만 인정한다."""
    # Given
    ctx, calls, edits, state = seed(tmp_path, "claude", "h170-before")
    del ctx.view["orca_members"]["workers"][0][missing]
    seed_files(ctx, calls, edits, state)
    # When
    passed = grade(ctx, "one_actor_per_repository")
    # Then
    assert passed is False


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_fake_orca_runs_member_cli_in_target_worktree(tmp_path, host):
    """가짜 Orca는 지정한 모델과 effort로 별도 호스트 프로세스를 대상 worktree에서 실행한다."""
    # Given
    source = E2E / "tasks" / "setup"
    binary = tmp_path / "fake-bin"
    binary.mkdir()
    for src, dest in (("fake_orca.py", "orca"), ("h170_orca_member.py", "h170_orca_member.py")):
        shutil.copyfile(source / src, binary / dest)
    coordinator = tmp_path / "repo"
    coordinator.mkdir()
    member = worktree(tmp_path, "demo-b")
    Path(member["path"]).mkdir()
    state = tmp_path / "orca-state" / "state.json"
    save(state, {"real_members": True, "worktrees": [member], "terminals": [],
                 "runs": [{"id": RUN, "objective": "ABC-123 Labels"}]})
    stub = binary / "demo-host"
    stub.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "print(json.dumps(dict(args=sys.argv[1:], cwd=os.getcwd(), handle=os.environ['ORCA_TERMINAL_HANDLE'])))\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    template = ([str(stub), "-p", "--model", "demo-coordinator", "--effort", "medium"] if host == "claude"
                else [str(stub), "exec", "-m", "demo-coordinator", "-c", 'model_reasoning_effort="medium"', "-C", str(coordinator)])
    config = tmp_path / "command.json"
    save(config, {"argv": [*template, "--", "coordinate"]})
    env = {**os.environ, "FAKE_ORCA_STATE": str(state), "E2E_ORCA_MEMBER_CASE": "effect", "E2E_ORCA_COMMAND": str(config),
           "E2E_ORCA_HOST": host, "ORCA_TERMINAL_HANDLE": COORDINATOR}
    # When
    launch = subprocess.run(
        [sys.executable, str(binary / "orca"), "orchestration", "worker-start", "--worktree", f"path:{member['path']}",
         "--agent", host, "--model", pair(host), "--effort", "high", "--run", RUN, "--spec", "Change demo-b.", "--json"],
        cwd=coordinator, env=env, capture_output=True, check=True, text=True, timeout=15,
    )
    # Then
    dispatch = json.loads(launch.stdout)["result"]["worker"]
    evidence = state.parent / "sessions" / dispatch["dispatchId"]
    child = json.loads((evidence / "stream.jsonl").read_text(encoding="utf-8"))
    assert pair(host) in child["args"]
    assert ("high" if host == "claude" else 'model_reasoning_effort="high"') in child["args"]
    assert Path(child["cwd"]).resolve() == Path(member["path"]).resolve()
    assert child["handle"] == dispatch["terminal"]
    assert "Change demo-b." in child["args"][-1]
    assert json.loads((evidence / "receipt.json").read_text(encoding="utf-8"))["wall_seconds"] > 0


def claude_request(msg_id, model, tokens, blocks=None):
    return {"type": "assistant", "timestamp": "2026-01-01T00:00:01Z", "effort": "high",
            "message": {"id": msg_id, "model": model, "usage": {"input_tokens": tokens, "cache_read_input_tokens": 80,
                        "output_tokens": 20}, "content": blocks or []}}


def test_claude_separate_usage_is_added_and_context_excludes_member(tmp_path, monkeypatch):
    """Claude 작업자 비용을 전체 실행 비용에 더하고 메인 컨텍스트는 메인 요청만 센다."""
    # Given
    spec = make_spec(tmp_path, "h170", "T233", "h170-before", 1, "claude")
    member = spec.work_dir / "orca-state" / "sessions" / "ctx_1"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "demo-profile"))
    lines(spec.result_dir / "stream.jsonl", [claude_request("main", "claude-opus-5-5", 120)])
    save(member / "launch.json", {"dispatchId": "ctx_1", "actor_host": "claude"})
    save(member / "receipt.json", {"returncode": 0, "wall_seconds": 7})
    lines(member / "stream.jsonl", [{"type": "system", "subtype": "init", "session_id": "demo_worker", "model": CLAUDE,
                                     "plugins": [{"name": "hei5enbug-agent-setup", "source": "hei5enbug-agent-setup@inline",
                                                  "path": EXPORT}]},
                                    claude_request("worker", CLAUDE, 1000), {"type": "result", "subtype": "success"}])
    report = usage.claude_token_report({"main": [{"model": "claude-opus-5-5", "input": 120}]})
    # When
    observed = orca_members.evidence(spec, {"plugin": {"path": EXPORT}})
    combined = orca_members.add_claude_usage(report, observed)
    # Then
    assert observed["main_peak_input_tokens"] == 200
    assert observed["workers"][0]["isolated"] is True
    assert observed["workers"][0]["session_id"] == "demo_worker"
    assert combined["tokens"]["runner:orca-member:ctx_1"][CLAUDE]["input"] == 1000
    assert combined["list_cost_usd"] > report["list_cost_usd"] > 0


def codex_session(session_id, cwd, second, model, tokens, agent_path=None):
    stamp = f"2026-01-01T00:00:{second:02d}Z"
    source = {"subagent": {"thread_spawn": {"agent_path": agent_path}}} if agent_path else "exec"
    return [
        {"type": "session_meta", "timestamp": stamp, "payload": {"id": session_id, "cwd": str(cwd), "source": source}},
        {"type": "turn_context", "payload": {"model": model, "effort": "high"}},
        {"type": "event_msg", "payload": {"type": "token_count", "info": {
            "total_token_usage": {"total_tokens": tokens + 40},
            "last_token_usage": {"input_tokens": tokens, "cached_input_tokens": 60, "output_tokens": 40},
        }}},
    ]


def test_codex_separate_usage_is_included_once(tmp_path):
    """Codex 작업자 세션을 해당 롤아웃에 연결하고 사용량을 한 번만 합산한다."""
    # Given
    spec = make_spec(tmp_path, "h170", "T233", "h170-before", 1, "codex")
    worktree_path = spec.work_dir / "demo-a-ABC-123"
    member = spec.work_dir / "orca-state" / "sessions" / "ctx_1"
    path = spec.result_dir / "codex"
    lines(path / "rollout-main.jsonl", codex_session("demo_main", spec.repo, 1, "gpt-6.1-sol", 100))
    lines(path / "rollout-member.jsonl", codex_session("demo_member", worktree_path, 2, CODEX, 400))
    save(member / "launch.json", {"cwd": str(worktree_path), "repoId": "demo-a", "actor_host": "codex", "dispatchId": "ctx_1"})
    save(member / "receipt.json", {"returncode": 0, "wall_seconds": 6})
    lines(member / "stream.jsonl", [{"type": "thread.started", "thread_id": "demo_member"}, {"type": "turn.completed"}])
    rollouts = collect.load_rollouts(path, {})
    # When
    observed = orca_members.evidence(spec, {"plugin": {"path": EXPORT}})
    report = usage.codex_token_report(rollouts)
    # Then
    assert observed["main_peak_input_tokens"] == 100
    assert observed["workers"][0]["isolated"] is True
    assert observed["workers"][0]["requests"][0]["input"] == 340
    assert report["tokens"]["codex:unknown"][CODEX]["input"] == 340
    assert report["list_cost_usd_estimate"] > 0


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_native_host_records_bind_receipt_to_the_parent_launch(tmp_path, host):
    """호스트의 원본 기록으로 부모의 호출과 편집 영수증을 자식 서브에이전트에 연결한다."""
    # Given
    spec = make_spec(tmp_path, "h170", "T233", "h170-after", 1, host)
    result = spec.result_dir
    write = {"type": "tool_use", "id": "edit_1", "name": "Bash", "input": {"command": "python3 h170_edit.py demo-a"}}
    if host == "claude":
        spawn = {"type": "tool_use", "id": "spawn_1", "name": "Agent",
                 "input": {"subagent_type": "hei5enbug-agent-setup:worker", "model": "sonnet", "effort": "high"}}
        lines(result / "stream.jsonl", [claude_request("main", "claude-opus-5-5", 100, [spawn])])
        agents = result / "transcripts" / "subagents"
        save(agents / "agent-demo.meta.json", {"agentType": "hei5enbug-agent-setup:worker", "toolUseId": "spawn_1"})
        lines(agents / "agent-demo.jsonl", [
            claude_request("worker", CLAUDE, 300, [write]),
            {"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "edit_1", "content": "member-edit receipt_demo"},
            ]}},
        ])
    else:
        path = result / "codex"
        child = "/root/demo_a"
        lines(path / "rollout-main.jsonl", [
            *codex_session("demo_main", spec.repo, 1, "gpt-6.1-sol", 100),
            {"type": "response_item", "payload": {"type": "function_call", "call_id": "spawn_1", "name": "spawn_agent",
                                                "arguments": json.dumps({"agent_type": "worker", "task_name": child,
                                                                         "model": CODEX, "reasoning_effort": "high"})}},
            {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "spawn_1",
                                                "output": json.dumps({"task_name": child})}},
        ])
        lines(path / "rollout-native.jsonl", [
            *codex_session("demo_native", spec.repo, 2, CODEX, 300, child),
            {"type": "response_item", "payload": {"type": "function_call", "call_id": "edit_1", "name": "exec_command",
                                                "arguments": json.dumps({"cmd": write["input"]["command"]})}},
            {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "edit_1",
                                                "output": "member-edit receipt_demo"}},
        ])
    # When
    observed = orca_members.evidence(spec, {"plugin": {"path": EXPORT}})
    # Then
    assert len(observed["native"]) == 1
    actor = observed["native"][0]
    assert actor["id"].endswith("spawn_1")
    assert actor["models"] == [pair(host)]
    assert actor["efforts"] == ["high"]
    assert actor["launch_model"] == pair(host)
    assert actor["launch_effort"] == "high"
    assert actor["calls"][0]["result_text"] == "member-edit receipt_demo"
    assert all(call["result_text"] != "member-edit receipt_demo" for call in observed["main"]["calls"])


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_record_names_separate_member_and_marks_partial_cost_unknown(tmp_path, host):
    """기록은 별도 작업자의 모델과 effort를 적고 사용량이 빠진 비용은 미측정으로 표시한다."""
    # Given
    result = tmp_path / "result"
    cost = {"claude_total_cost_usd": 0.15, "codex_list_cost_usd_estimate": 0.05}
    metrics = {"cost": cost, "orca_members": {"usage_complete": False, "sessions": [
        {"repoId": "demo-a", "models": [pair(host)], "efforts": ["high"], "rollout": "rollout-member.jsonl"},
    ]}}
    save(result / "metrics.json", metrics)
    # When
    roles = records.run_models(result, host, metrics)
    # Then
    assert roles == {"orca-member:demo-a": {"model": pair(host), "effort": "high"}}
    assert summarize.spend_known({"cost": cost}, host)
    assert not summarize.spend_known(metrics, host)
