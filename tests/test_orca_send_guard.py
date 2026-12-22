from __future__ import annotations

import json
import shlex
import subprocess
import sys
import time
from dataclasses import replace
from hashlib import sha256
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


def run(command, checks=dispatcher.CHECKS, **input_fields):
    event = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command}, **input_fields}
    stdout, stderr, code = dispatcher.run_checks(json.dumps(event).encode(), checks=checks, start=time.time())
    assert (stderr, code) == ("", 0)
    return json.loads(stdout).get("hookSpecificOutput", {}) if stdout else {}


@pytest.mark.parametrize("host_input", [{}, {"turn_id": "demo-turn", "tool_use_id": "demo-call"}],
                         ids=["claude", "codex"])
def test_이전_실험_설정이_남아_있어도_인계_전송을_막지_않는다(monkeypatch, host_input):
    # given
    monkeypatch.setenv("HEI5ENBUG_EXPERIMENT_HANDOFF_DECISIONS", "1")
    command = "orca orchestration send --type handoff --to term_demo-a --body 'Record the import.'"

    # when
    decision = run(command, **host_input)

    # then
    assert decision == {}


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


def test_terminal_send_does_not_treat_the_mail_route_as_local(orca):
    """터미널 입력의 메일 경로를 거부하고 로컬 터미널을 조회하지 않는다."""
    # given
    calls = orca()

    # when
    decision = run(f"{RELOAD} --on demo-peer")

    # then
    assert decision["permissionDecision"] == "deny"
    assert "orca orchestration send" in decision["permissionDecisionReason"]
    assert calls == []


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


WAKE_TERMINAL = "demo-a"
WAKE_NOTICE = "You have 1 orchestration message. Run `orca orchestration check --terminal demo-a`."
RUN_WAKE_NOTICE = "You have 2 orchestration messages. Run `orca orchestration check --run run_demo --terminal demo-a`."
CLAUDE_EMPTY = [CLAUDE_FRAME, "❯", CLAUDE_FRAME]


@pytest.fixture
def wake_records(tmp_path, monkeypatch):
    refresh_scripts = Path(__file__).resolve().parents[1] / "skills" / "orca-plugin-refresh" / "scripts"
    monkeypatch.syspath_prepend(str(refresh_scripts))
    import refresh_process

    def install(*, composer, turn, suggestion=None, session="demo-session"):
        orca_data = tmp_path / "orca"
        marker_dir = orca_data / "hei5enbug-agent-setup" / "terminals"
        marker_dir.mkdir(parents=True)
        monkeypatch.setenv("ORCA_USER_DATA_PATH", str(orca_data))
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
        session_id = "demo-session"
        transcript = tmp_path / f"{session_id}.jsonl"
        (marker_dir / f"{WAKE_TERMINAL}.json").write_text(json.dumps({"host": "claude", "transcript_path": str(transcript)}))
        entries = [{"type": "system", "subtype": "turn_duration"}]
        if turn == "busy":
            entries.append({"type": "user", "message": {"content": "Check the build"}})
        if turn != "missing":
            transcript.write_text("".join(json.dumps(entry) + "\n" for entry in entries))
        if composer is not None:
            written_at, typed = composer
            composer_dir = tmp_path / "hei5enbug-agent-setup" / "composer"
            composer_dir.mkdir(parents=True)
            (composer_dir / f"{session_id}.json").write_text(json.dumps({
                "session_id": session, "written_at": written_at, "typed_length": len(typed),
                "typed_sha256": sha256(typed.encode()).hexdigest(),
                "suggestion_sha256": sha256(suggestion.encode()).hexdigest() if suggestion is not None else None,
            }))
        system = refresh_process.ProcessOs(
            list_processes=lambda: [(123, "claude")],
            read_args=lambda pid: (["claude"], {"ORCA_TERMINAL_HANDLE": WAKE_TERMINAL}),
            exe_path=lambda pid: "/tmp/work/claude",
            started_at=lambda pid: 1796342400.0,
        )
        monkeypatch.setattr(refresh_process, "ProcessOs", lambda: system)

    return install


