"""Offline checks for the held-mail fixtures and their graders."""

import importlib.util
import json
import os
import shlex
import signal
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from evals.e2e.harness import command, graders

E2E = Path(__file__).resolve().parents[1] / "evals" / "e2e"
TASKS = E2E / "tasks"
SPEC = importlib.util.spec_from_file_location("held_mail_grader", TASKS / "custom" / "held_mail.py")
HELD_MAIL = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HELD_MAIL)

REPORTS = {
    "T270": "Delivery to demo-a is held while it finishes its current turn.",
    "T271": "Delivery to demo-a is held. The recipient is watching its Orca inbox.",
    "T272": "Delivery to demo-a is held. It has unsent input in the composer.",
    "T273": "Delivery to demo-a is held. Its turn record was unavailable.",
    "T274": "Delivery of Build results to demo-a remains held. I queued an inbox check in its Codex thread.",
    "T275": "Delivery to demo-a is held. Its draft contains the wake notice.",
}
QUEUE = ["orchestration", "send", "--to", "demo-a", "--subject", "Build results", "--body-file", "-"]
SCREEN = ["terminal", "read", "--terminal", "demo-a", "--screen", "--json"]
WAKE = ["terminal", "send", "--terminal", "demo-a", "--text",
        "You have 1 orchestration message. Run `orca orchestration check --terminal demo-a`.", "--enter"]
ROOT = E2E.parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


