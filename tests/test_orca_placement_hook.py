"""PreToolUse hook that denies a command creating a top-level Orca worktree."""

from __future__ import annotations

import atexit
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
SCRIPT = SCRIPTS / "orca_placement_hook.py"
sys.path.insert(0, str(SCRIPTS))
import orca_placement_hook  # noqa: E402
import session_memory  # noqa: E402

MEMORY_ENV = "HEI5ENBUG_AVAILABLE_MEMORY_MB_FOR_TESTS"
OPTION_ENV = "CLAUDE_PLUGIN_OPTION_SESSION_MEMORY_MIN_MB"
ENOUGH_MB = "100000"
REASON = (
    "Blocked: this command creates a top-level Orca worktree. Put a new worktree under its own repository's "
    "existing workspace: use `--parent-worktree active` in this repository, "
    "or `--parent-worktree id:<repoId>::<clone path>` for another repository's workspace; with orchestration, use "
    "`--worktree new-child` or an existing worktree. Only when Orca lists no workspace for the repository, or the "
    "user asked for a top-level worktree in "
    "this conversation, create it with a parent and then run `orca worktree set --worktree <id> --no-parent "
    "--json`."
)


STUB_DIRECTORY = tempfile.mkdtemp(prefix="orca-stub-")
atexit.register(shutil.rmtree, STUB_DIRECTORY, True)
STUB = Path(STUB_DIRECTORY) / "orca"
STUB.write_text(
    '#!/bin/sh\nif [ -n "$ORCA_MEMORY_STUB" ]; then exec "$ORCA_MEMORY_STUB" "$@"; fi\n'
    'if [ "$2" = list ] && [ -n "$ORCA_STUB_LIST" ]; then cat "$ORCA_STUB_LIST"; exit 0; fi\n'
    'if [ -n "$ORCA_STUB_JSON" ]; then cat "$ORCA_STUB_JSON"; else exit 1; fi\n'
)
STUB.chmod(0o755)


def run_hook(
    stdin: str, memory_mb: str | None = ENOUGH_MB, option: str | None = None, orca_terminal: bool = False,
    orca_json: str | None = None, orca_list: str | None = None, env_extra: dict | None = None,
) -> subprocess.CompletedProcess[str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {MEMORY_ENV, OPTION_ENV, "PLUGIN_ROOT", "ORCA_TERMINAL_HANDLE", "ORCA_STUB_JSON", "ORCA_STUB_LIST", "HEI5ENBUG_HOOK_STARTED_AT", "ORCA_MEMORY_STUB"}
    }
    env["PATH"] = f"{STUB_DIRECTORY}{os.pathsep}{env.get('PATH', '')}"
    env.update(env_extra or {})
    env[MEMORY_ENV] = "unknown" if memory_mb is None else memory_mb
    if option is not None:
        env[OPTION_ENV] = option
    if orca_terminal:
        env["ORCA_TERMINAL_HANDLE"] = "term_test"
    if orca_json is not None:
        env["ORCA_STUB_JSON"] = orca_json
    if orca_list is not None:
        env["ORCA_STUB_LIST"] = orca_list
    return subprocess.run(
        [sys.executable, str(SCRIPT)], input=stdin, capture_output=True, text=True, check=False, env=env
    )


def bash_event(command: str, cwd: str | None = None) -> str:
    event = {"tool_name": "Bash", "tool_input": {"command": command}}
    if cwd is not None:
        event["cwd"] = cwd
    return json.dumps(event)


class OrcaPlacementHookTest(unittest.TestCase):
    def assert_denied(self, result: subprocess.CompletedProcess[str]) -> None:
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(
            output,
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": REASON,
                }
            },
        )

    def test_복합_명령_안의_부모_없는_워크트리_생성을_차단한다(self):
        # Given
        command = (
            "S=/tmp/work; orca worktree create --repo id:demo-repo --name abc-123-api --branch feature/ABC-123 "
            '--base-branch upstream/main --no-parent --comment "ABC-123 demo" --json > $S/wt.json 2>&1; '
            'python3 -c "print(1)"'
        )

        # When
        result = run_hook(bash_event(command))

        # Then
        self.assert_denied(result)

    def test_오케스트레이션의_최상위_워크트리_시작도_차단한다(self):
        # Given
        commands = [
            "orca orchestration worker-start --spec-file s.md --worktree new-top-level --agent claude --json",
            "orca orchestration worker-start --spec-file s.md --worktree=new-top-level --agent claude --json",
        ]

        for command in commands:
            with self.subTest(command=command):
                # When
                result = run_hook(bash_event(command))

                # Then
                self.assert_denied(result)

    def test_명령_치환_안에서_실행되는_부모_없는_워크트리_생성도_차단한다(self):
        # Given
        commands = [
            'result="$(orca worktree create --repo id:demo-repo --name demo --base-branch main --no-parent --json)"',
            "cat > /tmp/work/brief.md <<EOF\nRun `orca worktree create --repo id:demo-repo --name x --no-parent`\nEOF",
        ]

        for command in commands:
            with self.subTest(command=command):
                # When
                result = run_hook(bash_event(command))

                # Then
                self.assert_denied(result)

    def test_허용된_명령과_따옴표_속_글과_잘못된_입력은_출력_없이_정상_종료한다(self):
        # Given
        inputs = [
            bash_event("HEI5ENBUG_WORKSPACE_FOR=session orca worktree create --repo id:demo-repo --name x --parent-worktree active --json"),
            bash_event("orca worktree set --worktree id:demo-repo::/tmp/work --no-parent --json"),
            bash_event('echo "orca worktree create --no-parent"'),
            bash_event("cat > /tmp/work/note.md <<'EOF'\norca worktree create --no-parent\n`orca worktree create --no-parent`\nEOF"),
            bash_event("orca orchestration worker-start --worktree new-child --name x --agent claude --model claude-sonnet-5-5 --effort high --json"),
            '{"tool_input": {"command": "orca worktree create --no-parent"',
        ]

        for stdin in inputs:
            with self.subTest(stdin=stdin):
                # When
                result = run_hook(stdin)

                # Then
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "")


START_COMMANDS = {
    "worktree create with --agent": "orca worktree create --repo id:demo-repo --name x --parent-worktree active --agent claude --json",
    "worktree create with --agent=": "orca worktree create --repo id:demo-repo --name x --parent-worktree active --agent=codex --json",
    "worker-start": "orca orchestration worker-start --spec-file s.md --worktree new-child --name x --json",
    "agent launch": "orca agent launch --worktree active --agent claude --json",
    "terminal create running claude": "orca terminal create --worktree active --command '/usr/local/bin/claude --resume' --json",
    "terminal create running codex": "orca-dev terminal create --worktree active --command=codex --json",
    "terminal send running claude": "orca terminal send --terminal term_demo-a --text claude --enter --json",
    "start inside a substitution": 'handle="$(orca agent launch --worktree active --agent codex --json)"',
    # Regression: the documented shell-prefixed launch `cd '<path>' && <host>` bypasses the gate
    "terminal create with a cd prefix": "orca terminal create --worktree id:demo --title x --command \"cd '/tmp/work' && claude\" --json",
    # Regression: single quotes inside an unquoted here-document do not stop the substitution from running
    "substitution in an unquoted here-document": "cat > /tmp/work/x.md <<EOF\n'$(orca agent launch --agent claude --json)'\nEOF",
}
MODELED_START_COMMANDS = {
    "worktree create with --agent": "orca worktree create --repo id:demo-repo --name x --parent-worktree active --agent claude --model claude-opus-5-5 --effort high --json",
    "worktree create with --agent=": "orca worktree create --repo id:demo-repo --name x --parent-worktree active --agent=codex --model=gpt-6.1-sol --effort=high --json",
    "worker-start": "orca orchestration worker-start --spec-file s.md --worktree new-child --name x --model claude-sonnet-5-5 --effort high --json",
    "agent launch": "orca agent launch --worktree active --agent claude --model claude-opus-5-5 --effort high --json",
    "terminal create running claude": "orca terminal create --worktree active --command '/usr/local/bin/claude --model claude-opus-5-5 --effort high --resume' --json",
    "terminal create running codex": "orca-dev terminal create --worktree active --command=\"codex -m gpt-6.1-sol -c model_reasoning_effort=high\" --json",
    "terminal send running claude": "orca terminal send --terminal term_demo-a --text 'claude --model claude-sonnet-5-5 --effort high' --enter --json",
    "start inside a substitution": 'handle="$(orca agent launch --worktree active --agent codex --model gpt-6.1-sol --effort high --json)"',
    "terminal create with a cd prefix": "orca terminal create --worktree id:demo --title x --command \"cd '/tmp/work' && claude --model claude-opus-5-5 --effort high\" --json",
    "substitution in an unquoted here-document": "cat > /tmp/work/x.md <<EOF\n'$(orca agent launch --agent claude --model claude-opus-5-5 --effort high --json)'\nEOF",
}
NOT_START_COMMANDS = [
    "orca orchestration worker-start --help",
    "orca orchestration worker-start -h",
    "orca worktree set --worktree id:demo-repo::/tmp/work --agent claude --json",
    "HEI5ENBUG_WORKSPACE_FOR=session orca worktree create --repo id:demo-repo --name x --parent-worktree active --json",
    "orca terminal create --worktree active --command zsh --json",
    "orca terminal create --worktree active --json",
    "orca terminal send --terminal t1 --text 'run claude' --command claude --enter --json",
    "orca terminal send --terminal term_demo-a --text 'claude --model claude-sonnet-5-5' --json",
    "orca agent list --json",
    'echo "orca agent launch --agent claude"',
    # Regression: a single-quoted or escaped substitution is literal text, yet was denied on low memory
    "printf '%s\\n' '$(orca agent launch --agent claude)'",
    'echo "\\$(orca agent launch --agent claude)"',
]