@pytest.mark.parametrize(("overrides", "reason"), [
    pytest.param({}, "queue", id="빈 입력창이 확인되어도 알림은 다시 입력할 수 없다"),
    pytest.param({"draft": RUN_WAKE_NOTICE}, "queue", id="실행 ID가 있는 알림도 다시 입력할 수 없다"),
    pytest.param({"body": WAKE_NOTICE[:-1] + "!"}, "queue", id="2 보낼 글이 한 글자라도 다르면 막는다"),
    pytest.param({"draft": RUN_WAKE_NOTICE, "body": RUN_WAKE_NOTICE.replace("run_demo", "run_demb")}, "queue",
                 id="2 두 문구 모두 알림이어도 실행 ID가 다르면 막는다"),
    pytest.param({"draft": "please check the build"}, "queue", id="3 알림 문구가 아닌 글은 초안과 같아도 막는다"),
    pytest.param({"draft": WAKE_NOTICE.replace("demo-a", "demo-b")}, "queue", id="4 다른 터미널에 온 알림은 막는다"),
    pytest.param({"draft": WAKE_NOTICE.replace(" --terminal", " --all --terminal")}, "queue", id="5 알림에 추가 옵션이 있으면 막는다"),
    pytest.param({"send_flags": " --json"}, "queue", id="JSON 응답을 요청해도 알림은 다시 입력할 수 없다"),
    pytest.param({"send_flags": " --json --json"}, "queue", id="5 같은 옵션을 두 번 붙이면 막는다"),
    pytest.param({"send_flags": " --interrupt"}, "queue", id="5 전송에 인터럽트 옵션을 붙이면 막는다"),
    pytest.param({"expand_body": True}, "queue", id="5 알림 안의 백틱이 셸 명령으로 실행되면 막는다"),
    pytest.param({"enter": False}, "queue", id="6 엔터 없이 알림만 보내면 막는다"),
    pytest.param({"composer": None}, "queue", id="7 작성창 기록이 없으면 막는다"),
    pytest.param({"composer": ("2026-12-03T23:59:59+00:00", "")}, "queue", id="7 프로세스보다 오래된 작성창 기록은 받아들이지 않는다"),
    pytest.param({"composer": ("2026-12-04T00:00:02+00:00", "typed")}, "queue", id="7 작성창 기록에 입력한 글이 있으면 막는다"),
    pytest.param({"lines": [CLAUDE_FRAME, "❯ my draft", CLAUDE_FRAME]}, "queue", id="8 화면의 입력창에 글이 있으면 막는다"),
    pytest.param({"lines": [*CLAUDE_EMPTY, *DIALOG]}, "queue", id="8 화면의 입력창이 비어 있어도 대화상자가 열려 있으면 막는다"),
    pytest.param({"turn": "busy"}, "queue", id="8 턴이 진행 중이면 막는다"),
    pytest.param({"turn": "missing"}, "queue", id="8 턴이 끝났다는 기록이 없으면 막는다"),
    pytest.param({"screen_source": "screen-unavailable"}, "queue", id="8 화면을 읽을 수 없으면 막는다"),
    pytest.param({"identity": "codex", "lines": ["› Ask Codex to do anything", CODEX_FOOTER], "composer": None},
                 "queue", id="9 코덱스 입력창이 비어 있어도 초안에 남은 알림을 다시 보낼 수 없다"),
    pytest.param({"body": "/reload-plugins"}, "mismatch", id="10 슬래시 명령을 막고 초안과 작성창이 다르다고 알린다"),
    pytest.param({"body": "/reload-plugins", "identity": "codex", "composer": None,
                  "lines": ["› Ask Codex to do anything", CODEX_FOOTER]}, "occupied",
                 id="10 코덱스의 알림 초안이 있으면 슬래시 명령의 기존 거부 이유를 표시한다"),
])
def test_알림을_입력하는_전송을_막고_호스트_명령은_작성창을_확인한다(orca, wake_records, overrides, reason):
    # given
    draft = overrides.get("draft", WAKE_NOTICE)
    body = overrides.get("body", draft)
    lines = overrides.get("lines", CLAUDE_EMPTY)
    identity = overrides.get("identity", "claude")
    wake_records(composer=overrides.get("composer", ("2026-12-04T00:00:02+00:00", "")), turn=overrides.get("turn", "idle"))
    calls = orca(
        record=result({"handle": WAKE_TERMINAL, "agentIdentity": identity}),
        screen=result({"handle": WAKE_TERMINAL, "source": overrides.get("screen_source", "screen"), "tail": lines, "draft": draft}),
    )
    literal = f'"{body}"' if overrides.get("expand_body") else shlex.quote(body)
    command = f"orca terminal send --terminal {WAKE_TERMINAL} --text {literal}"
    if overrides.get("enter", True):
        command += " --enter"
    command += overrides.get("send_flags", "")

    # when
    decision = run(command)

    # then
    assert decision["permissionDecision"] == "deny"
    if reason == "mismatch":
        assert "Orca's draft disagrees with the empty composer" in decision["permissionDecisionReason"]
    elif reason == "occupied":
        assert decision["permissionDecisionReason"].endswith(
            "Resend the host command to `demo-a` after the dialog closes or the input line is empty."
        )
    else:
        assert f"orca orchestration send --to {WAKE_TERMINAL}" in decision["permissionDecisionReason"]
        assert [call[2] for call in calls] == ["show"]


SUGGESTION = "Yes, approve and deploy demo-a"
FRESH = "2026-12-04T00:00:02+00:00"


def composer_screen(text, extra=()):
    return [CLAUDE_FRAME, f"❯ {text}" if text else "❯", CLAUDE_FRAME, *extra]


@pytest.fixture
def screens(monkeypatch):
    """Answer `orca terminal show` with a local Claude Code terminal and each `read` with the next screen given."""
    calls = []

    def install(*replies):
        queue = list(replies)

        def run(command, **kwargs):
            calls.append(command[2])
            if command[2] == "show":
                reply = result({"handle": WAKE_TERMINAL, "agentIdentity": "claude"})
            else:
                reply = result({"handle": WAKE_TERMINAL, "source": "screen", **queue.pop(0 if len(queue) > 1 else 0)})
            return subprocess.CompletedProcess(command, 0, json.dumps(reply), "")

        monkeypatch.setattr(subprocess, "run", run)
        return calls

    return install


