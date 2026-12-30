"""Which app a session uses, how it starts sessions in Herdr, and how it sends a message there."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import herdr_command  # noqa: E402
import herdr_message  # noqa: E402
import herdr_placement  # noqa: E402
import role_runner_child  # noqa: E402
import session_app  # noqa: E402
import session_context  # noqa: E402
from test_herdr_guards import herdr  # noqa: E402,F401

RULE = "─" * 40
EMPTY_SCREEN = f"{RULE}\n❯ \n{RULE}\n  ? for shortcuts"
DRAFT_SCREEN = f"{RULE}\n❯ draft text\n{RULE}\n  ? for shortcuts"
FAKE_HC = '''#!{python}
import json, os, sys, time
folder = {folder!r}
state = json.load(open(folder + "/state.json"))
with open(folder + "/calls.jsonl", "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
action = sys.argv[1]
if action == "get":
    if state.get("missing"):
        sys.exit(3)
    print(json.dumps({{"address": sys.argv[2], "status": state["status"]}}))
elif action == "read":
    sent = os.path.exists(folder + "/sent") and state.get("arrives", True)
    print(json.dumps({{"complete": True, "text": state["screen"] + (open(folder + "/sent").read() if sent else "")}}))
elif action == "send":
    if state.get("blocked_send"):
        print(json.dumps({{"error": {{"kind": "blocked", "message": "waits for a person"}}}}))
        sys.exit(9)
    open(folder + "/sent", "w").write(sys.argv[-1])
    time.sleep(state.get("hang", 0))
'''


@pytest.fixture
def recipient(herdr, tmp_path, monkeypatch):  # noqa: F811
    """상태, 화면, 전송 동작을 정할 수 있는 모의 수신 터미널."""
    folder = tmp_path / "recipient"
    folder.mkdir()
    program = tmp_path / "bin" / "hc"
    program.write_text(FAKE_HC.format(python=sys.executable, folder=str(folder)))
    herdr.write_text("draft_wait = 2\n")

    def configure(**values):
        state = {"status": {"state": "idle"}, "screen": EMPTY_SCREEN, **values}
        (folder / "state.json").write_text(json.dumps(state))

    def calls(action):
        log = folder / "calls.jsonl"
        rows = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        return [row for row in rows if row[0] == action]

    configure()
    configure.calls = calls
    return configure


@pytest.mark.parametrize(("environment", "expected"), [
    ({"ORCA_TERMINAL_HANDLE": "term_demo"}, "orca"),
    ({"HC_TERMINAL_ID": "t1"}, "herdr"),
])
def test_세션은_자기가_실행되는_앱을_쓴다(environment, expected):
    """다른 앱이 켜져 있어도 자기 터미널을 가진 앱을 고르고, 그때는 어느 앱도 조회하지 않는다."""
    # given
    def unused():
        raise AssertionError("다른 앱을 조회했다")
    # when
    app = session_app.current(environment, orca_reachable=unused, herdr_running=unused, processes=unused)
    # then
    assert app == expected


@pytest.mark.parametrize(("chain", "expected"), [
    ({10: (9, "zsh"), 9: (8, "/x/Herdr Core.app/Contents/MacOS/herdr-core"), 8: (1, "/x/orca-terminal-host")}, "herdr"),
    ({10: (9, "zsh"), 9: (8, "/x/orca-terminal-host"), 8: (1, "/x/herdr-core")}, "orca"),
])
def test_두_변수가_모두_있으면_가장_가까운_조상_앱을_쓴다(chain, expected):
    """한 앱의 터미널 안에서 다른 앱을 켠 경우 안쪽 앱이 이 세션의 앱이다."""
    # given
    environment = {"ORCA_TERMINAL_HANDLE": "term_demo", "HC_TERMINAL_ID": "t1"}
    # when
    app = session_app.current(environment, processes=lambda: chain, pid=10)
    # then
    assert app == expected


@pytest.mark.parametrize(("orca", "core", "expected"), [
    (True, True, "orca"), (False, True, "herdr"), (False, False, None),
])
def test_어느_터미널도_아니면_켜져_있는_앱을_고른다(orca, core, expected):
    """Orca가 응답하면 Orca, 아니면 이미 실행 중인 Herdr, 둘 다 아니면 앱 없음이다."""
    # given / when
    app = session_app.current({}, orca_reachable=lambda: orca, herdr_running=lambda: core)
    # then
    assert app == expected


@pytest.mark.parametrize("name", ["demo-worker", "date"])
def test_템플릿_이름은_같은_이름의_프로그램보다_먼저_템플릿의_명령으로_읽는다(herdr, name):  # noqa: F811
    """hc가 템플릿을 먼저 찾으므로 검사도 템플릿에 적힌 명령을 본다."""
    # given
    folder = herdr.parent / "templates"
    folder.mkdir()
    (folder / f"{name}.md").write_text(f"---\nname: {name}\ncommand: claude --model claude-sonnet-5-6\n---\nDo it.\n")
    # when
    call = herdr_command.parse(["hc", "run", "--bg", name, "fix it"])
    # then
    assert call.command == ("claude", "--model", "claude-sonnet-5-6")


def placement(command: str, memory: str = "64000", **environment) -> str:
    event = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": "/tmp"}
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / "orca_placement_hook.py")], input=json.dumps(event), capture_output=True, text=True,
        check=True, env={**os.environ, "HEI5ENBUG_AVAILABLE_MEMORY_MB_FOR_TESTS": memory, **environment})
    output = json.loads(result.stdout) if result.stdout.strip() else {}
    return output.get("hookSpecificOutput", {}).get("permissionDecisionReason", "")


@pytest.mark.parametrize(("command", "denied"), [
    ('hc run --bg claude "fix it"', "names no model"),
    ('hc run --bg claude --model claude-sonnet-5-6 "fix it"', "names no effort"),
    ('hc run --bg claude --model claude-sonnet-5-6 --effort high "fix it"', ""),
    ("hc run --bg \"cd /tmp && claude 'fix it'\"", "names no model"),
    ('hc run --bg codex -m gpt-5.6-luna "fix it"', "names no effort"),
    ("""hc run --bg codex -m gpt-5.6-luna -c model_reasoning_effort='"high"' "fix it\"""", ""),
    ("herdr-app do tab.new --argv '[\"claude\"]'", "names no model"),
    ("""herdr-app do space.new '{"argv":["claude","--model","claude-sonnet-5-6","--effort","high"]}'""", ""),
    ('hc run --bg claude --model claude-fable-5-2 --effort high "fix it"', "names `claude-fable-5-2`"),
    ("hc run claude plugin validate .", ""),
    ("hc run claude --version", ""),
    ('hc run --bg python3 -m http.server', ""),
    ('hc run demo-worker "fix it"', "names no model"),
    ('hc run demo-broken "fix it"', "cannot be read"),
])
def test_Herdr에서_시작하는_에이전트도_모델과_노력을_적어야_한다(herdr, command, denied):  # noqa: F811
    """직접 실행, 셸 한 줄, 창 명령, 템플릿 모두 같은 표로 안내하고, 관리 명령과 일반 프로그램은 통과시킨다."""
    # given
    folder = herdr.parent / "templates"
    folder.mkdir()
    (folder / "demo-worker.md").write_text("---\ncommand: claude\n---\n")
    (folder / "demo-broken.md").write_text("no command here\n")
    # when
    reason = placement(command)
    # then
    assert (denied in reason) if denied else reason == ""
    assert not denied or denied == "cannot be read" or "claude-sonnet-5-6" in reason