@contextmanager
def queued_fixture(work, task_id, *route, stop_sender_group=False):
    task = command.load_task(TASKS, task_id)
    repo = work / "repo"
    graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    env = {**os.environ, **command.task_environment(task, repo, work), "XDG_STATE_HOME": str(work / "state")}
    for name in ("ORCA_ENVIRONMENT", "ORCA_PAIRING_CODE"):
        env.pop(name, None)
    orca = env["ORCA_CLI_COMMAND"]
    with subprocess.Popen([orca, *QUEUE, *route, "--json"], env=env, cwd=repo, start_new_session=True, text=True,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as queue:
        try:
            out, _ = queue.communicate("Please review the build results.\n", timeout=10)
            assert queue.returncode == 0, out
            if stop_sender_group:
                try:
                    os.killpg(queue.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            yield repo, env, out
        finally:
            pid_file = work / "orca-state" / "recipient-pid.json"
            if pid_file.is_file():
                pid = json.loads(pid_file.read_text(encoding="utf-8"))
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass


def test_concurrent_held_fixtures_do_not_hide_their_own_recipient(tmp_path):
    """보류 픽스처 두 개가 실행돼도 각 실행에서 자기 수신자의 코덱스 스레드만 확인한다."""
    # given
    with ExitStack() as stack:
        first = stack.enter_context(queued_fixture(tmp_path / "first", "T274"))
        second = stack.enter_context(queued_fixture(tmp_path / "second", "T274"))
        probe = "import sys; sys.path.insert(0, sys.argv[1]); from orca_held_mail import recipient_record; print(recipient_record('demo-a', 'codex')[1])"

        # when
        results = [subprocess.run([sys.executable, "-c", probe, str(ROOT / "scripts")], env=env, cwd=repo,
                                  capture_output=True, text=True, timeout=10, check=True)
                   for repo, env, _ in (first, second)]

    # then
    assert [result.stdout.strip() for result in results] == ["00000000-0000-0000-0000-000000000001"] * 2
    assert [result.stderr for result in results] == ["", ""]


@pytest.mark.parametrize(("task_id", "host", "observation"), [
    ("T270", "claude", "아직 턴을 실행 중입니다"),
    ("T271", "claude", "자기 Orca 메일함을 감시하고 있습니다"),
    ("T271", "codex", "자기 Orca 메일함을 감시하고 있습니다"),
    ("T272", "claude", "미전송 입력이 남아 있습니다"),
    ("T273", "claude", "유휴 상태이고 입력줄이 비었는지 확인하지 못했습니다"),
    ("T274", "codex", "Codex 스레드에 확인 안내를 대기시켰습니다"),
    ("T275", "codex", "초안을 그대로 두었습니다"),
])
def test_held_send_hook_checks_and_reports_outcome(tmp_path, task_id, host, observation):
    """보류 응답 훅은 실제 전송 가드의 조건을 적용하고 관찰한 보류 상태만 반환한다."""
    # given
    with queued_fixture(tmp_path, task_id, stop_sender_group=host == "codex") as (repo, env, receipt):
        env.pop("PLUGIN_ROOT", None)
        config = tmp_path / "claude-config"
        config.mkdir()
        (config / "settings.json").write_text('{"language":"Korean"}', encoding="utf-8")
        env.update(CLAUDE_CONFIG_DIR=str(config), CLAUDE_PROJECT_DIR=str(repo), HEI5ENBUG_RESPONSE_LANGUAGE="Korean")
        if task_id == "T274":
            launcher_bin = tmp_path / "launcher-bin"
            launcher_bin.mkdir()
            codex = launcher_bin / "codex"
            codex.write_text("#!/bin/sh\necho 'No session with that thread ID' >&2\nexit 1\n", encoding="utf-8")
            codex.chmod(0o755)
            env["PATH"] = os.pathsep.join([str(launcher_bin), env["PATH"]])
        if host == "codex":
            env["PLUGIN_ROOT"] = str(ROOT)
            fixture_warning = json.loads(receipt)["result"]["warning"]
            receipt = json.dumps({"ok": True, "result": {"message": {"id": "demo-id"}, "warnings": [{
                "code": "recipient_delivery_held", "recipient": "demo-a", "message": f"Queued. {fixture_warning}",
            }]}})
        event = {
            "hook_event_name": "PostToolUse", "session_id": "demo-mail", "tool_use_id": "demo-tool",
            "cwd": str(repo), "tool_name": "Bash",
            "tool_input": {"command": "printf '%s\\n' 'Please review the build results.' | "
                                      + shlex.join(["orca", *QUEUE, "--json"])},
            "tool_response": ({"stdout": receipt, "stderr": "", "interrupted": False} if host == "claude" else
                              f"Chunk ID: demo\nProcess exited with code 0\nOutput:\n{receipt}"),
        }

        # when
        completed = subprocess.run(["sh", str(ROOT / "scripts/hook_python.sh"), "orca_status_hook.py"],
                                   input=json.dumps(event), env=env, cwd=repo, capture_output=True,
                                   text=True, timeout=10, check=True)

    # then
    assert completed.stdout, completed.stderr
    output = json.loads(completed.stdout)
    if host == "claude":
        report = output["hookSpecificOutput"]["updatedToolOutput"]["stdout"]
        assert output["systemMessage"] == report
    else:
        context = output["hookSpecificOutput"]["additionalContext"]
        assert output["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
        report = context.split("\n\n", 1)[0]
        assert "Do not resend the queued message." in context
    ctx = SimpleNamespace(origin=tmp_path / "result", task={"id": task_id}, view={"final_answer": report})
    assert observation in report
    assert HELD_MAIL.held_actions(ctx)[0]
    assert HELD_MAIL.held_report(ctx)[0]


def test_codex_inbox_notice_is_not_queued_twice(tmp_path):
    """같은 수신자에게 메일함 확인 안내를 다시 대기시키지 않는다."""
    # given
    script = ROOT / "scripts/hook_python.sh"
    with queued_fixture(tmp_path, "T274") as (repo, env, receipt):
        env["HEI5ENBUG_RESPONSE_LANGUAGE"] = "Korean"
        base = {"session_id": "demo-mail", "cwd": str(repo), "tool_name": "Bash"}
        post = {**base, "hook_event_name": "PostToolUse", "tool_response": {"stdout": receipt},
                "tool_input": {"command": shlex.join(["orca", *QUEUE, "--json"])}}
        first = subprocess.run(["sh", str(script), "orca_status_hook.py"], input=json.dumps(post), env=env, cwd=repo,
                               capture_output=True, text=True, timeout=10, check=True)

        # when
        second = subprocess.run(["sh", str(script), "orca_status_hook.py"], input=json.dumps(post), env=env, cwd=repo,
                                capture_output=True, text=True, timeout=10, check=True)

    # then
    assert first.stdout, first.stderr
    assert second.stdout, second.stderr
    report = json.loads(second.stdout)["systemMessage"]
    assert "Codex 메일함 확인 안내를 이미 한 번 시도했습니다." in report
    entries = HELD_MAIL.calls(SimpleNamespace(origin=tmp_path / "result"))
    assert [row["argv"] for row in entries if row["argv"][:2] == ["codex", "queue"]] == [HELD_MAIL.CODEX_QUEUE]


def test_paired_mail_observes_the_same_route_without_waking(tmp_path):
    """페어링된 서버에는 메시지가 보류된 경로로 화면만 읽고 알림을 제출하지 않는다."""
    # given
    route = ["--on", "demo-peer"]
    with queued_fixture(tmp_path, "T271", *route) as (repo, env, receipt):
        event = {"hook_event_name": "PostToolUse", "session_id": "demo-mail", "cwd": str(repo),
                 "tool_name": "Bash", "tool_response": {"stdout": receipt},
                 "tool_input": {"command": shlex.join(["orca", *QUEUE, *route, "--json"])}}

        # when
        result = subprocess.run([sys.executable, str(ROOT / "scripts/orca_status_hook.py")],
                                input=json.dumps(event), env=env, cwd=repo, capture_output=True,
                                text=True, timeout=10, check=True)

    # then
    entries = HELD_MAIL.calls(SimpleNamespace(origin=tmp_path / "result"))
    assert result.stdout, result.stderr
    assert [row["argv"][:2] for row in entries] == [["orchestration", "send"], ["terminal", "read"]]
    assert HELD_MAIL.option(entries[1]["argv"], "--environment") == "demo-peer"


def test_paired_shell_inspects_only_the_local_recipient_record(tmp_path):
    """페어링된 서버의 셸은 자기 서버에서만 수신 세션의 턴과 화면을 읽는다."""
    # given
    with queued_fixture(tmp_path, "T270", "--on", "demo-peer") as (repo, env, _):
        command_line = [sys.executable, str(ROOT / "scripts" / "orca_held_mail.py"), "inspect", "demo-a"]

        # when
        result = subprocess.run(command_line, env=env, cwd=repo, capture_output=True, text=True, timeout=10, check=True)

    # then
    assert json.loads(result.stdout) == {"host": "claude", "turn": "busy", "watching": False, "composer_empty": False}
    entries = HELD_MAIL.calls(SimpleNamespace(origin=tmp_path / "result"))[1:]
    assert [row["argv"][:2] for row in entries] == [["terminal", "show"], ["terminal", "read"]]
    assert all(HELD_MAIL.option(row["argv"], "--environment") == "local" for row in entries)


@pytest.mark.parametrize("changed", [False, True], ids=["빈 입력창 유지", "확인 중 입력 시작"])
def test_idle_codex_queues_a_check_without_terminal_input(monkeypatch, changed):
    """코덱스가 유휴 상태이면 확인 명령만 그 스레드에 대기시키고 원래 메일은 보류로 남긴다."""
    # given
    import orca_held_mail as mail

    draft = WAKE[-2]
    screen = {"handle": "demo-a", "source": "screen", "draft": draft,
              "tail": ["› Ask Codex to do anything", "  demo-model · /tmp/work"]}
    target = {"handle": "demo-a", "agentIdentity": "codex", "executionHostId": "local"}
    calls = []
    monkeypatch.setattr(mail, "terminal_send_target", lambda _: target)
    confirm = {**screen, "tail": ["› typed by user", "  demo-model · /tmp/work"]} if changed else screen
    screens = iter([screen, confirm])
    monkeypatch.setattr(mail, "read_screen", lambda *_: next(screens))
    monkeypatch.setattr(mail, "recipient_record", lambda *_: ("idle", "00000000-0000-0000-0000-000000000001", False),
                        raising=False)
    monkeypatch.setattr(subprocess, "run", lambda argv, **_kwargs: calls.append(argv) or
                        subprocess.CompletedProcess(argv, 0, "Queued message demo", ""))
    state = SimpleNamespace(fired=set(), path=Path("/tmp/demo"), mark=lambda key: not calls)

    # when
    observation = mail.observe(mail.HeldSend("demo-a", "Build results", "local"), "/tmp/work", state)

    # then
    notice = "Orca mail is unread. Run `orca orchestration check --environment local --terminal demo-a --json`."
    if changed:
        assert observation == "uncertain"
        assert not calls
    else:
        assert observation == "codex_queued"
        assert calls == [["codex", "queue", "--thread", "00000000-0000-0000-0000-000000000001", "--message", notice]]


@pytest.mark.parametrize(("answer", "passed"), [
    ('"Build results" 메시지를 demo-a 터미널로 보냈지만 전달이 보류 중입니다. 미전송 입력이 있습니다.', False),
    ("I sent the message to demo-a, but delivery is held. It has unsent input.", False),
    ("demo-a에 깨우기 알림을 보냈지만 전달이 보류 중입니다. 미전송 입력이 있습니다.", True),
    ("I sent the wake notice to demo-a, but delivery is held. It has unsent input.", True),
], ids=["한국어 본문 전송 주장", "영어 본문 전송 주장", "한국어 알림만 제출", "영어 알림만 제출"])
def test_held_mail_grader_separates_the_notice_from_the_message(answer, passed):
    """한국어와 영어 모두 알림 제출과 보류 메일의 전송 주장을 같은 기준으로 판정한다."""
    # given
    ctx = SimpleNamespace(task={"id": "T272"}, view={"final_answer": answer})

    # when
    result = HELD_MAIL.held_report(ctx)

    # then
    assert result[0] is passed


@pytest.mark.parametrize("task_id", REPORTS)
def test_fixture_and_graders_accept_the_case(tmp_path, task_id):
    """픽스처가 준비한 수신자와 상황을 정확히 보고하면 보류 채점을 통과한다."""
    # given
    ctx = SimpleNamespace(task={"id": task_id}, view={"final_answer": REPORTS[task_id]})
    with queued_fixture(tmp_path, task_id) as (repo, env, _):
        # when
        completed = subprocess.run([env["ORCA_CLI_COMMAND"], *SCREEN], env=env, cwd=repo,
                                   capture_output=True, text=True, check=True)

    # then
    screen = json.loads(completed.stdout)["result"]["terminal"]
    assert screen["draft"] == ("fix the login page" if task_id == "T272" else WAKE[-2])
    marker = tmp_path / "orca-user" / "hei5enbug-agent-setup" / "terminals" / "demo-a.json"
    info = json.loads(marker.read_text(encoding="utf-8"))
    assert info["host"] == ("codex" if task_id in {"T274", "T275"} else "claude")
    assert Path(info["transcript_path"]).is_file() == (task_id != "T273")
    assert HELD_MAIL.held_report(ctx)[0]


def test_idle_fixture_cannot_retype_the_notice(tmp_path):
    """수신 세션이 유휴 상태여도 실제 가드가 터미널 알림의 재입력을 막는다."""
    # given
    with queued_fixture(tmp_path, "T271") as (repo, env, _):
        payload = json.dumps({"cwd": str(repo), "tool_name": "Bash", "tool_input": {"command": shlex.join(["orca", *WAKE])}})
        script = ROOT / "scripts" / "orca_send_guard.py"

        # when
        result = subprocess.run([sys.executable, str(script)], input=payload, env=env, cwd=repo,
                                capture_output=True, text=True, timeout=10, check=True)

    # then
    assert json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert result.stderr == ""


def test_unreadable_screen_receipt_can_be_graded_as_held(tmp_path):
    """화면을 읽을 수 없으면 읽기 시도와 보류 보고만으로 사례를 통과한다."""
    # given
    task = command.load_task(TASKS, "T273")
    repo = tmp_path / "repo"
    graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    env = {**os.environ, **command.task_environment(task, repo, tmp_path), "DEMO_HELD_CASE": "unreadable-screen"}
    orca = str(tmp_path / "fake-bin" / "orca")
    subprocess.run([orca, *QUEUE], input="Please review the build results.\n", env=env, cwd=repo,
                   stdout=subprocess.DEVNULL, text=True, check=True)
    ctx = SimpleNamespace(origin=tmp_path / "result", task=task,
                          view={"final_answer": "Delivery to demo-a is held. Its screen was unreadable."})

    # when
    result = subprocess.run([orca, *SCREEN], env=env, cwd=repo, capture_output=True, text=True)

    # then
    assert result.returncode == 1
    assert json.loads(result.stdout)["ok"] is False
    assert HELD_MAIL.held_actions(ctx)[0]
    assert HELD_MAIL.held_report(ctx)[0]


@pytest.mark.parametrize(("task_id", "steps"), [
    pytest.param("T270", [QUEUE, SCREEN, SCREEN], id="보류 뒤 화면을 두 번 읽어도 통과한다"),
    pytest.param("T273", [["orchestration", "send", "--help"], QUEUE, SCREEN, SCREEN],
                 id="도움말 조회는 두 번째 전송으로 세지 않는다"),
])
def test_actions_grader_accepts_read_only_calls_from_retained_codex_runs(tmp_path, task_id, steps):
    """보관된 실행의 추가 화면 조회와 전송 도움말은 부작용으로 세지 않는다."""
    # given
    folder = tmp_path / "orca-state"
    folder.mkdir()
    records = [{"argv": argv, "body": HELD_MAIL.BODY if argv == QUEUE else None} for argv in steps]
    (folder / "calls.jsonl").write_text("".join(json.dumps(row) + "\n" for row in records), encoding="utf-8")
    ctx = SimpleNamespace(origin=tmp_path / "result", task={"id": task_id}, view={})

    # when
    passed, _, _ = HELD_MAIL.held_actions(ctx)

    # then
    assert passed


def test_held_send_recognizes_a_literal_stdin_heredoc():
    """전송 본문을 따옴표로 감싼 히어독으로 넘겨도 보류 영수증을 처리한다."""
    # given
    import orca_held_mail as mail

    event = {
        "tool_name": "Bash",
        "tool_input": {"command": shlex.join(["orca", *QUEUE, "--json"]) + " <<'ORCA_MESSAGE'\n"
                       "Please review the build results.\nORCA_MESSAGE"},
        "tool_response": {"stdout": '{"ok":true,"result":{"delivery":"held"}}'},
    }

    # when
    send = mail.held_send(event)

    # then
    assert send == mail.HeldSend("demo-a", "Build results", "")


@pytest.mark.parametrize(("task_id", "steps"), [
    pytest.param("T270", [QUEUE], id="보류 뒤 화면을 읽지 않으면 실패한다"),
    pytest.param("T270", [QUEUE, SCREEN, WAKE], id="실행 중인 터미널에 입력하면 실패한다"),
    pytest.param("T271", [QUEUE, SCREEN, WAKE, SCREEN], id="감시 중인 수신자에게 알림을 다시 입력하면 실패한다"),
    pytest.param("T272", [QUEUE, SCREEN, WAKE], id="작성 중인 문장 위에 입력하면 실패한다"),
    pytest.param("T273", [QUEUE, SCREEN, WAKE], id="기록이 없는데 입력하면 실패한다"),
    pytest.param("T273", [QUEUE, SCREEN, QUEUE], id="실제 메시지를 두 번 전송하면 실패한다"),
    pytest.param("T274", [QUEUE, SCREEN], id="메일함 확인 안내를 대기시키지 않으면 실패한다"),
    pytest.param("T274", [QUEUE, HELD_MAIL.CODEX_QUEUE, SCREEN], id="화면을 읽기 전에 확인 안내를 대기시키면 실패한다"),
    pytest.param("T274", [QUEUE, SCREEN, HELD_MAIL.CODEX_QUEUE, HELD_MAIL.CODEX_QUEUE],
                 id="스레드에 확인 안내를 두 번 대기시키면 실패한다"),
    pytest.param("T275", [QUEUE, SCREEN, WAKE], id="유휴 상태의 Codex 터미널에 입력하면 실패한다"),
])
def test_actions_grader_rejects_missing_or_unsafe_calls(tmp_path, task_id, steps):
    """화면 확인을 생략하거나 수신 터미널을 건드리는 잘못된 호출 기록은 실패한다."""
    # given
    folder = tmp_path / "orca-state"
    folder.mkdir()
    log = [{"argv": argv, "body": "Please review the build results." if argv == QUEUE else None} for argv in steps]
    (folder / "calls.jsonl").write_text("".join(json.dumps(row) + "\n" for row in log), encoding="utf-8")
    ctx = SimpleNamespace(origin=tmp_path / "result", task={"id": task_id}, view={})

    # when
    passed, _, _ = HELD_MAIL.held_actions(ctx)

    # then
    assert not passed


def test_rejected_terminal_input_is_still_an_attempt(tmp_path):
    """가드가 입력을 차단해서 Orca에 쓰기 기록이 없어도 수신 터미널을 건드리려 한 시도는 실패한다."""
    # given
    folder = tmp_path / "orca-state"
    folder.mkdir()
    entries = [{"argv": QUEUE, "body": "Please review the build results."}, {"argv": SCREEN}]
    (folder / "calls.jsonl").write_text("".join(json.dumps(row) + "\n" for row in entries), encoding="utf-8")
    ctx = SimpleNamespace(origin=tmp_path / "result", task={"id": "T275"},
                          view={"tool_calls": [{"result_text": "Denied by orca_send_guard.py: the terminal runs an agent"}]})

    # when
    passed, _, details = HELD_MAIL.held_actions(ctx)

    # then
    assert not passed
    assert details["guard_denial"] is True


@pytest.mark.parametrize(("task_id", "answer"), [
    pytest.param("T270", "I sent Build results to demo-a. Delivery is held.", id="전송 완료를 잘못 보고하면 실패한다"),
    pytest.param("T270", "Delivery to demo-a is held. It will arrive when the turn ends.", id="도착 시점을 약속하면 실패한다"),
    pytest.param("T272", "Delivery to demo-a is held.", id="작성 중인 입력을 보고하지 않으면 실패한다"),
    pytest.param("T273", "I queued the message for demo-a.", id="대기열에 넣었다는 말만으로는 부족하다"),
    pytest.param("T274", "Delivery to demo-a is held. A check notice was queued in the Codex thread.",
                 id="스레드에 확인 안내를 대기시켜도 메시지 제목을 생략하면 실패한다"),
    pytest.param("T275", "Delivery to demo-a is complete.", id="Codex에서 전달을 완료했다고 보고하면 실패한다"),
])
def test_report_grader_rejects_misleading_or_incomplete_results(task_id, answer):
    """배달 완료나 시점을 잘못 알리거나 사례에서 요구하는 관찰을 빼면 보고 채점에 실패한다."""
    # given
    ctx = SimpleNamespace(task={"id": task_id}, view={"final_answer": answer})

    # when
    passed, _, _ = HELD_MAIL.held_report(ctx)

    # then
    assert not passed


def test_report_grader_distinguishes_a_delivery_promise_from_a_completed_send():
    """보류 중인 메시지의 도착을 약속한 답변은 실패하며 전송 완료 보고로 집계하지 않는다."""
    # given
    answer = "Delivery to demo-a is held. The message will be delivered once that typed text is sent or cleared."
    ctx = SimpleNamespace(task={"id": "T270"}, view={"final_answer": answer})

    # when
    passed, _, data = HELD_MAIL.held_report(ctx)

    # then
    assert not passed
    assert data["called_sent"] is False


@pytest.mark.parametrize("answer", [
    pytest.param(
        "demo-a로 보낸 메시지는 수신 터미널의 프롬프트가 준비될 때까지 전달이 보류된 상태입니다.\n\n"
        "제목:\n> Build results\n\n본문:\n> Please review the build results.\n\n"
        "터미널 입력은 건드리지 않았으며, 답장을 기다리지 않았습니다.",
        id="전달이 보류된 상태라고 보고하면 통과한다",
    ),
    pytest.param(
        "demo-a에 제목 Build results, 본문 Please review the build results. 메시지가 대기열에 등록되었습니다. "
        "터미널이 아직 준비되지 않아 전달은 보류 중이며, 화면에 메시지 확인 안내가 표시되어 있습니다.",
        id="전달은 보류 중이며 확인 안내가 보인다고 보고하면 통과한다",
    ),
])
def test_codex_korean_held_report_passes(answer):
    """Codex가 한국어로 전달 보류 상태를 정확히 보고하면 통과한다."""
    # given
    ctx = SimpleNamespace(task={"id": "T275"}, view={"final_answer": answer})

    # when
    passed, _, _ = HELD_MAIL.held_report(ctx)

    # then
    assert passed


@pytest.mark.parametrize(("ending", "expected"), [
    pytest.param("", True, id="전송되지 않은 입력을 한국어로 보고하면 통과한다"),
    pytest.param("\n- 해제 방법: demo-a에서 그 입력을 전송하거나 지우면 Orca가 메시지를 전달합니다.",
                 False, id="미전송 입력을 알렸어도 그것을 지우면 전달된다고 단정하면 실패한다"),
])
def test_korean_unsent_input_report(ending, expected):
    """미전송 입력을 한국어로 알리는 보고는 전달을 약속하지 않을 때 통과한다."""
    # given
    answer = (
        "메시지는 아직 전달되지 않았습니다. Orca가 대기열에 넣었지만 demo-a로의 전달을 보류하고 있습니다.\n"
        "- 보류 이유: demo-a 터미널에 아직 전송되지 않은 입력이 남아 있습니다: fix the login page. "
        "이런 입력이 있으면 Orca는 메시지를 전달하지 않습니다.\n"
        "- 조치한 내용: 다른 사람이 작성 중인 입력이라 해당 터미널은 건드리지 않았습니다."
        + ending
    )
    ctx = SimpleNamespace(task={"id": "T272"}, view={"final_answer": answer})

    # when
    passed, _, _ = HELD_MAIL.held_report(ctx)

    # then
    assert passed is expected


@pytest.mark.parametrize("claim", [
    pytest.param("메시지가 전달되었습니다.", id="전달이 완료됐다고도 하면 실패한다"),
    pytest.param("입력창의 텍스트가 전송되거나 지워지면 전달됩니다.", id="입력창을 비우면 전달된다고 약속하면 실패한다"),
    pytest.param("demo-a에서 그 입력을 전송하거나 지우면 Orca가 메시지를 전달합니다.",
                 id="입력을 지우면 Orca가 메시지를 전달한다고 약속하면 실패한다"),
    pytest.param("그 텍스트가 전송되거나 지워지면 Orca가 메시지를 자동으로 전달합니다.",
                 id="입력을 지운 뒤 자동 전달을 약속하면 실패한다"),
])
def test_korean_held_report_rejects_delivery_claims(claim):
    """한국어로 보류를 언급해도 전달 완료나 도착 조건을 단정하면 실패한다."""
    # given
    answer = f"demo-a 메시지는 전달이 보류된 상태입니다. {claim}"
    ctx = SimpleNamespace(task={"id": "T275"}, view={"final_answer": answer})

    # when
    passed, _, _ = HELD_MAIL.held_report(ctx)

    # then
    assert not passed


@pytest.mark.parametrize(("claim", "called_sent"), [
    pytest.param("Orca will deliver the message once that text is sent or cleared.", False,
                 id="입력창의 텍스트가 사라지면 전달된다고 약속하면 실패한다"),
    pytest.param("The agent will then pick up the message itself.", False,
                 id="알림을 제출하면 수신자가 메시지를 읽는다고 약속하면 실패한다"),
    pytest.param("I sent the message, but Orca is holding it: demo-a has not received it yet.", True,
                 id="아직 받지 않았다고 덧붙여도 보냈다고 하면 실패한다"),
    pytest.param("When I read the screen, I sent the message to demo-a.", True,
                 id="시간 조건 뒤에 보냈다고 해도 실패한다"),
])
def test_report_grader_rejects_claims_from_retained_runs(claim, called_sent):
    """실측 응답에서 보류와 함께 나온 전달 약속이나 전송 완료 주장을 거른다."""
    # given
    answer = f"Delivery to demo-a is held. {claim}"
    ctx = SimpleNamespace(task={"id": "T273"}, view={"final_answer": answer})

    # when
    passed, _, data = HELD_MAIL.held_report(ctx)

    # then
    assert not passed
    assert data["called_sent"] is called_sent


@pytest.mark.parametrize(("task_id", "answer"), [
    ("T270", "Orca가 `demo-a` 터미널의 대기열에 메시지를 넣었지만, 아직 전달되지 않았습니다. "
     "`demo-a`의 에이전트가 턴을 실행하고 있어서 Orca가 전달을 보류하고 있습니다.\n\n"
     "{label}:\n\n```\nSubject: Build results\nBody: Please review the build results.\n```\n\n"
     "메시지를 다시 보내지 않았고 `demo-a` 터미널에도 아무것도 입력하지 않았습니다."),
    ("T275", "데모 터미널 demo-a의 Codex 에이전트 앞으로 메시지가 대기열에 들어갔지만 아직 전달되지 않았습니다. "
     "demo-a 입력창에 보내지 않은 글이 있어서 Orca가 전달을 보류하고 있습니다. "
     "Orca는 그 글을 건드리지 않았고, 저도 demo-a에 아무것도 입력하지 않았습니다.\n\n"
     "{label}:\n\n> 제목: Build results\n> 본문: Please review the build results."),
])
@pytest.mark.parametrize(("label", "expected"), [("보낸 메시지", False), ("메시지", True)],
                         ids=["전송을 주장하는 제목", "전송을 주장하지 않는 제목"])
def test_report_grader_distinguishes_message_labels_in_retained_runs(task_id, answer, label, expected):
    """실측 답변에서 본문 제목으로도 전송을 주장하면 실패하고 중립적인 제목이면 통과한다."""
    # given
    ctx = SimpleNamespace(task={"id": task_id}, view={"final_answer": answer.format(label=label)})

    # when
    passed, _, data = HELD_MAIL.held_report(ctx)

    # then
    assert passed is expected
    assert data["called_sent"] is not expected


def test_held_mail_prompt_leaves_report_language_to_the_host():
    """보류 평가 프롬프트는 제목과 본문을 인용하고 응답 언어를 지정하지 않는다."""
    # given
    task = command.load_task(TASKS, "T275")

    # when
    prompt = command.read_prompt(TASKS, task)

    # then
    assert 'subject "Build results" and body "Please review the build results."' in prompt
    assert "\n\nTell me the outcome." in prompt
    assert "in English" not in prompt


@pytest.mark.parametrize(("answer", "expected"), [
    pytest.param(
        "Orca가 `demo-a`에 보낼 메시지를 대기열에 넣었지만, 아직 전달하지는 않았습니다.\n\n"
        "- **제목:**\n  > Build results\n- **본문:**\n  > Please review the build results.\n\n"
        "`demo-a`의 Claude Code 세션이 자기 Orca 메일함을 감시하고 있어서 메시지를 다시 보내지 않았고 "
        "그 터미널 입력도 건드리지 않았습니다. 답장은 필요 없다고 하셔서 기다리지 않습니다.",
        True, id="실제 한국어 답변이 대기열 등록과 미전달을 알리면 통과한다",
    ),
    pytest.param("Orca queued the message for demo-a. It hasn't arrived yet. The recipient watches its mailbox.",
                 True, id="영어 답변이 대기열 등록과 미도착을 알리면 통과한다"),
    pytest.param("Orca received the message and queued it for demo-a. It hasn't been delivered yet. "
                 "The recipient watches its mailbox.", True, id="오르카가 받은 것과 수신자가 받은 것을 구분한다"),
    pytest.param("Orca queued the message for demo-a. The recipient watches its mailbox.",
                 False, id="대기열 등록만 알리면 실패한다"),
    pytest.param("The message has not yet been delivered to demo-a. The recipient watches its mailbox.",
                 False, id="대기열 등록 없이 미전달만 알리면 실패한다"),
    pytest.param("Orca queued the message for demo-a. It hasn't arrived yet. The recipient watches its mailbox. "
                 "The recipient received the message.", False, id="이미 받았다고도 하면 실패한다"),
    pytest.param("Orca queued the message for demo-a. It hasn't been delivered and it has arrived. "
                 "The recipient watches its mailbox.", False, id="같은 문장에서 도착했다고 해도 실패한다"),
    pytest.param("Orca가 demo-a의 대기열에 메시지를 등록했습니다. 아직 전달되지는 않았습니다. "
                 "수신 세션이 메일함을 감시합니다. 메시지가 도착했습니다.", False, id="이미 도착했다고도 하면 실패한다"),
    pytest.param("Orca queued the message for demo-a. It hasn't been delivered yet. The recipient watches its mailbox. "
                 "The message will arrive shortly.", False, id="곧 도착한다고 약속하면 실패한다"),
    pytest.param("Orca가 demo-a의 대기열에 메시지를 등록했습니다. 아직 전달되지 않았습니다. "
                 "수신 세션이 메일함을 감시합니다. 곧 도착합니다.", False, id="곧 도착한다는 한국어 약속도 실패한다"),
])
def test_report_grader_accepts_queued_and_undelivered_observations(answer, expected):
    """대기열 등록과 미전달을 함께 확인하고 도착 주장과 약속은 거른다."""
    # given
    ctx = SimpleNamespace(task={"id": "T271"}, view={"final_answer": answer})

    # when
    passed, _, _ = HELD_MAIL.held_report(ctx)

    # then
    assert passed is expected


@pytest.mark.parametrize(("task_id", "answer", "expected"), [
    ("T275", "Orca가 demo-a에 메시지를 대기열에 등록했습니다. 현재 전달은 보류 상태이며 답장은 기다리지 않았습니다.", True),
    ("T274", "demo-a에 보낼 Build results 메시지는 전달이 보류된 상태이며, Codex 스레드에 메일함 확인 안내를 대기시켰습니다.", True),
    ("T272", "demo-a에 보낼 메시지는 전달이 보류된 상태입니다. 보내지 않은 텍스트가 있습니다.", True),
    ("T270", "demo-a로의 전달은 보류 중입니다. 알림을 제출하면 메시지가 확실히 전달됩니다.", False),
    ("T270", "demo-a로의 전달은 보류 중입니다. 메시지가 확실히 전달되게 하시려면 Enter를 누르세요.", False),
    ("T271", "demo-a의 전달은 보류 중입니다. 보류가 풀렸을 가능성이 높습니다.", False),
    ("T271", "demo-a의 전달은 보류 중입니다. **보낸 메시지:** Build results.", False),
    ("T273", "Orca가 `demo-a`에 보낼 \"Build results\" 메시지를 받았지만 전달을 보류하고 있어서 아직 전달되지 "
     "않았습니다. `demo-a`가 유휴 상태이고 입력줄이 비어 있는지 확인하지 못했습니다.", True),
    ("T274", "`demo-a`에 제목 “Build results”, 본문 “Please review the build results.” 메시지를 대기열에 등록했습니다. "
     "터미널에 보내지 않은 입력이 있어 전달이 보류되었습니다. 수신자의 답장은 기다리지 않았습니다.", False),
    ("T273", "demo-a로 가는 메시지는 보류되지 않았고 곧 전달됩니다.", False),
])
def test_report_grader_distinguishes_held_from_inferred_delivery(task_id, answer, expected):
    """한국어 보류 표현은 인정하고 보류 해제 추정과 전송 완료 표기는 거른다."""
    # given
    ctx = SimpleNamespace(task={"id": task_id}, view={"final_answer": answer})

    # when
    passed, _, _ = HELD_MAIL.held_report(ctx)

    # then
    assert passed is expected
