from __future__ import annotations

import json
import shlex
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bash_pretool_checks as dispatcher


SEND = "orca terminal send --terminal term_demo-a --text"
RELOAD = f"{SEND} /reload-plugins --enter"
CLAUDE_FRAME = "────────────────────────"
CODEX_FOOTER = "  demo-model · /tmp/work"
DIALOG = ["Pick a value", "  ❯ 1. First", "    2. Second", "  Esc to cancel"]


def result(terminal: dict) -> dict:
    return {"ok": True, "result": {"terminal": terminal}}


@pytest.fixture
def orca(monkeypatch):
    calls = []

    def install(*, record=result({"handle": "term_demo-a", "agentIdentity": "claude"}), screen=None, slow=None):
        def run(command, **kwargs):
            assert command[:2] == ["orca", "terminal"]
            action = command[2]
            calls.append(command)
            if action == slow:
                time.sleep(30)
            reply = {"show": record, "read": screen}[action]
            if isinstance(reply, Exception):
                raise reply
            return subprocess.CompletedProcess(command, 0, json.dumps(reply), "")

        monkeypatch.setattr(subprocess, "run", run)
        return calls

    return install


def run(command, checks=dispatcher.CHECKS):
    event = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}}
    stdout, stderr, code = dispatcher.run_checks(json.dumps(event).encode(), checks=checks, start=time.time())
    assert (stderr, code) == ("", 0)
    return json.loads(stdout).get("hookSpecificOutput", {}) if stdout else {}


@pytest.mark.parametrize(("identity", "body", "blocked"), [
    pytest.param("claude", "Review is ready", True, id="에이전트에게 보내는 일반 메시지를 막는다"),
    pytest.param(None, "Review is ready", False, id="셸에 보내는 같은 텍스트는 허용한다"),
    pytest.param("codex", "/tmp/work/demo.txt", True, id="파일 경로는 호스트 명령이 아니다"),
    pytest.param("codex", "/reload-plugins\nReview is ready", True, id="여러 줄을 호스트 명령으로 취급하지 않는다"),
    pytest.param("codex", "--environment=demo-server", True, id="메시지 본문은 대상 서버를 바꾸지 않는다"),
])
def test_일반_메시지는_대상이_에이전트일_때만_막고_큐_명령을_안내한다(orca, identity, body, blocked):
    # given
    calls = orca(record=result({"handle": "term_demo-a", "agentIdentity": identity}))

    # when
    decision = run(f"{SEND} {shlex.quote(body)}")

    # then
    assert [call[2] for call in calls] == ["show"]
    if blocked:
        assert decision["permissionDecision"] == "deny"
        reason = decision["permissionDecisionReason"]
        assert "orca_send_guard.py" in reason and "orca orchestration send --to term_demo-a" in reason
        assert "\n" not in reason
    else:
        assert decision == {}


@pytest.mark.parametrize(("identity", "lines", "draft", "blocked"), [
    pytest.param("claude", [CLAUDE_FRAME, "❯", CLAUDE_FRAME], "", False, id="빈 입력창에서는 허용한다"),
    pytest.param("claude", [CLAUDE_FRAME, '❯ Try "review"', CLAUDE_FRAME], None, False, id="제안만 있으면 허용한다"),
    pytest.param("codex", ["› Ask Codex to do anything", CODEX_FOOTER], None, False, id="자리표시자만 있으면 허용한다"),
    pytest.param("claude", [CLAUDE_FRAME, "❯ my draft", CLAUDE_FRAME], None, True, id="클로드 입력창에 초안이 있으면 막는다"),
    pytest.param("codex", ["› my draft", CODEX_FOOTER], None, True, id="코덱스 입력창에 초안이 있으면 막는다"),
    pytest.param("codex", ["› Ask Codex to do anything", CODEX_FOOTER], "my draft", True,
                 id="화면에 보이지 않는 오르카 작성창 초안이 있으면 막는다"),
    pytest.param("claude", DIALOG, None, True, id="대화상자가 열려 있으면 막는다"),
    pytest.param("claude", ["Loading a session"], None, False, id="판단할 수 없는 화면에서는 허용한다"),
])
def test_호스트_명령은_화면을_한_번_읽어_열린_대화상자나_입력_중인_글이_있을_때만_막는다(orca, identity, lines, draft, blocked):
    # given
    screen = {"tail": lines, **({"draft": draft} if draft is not None else {})}
    calls = orca(record=result({"handle": "term_demo-a", "agentIdentity": identity}), screen=result(screen))

    # when
    decision = run(f"{RELOAD} --environment demo-server")

    # then
    assert [call[2] for call in calls] == ["show", "read"]
    assert all(call[call.index("--environment") + 1] == "demo-server" for call in calls)
    assert "--screen" in calls[1] and "--json" in calls[1]
    assert (decision.get("permissionDecision") == "deny") == blocked
    if blocked:
        reason = decision["permissionDecisionReason"]
        assert "Resend the host command to `term_demo-a` after the dialog closes or the input line is empty." in reason
        assert "orca orchestration send" not in reason


@pytest.mark.parametrize(("failure", "check_count"), [
    pytest.param({"record": OSError("unreadable record")}, 1, id="대상 기록을 읽을 수 없으면 허용한다"),
    pytest.param({"record": result({"handle": "term_demo-b", "agentIdentity": "claude"})}, 1,
                 id="다른 터미널 기록이 돌아오면 허용한다"),
    pytest.param({"screen": OSError("unreadable screen")}, 2, id="화면을 읽을 수 없으면 허용한다"),
    pytest.param({"screen": result({"source": "screen-unavailable", "tail": DIALOG})}, 2,
                 id="화면을 사용할 수 없으면 남은 출력으로 막지 않는다"),
    pytest.param({"screen": result({"tail": DIALOG}), "slow": "show"}, 1, id="대상 기록 조회가 오래 걸리면 허용한다"),
    pytest.param({"screen": result({"tail": DIALOG}), "slow": "read"}, 2, id="화면 조회가 오래 걸리면 허용한다"),
])
def test_오르카_조회가_실패하거나_시간을_넘으면_명령을_허용한다(orca, failure, check_count):
    # given
    calls = orca(**failure)
    guard = next(check for check in dispatcher.CHECKS if check.script == "orca_send_guard.py")

    # when
    decision = run(RELOAD, checks=(replace(guard, limit=0.1),))

    # then
    assert decision == {}
    assert len(calls) == check_count


@pytest.mark.parametrize("command", [
    pytest.param("orca orchestration send --to term_demo-a --subject Review --body-file -", id="큐로 메시지를 보낸다"),
    pytest.param("orca terminal rename --terminal term_demo-a --title Review", id="터미널 이름을 바꾼다"),
    pytest.param(f"{SEND} Review --help", id="터미널 입력 명령의 도움말을 연다"),
    pytest.param(f"orca status # $( {SEND} Review )", id="주석에 명령 예시를 적는다"),
    pytest.param(f"cat <<'EOF'\n{SEND} Review\nEOF", id="인용된 여러 줄 본문에 명령 예시를 적는다"),
    pytest.param(f'{SEND} "$(cat brief.md)"', id="셸 치환 본문은 읽지 않고 허용한다"),
    pytest.param(f'{SEND} "$MSG"', id="셸 변수로 만든 본문은 읽지 않고 허용한다"),
])
def test_다른_명령은_대상_터미널을_읽지_않고_허용한다(orca, command):
    # given
    calls = orca()

    # when
    decision = run(command)

    # then
    assert decision == {}
    assert calls == []