def test_메모리가_모자라면_Herdr에서도_세션을_시작하지_않는다(herdr):  # noqa: F811
    """모델과 노력을 적었어도 설정한 여유 메모리보다 적으면 거부한다."""
    # given
    command = 'hc run --bg claude --model claude-sonnet-5-6 --effort high "fix it"'
    # when
    reason = placement(command, memory="10")
    # then
    assert "10 MB" in reason


@pytest.mark.parametrize("command", ["cd /tmp && git worktree add /tmp/work-new -b demo main", "git worktree add $X -b demo main"])
def test_Herdr_터미널에서도_기록할_수_없는_워크트리_생성은_막는다(herdr, command):  # noqa: F811
    """정리 기능이 찾을 수 있는 한 줄 명령만 허용한다."""
    # given / when
    reason = placement(command)
    # then
    assert "Run the creation alone with literal values" in reason


def test_빈_입력줄에는_메시지를_한_번_보내고_전달했다고_알린다(recipient):
    """화면을 먼저 읽고, 강제 옵션 없이 한 번만 보낸다."""
    # given / when
    result = herdr_message.send("t3", "Result: done")
    # then
    assert result["delivered"] is True
    assert recipient.calls("send") == [["send", "t3", "Result: done"]]


@pytest.mark.parametrize(("state", "reason"), [
    ({"screen": DRAFT_SCREEN}, "unsent_text"),
    ({"status": {"state": "blocked"}}, "blocked"),
    ({"blocked_send": True}, "blocked"),
    ({"missing": True}, "not_found"),
    ({"screen": "some other program"}, "input_line_unreadable"),
])
def test_보낼_수_없는_상태면_보내지_않고_메시지와_이유를_돌려준다(recipient, state, reason):
    """입력 중인 글, 확인 창, 없는 터미널, 읽을 수 없는 화면이면 메시지를 그대로 들고 있고 강제로 보내지 않는다."""
    # given
    recipient(**state)
    # when
    result = herdr_message.send("t3", "Result: done")
    # then
    assert (result["delivered"], result["reason"], result["terminal"], result["message"]) == (
        False, reason, "t3", "Result: done")
    assert not any("--force" in call for call in recipient.calls("send"))
    assert bool(recipient.calls("send")) is bool(state.get("blocked_send"))