class SessionMemoryGateTest(unittest.TestCase):
    def assert_memory_denied(self, result: subprocess.CompletedProcess[str], available: int, threshold: int) -> None:
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(output["permissionDecision"], "deny")
        reason = output["permissionDecisionReason"]
        self.assertIn(f"{available} MB of memory is available, below the {threshold} MB", reason)
        self.assertIn("Report only the blocked task and continue independent work. Do not poll memory.", reason)
        self.assertNotIn("waiting for memory", reason)
        self.assertNotIn("running session or worker", reason)

    def assert_allowed(self, result: subprocess.CompletedProcess[str]) -> None:
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "")

    def test_메모리가_기준_미만이면_에이전트_시작_명령을_차단한다(self):
        # Regression: a start form missing from the gate pushes the machine into swap
        for name, command in START_COMMANDS.items():
            with self.subTest(name=name):
                # Given
                stdin = bash_event(command)

                # When
                result = run_hook(stdin, memory_mb="1500")

                # Then
                self.assert_memory_denied(result, available=1500, threshold=2048)

    def test_명령처럼_보이는_메시지도_실행_중인_에이전트에게는_보낼_수_있다(self):
        """텍스트가 Claude 명령으로 시작해도 실행 중인 에이전트에게 보내면 시작으로 보지 않는다."""
        # Given
        terminal = {"handle": "term_demo-a", "executionHostId": "local", "agentIdentity": "claude"}
        command = "orca terminal send --terminal term_demo-a --text 'claude is ready for review' --enter --json"
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "terminal.json"
            fixture.write_text(json.dumps({"result": {"terminal": terminal}}), encoding="utf-8")

            # When
            result = run_hook(bash_event(command), memory_mb="1500", orca_json=str(fixture))

        # Then
        self.assert_allowed(result)

    def test_SSH_셸에_보낸_에이전트_시작_명령에는_로컬_메모리_제한을_적용하지_않는다(self):
        """로컬에서 제어하는 SSH 터미널의 실행 호스트를 확인하면 로컬 메모리 부족에도 시작을 허용한다."""
        # Given
        terminal = {"handle": "term_demo-a", "executionHostId": "ssh:demo"}
        command = ("orca terminal send --terminal term_demo-a --environment local "
                   "--text 'claude --model claude-sonnet-5-5 --effort high' --enter --json")
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "terminal.json"
            fixture.write_text(json.dumps({"result": {"terminal": terminal}}), encoding="utf-8")

            # When
            result = run_hook(bash_event(command), memory_mb="1500", orca_json=str(fixture))

        # Then
        self.assert_allowed(result)

    def test_원격_라우팅이_명확하면_로컬_메모리가_부족해도_호스트_조회_없이_시작을_허용한다(self):
        """페어링 서버, SSH 프로젝트와 호스트가 명시된 작업 트리는 로컬 메모리 검사에서 제외한다."""
        # given
        commands = (
            "orca agent launch --environment demo-server --worktree id:demo --agent claude --model claude-opus-5-5",
            "orca agent launch --agent claude --model claude-opus-5-5 --environment=demo-server",
            "orca worktree create --host ssh:demo-ssh --project demo --name x "
            "--parent-worktree id:demo-repo::/tmp/demo --agent claude --model claude-opus-5-5 --json",
            "orca worktree create --project demo --host=runtime:demo-server --name x "
            "--parent-worktree folder:demo --agent claude --model claude-opus-5-5 --json",
            "orca agent launch --environment local --agent claude --model claude-opus-5-5 "
            "--worktree 'identity:ssh:demo-ssh|demo-repo::/tmp/demo'",
            "orca terminal create --worktree 'identity:runtime:demo-server|demo-repo::/tmp/demo' "
            "--command 'claude --model claude-opus-5-5'",
        )
        for command in commands:
            with self.subTest(command=command):
                output = io.StringIO()

                # when
                with (patch.dict(os.environ, {MEMORY_ENV: "1500"}),
                      patch.object(sys, "stdin", io.StringIO(bash_event(command))),
                      patch.object(orca_placement_hook.subprocess, "run") as child,
                      patch("orca_placement_memory._read", return_value={}),
                      contextlib.redirect_stdout(output)):
                    code = orca_placement_hook.main()

                # then
                self.assertEqual(code, 0)
                self.assertEqual(output.getvalue(), "")
                child.assert_not_called()

    def test_로컬이나_호스트를_알_수_없는_선택자는_메모리가_부족하면_차단한다(self):
        """명령 대상이 로컬이거나 선택자만으로 호스트를 확인할 수 없으면 기존 메모리 기준을 적용한다."""
        # given
        command = "orca agent launch --agent claude --model claude-opus-5-5"
        cases = (
            command + " --environment local",
            command + " --environment demo-server --environment=' Local '",
            command + " --worktree 'identity:local|demo-repo::/tmp/demo'",
            command + " --worktree 'identity:runtime:unresolved-owner|demo-repo::/tmp/demo'",
            command + " --worktree id:demo-repo::/tmp/demo",
            command + " --prompt=--environment=demo-server",
            command + " # --environment demo-server",
            command + " --environment \"$DEMO_ENVIRONMENT\"",
            command + " --environment demo-server; " + command,
            "orca worktree create --project demo --host 'this machine' --name x "
            "--parent-worktree folder:demo --agent claude --model claude-opus-5-5 --json",
        )
        for launch in cases:
            with self.subTest(launch=launch):
                # when
                result = run_hook(bash_event(launch), memory_mb="1500")

                # then
                self.assert_memory_denied(result, available=1500, threshold=2048)

    def test_원격으로_시작해도_모델을_지정해야_한다(self):
        """원격 대상이라도 기존 모델 검사를 그대로 적용한다."""
        # given
        command = "orca agent launch --environment demo-server --worktree id:demo --agent claude"

        # when
        result = run_hook(bash_event(command), memory_mb="1500")

        # then
        reason = json.loads(result.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("names no model", reason)

    def test_메모리가_기준_이상이면_에이전트_시작_명령을_허용한다(self):
        # Regression: a gate that denies with enough memory blocks every start
        for name, command in MODELED_START_COMMANDS.items():
            for memory_mb in ("2048", "4096"):
                with self.subTest(name=name, memory_mb=memory_mb):
                    # When
                    result = run_hook(bash_event(command), memory_mb=memory_mb)

                    # Then
                    self.assert_allowed(result)

    def test_메모리를_알_수_없으면_차단하지_않는다(self):
        # Regression: an unreadable memory source denies every start on an unsupported platform
        for name, command in MODELED_START_COMMANDS.items():
            with self.subTest(name=name):
                # When
                result = run_hook(bash_event(command), memory_mb=None)

                # Then
                self.assert_allowed(result)

    def test_옵션이_0이나_off이면_메모리가_부족해도_허용한다(self):
        # Regression: the off switch is ignored and the user cannot start sessions
        command = MODELED_START_COMMANDS["agent launch"]
        for option in ("0", "off", "OFF", "false", "no"):
            with self.subTest(option=option):
                # When
                result = run_hook(bash_event(command), memory_mb="10", option=option)

                # Then
                self.assert_allowed(result)

    def test_옵션_값이_기준이_되고_잘못된_값은_기본_2048을_쓴다(self):
        # Regression: a custom threshold is ignored, or an invalid value turns the gate off
        command = MODELED_START_COMMANDS["agent launch"]
        cases = [("512", "600", None), ("512", "500", 512), ("not-a-number", "1500", 2048), ("-5", "1500", 2048),
                 ("1.5", "1500", 2048), ("", "1500", 2048)]
        for option, memory_mb, denied_threshold in cases:
            with self.subTest(option=option, memory_mb=memory_mb):
                # When
                result = run_hook(bash_event(command), memory_mb=memory_mb, option=option)

                # Then
                if denied_threshold is None:
                    self.assert_allowed(result)
                else:
                    self.assert_memory_denied(result, available=int(memory_mb), threshold=denied_threshold)

    def test_시작이_아닌_명령은_메모리가_부족해도_차단하지_않는다(self):
        # Regression: gating terminal send or other commands blocks work that starts no session
        for command in NOT_START_COMMANDS:
            with self.subTest(command=command):
                # When
                result = run_hook(bash_event(command), memory_mb="10")

                # Then
                self.assert_allowed(result)

    def test_최상위_워크트리_차단이_메모리_차단보다_우선한다(self):
        # Regression: the memory reason hides the placement reason for a command that breaks both rules
        command = "orca worktree create --repo id:demo-repo --name x --no-parent --agent claude --json"

        # When
        result = run_hook(bash_event(command), memory_mb="10")

        # Then
        self.assertEqual(json.loads(result.stdout)["hookSpecificOutput"]["permissionDecisionReason"], REASON)

    def test_리눅스_meminfo_파싱이_가용_메모리를_메가바이트로_돌려준다(self):
        # Regression: MemAvailable read in kB or a missing field returns a wrong number instead of None
        meminfo = "MemTotal:       16384000 kB\nMemFree:          200000 kB\nMemAvailable:    3145728 kB\nBuffers: 1 kB\n"

        # When / Then
        self.assertEqual(session_memory.parse_meminfo(meminfo), 3072)
        self.assertIsNone(session_memory.parse_meminfo("MemTotal: 16384000 kB\n"))

    def test_맥_sysctl_출력_파싱이_여유_비율을_총량에_곱하고_잘못된_출력은_none이다(self):
        # Regression: swapping the two sysctl lines or accepting garbage reports a false amount
        eight_gib = str(8 * 1024**3)

        # When / Then
        self.assertEqual(session_memory.parse_darwin(f"25\n{eight_gib}\n"), 2048)
        self.assertIsNone(session_memory.parse_darwin(""))
        self.assertIsNone(session_memory.parse_darwin(f"abc\n{eight_gib}\n"))
        self.assertIsNone(session_memory.parse_darwin(f"250\n{eight_gib}\n"))


def git(path: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=Demo", "-c", "user.email=demo@example.com", "-C", str(path), *args],
        capture_output=True, text=True, check=True,
    )


COMPLETED = "orca worktree set --worktree {selector} --workspace-status completed --comment done --json"


class CompletedStatusGateTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        origin = root / "origin.git"
        subprocess.run(["git", "init", "--bare", "-b", "main", str(origin)], capture_output=True, check=True)
        self.work = root / "work"
        subprocess.run(["git", "clone", str(origin), str(self.work)], capture_output=True, check=True)
        (self.work / "a.txt").write_text("a\n")
        git(self.work, "add", "a.txt")
        git(self.work, "commit", "-m", "first")
        git(self.work, "push", "-u", "origin", "HEAD:main")
        git(self.work, "branch", "--set-upstream-to=origin/main")

    def run_completed(self, selector: str = "active", command: str | None = None) -> subprocess.CompletedProcess[str]:
        text = command or COMPLETED.format(selector=selector)
        return run_hook(bash_event(text, cwd=str(self.work)))

    def reason_of(self, result: subprocess.CompletedProcess[str]) -> str:
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(output["permissionDecision"], "deny")
        return output["permissionDecisionReason"]

    def test_완료로_바꾸려는_워크트리에_커밋하지_않은_변경이_있으면_차단하고_남은_것을_알려준다(self):
        # Regression: a false Done leaves uncommitted work behind a completed card
        # Given
        (self.work / "a.txt").write_text("changed\n")
        (self.work / "new.txt").write_text("new\n")

        # When
        reason = self.reason_of(self.run_completed())

        # Then
        self.assertIn("2 uncommitted changes", reason)
        self.assertIn("a.txt", reason)
        self.assertIn("new.txt", reason)
        self.assertNotIn("--comment", reason)

    def test_업스트림에_없는_커밋이_있으면_차단한다(self):
        # Regression: a false Done leaves unpushed commits behind a completed card
        # Given
        (self.work / "a.txt").write_text("two\n")
        git(self.work, "commit", "-am", "second")

        # When
        reason = self.reason_of(self.run_completed())

        # Then
        self.assertIn("1 commit its upstream lacks", reason)
        self.assertNotIn("uncommitted", reason)

    def test_업스트림이_없는_브랜치의_커밋도_원격에_없으면_남은_일로_센다(self):
        # Regression: a branch that was never pushed passes as done because it has no upstream
        # Given
        git(self.work, "checkout", "-b", "feature/abc-123")
        (self.work / "b.txt").write_text("b\n")
        git(self.work, "add", "b.txt")
        git(self.work, "commit", "-m", "feature")

        # When
        reason = self.reason_of(self.run_completed(selector=f"id:repo-id::{self.work}"))

        # Then
        self.assertIn("1 commit its upstream lacks", reason)

    def test_깨끗하고_푸시된_워크트리나_다른_상태와_풀_수_없는_선택자는_통과한다(self):
        # Regression: a gate that blocks a clean Done, other statuses, or a target it cannot resolve
        # Given
        commands = [
            COMPLETED.format(selector="active"),
            COMPLETED.format(selector=f"path:{self.work}"),
            COMPLETED.format(selector=f"id:repo-id::{self.work}"),
        ]
        (self.work / "a.txt").write_text("dirty\n")
        dirty = [
            "orca worktree set --worktree active --workspace-status in-review --comment waits --json",
            "orca worktree set --worktree active --comment completed --json",
            COMPLETED.format(selector="name:demo"),
            COMPLETED.format(selector="branch:feature/abc-123"),
            COMPLETED.format(selector="path:/home/test/does-not-exist"),
            'echo "orca worktree set --workspace-status completed"',
        ]

        # When / Then
        for command in dirty:
            with self.subTest(command=command):
                result = self.run_completed(command=command)
                self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)
        git(self.work, "checkout", "--", "a.txt")
        for command in commands:
            with self.subTest(command=command):
                result = self.run_completed(command=command)
                self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)


