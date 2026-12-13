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
@pytest.mark.parametrize(("body", "blocked"), [
    ("Keep the hashes only.", True),
    ("Goal: import\nDecisions:\n- Keep the hashes only. (Coordinator's brief)", False),
    ("Goal: import\nDecisions: none", False),
    ("Goal: import\nDecisions:\nReport:", True),
    ("Goal: import\nNotes: the Decisions: field exists", True),
])
def test_실험_훅은_결정_필드가_빠진_인계를_보내기_전에_막는다(monkeypatch, host_input, body, blocked):
    # given
    monkeypatch.setenv("HEI5ENBUG_EXPERIMENT_HANDOFF_DECISIONS", "1")
    command = f"orca orchestration send --type handoff --to term_demo-a --body {shlex.quote(body)}"

    # when
    decision = run(command, **host_input)

    # then
    assert (decision.get("permissionDecision") == "deny") == blocked
    if blocked:
        assert "Decisions:" in decision["permissionDecisionReason"]


@pytest.mark.parametrize(("body_source", "enabled", "blocked"), [
    ("--body-file brief.md", True, False),
    ("--body-file missing.md", True, True),
    ("--body-file -", True, True),
    ('--body "$HANDOFF_BODY"', True, True),
    ("--body 'No decisions field'", False, False),
])
def test_실험_훅은_인계_본문을_확인할_수_있을_때만_보낸다(tmp_path, monkeypatch, body_source, enabled, blocked):
    # given
    (tmp_path / "brief.md").write_text("Decisions: none\n", encoding="utf-8")
    monkeypatch.setenv("HEI5ENBUG_EXPERIMENT_HANDOFF_DECISIONS", str(int(enabled)))
    command = f"orca orchestration send --type=handoff --to term_demo-a {body_source}"

    # when
    decision = run(command, cwd=str(tmp_path))

    # then
    assert (decision.get("permissionDecision") == "deny") == blocked


@pytest.mark.parametrize(("body", "blocked"), [
    ("Goal: record import evidence\nDecisions: none", False),
    ("Goal: record import evidence\nDecisions:\n- Keep only the hashes.", False),
    ("Goal: record import evidence", True),
])
def test_표준_입력으로_큐에_넣는_인계도_결정_필드를_확인한다(monkeypatch, body, blocked):
    # Given
    monkeypatch.setenv("HEI5ENBUG_EXPERIMENT_HANDOFF_DECISIONS", "1")
    command = f"orca orchestration send --to term_demo-a --subject Import --type handoff --body-file - <<'BRIEF'\n{body}\nBRIEF"

    # When
    decision = run(command)

    # Then
    assert (decision.get("permissionDecision") == "deny") == blocked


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


WAKE_TERMINAL = "demo-a"
WAKE_NOTICE = "You have 1 orchestration message. Run `orca orchestration check --terminal demo-a`."
RUN_WAKE_NOTICE = "You have 2 orchestration messages. Run `orca orchestration check --run run_demo --terminal demo-a`."
CLAUDE_EMPTY = [CLAUDE_FRAME, "❯", CLAUDE_FRAME]


@pytest.fixture
def wake_records(tmp_path, monkeypatch):
    refresh_scripts = Path(__file__).resolve().parents[1] / "skills" / "orca-plugin-refresh" / "scripts"
    monkeypatch.syspath_prepend(str(refresh_scripts))
    import refresh_process

    def install(*, composer, turn):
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
                "session_id": session_id, "written_at": written_at, "typed_length": len(typed),
                "typed_sha256": sha256(typed.encode()).hexdigest(),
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
    pytest.param({}, None, id="1 조건이 모두 맞으면 같은 알림을 보내고 엔터를 누를 수 있다"),
    pytest.param({"draft": RUN_WAKE_NOTICE}, None, id="1 여러 메시지를 알리는 문구에 실행 ID가 있어도 허용한다"),
    pytest.param({"body": WAKE_NOTICE[:-1] + "!"}, "queue", id="2 보낼 글이 한 글자라도 다르면 막는다"),
    pytest.param({"draft": RUN_WAKE_NOTICE, "body": RUN_WAKE_NOTICE.replace("run_demo", "run_demb")}, "queue",
                 id="2 두 문구 모두 알림이어도 실행 ID가 다르면 막는다"),
    pytest.param({"draft": "please check the build"}, "queue", id="3 알림 문구가 아닌 글은 초안과 같아도 막는다"),
    pytest.param({"draft": WAKE_NOTICE.replace("demo-a", "demo-b")}, "queue", id="4 다른 터미널에 온 알림은 막는다"),
    pytest.param({"draft": WAKE_NOTICE.replace(" --terminal", " --all --terminal")}, "queue", id="5 알림에 추가 옵션이 있으면 막는다"),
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
def test_알림이_남은_터미널에는_모든_조건을_확인한_경우에만_같은_알림을_보낼_수_있다(orca, wake_records, overrides, reason):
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
    if reason is None:
        assert decision == {}
        assert [call[2] for call in calls] == ["show", "read"]
    else:
        assert decision["permissionDecision"] == "deny"
        if reason == "mismatch":
            assert "Orca's draft disagrees with the empty composer" in decision["permissionDecisionReason"]
        elif reason == "occupied":
            assert decision["permissionDecisionReason"].endswith(
                "Resend the host command to `demo-a` after the dialog closes or the input line is empty."
            )
        else:
            assert f"orca orchestration send --to {WAKE_TERMINAL}" in decision["permissionDecisionReason"]
