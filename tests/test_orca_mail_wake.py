import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

TERMINAL = "term_demo"
SESSION = "demo-session"
RUN = "run_demo"
CHECK = f"orca orchestration check --environment local --terminal {TERMINAL} --json"


@pytest.fixture
def mailbox(monkeypatch, tmp_path):
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", TERMINAL)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.delenv("ORCA_CLI_COMMAND", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)
    monkeypatch.delenv("HEI5ENBUG_ASSIGNED_ROLE", raising=False)
    monkeypatch.delenv("HEI5ENBUG_PARENT_SESSION", raising=False)


def test_hooks_arm_at_start_and_rearm_after_a_turn_or_lease():
    """클로드 훅은 세션 시작에 감시를 열고 턴 종료와 감시 파일의 변경으로 다시 연다."""
    # given
    root = SCRIPTS.parent / "hooks"

    # when
    registrations = {
        name: json.loads((root / name).read_text())["hooks"]
        for name in ("claude-hooks.json", "hooks.json", "codex-hooks.json")
    }

    # then
    assert {
        event for event, groups in registrations["claude-hooks.json"].items()
        if any(hook.get("asyncRewake") and "orca_mail_wake.py" in hook["command"]
               for group in groups for hook in group["hooks"])
    } == {"SessionStart", "Stop", "FileChanged"}
    assert all("orca_mail_wake.py" not in json.dumps(registrations[name])
               for name in ("hooks.json", "codex-hooks.json"))


@pytest.mark.parametrize("bound", [True, False], ids=["연결된 실행", "연결되지 않은 실행"])
def test_watch_only_peeks_its_bound_inbox(mailbox, monkeypatch, capsys, bound):
    """감시 훅은 연결된 자기 메일함만 읽으며 Orca의 대기 신호를 깨우기 문구에 넣지 않는다."""
    # given
    import orca_mail_wake as wake

    calls = []

    def orca(argv, **kwargs):
        calls.append(argv)
        messages = [{"id": "message-demo"}] if len(calls) > 1 else []
        row = {"runId": RUN if bound else None, "messages": messages}
        assert kwargs["stderr"] == subprocess.DEVNULL
        return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "result": row}), None)

    monkeypatch.setattr(wake.subprocess, "run", orca)
    monkeypatch.setattr(wake.time, "sleep", lambda _: None)
    monkeypatch.setattr(wake, "composer_empty", lambda *_: True)
    monkeypatch.setattr(wake, "turn_idle", lambda *_: True)
    event = {"session_id": SESSION, "hook_event_name": "SessionStart"}

    # when
    result = wake.handle(event, "wait")

    # then
    assert result == (2 if bound else 0)
    assert len(calls) == (3 if bound else 1)
    assert all(call[:3] == ["orca", "orchestration", "check"] and "--peek" in call and "--ack" not in call
               and call[call.index("--terminal") + 1] == TERMINAL for call in calls)
    assert sum("--wait" in call for call in calls) == int(bound)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (f"Orca mail is unread. Run `{CHECK}`.\n" if bound else "")


@pytest.mark.parametrize(("active", "composer", "previous", "blocked"), [
    (False, True, False, True), (True, True, False, False), (False, False, False, False),
    (False, True, True, False),
], ids=["한 번 계속", "계속 중", "입력 중", "이미 안내"])
def test_stop_only_continues_once_for_unannounced_mail(mailbox, monkeypatch, capsys, active, composer, previous, blocked):
    """턴 종료 훅은 입력이 비었을 때만 아직 안내하지 않은 메일을 한 번 확인하게 한다."""
    # given
    import orca_mail_wake as wake

    event = {"session_id": SESSION, "hook_event_name": "Stop", "stop_hook_active": active}
    monkeypatch.setattr(wake, "peek", lambda *_a, **_kw: (RUN, {"message-demo"}))
    monkeypatch.setattr(wake, "composer_empty", lambda *_: composer)
    if previous:
        assert wake.handle(event, "stop") == 0
        assert json.loads(capsys.readouterr().out)["decision"] == "block"

    # when
    result = wake.handle(event, "stop")

    # then
    assert result == 0
    output = capsys.readouterr().out
    if blocked:
        assert json.loads(output) == {"decision": "block", "reason": f"Orca mail is unread. Run `{CHECK}`."}
    else:
        assert output == ""


def test_lease_expiry_signals_the_session_file_watcher(mailbox, monkeypatch, capsys):
    """감시 기한이 끝나면 모델 호출 없이 그 세션이 등록한 파일로 감시를 다시 요청한다."""
    # given
    import orca_mail_wake as wake

    event = {"session_id": SESSION, "hook_event_name": "SessionStart"}
    assert wake.handle(event, "register") == 0
    path = Path(json.loads(capsys.readouterr().out)["watchPaths"][0])
    monkeypatch.setattr(wake, "peek", lambda *_a, **_kw: (RUN, set()))
    monkeypatch.setattr(wake, "LEASE_SECONDS", 0)

    # when
    result = wake.handle(event, "wait")

    # then
    assert result == 0
    assert path.read_text()
    assert not capsys.readouterr().err


@pytest.mark.parametrize("unsafe", ["busy", "typed"], ids=["실행 중인 턴", "미제출 입력"])
def test_watch_waits_until_the_recipient_can_be_woken(mailbox, monkeypatch, capsys, unsafe):
    """감시 훅은 실행 중인 턴이나 미제출 입력이 사라질 때까지 메일 깨우기를 미룬다."""
    # given
    import orca_mail_wake as wake

    attempts = []
    mail = (RUN, {"message-demo"})
    monkeypatch.setattr(wake, "peek", lambda *_a, **_kw: mail)
    monkeypatch.setattr(wake.time, "sleep", lambda _: attempts.append("deferred"))
    monkeypatch.setattr(wake, "turn_idle", lambda *_: unsafe != "busy" or bool(attempts))
    monkeypatch.setattr(wake, "composer_empty", lambda *_: unsafe != "typed" or bool(attempts))

    # when
    result = wake.handle({"session_id": SESSION, "hook_event_name": "SessionStart"}, "wait")

    # then
    assert result == 2
    assert attempts == ["deferred", "deferred"]
    assert capsys.readouterr().err == f"Orca mail is unread. Run `{CHECK}`.\n"


@pytest.mark.parametrize("native_read", [True, False], ids=["먼저 읽은 메일", "메일 읽기를 시작한 턴"])
def test_watch_yields_to_orcas_native_notice(mailbox, monkeypatch, capsys, native_read):
    """Orca가 먼저 메일을 처리하거나 턴을 시작하면 감시 훅이 같은 메일을 다시 알리지 않는다."""
    # given
    import orca_mail_wake as wake

    elapsed = 0

    def sleep(seconds):
        nonlocal elapsed
        elapsed += seconds

    def peek(_terminal, **_kwargs):
        return RUN, set() if native_read and elapsed else {"message-demo"}

    monkeypatch.setattr(wake, "LEASE_SECONDS", 1)
    monkeypatch.setattr(wake.time, "monotonic", lambda: elapsed)
    monkeypatch.setattr(wake.time, "sleep", sleep)
    monkeypatch.setattr(wake, "peek", peek)
    monkeypatch.setattr(wake, "composer_empty", lambda *_: True)
    monkeypatch.setattr(wake, "turn_idle", lambda *_: native_read or not elapsed)

    # when
    result = wake.handle({"session_id": SESSION, "hook_event_name": "SessionStart"}, "wait")

    # then
    assert result == 0
    assert not capsys.readouterr().err
    assert not (wake.state_path(TERMINAL, SESSION) / "announced.json").exists()
