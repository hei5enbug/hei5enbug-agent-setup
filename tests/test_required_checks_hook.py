"""Check the required-checks hook's Bash input and response."""

from __future__ import annotations

import io
import json
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path

import pytest

from test_required_checks import PYTHON_SUITE, checkout, record  # noqa: F401
import required_checks_hook
from required_checks import Evidence, state_path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "required_checks_hook.py"
MESSAGE = (
    "Before a commit or push, the reply lists each check that the project instructions or a changed skill "
    "require for this change, such as an evaluation, a test run, or a final review, as done or as not done with "
    "its reason. A required check is never waived by judging the change small or reference-only, and a commit or "
    "push with a check not done waits until the user agrees after seeing that list."
)


def run_hook(stdin: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT)], input=stdin, capture_output=True, text=True, check=False)


def bash_event(command: str) -> str:
    return json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})


class RequiredChecksHookTest(unittest.TestCase):
    def assert_reminder(self, command: str) -> None:
        result = run_hook(bash_event(command))
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output["hookSpecificOutput"]["additionalContext"], MESSAGE)

    def test_커밋_명령은_필수_검사_목록_알림을_출력한다(self):
        # Given
        commands = ["git commit -m x", "git -C /tmp/work commit -m x"]

        for command in commands:
            with self.subTest(command=command):
                # When / Then
                self.assert_reminder(command)

    def test_복합_명령_안의_커밋도_알림을_출력한다(self):
        # Given
        commands = [
            "cd /tmp/work && git add -A && git commit -m x",
            "(git commit -m demo)",
            "git status; git -c user.name=demo commit -m x",
            "echo done | git commit -m demo",
            "cd /tmp/work\ngit commit -m demo",
            "git -C '/tmp/work (copy)' commit -m demo",
            "if true; then git commit -m demo; fi",
            "if false; then echo a; elif true; then git commit -m demo; else echo b; fi",
            "if false; then echo a; else git commit -m demo; fi",
            "while true; do git commit -m demo; done",
            "until false; do git commit -m demo; break; done",
            "! git commit -m demo",
            "{ git commit -m demo; }",
            "if ! git commit -m demo; then echo failed; fi",
            "if true; then if true; then git commit -m demo; fi; fi",
        ]

        for command in commands:
            with self.subTest(command=command):
                # When / Then
                self.assert_reminder(command)

    def test_커밋과_푸시가_아닌_입력은_출력_없이_정상_종료한다(self):
        # Given
        inputs = [
            bash_event("git status"),
            bash_event("git log --oneline"),
            bash_event("git log --grep commit"),
            bash_event("echo 'example; git push origin main'"),
            bash_event("echo ';' git push"),
            bash_event("echo '|' git commit -m x"),
            bash_event("echo \\; git push"),
            bash_event('echo "a && git push"'),
            bash_event("if true; then echo git push; fi"),
            bash_event("ls"),
            json.dumps({"tool_name": "Read", "tool_input": {"file_path": "/tmp/work/git-commit.md"}}),
            json.dumps({"tool_name": "Bash", "tool_input": {"command": 3}}),
            "git commit {not json",
            "",
        ]

        for stdin in inputs:
            with self.subTest(stdin=stdin):
                # When
                result = run_hook(stdin)

                # Then
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "")

    def test_출력은_차단이나_승인_결정_없는_PreToolUse_객체_하나다(self):
        # Given
        stdin = bash_event("git commit -m x")

        # When
        result = run_hook(stdin)

        # Then
        output = json.loads(result.stdout)
        self.assertEqual(list(output), ["hookSpecificOutput"])
        self.assertEqual(output["hookSpecificOutput"]["hookEventName"], "PreToolUse")
        self.assertNotIn("permissionDecision", output["hookSpecificOutput"])
        self.assertEqual(result.stdout.count("\n"), 1)


@pytest.mark.parametrize("passed", [
    pytest.param(False, id="증거가 없으면 도구 호출을 거부한다"),
    pytest.param(True, id="증거가 있으면 도구 호출을 허용한다"),
])
def test_pretooluse_checks_push_evidence(checkout, passed):
    """작업 디렉터리에서 가리키는 푸시 커밋의 테스트 증거에 따라 결정한다."""
    # given
    evidence = Evidence(state_path())
    evidence.save_suite(checkout, [PYTHON_SUITE])
    if passed:
        record(evidence, checkout)
    event = {"hook_event_name": "PreToolUse", "cwd": str(checkout.directory.parent), "tool_name": "Bash",
             "tool_input": {"command": "git status && git push origin main", "workdir": checkout.directory.name}}

    # when
    result = run_hook(json.dumps(event))

    # then
    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout)["hookSpecificOutput"]
    if passed:
        assert "permissionDecision" not in output
        assert "lists each check" in output["additionalContext"]
    else:
        assert output["permissionDecision"] == "deny"
        assert "demo-tests python" in output["permissionDecisionReason"]


def test_locked_evidence_store_denies_push(checkout, monkeypatch, capsys):
    """증거 저장소가 잠기면 푸시를 거부하고 재시도와 증거 명령을 한 줄로 안내한다."""
    # given
    evidence = Evidence(state_path())
    evidence.save_suite(checkout, [PYTHON_SUITE])
    lock = sqlite3.connect(evidence.path)
    lock.execute("BEGIN EXCLUSIVE")
    event = {"hook_event_name": "PreToolUse", "cwd": str(checkout.directory), "tool_name": "Bash",
             "tool_input": {"command": "git push origin main"}}

    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))

    # when
    try:
        code = required_checks_hook.main()
    finally:
        lock.close()

    # then
    result = capsys.readouterr()
    assert (code, result.err) == (0, "")
    output = json.loads(result.out)["hookSpecificOutput"]
    assert output["permissionDecision"] == "deny"
    reason = output["permissionDecisionReason"]
    assert "could not check" in reason and "\n" not in reason
    assert "required_checks.py run --" in reason and "retry the push" in reason
    assert "database is locked" not in reason
