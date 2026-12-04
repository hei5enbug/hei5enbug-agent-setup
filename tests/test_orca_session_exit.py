from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/orca_session_exit.py"
FAKE_ORCA = ROOT / "evals/e2e/tasks/setup/fake_orca.py"
HANDLE = "term_demo_a"
COMPOSER = ["──────────", "❯ ", "──────────"]


@pytest.fixture
def fake_orca(tmp_path, monkeypatch):
    state = tmp_path / "state.json"
    log = tmp_path / "calls.jsonl"
    other = {"handle": "term_demo_b", "worktreeId": "w1", "prompt": "demo % "}
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", HANDLE)
    executable = tmp_path / "orca"
    shutil.copyfile(FAKE_ORCA, executable)
    executable.chmod(0o700)
    monkeypatch.setenv("ORCA_CLI_COMMAND", str(executable))
    monkeypatch.setenv("FAKE_ORCA_STATE", str(state))
    monkeypatch.delenv("FAKE_ORCA_FAIL", raising=False)

    def seed(**fields):
        terminal = {"handle": HANDLE, "worktreeId": "w1", "agentIdentity": "claude", "screen": COMPOSER,
                    "idle": False, "idle_on_wait": True, "exit_screen": ["demo % "], **fields}
        state.write_text(json.dumps({"terminals": [terminal, other]}), encoding="utf-8")
        return state, log

    return seed


def run_exit(*arguments):
    return subprocess.run([sys.executable, "-B", str(SCRIPT), *arguments], capture_output=True, text=True, timeout=7)


def calls(log):
    return [json.loads(line)["argv"] for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


@pytest.mark.parametrize(("path", "heading", "condition"), [
    ("instructions/cross-repository.md", "Handoff for one result",
     "If the brief identifies the terminal as handoff-owned,"),
    ("docs/ko/instructions/cross-repository.ko.md", "결과 하나를 받는 인수인계",
     "작업 요약에 인수인계 소유권 문장이 있고 보고가 보낸 쪽에 닿으면"),
])
def test_handoff_rule_requires_ownership_in_the_brief(path, heading, condition):
    """두 언어의 인수인계 규칙은 작업 요약에 소유권을 밝힌 터미널에만 종료 명령을 실행한다."""
    # given
    contents = (ROOT / path).read_text(encoding="utf-8")
    section = contents.split(f"### {heading}\n", 1)[1].split("\n## ", 1)[0]

    # when
    instructions = [" ".join(item.split()) for item in section.split("\n- ") if "--handoff-owned" in item]

    # then
    assert len(instructions) == 1
    assert instructions[0].startswith(condition)


@pytest.mark.parametrize("handoff", [False, True])
def test_exit_starts_once_after_idle_and_only_closes_a_handoff(fake_orca, handoff):
    """세션이 대기 상태가 된 뒤 종료 명령을 한 번 보내고 셸을 확인한 뒤 인수인계 터미널만 닫는다."""
    # given
    state, log = fake_orca()
    expected = ["wait", "read", "send", "read"] + (["close"] if handoff else [])

    # when
    result = run_exit("--run", *(["--handoff-owned"] if handoff else []))

    # then
    assert result.returncode == 0, result.stderr
    observed = calls(log)
    assert [args[1] for args in observed] == expected
    assert all(args[args.index("--terminal") + 1] == HANDLE for args in observed)
    assert observed[0][observed[0].index("--for") + 1] == "tui-idle"
    assert observed[2][observed[2].index("--text") + 1] == "/exit" and "--enter" in observed[2]
    terminals = json.loads(state.read_text(encoding="utf-8"))["terminals"]
    assert [item["handle"] for item in terminals] == (["term_demo_b"] if handoff else [HANDLE, "term_demo_b"])
    assert all(not item.get("agentIdentity") for item in terminals)


@pytest.mark.parametrize(("fields", "expected"), [
    pytest.param({"idle_on_wait": False}, ["wait"], id="busy"),
    pytest.param({"draft": "unsent"}, ["wait", "read"], id="draft"),
    pytest.param({"screen": ["Confirm?", "❯ 1. Yes", "  2. No"]}, ["wait", "read"], id="dialog"),
    pytest.param({"exit_screen": [], "exit_status": "exited"}, ["wait", "read", "send", "read"], id="no-confirmation"),
])
def test_exit_stops_when_safety_or_confirmation_check_fails(fake_orca, fields, expected):
    """작업 중이거나 초안이나 대화상자가 있으면 입력하지 않고 셸이 확인되지 않으면 터미널을 닫지 않는다."""
    # given
    state, log = fake_orca(**fields)

    # when
    result = run_exit("--run", "--handoff-owned")

    # then
    assert result.returncode == 1, result.stderr
    assert "Type /exit" in result.stdout
    assert [args[1] for args in calls(log)] == expected
    assert [item["handle"] for item in json.loads(state.read_text(encoding="utf-8"))["terminals"]] == [
        HANDLE, "term_demo_b",
    ]


def test_exit_outside_orca_gives_manual_command(fake_orca, monkeypatch):
    """Orca 밖에서는 종료 명령을 안내하고 터미널에 입력을 보내지 않는다."""
    # given
    _, log = fake_orca()
    monkeypatch.delenv("ORCA_TERMINAL_HANDLE")

    # when
    result = run_exit()

    # then
    assert result.returncode == 1
    assert "Type /exit" in result.stdout
    assert not log.exists()


def test_exit_launch_detaches_the_helper_and_gives_manual_fallback(fake_orca):
    """종료 확인을 기다리지 않고 수동 종료 방법을 안내하며 별도 프로세스가 종료를 확인한다."""
    # given
    state, log = fake_orca()

    # when
    result = run_exit()
    deadline = time.monotonic() + 5
    while len(calls(log)) < 4 and time.monotonic() < deadline:
        time.sleep(0.02)

    # then
    assert result.returncode == 0, result.stderr
    assert "type /exit" in result.stdout
    assert [args[1] for args in calls(log)] == ["wait", "read", "send", "read"]
    assert not json.loads(state.read_text(encoding="utf-8"))["terminals"][0].get("agentIdentity")