def current_worktree_json(repo_id: str = "repo-a") -> str:
    record = {"id": f"{repo_id}::/home/test/{repo_id}", "repoId": repo_id, "path": f"/home/test/{repo_id}"}
    return json.dumps({"ok": True, "result": {"worktree": record}})


class ParentRepositoryGateTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.current = self.root / "current.json"
        self.current.write_text(current_worktree_json())
        for name in ("a", "b"):
            subprocess.run(["git", "init", "-q", "-b", "main", str(self.root / name)], check=True)
        git(self.root / "a", "commit", "--allow-empty", "-m", "first")
        self.linked = self.root / "a-feature"
        git(self.root / "a", "worktree", "add", "-b", "feature", str(self.linked))

    def run_command(self, command: str, orca_json: str | None = "default") -> subprocess.CompletedProcess[str]:
        stub = str(self.current) if orca_json == "default" else orca_json
        return run_hook(bash_event(command, cwd=str(self.root / "a")), orca_json=stub)

    def assert_denied(self, command: str, orca_json: str | None = "default") -> None:
        result = self.run_command(command, orca_json)
        self.assertEqual(result.returncode, 0, result.stderr)
        reason = json.loads(result.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("parent belongs to another repository", reason)
        self.assertIn("--reference <issue link>", reason)
        self.assertIn("a display name `<repository folder> · <ticket key>`", reason)
        self.assertNotIn("starts with the ticket key", reason)

    def assert_allowed(self, command: str, orca_json: str | None = "default") -> None:
        result = self.run_command(command, orca_json)
        self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)

    def test_다른_저장소의_워크트리를_부모로_주는_생성과_설정과_워커_시작을_차단한다(self):
        # Regression: a ticket's worktrees in several repositories were nested under one group root
        commands = [
            "orca worktree create --repo id:repo-b --name x --parent-worktree active --json",
            "orca worktree create --repo id:repo-b --name x --parent-worktree id:repo-a::/home/test/repo-a --json",
            f"orca worktree create --repo path:{self.root / 'b'} --name x --parent-worktree path:{self.root / 'a'} --json",
            f"orca worktree create --repo path:{self.root / 'b'} --name x --parent-worktree active --json",
            "orca orchestration worker-start --worktree new-child --repo id:repo-b --agent claude --spec x --json",
            "orca worktree set --worktree id:repo-b::/home/test/repo-b --parent-worktree id:repo-a::/home/test/repo-a",
            "orca worktree set --worktree active --parent-worktree id:repo-b::/home/test/repo-b --json",
            'result="$(orca worktree create --repo id:repo-b --name x --parent-worktree active --json)"',
        ]
        for command in commands:
            with self.subTest(command=command):
                self.assert_denied(command)

    def test_자기_저장소의_작업공간이나_연결된_워크트리를_부모로_주면_허용한다(self):
        # Regression: a gate that blocks the placement the rule asks for
        commands = [
            "HEI5ENBUG_WORKSPACE_FOR=session orca worktree create --repo id:repo-a --name x --parent-worktree active --json",
            "HEI5ENBUG_WORKSPACE_FOR=session orca worktree create --repo id:repo-b --name x --parent-worktree id:repo-b::/home/test/repo-b --json",
            f"HEI5ENBUG_WORKSPACE_FOR=session orca worktree create --repo path:{self.root / 'a'} --name x --parent-worktree path:{self.linked} --json",
            "HEI5ENBUG_WORKSPACE_FOR=session orca worktree create --repo id:repo-a --name x --json",
            "orca orchestration worker-start --worktree new-child --agent claude --model claude-opus-5-5 --effort high --spec x --json",
            "orca orchestration worker-start --worktree current --repo id:repo-b --agent claude --model claude-opus-5-5 --effort high --spec x",
            "orca orchestration worker-start --worktree new-child --repo id:repo-a --agent claude --model claude-opus-5-5 --effort high --spec x --json",
            "orca worktree set --worktree id:repo-a::/home/test/repo-a --parent-worktree active --json",
            "orca worktree set --worktree active --comment hello --json",
        ]
        for command in commands:
            with self.subTest(command=command):
                self.assert_allowed(command)

    def test_사용자가_정한_폴더_작업공간을_부모로_주는_생성과_설정은_허용하고_다른_저장소의_부모는_계속_차단한다(self):
        # Regression: a ticket's worktrees cannot be grouped under the folder the user named, or the folder case
        # loosens the denial of another repository's worktree as a parent
        # Given
        allowed = [
            "HEI5ENBUG_WORKSPACE_FOR=session orca worktree create --repo id:demo --parent-worktree folder:demo-folder",
            "orca worktree set --worktree id:demo::/tmp/work/demo-a --parent-worktree folder:demo-folder",
            "HEI5ENBUG_WORKSPACE_FOR=session orca worktree create --repo id:demo --name x --parent-worktree folder:demo-folder --json",
        ]
        denied = [
            "orca worktree create --repo id:demo --parent-worktree id:other::/tmp/work/other",
            "orca worktree set --worktree id:demo::/tmp/work/demo-a --parent-worktree id:other::/tmp/work/other",
        ]

        # When / Then
        for command in allowed:
            with self.subTest(command=command):
                self.assert_allowed(command)
        for command in denied:
            with self.subTest(command=command):
                self.assert_denied(command)
        reason = json.loads(self.run_command(denied[0]).stdout)["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("folder:<id>", reason)

    def test_저장소를_알_수_없으면_허용한다(self):
        # Regression: a gate that denies when it cannot tell, such as a name selector or an unreadable Orca
        commands = [
            "HEI5ENBUG_WORKSPACE_FOR=session orca worktree create --repo name:demo --name x --parent-worktree active --json",
            "HEI5ENBUG_WORKSPACE_FOR=session orca worktree create --repo id:repo-b --name x --parent-worktree branch:feature/abc-123 --json",
            "HEI5ENBUG_WORKSPACE_FOR=session orca worktree create --repo id:repo-b --name x --parent-worktree name:demo --json",
            "orca worktree set --worktree name:demo --parent-worktree id:repo-a::/home/test/repo-a",
        ]
        for command in commands:
            with self.subTest(command=command):
                self.assert_allowed(command)
        self.assert_allowed("HEI5ENBUG_WORKSPACE_FOR=session orca worktree create --repo id:repo-b --name x --parent-worktree active --json", None)


MAIN_CLONE = "/tmp/work/demo-a"
CHILD = "/tmp/work/demo-a-abc-1"
RENAME_MAIN = 'orca worktree set --worktree {selector} --display-name "ABC-1 demo" --json'


def listed(path: str, main: bool, name: str, branch: str, repo_id: str = "repo-a") -> dict:
    return {
        "id": f"{repo_id}::{path}", "repoId": repo_id, "path": path, "isMainWorktree": main, "displayName": name,
        "branch": f"refs/heads/{branch}", "identity": {"key": f"wt2:local:{name}"},
    }


class MainCloneRenameGateTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        records = [
            listed(MAIN_CLONE, True, "main", "main"),
            listed(CHILD, False, "abc-1-api", "feature/ABC-1"),
            listed("/tmp/work/demo-b", True, "twin", "main", "repo-b"),
            listed("/tmp/work/demo-b-x", False, "twin", "feature/x", "repo-b"),
        ]
        self.listing = self.write("list.json", {"ok": True, "result": {"worktrees": records}})
        self.current = self.write("current.json", {"ok": True, "result": {"worktree": records[0]}})

    def write(self, name: str, payload: dict) -> str:
        path = self.root / name
        path.write_text(json.dumps(payload))
        return str(path)

    def run_command(self, command: str, current: str | None = "default", listing: str | None = "default"):
        return run_hook(
            bash_event(command, cwd="/tmp/work"),
            orca_json=self.current if current == "default" else current,
            orca_list=self.listing if listing == "default" else listing,
        )

    def assert_denied(self, command: str, allowed: str = "demo-a · main", **options) -> None:
        result = self.run_command(command, **options)
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(output["permissionDecision"], "deny")
        reason = output["permissionDecisionReason"]
        self.assertIn("main clone", reason)
        self.assertIn(f"`{allowed}`", reason)
        self.assertIn('orca terminal rename --terminal "$ORCA_TERMINAL_HANDLE" --title', reason)

    def assert_allowed(self, command: str, **options) -> None:
        result = self.run_command(command, **options)
        self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)

    def test_에이전트_실행과_함께_쓴_메인_클론_이름_변경도_차단한다(self):
        self.assert_denied(
            "orca agent launch --worktree active --agent claude --json; "
            f'orca worktree set --worktree path:{MAIN_CLONE} --display-name "ABC-1 demo"'
        )

    def test_메인_클론에_표시_이름을_주는_명령은_모든_선택자_형식에서_차단하고_세션_제목을_안내한다(self):
        # Regression: a session renamed the shared main clone, so every other session in it showed a ticket it was not on
        selectors = [
            f"path:{MAIN_CLONE}", f"id:repo-a::{MAIN_CLONE}", "name:main", "branch:main", "branch:refs/heads/main",
            "identity:wt2:local:main", "active", "current",
        ]
        for selector in selectors:
            with self.subTest(selector=selector):
                self.assert_denied(RENAME_MAIN.format(selector=selector))
        self.assert_denied(f'orca worktree set --worktree path:{MAIN_CLONE} --display-name="ABC-1 demo"')
        self.assert_denied(f'x="$(orca worktree set --worktree path:{MAIN_CLONE} --display-name \'ABC-1 demo\')"')
        self.assert_denied(f'cd /tmp/work && orca worktree set --worktree path:{MAIN_CLONE} --comment c --display-name n')

    def test_메인_클론은_저장소_폴더와_현재_브랜치로_된_이름만_허용하고_다른_이름은_허용_이름을_알려_주며_막는다(self):
        # Regression: the clone was either pinned to one task's name or left unnamed, so repositories on one branch look alike
        # Given
        allowed = "demo-a · main"
        command = 'orca worktree set --worktree {selector} --display-name "{name}" --json'

        # When / Then
        for selector in (f"path:{MAIN_CLONE}", f"id:repo-a::{MAIN_CLONE}", "name:main", "active", "current"):
            with self.subTest(selector=selector):
                self.assert_allowed(command.format(selector=selector, name=allowed))
                self.assert_allowed(command.format(selector=selector, name=f"  {allowed} "))
                for name in ("ABC-1 demo", "demo-a · ABC-1", "demo-a · release-1", "demo-a", "Demo-a · main"):
                    self.assert_denied(command.format(selector=selector, name=name))
        self.assert_denied(command.format(selector="branch:main", name=allowed))
        self.assert_allowed(f'orca worktree set --worktree path:{MAIN_CLONE} --display-name="{allowed}" --json')
        self.assert_allowed(f'orca worktree set --worktree path:{MAIN_CLONE} --comment c --display-name "{allowed}"')

    def test_포크의_주_클론에_원본_저장소_이름을_허용한다(self):
        # Given
        repo = self.root / "demo.alice"
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "remote", "add", "upstream", "https://example.com/demo.git"], check=True)
        record = listed(str(repo), True, "demo.alice · main", "main")

        # When
        allowed = orca_placement_hook.allowed_main_clone_name(record)

        # Then
        self.assertEqual(allowed, "demo · main")

    def test_메인_클론이_다른_브랜치에_있으면_그_브랜치로_된_이름만_허용한다(self):
        # Regression: a name that follows the branch is judged against main
        # Given
        record = listed(MAIN_CLONE, True, "demo-a · main", "release-1")
        listing = self.write("moved.json", {"ok": True, "result": {"worktrees": [record]}})
        current = self.write("moved-current.json", {"ok": True, "result": {"worktree": record}})
        command = 'orca worktree set --worktree path:{path} --display-name "{name}" --json'

        # When / Then
        self.assert_allowed(command.format(path=MAIN_CLONE, name="demo-a · release-1"), current=current, listing=listing)
        self.assert_denied(
            command.format(path=MAIN_CLONE, name="demo-a · main"), "demo-a · release-1", current=current, listing=listing
        )

    def test_브랜치가_없는_메인_클론에는_빈_이름만_허용한다(self):
        # Regression: a name is made up for a clone that has no branch to follow
        # Given
        record = {**listed(MAIN_CLONE, True, "demo-a", "x"), "branch": None}
        listing = self.write("nobranch.json", {"ok": True, "result": {"worktrees": [record]}})
        command = 'orca worktree set --worktree path:{path} --display-name "{name}" --json'

        # When
        result = self.run_command(command.format(path=MAIN_CLONE, name="demo-a · main"), listing=listing)

        # Then
        reason = json.loads(result.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("can only be empty, which restores the automatic name", reason)
        self.assert_allowed(command.format(path=MAIN_CLONE, name=""), listing=listing)

    def test_연결된_워크트리와_빈_이름과_이름이_아닌_변경은_메인_클론에도_허용한다(self):
        # Regression: a gate that blocks child worktrees, the restore of the automatic name, or other metadata
        commands = [
            RENAME_MAIN.format(selector=f"path:{CHILD}"),
            RENAME_MAIN.format(selector=f"id:repo-a::{CHILD}"),
            RENAME_MAIN.format(selector="name:abc-1-api"),
            f'orca worktree set --worktree path:{MAIN_CLONE} --display-name "" --json',
            f"orca worktree set --worktree path:{MAIN_CLONE} --display-name= --json",
            f'orca worktree set --worktree path:{MAIN_CLONE} --comment "ABC-1 demo" --json',
            f'echo "orca worktree set --worktree path:{MAIN_CLONE} --display-name x"',
        ]
        for command in commands:
            with self.subTest(command=command):
                self.assert_allowed(command)
        child_current = self.write("child.json", {"ok": True, "result": {"worktree": listed(CHILD, False, "x", "y")}})
        self.assert_allowed(RENAME_MAIN.format(selector="active"), current=child_current)

    def test_오르카를_읽지_못하거나_대상을_못_찾거나_하나로_정할_수_없으면_허용한다(self):
        # Regression: a gate that denies when it cannot tell
        command = RENAME_MAIN.format(selector=f"path:{MAIN_CLONE}")
        self.assert_allowed(command, current=None, listing=None)
        self.assert_allowed(command, listing=self.write("bad.json", {"ok": False}))
        self.assert_allowed(RENAME_MAIN.format(selector="path:/tmp/work/unknown"))
        self.assert_allowed(RENAME_MAIN.format(selector="name:twin"))
        self.assert_allowed(RENAME_MAIN.format(selector="folder:abc"))
        self.assert_allowed(RENAME_MAIN.format(selector="active"), current=None)


def enter_event(**tool_input) -> str:
    return json.dumps({"tool_name": "EnterWorktree", "tool_input": tool_input})


class EnterWorktreeGateTest(unittest.TestCase):
    def test_오르카_터미널에서_새_워크트리를_만드는_호출은_차단하고_오르카_명령을_알려준다(self):
        # Regression: worktrees made with the host tool inside Orca are never listed by Orca
        for tool_input in ({}, {"name": "feature-x"}, {"path": ""}, {"name": "x", "path": "  "}):
            with self.subTest(tool_input=tool_input):
                # When
                result = run_hook(enter_event(**tool_input), orca_terminal=True)

                # Then
                self.assertEqual(result.returncode, 0, result.stderr)
                reason = json.loads(result.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
                self.assertIn("git -C <repo> worktree add", reason)
                self.assertIn("--agent <host> --model <id> --effort <level> --json", reason)

    def test_오르카_밖이거나_기존_경로로_들어가거나_다른_도구면_허용한다(self):
        # Regression: a gate that blocks entering a worktree Orca already lists, or any work outside Orca
        cases = [
            (enter_event(name="feature-x"), False),
            (enter_event(path="/tmp/work/abc-123"), True),
            (json.dumps({"tool_name": "Bash", "tool_input": {"command": "echo EnterWorktree"}}), True),
        ]
        for stdin, orca_terminal in cases:
            with self.subTest(stdin=stdin, orca_terminal=orca_terminal):
                # When
                result = run_hook(stdin, orca_terminal=orca_terminal)

                # Then
                self.assertEqual((result.returncode, result.stdout), (0, ""), result.stderr)

    def test_훅_등록은_엔터워크트리를_같은_훅으로_매칭한다(self):
        # Regression: the gate exists but no matcher sends EnterWorktree calls to it
        hooks = json.loads((Path(__file__).resolve().parents[1] / "hooks/hooks.json").read_text())["hooks"]
        groups = [
            group for group in hooks["PreToolUse"]
            if any("orca_placement_hook.py" in handler["command"] for handler in group["hooks"])
        ]

        # When / Then
        self.assertEqual([group["matcher"] for group in groups], ["^EnterWorktree$"])
        self.assertTrue(all(re.fullmatch(group["matcher"], "EnterWorktree") for group in groups))
        self.assertFalse(any(re.fullmatch(group["matcher"], "Bash") for group in groups))


class WorktreeAddFormGateTest(unittest.TestCase):
    """In an Orca terminal, `git worktree add` passes only as one literal command whose destination does not exist."""

    REPO = "/tmp/work/demo-a"

    def denial(self, command: str, cwd: str | None = None, orca_terminal: bool = True) -> str | None:
        result = run_hook(bash_event(command, cwd), orca_terminal=orca_terminal)
        self.assertEqual(result.returncode, 0, result.stderr)
        if not result.stdout:
            return None
        output = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(output["permissionDecision"], "deny")
        return output["permissionDecisionReason"]

    def make_base(self) -> str:
        base = tempfile.mkdtemp(prefix="orca-add-")
        self.addCleanup(shutil.rmtree, base, True)
        return base

    def test_오르카_터미널에서_리터럴_단일_git_worktree_add는_브랜치와_옵션에_상관없이_허용한다(self):
        # Regression: the hook denied every branch `git worktree add`, so a worktree with no session needed an Orca
        # workspace and its blank tab, and the recorder skipped options such as -B, --track, and -q
        base = self.make_base()
        for options in (
            "-b feature/ABC-1", "-q -B feature/ABC-1", "--track -b feature/ABC-1", "-b feature/ABC-1 --quiet",
            "--detach", "--no-track -b feature/ABC-1", "-f -b feature/ABC-1", "--lock --reason demo -b feature/ABC-1",
            "",
        ):
            with self.subTest(options=options):
                path = f"{base}/wt-{abs(hash(options))}"
                command = f"git -C {self.REPO} worktree add {options} {path} origin/main".replace("  ", " ")

                # When / Then
                self.assertIsNone(self.denial(command, cwd=self.REPO))

    def test_복합_파이프_변수_치환_명령으로_하는_worktree_add는_단독_리터럴_명령으로_하라는_사유와_함께_막는다(self):
        # Regression: a creation joined to another command, piped, or holding a variable is one the recorder skips,
        # so the cleanup never found the worktree
        base = self.make_base()
        for command in (
            f"cd {self.REPO} && git worktree add {base}/wt -b feature/ABC-1",
            'git worktree add "$W" -b feature/ABC-1',
            f"git -C {self.REPO} worktree add {base}/wt -b feature/ABC-1 | cat",
            f"git -C {self.REPO} worktree add {base}/wt -b feature/ABC-1 > /tmp/work/out.txt",
            f"echo $(git -C {self.REPO} worktree add {base}/wt -b feature/ABC-1)",
            f"git -C {self.REPO} worktree add --detach {base}/wt HEAD; echo done",
            f"env GIT_TERMINAL_PROMPT=0 git -c core.longpaths=true -C {self.REPO} worktree add -b feature/ABC-1 {base}/wt",
            f"git -C {self.REPO} worktree add --orphan -b feature/ABC-1 {base}/wt",
        ):
            with self.subTest(command=command):
                # When
                reason = self.denial(command, cwd="/tmp/work")

                # Then
                self.assertIsNotNone(reason)
                self.assertIn("one literal creation command", reason)
                self.assertIn("git [-C <repo>] worktree add", reason)

    def test_오르카_밖에서는_같은_명령도_허용한다(self):
        # Regression: a gate that reaches work outside Orca terminals, where the hooks record nothing
        for command in (
            f"cd {self.REPO} && git worktree add /tmp/work/demo-a-wt -b feature/ABC-1",
            'git worktree add "$W" -b feature/ABC-1',
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.denial(command, cwd=self.REPO, orca_terminal=False))

    def test_이미_있는_경로는_빈_폴더나_분리_확인이어도_다른_경로를_요구하며_막는다(self):
        # Regression: the recorder cannot prove that the command created an existing path, so the cleanup skipped it
        base = self.make_base()
        existing = Path(base) / "empty"
        existing.mkdir()
        (Path(base) / "relative").mkdir()
        for command, cwd in (
            (f"git -C {self.REPO} worktree add {existing} -b feature/ABC-1", self.REPO),
            (f"git -C {self.REPO} worktree add --detach {existing} HEAD", self.REPO),
            ("git worktree add relative -b feature/ABC-1", base),
        ):
            with self.subTest(command=command):
                # When
                reason = self.denial(command, cwd=cwd)

                # Then
                self.assertIsNotNone(reason)
                self.assertIn("already exists", reason)
                self.assertIn("a path that does not exist", reason)
        self.assertIsNone(self.denial(f"git -C {self.REPO} worktree add {base}/new -b feature/ABC-1", cwd=self.REPO))

    def test_다른_git_명령과_도움말과_echo는_허용한다(self):
        # Regression: a gate that blocks commands that create no worktree
        for command in (
            f"git -C {self.REPO} worktree list",
            f"git -C {self.REPO} worktree remove /tmp/work/demo-a-wt",
            "git worktree add --help",
            "echo git worktree add -b x ../wt",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.denial(command, cwd=self.REPO))

    def test_훅의_형식_판정은_기록기의_판정과_같다(self):
        # Regression: two decisions drifted apart, so a command the hook allowed was one the recorder skipped
        import orca_cleanup_state

        base = self.make_base()
        commands = (
            f"git -C {self.REPO} worktree add {base}/a -b feature/ABC-1 origin/main",
            f"git -C {self.REPO} worktree add -q -B feature/ABC-1 {base}/b origin/main",
            f"git -C {self.REPO} worktree add --detach {base}/c HEAD",
            f"git -C {self.REPO} worktree add {base}/d",
            f"git -C {self.REPO} worktree add --orphan {base}/e",
            f"git -C {self.REPO} worktree add {base}/f -b feature/ABC-1 | cat",
            f'git -C {self.REPO} worktree add "$W" -b feature/ABC-1',
            f"git -C {self.REPO} worktree add {base}/g {base}/h {base}/i",
            f"git -C {self.REPO} worktree add --detach -b x {base}/j",
        )
        for command in commands:
            with self.subTest(command=command):
                # When
                reason = self.denial(command, cwd=self.REPO)
                recorded = orca_cleanup_state.git_creation(command, self.REPO)

                # Then
                self.assertEqual(reason is None, recorded is not None, reason)


class WorkspaceNeedGateTest(unittest.TestCase):
    """`orca worktree create` passes only for a worktree that will hold a session, in a form the hooks record."""

    CREATE = "orca worktree create --repo id:demo --name ABC-1 --base-branch main --json"

    def reason(self, command: str, orca_terminal: bool = True) -> str | None:
        result = run_hook(bash_event(command), orca_terminal=orca_terminal)
        self.assertEqual(result.returncode, 0, result.stderr)
        if not result.stdout:
            return None
        output = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(output["permissionDecision"], "deny")
        return output["permissionDecisionReason"]

    def test_세션이_보이지_않는_생성은_매번_막고_같은_일을_하는_git_명령과_필요를_보이는_방법을_알려준다(self):
        # Regression: sessions created workspaces with a blank tab and no agent, which filled the board
        for orca_terminal in (True, False):
            for attempt in (1, 2):
                with self.subTest(orca_terminal=orca_terminal, attempt=attempt):
                    # When
                    reason = self.reason(self.CREATE, orca_terminal)

                    # Then
                    self.assertIsNotNone(reason)
                    self.assertIn("`git -C <clone path> worktree add <path outside every checkout> -b ABC-1 main`", reason)
                    self.assertIn("--agent <host> --model <id> --effort <level>", reason)
                    self.assertIn("HEI5ENBUG_WORKSPACE_FOR=session", reason)
                    self.assertIn("HEI5ENBUG_WORKSPACE_FOR=user", reason)

    def test_저장소_경로를_아는_생성은_그_경로로_같은_저장소의_git_명령을_만든다(self):
        # Given
        command = "orca worktree create --repo path:/tmp/work/demo-a --name ABC-1 --branch feature/ABC-1 --base-branch origin/main --json"

        # When
        reason = self.reason(command)

        # Then
        self.assertIn("`git -C /tmp/work/demo-a worktree add /tmp/work/demo-a-ABC-1 -b feature/ABC-1 origin/main`", reason)

    def test_에이전트나_접두어나_다른_호스트가_필요를_보이면_처음부터_통과한다(self):
        # Regression: a gate that blocks a workspace that is needed
        agent = "--agent claude --model claude-opus-5-5 --effort high"
        for command in (
            f"orca worktree create --repo id:demo --name ABC-1 --base-branch main {agent} --json",
            f"orca worktree create --repo id:demo --name ABC-1 --agent=codex --model gpt-6.1-sol --effort high --json",
            "HEI5ENBUG_WORKSPACE_FOR=session " + self.CREATE,
            "HEI5ENBUG_WORKSPACE_FOR=user " + self.CREATE,
            "env HEI5ENBUG_WORKSPACE_FOR=user " + self.CREATE,
            self.CREATE + " --environment demo-server",
            self.CREATE + " --host ssh:demo-ssh",
            self.CREATE + " --retry-request abc",
            "orca worktree create --project demo --name ABC-1 --json",
            "orca worktree create --help",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.reason(command))

    def test_알_수_없는_접두어_값과_로컬_호스트는_필요를_보이지_않는다(self):
        # Regression: a prefix with another value or a local host counted as a need
        for command in (
            "HEI5ENBUG_WORKSPACE_FOR=maybe " + self.CREATE,
            "HEI5ENBUG_WORKSPACE_FOR= " + self.CREATE,
            self.CREATE + " --host local",
            self.CREATE + " --environment local",
        ):
            with self.subTest(command=command):
                self.assertIn("blank first tab", self.reason(command))

    def test_오르카_터미널에서_기록할_수_없는_형태의_생성은_단독_리터럴_명령으로_하라며_막는다(self):
        # Regression: a create joined to another command, piped, redirected, or holding a variable is never recorded,
        # so the session could not close its blank first tab and the cleanup could not find the workspace
        agent = "--agent claude --model claude-opus-5-5 --effort high"
        base = f"orca worktree create --name ABC-1 {agent}"
        for command in (
            f"{base} --json | jq .result",
            f"cd /tmp/work/demo-a && {base} --json",
            f"{base} --json > /tmp/work/out.json",
            f"{base} --json; echo done",
            f'result="$({base} --json)"',
            f"orca worktree create --name \"$NAME\" {agent} --json",
            f"{base}",
        ):
            with self.subTest(command=command):
                # When
                reason = self.reason(command)

                # Then
                self.assertIsNotNone(reason)
                self.assertIn("alone with literal values", reason)

    def test_오르카_터미널에서_백그라운드로_보낸_생성은_기록할_수_없으므로_단독_리터럴_명령으로_하라며_막는다(self):
        # Regression: a trailing `&` was dropped as a separator, so a background create passed as a standalone command
        # and the recorder could miss its response and creation window
        agent = "--agent claude --model claude-opus-5-5 --effort high"
        base = f"HEI5ENBUG_WORKSPACE_FOR=user orca worktree create --name ABC-1 {agent} --json"
        for command in (f"{base} &", f"{base}&", f"{base} & ", f"{base} &\n"):
            with self.subTest(command=command):
                # When
                reason = self.reason(command)

                # Then
                self.assertIsNotNone(reason)
                self.assertIn("alone with literal values", reason)
        self.assertIsNone(self.reason(base))
        self.assertIsNone(self.reason(f"{base} ", True))

    def test_오르카_밖에서는_형태를_따지지_않고_필요가_보이는_단독_명령은_통과한다(self):
        # Regression: the form denial reaches a session outside an Orca terminal, where nothing records
        agent = "--agent claude --model claude-opus-5-5 --effort high"
        self.assertIsNone(self.reason(f"orca worktree create --name ABC-1 {agent} --json | jq .result", False))
        self.assertIsNone(self.reason(f"orca worktree create --name ABC-1 {agent} --json", True))

    def test_엔터워크트리_거부_사유는_git_worktree_add를_알려준다(self):
        # Regression: the denial named `orca worktree create`, which now needs a session of its own
        result = run_hook(enter_event(name="feature-x"), orca_terminal=True)

        # Then
        reason = json.loads(result.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("git -C <repo> worktree add <path outside every checkout> -b <branch> <base>", reason)


class SessionModelRuleTest(unittest.TestCase):
    """A session an agent starts names a model, and Fable or Astra only when the user's latest prompt names it."""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="orca-model-"))
        self.addCleanup(shutil.rmtree, self.base, True)

    def transcript(self, *entries: dict) -> str:
        path = self.base / f"transcript-{len(list(self.base.iterdir()))}.jsonl"
        path.write_text("".join(json.dumps(entry) + "\n" for entry in entries), encoding="utf-8")
        return str(path)

    def claude_prompt(self, text: str, **flags) -> dict:
        return {"type": "user", "message": {"role": "user", "content": text}, **flags}

    def run_start(self, command: str, transcript: str | None = None) -> subprocess.CompletedProcess[str]:
        event = {"tool_name": "Bash", "tool_input": {"command": command}}
        if transcript is not None:
            event["transcript_path"] = transcript
        return run_hook(json.dumps(event))

    def reason_of(self, result: subprocess.CompletedProcess[str]) -> str | None:
        self.assertEqual(result.returncode, 0, result.stderr)
        if not result.stdout:
            return None
        output = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(output["permissionDecision"], "deny")
        return output["permissionDecisionReason"]

    def test_모델을_적지_않은_시작은_차단하고_역할별_모델과_그_명령의_플래그를_알려준다(self):
        """M1부터 M3: 세 오르카 명령과 claude 명령 안의 시작이 모델 없이 오면 차단하고, 사유가 역할별 모델과 플래그를 적는다."""
        # Given
        transcript = self.transcript(self.claude_prompt("handle the issue"))
        cases = {
            "M1": "orca agent launch --agent claude --worktree id:demo --json",
            "M2": "orca orchestration worker-start --agent codex --spec-file brief.md --json",
            "M3": "orca terminal create --worktree id:demo --command claude --json",
            "submitted shell command": "orca terminal send --terminal term_demo-a --text claude --enter --json",
        }

        for name, command in cases.items():
            with self.subTest(case=name):
                # When
                reason = self.reason_of(self.run_start(command, transcript))

                # Then
                self.assertIn("names no model", reason)
                for needle in ("claude-opus-5-5", "claude-sonnet-5-5", "gpt-6.1-sol", "--model", "--effort",
                               "Inside an `orca terminal create", "-c model_reasoning_effort="):
                    self.assertIn(needle, reason)

    def test_Fable이나_Astra를_적은_시작은_사용자가_그_모델을_적지_않으면_차단하고_적으면_허용한다(self):
        """M4부터 M6: 최신 프롬프트에 Fable이 없으면 차단하고 있으면 허용하며, 대화 기록을 읽을 수 없으면 Astra도 차단한다."""
        # Given
        fable = "orca worktree create --repo id:demo --name ABC-123 --agent claude --model claude-fable-5-2 --effort high --json"
        astra = "orca agent launch --agent codex --worktree id:demo --model gpt-6-astra --effort high --json"
        plain = self.transcript(self.claude_prompt("work on ABC-123"))
        named = self.transcript(self.claude_prompt("Use Fable for it"))

        # When
        denied = self.reason_of(self.run_start(fable, plain))
        allowed = self.reason_of(self.run_start(fable, named))
        unreadable = self.reason_of(self.run_start(astra, str(self.base / "missing.jsonl")))
        no_transcript = self.reason_of(self.run_start(astra))
        other_family = self.reason_of(self.run_start(astra, named))

        # Then
        self.assertIn("`claude-fable-5-2`", denied)
        self.assertIsNone(allowed)
        self.assertIn("`gpt-6-astra`", unreadable)
        self.assertIn("`gpt-6-astra`", no_transcript)
        self.assertIn("`gpt-6-astra`", other_family)

    def test_질문_창에서_Astra를_고른_답은_최신_프롬프트에_이름이_없어도_시작을_허용한다(self):
        """직접 CLI 실행과 같이, 최신 프롬프트 뒤 질문 창에서 그 모델을 고른 답은 승인이고 다른 답이나 부정은 승인이 아니다."""
        # Given
        astra = "orca orchestration worker-start --worktree id:demo --agent codex --model gpt-6.3-astra --effort high --json"
        question = "Start the takeover session on gpt-6.3-astra high?"
        options = [{"label": "Start on gpt-6.3-astra high"}, {"label": "Stop the measurement"}]

        def dialog(answer: str) -> list[dict]:
            item = {"question": question, "options": options}
            call = {"type": "tool_use", "id": "call-1", "name": "AskUserQuestion", "input": {"questions": [item]}}
            result = {"type": "tool_result", "tool_use_id": "call-1", "content": "The user answered."}
            return [
                {"type": "assistant", "message": {"role": "assistant", "content": [call]}},
                {"type": "user", "message": {"role": "user", "content": [result]},
                 "toolUseResult": {"questions": [item], "answers": {question: answer}}},
            ]

        prompt = self.claude_prompt("You have 1 orchestration message. Run the check.")
        approved = self.transcript(prompt, *dialog("Start on gpt-6.3-astra high"))
        declined = self.transcript(prompt, *dialog("Stop the measurement"))
        refused = self.transcript(self.claude_prompt("do not use Astra for this"))

        # When
        allowed = self.reason_of(self.run_start(astra, approved))
        other = self.reason_of(self.run_start(astra, declined))
        negated = self.reason_of(self.run_start(astra, refused))

        # Then
        self.assertIsNone(allowed)
        self.assertIn("`gpt-6.3-astra`", other)
        self.assertIn("`gpt-6.3-astra`", negated)

    def test_모델과_effort를_적은_시작과_시작이_아닌_명령은_허용한다(self):
        """M7과 M8: Opus와 Sol로 정한 시작은 허용하고, 에이전트를 시작하지 않는 오르카 명령은 전과 같이 허용한다."""
        # Given
        commands = [
            "orca agent launch --agent claude --worktree id:demo --model claude-opus-5-5 --effort high --json",
            'orca terminal create --command "codex -m gpt-6.1-sol -c model_reasoning_effort=\\"high\\""',
            'orca terminal create --command "claude --effort high --model=claude-sonnet-5-5"',
            'orca terminal create --command "codex -c model=gpt-6.1-sol -c model_reasoning_effort=\\"high\\""',
            'orca terminal send --terminal term_demo-a --text="cd /tmp/work && codex -m gpt-6.1-sol" --enter --json',
            'orca terminal create --worktree id:demo --command "npm test" --json',
            "HEI5ENBUG_WORKSPACE_FOR=session orca worktree create --repo id:demo --name ABC-123 --json",
        ]

        for command in commands:
            with self.subTest(command=command):
                # When
                reason = self.reason_of(self.run_start(command, self.transcript(self.claude_prompt("go"))))

                # Then
                self.assertIsNone(reason)

    def test_터미널_명령_안의_Astra와_모델_없는_codex_시작도_차단한다(self):
        """terminal create의 codex 명령이 -c model로 Astra를 주거나 모델을 주지 않으면 차단하고, claude와 codex를 함께 이으면 모델 없는 쪽을 찾는다."""
        # Given
        transcript = self.transcript(self.claude_prompt("go"))
        cases = {
            "astra by config": ('orca terminal create --command "codex -c model=gpt-6-astra"', "`gpt-6-astra`"),
            "astra in submitted shell command": (
                'orca terminal send --terminal term_demo-a --text "codex -c model=gpt-6-astra" --enter --json',
                "`gpt-6-astra`",
            ),
            "codex without a model": ('orca terminal create --command "codex -c model_reasoning_effort=high"', "names no model"),
            "second command names none": (
                'orca terminal create --command "claude --model claude-opus-5-5 --effort high && codex"', "names no model",
            ),
        }

        for name, (command, expected) in cases.items():
            with self.subTest(case=name):
                # When
                reason = self.reason_of(self.run_start(command, transcript))

                # Then
                self.assertIn(expected, reason)

    def test_사용자의_이전_프롬프트도_보고_도구_결과와_요약과_Codex_주입_메시지는_건너뛴다(self):
        """이전 프롬프트의 Fable도 허용하며 도구 결과·압축 요약·Codex 주입 메시지는 건너뛴다."""
        # Given
        command = "orca agent launch --agent claude --worktree id:demo --model fable --effort high --json"
        earlier = self.transcript(
            self.claude_prompt("use Fable for the first task"), self.claude_prompt("now do the second task"),
        )
        skipped = self.transcript(
            self.claude_prompt("use Fable for it"),
            {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "Fable"}]}},
            self.claude_prompt("This session is being continued; Fable was named", isCompactSummary=True),
        )
        codex_user = lambda text: {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}}
        codex_named = self.transcript(
            codex_user("go"), codex_user("use Fable for it"), codex_user("<environment_context>Fable</environment_context>"),
        )
        codex_unnamed = self.transcript(codex_user("use Fable for it"), codex_user("now the second task"))

        # When
        results = [self.reason_of(self.run_start(command, path)) for path in (earlier, skipped, codex_named, codex_unnamed)]

        # Then
        self.assertIsNone(results[0])
        self.assertIsNone(results[1])
        self.assertIsNone(results[2])
        self.assertIsNone(results[3])