@pytest.mark.parametrize(("arrives", "delivered"), [(True, True), (False, False)])
def test_멈춘_전송은_draft_wait보다_먼저_끊고_화면으로_도착을_확인한다(recipient, arrives, delivered):
    """사용자가 그 사이 친 글과 함께 제출되지 않게 끊고, 화면에 글이 없을 때만 전달되지 않았다고 알린다."""
    # given
    recipient(hang=30, arrives=arrives)
    started = time.monotonic()
    # when
    result = herdr_message.send("t3", "Result: done")
    # then
    assert time.monotonic() - started < 6
    assert result["delivered"] is delivered


def test_입력줄을_직접_확인했다고_밝히면_알_수_없는_화면에도_보낸다(recipient):
    """Claude Code와 Codex가 아닌 에이전트에게도 보낼 수 있다."""
    # given
    recipient(screen="some other program")
    # when
    result = herdr_message.send("t3", "Result: done", input_line_checked=True)
    # then
    assert result["delivered"] is True


def test_입력_기록이_제안이라고_확인한_글은_빈_입력줄로_본다(recipient, monkeypatch):
    """Claude Code가 흐리게 보여 주는 제안 때문에 메시지가 막히지 않는다."""
    # given
    recipient(screen=DRAFT_SCREEN)
    monkeypatch.syspath_prepend(str(herdr_message.REFRESH_SCRIPTS))
    import refresh_herdr
    monkeypatch.setattr(refresh_herdr, "handle_for", lambda record: "herdr:demo:t3:1")
    monkeypatch.setattr(refresh_herdr, "suggestion_only", lambda handle, shown: shown == "draft text")
    # when
    result = herdr_message.send("t3", "Result: done")
    # then
    assert result["delivered"] is True


def test_Herdr_터미널_밖에서_보내면_태그를_직접_붙인다(recipient, monkeypatch):
    """보낸 이의 터미널이 없으면 Herdr가 태그를 붙이지 않으므로, 받는 쪽이 사용자의 말로 읽지 않게 감싼다."""
    # given
    monkeypatch.delenv("HC_TERMINAL_ID")
    # when
    herdr_message.send("t3", "승인")
    # then
    assert recipient.calls("send")[0][-1] == '<hc from="another agent session">승인</hc>'