@pytest.mark.parametrize("draft", [None, SUGGESTION], ids=["화면에만 제안", "오르카 초안에도 제안"])
def test_입력_없이_기록된_제안만_보이면_승인된_호스트_명령을_한_번_보낸다(wake_records, screens, draft):
    """빈 입력에 기록된 제안만 보이고 대화상자가 없으면 화면과 기록을 두 번 확인한 뒤 /model 명령을 허용한다.
    제안 문구가 승인이나 완료를 말해도 그 문구는 판정에 쓰이지 않는다."""
    # given
    wake_records(composer=(FRESH, ""), turn="idle", suggestion=SUGGESTION)
    screen = {"tail": composer_screen(SUGGESTION), **({"draft": draft} if draft else {})}
    calls = screens(screen, screen)

    # when
    decision = run(f"orca terminal send --terminal {WAKE_TERMINAL} --text '/model sonnet' --enter")

    # then
    assert decision == {}
    assert calls == ["show", "read", "read"]


@pytest.mark.parametrize(("typed", "shown"), [
    pytest.param(SUGGESTION, SUGGESTION, id="같은 글을 직접 입력하거나 Tab으로 받아들임"),
    pytest.param("Yes, approve", SUGGESTION, id="입력한 앞부분과 제안된 뒷부분"),
])
def test_제안과_같은_글이라도_입력한_글이면_명령을_보내지_않는다(wake_records, screens, typed, shown):
    """입력창 기록에 입력한 글이 있으면 화면이 제안과 같아도 막고 입력을 건드리지 않는다."""
    # given
    wake_records(composer=(FRESH, typed), turn="idle", suggestion=None)
    screen = {"tail": composer_screen(shown)}
    screens(screen, screen)

    # when
    decision = run(f"orca terminal send --terminal {WAKE_TERMINAL} --text '/model sonnet' --enter")

    # then
    assert decision["permissionDecision"] == "deny"
    assert "after the dialog closes or the input line is empty" in decision["permissionDecisionReason"]


@pytest.mark.parametrize("case", ["stale record", "other session", "dialog", "changed between reads", "no record",
                                  "record changed between reads"])
def test_근거가_오래됐거나_다르거나_바뀌면_명령을_보내지_않는다(wake_records, screens, monkeypatch, case):
    """오래된 기록, 다른 세션의 기록, 열린 대화상자, 두 번의 확인 사이에 바뀐 입력, 없는 기록은 모두 막는다."""
    # given
    written = "2026-12-03T23:59:59+00:00" if case == "stale record" else FRESH
    wake_records(composer=None if case == "no record" else (written, ""), turn="idle", suggestion=SUGGESTION,
                 session="other-session" if case == "other session" else "demo-session")
    first = {"tail": composer_screen(SUGGESTION, DIALOG if case == "dialog" else ())}
    second = {"tail": composer_screen(SUGGESTION + " now")} if case == "changed between reads" else first
    if case == "record changed between reads":
        import orca_send_guard

        original = orca_send_guard.read_screen
        reads = []

        def rewrite_then_read(*args):
            reads.append(args)
            if len(reads) == 1:
                return original(*args)
            record = Path(orca_send_guard.os.environ["XDG_STATE_HOME"]) / "hei5enbug-agent-setup" / "composer" / "demo-session.json"
            data = json.loads(record.read_text())
            record.write_text(json.dumps({**data, "written_at": "2026-12-04T00:00:09+00:00"}))
            return original(*args)

        monkeypatch.setattr(orca_send_guard, "read_screen", rewrite_then_read)
    screens(first, second)

    # when
    decision = run(f"orca terminal send --terminal {WAKE_TERMINAL} --text '/model sonnet' --enter")

    # then
    assert decision["permissionDecision"] == "deny"
    assert "typed" not in decision["permissionDecisionReason"]


@pytest.mark.parametrize(("typed", "shown", "expected"), [
    ("", SUGGESTION, "suggestion"), (SUGGESTION, SUGGESTION, "text"), ("", "", "empty"),
])
def test_분류_명령은_입력창을_읽기만_하고_제안_입력_빈칸을_구분한다(wake_records, screens, capsys, monkeypatch, typed, shown, expected):
    """classify는 화면과 기록만 읽어 suggestion, text, empty를 출력하고 터미널에 아무것도 보내지 않는다."""
    import orca_send_guard

    # given
    wake_records(composer=(FRESH, typed), turn="idle", suggestion=SUGGESTION if not typed else None)
    screen = {"tail": composer_screen(shown)}
    calls = screens(screen, screen)
    monkeypatch.setattr(sys, "argv", ["orca_send_guard.py", "classify", "--terminal", WAKE_TERMINAL])

    # when
    code = orca_send_guard.main()

    # then
    assert code == 0
    assert json.loads(capsys.readouterr().out) == {"terminal": WAKE_TERMINAL, "input": expected}
    assert "send" not in calls