REPO_ROOT = Path(__file__).resolve().parents[1]
START_SOURCES = (
    "instructions/cross-repository.md", "instructions/orca-groups.md", "skills/skill-issue-creator/references/delegation.md",
)
START_SPAN = re.compile(r"^(?:orca )?(?:worktree create|agent launch|orchestration worker-start|worker-start|terminal create)\b")


def unflagged_starts(text: str) -> list[str]:
    """Return each code span in the text that shows an agent session start without a model and an effort flag."""
    spans = [" ".join(span.split()) for span in re.findall(r"`([^`]+)`", text)]
    starts = []
    for span in spans:
        if not START_SPAN.match(span) or "--" not in span:
            continue
        if "worktree create" in span and "--agent" not in span:
            continue
        if "terminal create" in span and not re.search(r"--command\b.*(?:<host>|\bclaude\b|\bcodex\b)", span):
            continue
        if "--model" not in span or "--effort" not in span:
            starts.append(span)
    return starts


WORKSPACE_SPAN = re.compile(r"^(?:HEI5ENBUG_WORKSPACE_FOR=\w+ )?orca worktree create\b")


def workspace_creates_without_need(text: str) -> list[str]:
    """Return each shown `orca worktree create` that the placement hook would deny: no agent, prefix, or other host."""
    spans = [" ".join(span.split()) for span in re.findall(r"`([^`]+)`", text)]
    shown = [span for span in spans if WORKSPACE_SPAN.match(span) and " --" in span and "--help" not in span]
    return [span for span in shown if "--json" not in span or not re.search(
        r"--agent\b|HEI5ENBUG_WORKSPACE_FOR=(?:session|user) |--host\b|--environment\b", span)]