def test_자식_실행에는_Herdr_터미널_주소를_물려주지_않는다(herdr):  # noqa: F811
    """자식이 부모의 터미널을 자기 것으로 여기지 않게 한다."""
    # given / when
    environment = role_runner_child.child_environment("demo")
    # then
    assert "HC_TERMINAL_ID" not in environment
    assert environment["PATH"] == os.environ["PATH"]


@pytest.mark.parametrize(("terminal", "shown"), [("t1", True), (None, False)])
def test_Herdr_규칙은_Herdr_터미널의_세션에만_알린다(monkeypatch, terminal, shown):
    """다른 세션의 시작 문맥은 한 글자도 늘지 않는다."""
    # given
    monkeypatch.delenv("ORCA_TERMINAL_HANDLE", raising=False)
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    if terminal:
        monkeypatch.setenv("HC_TERMINAL_ID", terminal)
    # when
    notices = session_context.herdr_notices(ROOT)
    # then
    assert any("herdr-sessions.md" in notice and "terminal t1" in notice for notice in notices) is shown


@pytest.mark.parametrize(("app", "command", "route"), [
    ("HC_TERMINAL_ID", "nohup ./slow-check.sh > /tmp/work/log 2>&1 &", "hc run --bg --outlive-parent"),
    ("ORCA_TERMINAL_HANDLE", "DEMO=1 nohup ./slow-check.sh &", "orca terminal create"),
    ("HC_TERMINAL_ID", "./slow-check.sh & disown", "hc run"),
    ("HC_TERMINAL_ID", "python3 -I -c 'import subprocess; subprocess.Popen([\"./slow-check.sh\"], start_new_session=True)'", "hc run"),
    ("HC_TERMINAL_ID", "rg nohup docs", None),
    ("HC_TERMINAL_ID", "./slow-check.sh", None),
    ("HC_TERMINAL_ID", "rg 'start_new_session=True' scripts", None),
    (None, "nohup ./slow-check.sh &", None),
])
def test_분리한_명령은_자기_터미널로_안내한다(monkeypatch, app, command, route):
    """분리한 프로세스는 끝을 알리지 않고 닫을 터미널도 없다. 두 앱 밖에서는 막지 않는다."""
    # given
    import bash_pretool_checks
    for name in ("HC_TERMINAL_ID", "ORCA_TERMINAL_HANDLE"):
        monkeypatch.delenv(name, raising=False)
    if app:
        monkeypatch.setenv(app, "t1")
    checks = tuple(check for check in bash_pretool_checks.CHECKS if check.script == "detached_command_hook.py")
    event = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}).encode()
    # when
    _, message, code = bash_pretool_checks.run_checks(event, checks, start=time.time())
    # then
    assert code == (2 if route else 0) and (route or "") in message and ("terminal-commands.md" in message) is bool(route)


@pytest.mark.parametrize(("available", "denied"), [(500, True), (8000, False), (None, False)])
def test_다른_기기에서_시작하는_세션도_그_기기의_메모리를_확인한다(monkeypatch, available, denied):
    """읽은 값이 기준보다 작을 때만 거부하고, 읽지 못하면 페어링한 환경처럼 통과시킨다."""
    # given
    import herdr_machines
    monkeypatch.setenv("HEI5ENBUG_AVAILABLE_MEMORY_MB_FOR_TESTS", "9000")
    monkeypatch.setattr(herdr_machines, "reading", lambda name, seconds=0: {} if available is None else {"available_mib": available})
    # when
    reason = herdr_placement.denial('hc run --bg --on demo-box claude --model claude-sonnet-5-6 --effort high "fix it"', {}, "low {available}")
    # then
    assert bool(reason) is denied and (not denied or "demo-box has 500 MB" in reason)