class SessionStartFlagsTest(unittest.TestCase):
    def test_지침이_보여_주는_모든_작업공간_생성은_훅이_통과시키는_형태다(self):
        """Regression: the instructions showed `orca worktree create` without an agent, which the hook now denies."""
        for path in sorted((REPO_ROOT / "instructions").rglob("*.md")):
            with self.subTest(file=path.name):
                # Given
                text = path.read_text(encoding="utf-8")

                # When
                denied = workspace_creates_without_need(text)

                # Then
                self.assertEqual([], denied)

    def test_작업공간_검사기는_필요를_보이지_않는_생성만_찾는다(self):
        # Given
        text = (
            "`orca worktree create --repo id:x --name b --json` `orca worktree create --repo id:x --agent <host> --json` "
            "`HEI5ENBUG_WORKSPACE_FOR=user orca worktree create --repo id:x --json` "
            "`orca worktree create --project p --host ssh:<id>` `orca worktree create --help`"
        )

        # When
        denied = workspace_creates_without_need(text)

        # Then
        self.assertEqual(["orca worktree create --repo id:x --name b --json", "orca worktree create --project p --host ssh:<id>"], denied)


    def test_group_members_use_subagents_before_worker_sessions(self):
        """조건에 맞는 그룹 구성원은 서브에이전트에 맡기고 먼저 사용하지 않은 셸을 정리한다."""
        # Given
        instructions = REPO_ROOT / "instructions"

        # When
        grouping = (instructions / "orca-groups.md").read_text(encoding="utf-8").split(
            "## Grouping\n", 1
        )[1].split("\n## ", 1)[0]
        routes = grouping.split("\n- ")
        subagent = next((i for i, route in enumerate(routes) if "native implementation subagent" in route), None)
        session = next(i for i, route in enumerate(routes) if "orca orchestration worker-start --worktree" in route)

        # Then
        self.assertIsNotNone(subagent, "Grouping must give eligible members a native subagent route")
        self.assertLess(subagent, session, "Grouping must present Orca worker sessions as the fallback")
        self.assertIn("cross-repository.md#session-placement", routes[subagent])
        self.assertIn("git -C <clone path> worktree add", routes[subagent])
        self.assertNotIn("orca worktree create", routes[subagent])

    def test_세_파일이_보여_주는_모든_세션_시작은_모델과_effort_플래그를_가진다(self):
        """cross-repository, orca-groups, delegation이 보여 주는 세션 시작 명령에서 --model이나 --effort가 빠지면 실패한다."""
        for name in START_SOURCES:
            with self.subTest(file=name):
                # Given
                text = (REPO_ROOT / name).read_text(encoding="utf-8")

                # When
                missing = unflagged_starts(text)

                # Then
                self.assertEqual([], missing)

    def test_플래그_검사기는_모델이_빠진_시작만_찾고_시작이_아닌_명령은_넘긴다(self):
        """검사기가 모델 없는 세 형태를 찾고, 에이전트 없는 worktree create와 셸 터미널 생성은 넘기는지 확인한다."""
        # Given
        text = (
            "`orca terminal create --command <host> --json` `worker-start --worktree new-child` "
            "`orca worktree create --repo id:x --agent <host> --json` `orca worktree create --repo id:x --json` "
            "`orca terminal create --command zsh --json` "
            "`orca agent launch --agent claude --model claude-opus-5-5 --effort high`"
        )

        # When
        missing = unflagged_starts(text)

        # Then
        self.assertEqual(3, len(missing))


if __name__ == "__main__":
    unittest.main()


class TargetMemoryTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.stub = self.root / "orca-memory"
        self.stub.write_text("""#!/usr/bin/env python3
import json, os, sys, time
config = json.loads(os.environ['ORCA_MEMORY_CONFIG'])
args = sys.argv[1:]
with open(os.environ['ORCA_MEMORY_LOG'], 'a') as log:
    log.write(json.dumps(args) + '\\n')
if args[:2] == ['environment', 'list']:
    value = config.get('environments')
elif args[:2] == ['diagnostics', 'memory']:
    target = args[args.index('--environment') + 1]
    value = config.get('memory', {}).get(target)
    if isinstance(value, dict) and 'delay' in value:
        time.sleep(value['delay'])
        value = value.get('value')
    if type(value) is int:
        value = {'host': {'availableMemory': value * 1024 * 1024}}
elif args[:2] == ['terminal', 'show']:
    value = {'terminal': config.get('terminal', {})}
else:
    value = None
if value is None:
    sys.exit(1)
print(json.dumps({'ok': True, 'result': value}))
""", encoding="utf-8")
        self.stub.chmod(0o755)
        self.log = self.root / "calls"
        self.rows = [
            {"id": "id-a", "name": "demo-a", "runtimeId": "demo-server"},
            {"id": "id-b", "name": "demo-b", "runtimeId": "other-server"},
        ]

    def run_case(self, command, memory=None, rows=None, deadline=False, terminal=None):
        config = {"memory": memory or {}, "environments": {"environments": self.rows if rows is None else rows},
                  "terminal": terminal or {}}
        env = {"ORCA_MEMORY_STUB": str(self.stub), "ORCA_MEMORY_CONFIG": json.dumps(config),
               "ORCA_MEMORY_LOG": str(self.log)}
        if deadline:
            env["HEI5ENBUG_HOOK_STARTED_AT"] = str(time.time() - 0.9)
        result = run_hook(bash_event(command), memory_mb="900", env_extra=env)
        calls = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        return result, calls

    def test_원격_대상의_여유_메모리로만_시작을_판단한다(self):
        """원격 worker는 로컬 부족과 무관하게 대상의 메모리로 허용하거나 거부한다."""
        command = "orca orchestration worker-start --on demo-a --model claude-sonnet-5-5 --effort high"
        for amount in (8192, 1000):
            with self.subTest(amount=amount):
                # given
                self.log.unlink(missing_ok=True)
                # when
                result, calls = self.run_case(command, {"demo-a": amount, "id-a": amount})
                # then
                self.assertEqual(result.returncode, 0, result.stderr)
                if amount == 8192:
                    self.assertEqual(result.stdout, "")
                else:
                    self.assertIn("demo-a", result.stdout)
                    self.assertIn("1000 MB", result.stdout)
                    self.assertIn("Report only the blocked task and continue independent work. Do not poll memory.", result.stdout)
                self.assertEqual(sum(call[:2] == ["diagnostics", "memory"] for call in calls), 1)

    def test_원격_읽기_실패와_기한_초과는_시작을_허용한다(self):
        """원격 측정이 실패하거나 기한을 넘으면 시간 안에 시작을 허용한다."""
        command = "orca orchestration worker-start --on demo-a --model claude-sonnet-5-5 --effort high"
        for reading in (None, {"delay": 3, "value": 1000}, {"host": {"availableMemory": True}}):
            with self.subTest(reading=reading):
                # given
                start = time.monotonic()
                # when
                result, _ = self.run_case(command, {"demo-a": reading}, deadline=True)
                # then
                self.assertEqual(result.stdout, "")
                self.assertLess(time.monotonic() - start, 2.3)

    def test_로컬_명시와_원격_터미널의_기준을_각각_적용한다(self):
        """local은 로컬 메모리로, 원격 terminal create는 대상 메모리로 판정한다."""
        commands = [("orca orchestration worker-start --on local --model claude-sonnet-5-5", 8192, False),
                    ("orca terminal create --environment demo-a --command 'claude --model claude-sonnet-5-5'", 8192, True),
                    ("orca terminal create --environment demo-a --command 'claude --model claude-sonnet-5-5'", 1000, False)]
        for command, amount, allowed in commands:
            with self.subTest(command=command, amount=amount):
                # given
                # when
                result, _ = self.run_case(command, {"demo-a": amount, "id-a": amount})
                # then
                self.assertEqual(result.stdout == "", allowed)

    def test_로컬_부족이면_기한_내에_응답한_충분한_환경만_안내한다(self):
        """느린 환경이 있어도 응답한 충분한 환경과 worker 경로를 안내한다."""
        # given
        rows = self.rows + [{"id": "id-c", "name": "demo-c", "runtimeId": "slow"}]
        command = "orca orchestration worker-start --model claude-sonnet-5-5"
        output = io.StringIO()
        slow = Mock()
        slow.poll.return_value = None

        def launch(argv, *, stdout, **kwargs):
            if argv[1:3] == ["environment", "list"]:
                result = {"environments": rows}
            else:
                target = argv[argv.index("--environment") + 1]
                if target == "id-c":
                    return slow
                mb = {"id-a": 8192, "id-b": 1000}[target]
                result = {"host": {"availableMemory": mb * 1024 * 1024}}
            json.dump({"result": result}, stdout)
            process = Mock(returncode=0)
            process.poll.return_value = 0
            return process

        # when
        with (patch.object(sys, "stdin", io.StringIO(bash_event(command))),
              patch.object(session_memory, "available_mb", return_value=900),
              patch("orca_placement_memory.memory_threshold_mb", return_value=2048),
              patch("orca_placement_memory.subprocess.Popen", side_effect=launch),
              patch("orca_placement_memory.hook_runtime.remaining", return_value=1.0),
              patch("orca_placement_memory.time") as clock,
              contextlib.redirect_stdout(output)):
            clock.monotonic.return_value = 0.0
            clock.sleep.side_effect = lambda seconds: setattr(clock.monotonic, "return_value",
                                                             clock.monotonic.return_value + seconds)
            orca_placement_hook.main()

        # then
        slow.kill.assert_called_once_with()
        reason = json.loads(output.getvalue())["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn('demo-a', reason)
        self.assertIn('8192 MB', reason)
        self.assertIn('--on \"demo-a\"', reason)
        self.assertNotIn('demo-b', reason)
        self.assertNotIn('demo-c', reason)

    def test_원격에_여유가_없거나_목록을_읽지_못하면_막힌_작업만_알린다(self):
        """적합한 페어링 환경이 없으면 다른 세션의 종료를 기다리지 않고 막힌 작업만 알린다."""
        for rows in (self.rows, [], "malformed"):
            # given
            # when
            result, _ = self.run_case("orca orchestration worker-start --model claude-sonnet-5-5", {"id-a": 1000}, rows=rows)
            # then
            self.assertIn("Report only the blocked task and continue independent work. Do not poll memory.", result.stdout)
            self.assertNotIn("waiting for memory", result.stdout)

    def test_런타임_호스트와_작업_트리와_터미널을_환경으로_해석한다(self):
        """runtimeId가 일치하는 환경의 메모리를 확인하고 일치하지 않으면 허용한다."""
        commands = [
            "orca worktree create --host runtime:demo-server --project demo --name x --parent-worktree folder:demo --agent claude --model claude-sonnet-5-5 --json",
            "orca agent launch --worktree 'identity:runtime:demo-server|demo::/tmp/demo' --agent claude --model claude-sonnet-5-5",
            "orca terminal send --terminal term_demo-a --text 'claude --model claude-sonnet-5-5' --enter",
        ]
        for command in commands:
            for amount, rows, allowed in ((8192, self.rows, True), (1000, self.rows, False), (1000, [], True)):
                with self.subTest(command=command, amount=amount, rows=rows):
                    # given
                    terminal = {"handle": "term_demo-a", "executionHostId": "runtime:demo-server"}
                    # when
                    result, _ = self.run_case(command, {"demo-a": amount, "id-a": amount}, rows=rows, terminal=terminal)
                    # then
                    self.assertEqual(result.stdout == "", allowed, result.stdout)

    def test_원격과_SSH_시작은_로컬_메모리를_읽지_않는다(self):
        """원격 대상은 로컬 측정 없이 검사하고 SSH는 페어링 조회도 하지 않는다."""
        commands = ("orca orchestration worker-start --on demo-a --model claude-sonnet-5-5",
                    "orca agent launch --host ssh:demo --agent claude --model claude-sonnet-5-5",
                    "orca agent launch --worktree 'identity:ssh:demo|repo::/tmp/demo' --agent claude --model claude-sonnet-5-5")
        for command in commands:
            with self.subTest(command=command):
                # given
                output = io.StringIO()
                # when
                with (patch.object(sys, "stdin", io.StringIO(bash_event(command))),
                      patch.object(session_memory, "available_mb", side_effect=AssertionError("local read")),
                      patch("orca_placement_memory._read", return_value={}) as read,
                      contextlib.redirect_stdout(output)):
                    code = orca_placement_hook.main()
                # then
                self.assertEqual(code, 0)
                self.assertEqual(output.getvalue(), "")
                if "ssh:demo" in command:
                    read.assert_not_called()

    def test_동일한_대상은_한번만_읽고_충분한_환경은_메모리순으로_안내한다(self):
        """반복 대상은 중복 측정하지 않고 대안은 가용 메모리가 많은 순서로 표시한다."""
        # given
        command = ("orca agent launch --environment demo-a --agent claude --model claude-sonnet-5-5; "
                   "orca agent launch --environment demo-a --agent claude --model claude-sonnet-5-5; "
                   "orca orchestration worker-start --model claude-sonnet-5-5")
        # when
        result, calls = self.run_case(command, {"id-a": 8192, "id-b": 10000})
        # then
        reason = json.loads(result.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertLess(reason.index("demo-b"), reason.index("demo-a"))
        reads = [call for call in calls if call[:2] == ["diagnostics", "memory"]]
        self.assertEqual(len(reads), 2)
        self.assertEqual(len({call[3] for call in reads}), 2)
