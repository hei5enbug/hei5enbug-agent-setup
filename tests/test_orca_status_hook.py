"""Exercise workspace naming and tab title reminders through the status hook."""

from __future__ import annotations

import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
SCRIPT = SCRIPTS / "orca_status_hook.py"
sys.path.insert(0, str(SCRIPTS))
import orca_status_hook  # noqa: E402

WORKTREE = "/home/test/work/abc-123-api"
PULL_REQUEST = "gh pr create --title t --body b"
PR_URL = "https://example.com/org/repo/pull/7"
SET_NAME = 'orca worktree set --worktree active --display-name "ABC-123 api" --json'
RENAME = 'orca terminal rename --terminal "$ORCA_TERMINAL_HANDLE" --title "ABC-123 api" --json'


def worktree_json(path: str = WORKTREE, main: bool = False, mode: str = "automatic", status: str | None = None,
                  comment: str = "", name: str = "abc-123-api", branch: str = "feature/ABC-123") -> str:
    record = {
        "id": f"repo-id::{path}", "repoId": "repo-id", "path": path, "isMainWorktree": main, "displayName": name,
        "displayNameMode": mode, "workspaceStatus": status, "comment": comment, "branch": f"refs/heads/{branch}",
    }
    return json.dumps({"ok": True, "result": {"worktree": record}})


def repos_json(path: str = "/home/test/work/demo-api.dev") -> str:
    return json.dumps({"ok": True, "result": {"repos": [{"id": "repo-id", "path": path, "displayName": "x"}]}})


def entry(kind: str, message: dict, **extra) -> str:
    return json.dumps({"type": kind, "isSidechain": False, "message": message, **extra}, separators=(",", ":"))


def prompt(text: str = "do the task") -> str:
    return entry("user", {"role": "user", "content": text})


def tool_result() -> str:
    block = {"type": "tool_result", "tool_use_id": "t1", "content": "ok"}
    return entry("user", {"role": "user", "content": [block]})


def assistant(*blocks: dict, message_id: str = "m1") -> str:
    return entry("assistant", {"id": message_id, "role": "assistant", "content": list(blocks)})


def text(value: str) -> dict:
    return {"type": "text", "text": value}


def bash(command: str) -> dict:
    return {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": command}}


def tool(name: str, **tool_input) -> dict:
    return {"type": "tool_use", "id": "t1", "name": name, "input": tool_input}


def edit(path: str) -> dict:
    return tool("Edit", file_path=path, old_string="a", new_string="b")


def read(path: str) -> dict:
    return tool("Read", file_path=path)


def codex_item(payload: dict) -> str:
    return json.dumps({"type": "response_item", "payload": payload}, separators=(",", ":"))


def codex_prompt(value: str = "do the task") -> str:
    return codex_item({"type": "message", "role": "user", "content": [{"type": "input_text", "text": value}]})


def codex_reply(value: str) -> str:
    return codex_item({"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": value}]})


def codex_script(command: str) -> str:
    return f"const r = await tools.exec_command({{cmd: {json.dumps(command)}}}); text(r.output);"


def codex_call(script: str) -> str:
    return codex_item({"type": "custom_tool_call", "name": "exec", "call_id": "c1", "input": script})


def codex_function_call(command: str) -> str:
    return codex_item({"type": "function_call", "name": "exec_command", "call_id": "c1",
                       "arguments": json.dumps({"cmd": command})})


CODEX_CONTEXT = (
    codex_item({"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "rules"}]}),
    codex_prompt("# AGENTS.md instructions for /tmp/work\n\n<INSTRUCTIONS>x</INSTRUCTIONS>"),
    codex_prompt("<environment_context>\n<cwd>/tmp/work</cwd>\n</environment_context>"),
)


class HookCase(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.transcript = self.root / "session.jsonl"
        self.state = self.root / "state"
        self.config = self.root / "config"
        self.config.mkdir()
        self.log = self.root / "orca.log"
        self.set_orca(worktree_json())

    def set_orca(self, current: str | None, repos: str | None = None, *, terminals=(),
                 created: dict | None = None, fail_set: bool = False) -> None:
        program = self.bin / "orca"
        if current is None:
            program.write_text("#!/bin/sh\nexit 1\n")
        else:
            (self.root / "orca.json").write_text(current)
            (self.root / "repos.json").write_text(repos or repos_json())
            (self.root / "terminals.json").write_text(json.dumps({"result": {"terminals": list(terminals)}}))
            (self.root / "created.json").write_text(json.dumps({"result": {"worktree": created}}))
            (self.root / "worktrees.json").write_text(json.dumps({"result": {"worktrees": [created] if created else []}}))
            set_result = "exit 1" if fail_set else """echo '{"ok":true}'"""
            program.write_text(
                f"#!/bin/sh\necho \"$@\" >> '{self.log}'\n"
                f"case \"$1 $2\" in 'worktree current') cat '{self.root / 'orca.json'}';; "
                f"'worktree show') cat '{self.root / 'created.json'}';; "
                f"'worktree list') cat '{self.root / 'worktrees.json'}';; "
                f"'terminal list') cat '{self.root / 'terminals.json'}';; "
                f"'repo list') cat '{self.root / 'repos.json'}';; "
                f"'worktree set') {set_result};; esac\n"
            )
        program.chmod(program.stat().st_mode | stat.S_IXUSR)

    def set_title(self, title: str = "ABC-1 login fix") -> None:
        output = json.dumps({"ok": True, "result": {"rename": {"handle": "term_test", "title": title}}})
        command = f'orca terminal rename --terminal "$ORCA_TERMINAL_HANDLE" --title "{title}" --json'
        self.tool_event("Bash", {"command": command}, {"stdout": output})

    def calls(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []

    def writes(self) -> list[str]:
        return [line for line in self.calls() if line.startswith("worktree set")]

    def reads(self) -> list[str]:
        return [line for line in self.calls() if line.startswith("worktree current")]

    def write(self, *lines: str) -> None:
        self.transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def state_reset(self) -> None:
        for path in self.state.rglob("*.json"):
            path.unlink()

    def hook_command(self) -> list[str]:
        return [sys.executable, str(SCRIPT)]

    def run_event(self, event: dict, env: dict | None = None) -> dict | None:
        payload = {"session_id": "s1", "cwd": WORKTREE, **event}
        environment = {
            key: value for key, value in os.environ.items()
            if not key.startswith(("ORCA_", "HEI5ENBUG_", "CLAUDE_PLUGIN_OPTION_")) and key != "PLUGIN_ROOT"
        }
        environment.update({
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}", "XDG_STATE_HOME": str(self.state),
            "CLAUDE_CONFIG_DIR": str(self.config), "ORCA_TERMINAL_HANDLE": "term_test",
        })
        environment.update(env or {})
        environment = {key: value for key, value in environment.items() if value is not None}
        result = subprocess.run(
            self.hook_command(), input=json.dumps(payload), capture_output=True, text=True, env=environment,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout) if result.stdout else None

    def stop(self, env: dict | None = None, **event) -> dict | None:
        return self.run_event(
            {"hook_event_name": "Stop", "transcript_path": str(self.transcript), **event}, env
        )

    def tool_event(self, name: str, tool_input: dict, response: dict | None = None, env: dict | None = None,
                   **event) -> dict | None:
        payload = {"hook_event_name": "PostToolUse", "tool_name": name, "tool_input": tool_input,
                   "tool_use_id": "toolu_1", "tool_response": response or {}, **event}
        return self.run_event(payload, env)

    def submit_prompt(self, env: dict | None = None, **event) -> dict | None:
        return self.run_event({"hook_event_name": "UserPromptSubmit", "prompt": "next", **event}, env)

    def assert_blocks(self, output: dict | None, *needles: str) -> str:
        self.assertIsNotNone(output)
        self.assertEqual(output["hookSpecificOutput"]["hookEventName"], "Stop")
        self.assertNotIn("decision", output)
        reason = output["hookSpecificOutput"]["additionalContext"]
        self.assertLessEqual(reason.count(". ") + 1, 2, reason)
        self.assertIn("end the turn without repeating the reply", reason)
        for needle in needles:
            self.assertIn(needle, reason)
        return reason


class TabTitleContextTest(HookCase):
    def rename(self, title: str, terminal: str = '"$ORCA_TERMINAL_HANDLE"', env: dict | None = None) -> None:
        command = f"orca terminal rename --terminal {terminal} --title {title} --json"
        shown = title.strip('"')
        output = json.dumps({"id": "req_1", "ok": True, "result": {"rename": {"handle": "term_test", "title": shown}}},
                            indent=2)
        self.tool_event("Bash", {"command": command}, {"stdout": output}, env)

    def context_of(self, output: dict | None) -> str | None:
        if output is None:
            return None
        self.assertEqual(output["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        return output["hookSpecificOutput"]["additionalContext"]

    def test_탭_제목을_바꾼_세션은_다음_프롬프트마다_그_제목과_재설정_안내_한_줄을_받는다(self):
        # Regression: the session never sees the title it set, so it cannot tell that a new request is another task
        # Given
        self.rename('"ABC-1 login fix"')

        # When
        first = self.context_of(self.submit_prompt())
        second = self.context_of(self.submit_prompt())

        # Then
        self.assertEqual(first, second)
        self.assertEqual(len(first.splitlines()), 1)
        self.assertIn("Current Orca tab title: ABC-1 login fix.", first)
        self.assertIn("retitle the tab", first)
        self.assertNotIn("worktree comment", first)
        self.assertIn("as does one the user set", first)

    def test_탭_제목을_바꾼_적이_없으면_프롬프트에_아무것도_더하지_않는다(self):
        # Regression: a session without a title gets a line that names nothing, on top of the missing-title reminder
        # Given
        self.tool_event("Bash", {"command": SET_NAME}, {"stdout": "{}"})

        # When
        output = self.submit_prompt()

        # Then
        self.assertIsNone(output)

    def test_제목을_다시_바꾸면_새_제목으로_바뀌고_첫_제목은_남지_않는다(self):
        # Regression: the line keeps the first task's title after the session retitled the tab
        # Given
        self.rename('"ABC-1 login fix"')
        self.rename('"ABC-2 report export"')

        # When
        context = self.context_of(self.submit_prompt())

        # Then
        self.assertIn("Current Orca tab title: ABC-2 report export.", context)
        self.assertNotIn("ABC-1", context)

    def test_다른_터미널의_이름_변경은_기록하지_않고_이전_제목을_그대로_둔다(self):
        # Regression: a rename of another tab replaces this session's title, or creates one it never set
        # Given
        self.rename('"ABC-9 other tab"', terminal="term_other")

        # When
        before = self.submit_prompt()
        self.rename('"ABC-1 login fix"')
        self.rename('"ABC-9 other tab"', terminal="term_other")
        after = self.context_of(self.submit_prompt())

        # Then
        self.assertIsNone(before)
        self.assertIn("ABC-1 login fix", after)
        self.assertNotIn("ABC-9", after)

    def test_이_세션의_터미널_핸들을_값으로_직접_써도_기록한다(self):
        # Regression: a command that spells out the handle instead of the variable is missed
        # Given
        self.rename('"ABC-3 literal handle"', terminal="term_test")

        # When
        context = self.context_of(self.submit_prompt())

        # Then
        self.assertIn("Current Orca tab title: ABC-3 literal handle.", context)

    def test_글자_그대로_읽을_수_없는_제목은_기록하지_않고_이전_제목을_그대로_둔다(self):
        # Regression: a shell variable or command substitution is stored as a title, or erases the earlier one
        # Given
        self.rename('"ABC-1 login fix"')

        # When
        for title in ('"$NEW_TITLE"', '"ABC-2 $(git branch --show-current)"', '"ABC-2 `date`"', "$(date)"):
            with self.subTest(title=title):
                self.rename(title)
                context = self.context_of(self.submit_prompt())

                # Then
                self.assertIn("Current Orca tab title: ABC-1 login fix.", context)

    def test_실행되지_않은_이름_변경은_성공한_명령_안에_있어도_기록하지_않는다(self):
        # Regression: `true || orca terminal rename ...` succeeds without renaming, yet its title is reported as current
        # Given
        command = 'true || orca terminal rename --terminal "$ORCA_TERMINAL_HANDLE" --title "ABC-2 export" --json'

        # When
        self.tool_event("Bash", {"command": command}, {"stdout": ""})
        before = self.submit_prompt()
        self.tool_event("Bash", {"command": command}, {"stdout": '{"ok": true, "result": {"rename": {"title": "ABC-9 other"}}}'})
        mismatched = self.submit_prompt()

        # Then
        self.assertIsNone(before)
        self.assertIsNone(mismatched)

    def test_last_confirmed_own_title(self):
        """한 명령에서 내 탭 이름만 바뀌면 다른 탭의 응답이나 실패한 변경을 무시한다."""
        # Given
        self.rename('"ABC-1 login"')
        command = "; ".join(RENAME.replace("ABC-123 api", title)
                            for title in ("ABC-2 export", "ABC-3 import"))
        output = "\n".join(json.dumps({"ok": ok, "result": {"rename": {"handle": handle, "title": title}}})
                           for ok, handle, title in ((True, "term_test", "ABC-2 export"),
                                                     (True, "term_other", "ABC-3 import"),
                                                     (False, "term_test", "ABC-3 import")))
        self.tool_event("Bash", {"command": command}, {"stdout": output})

        # When
        context = self.context_of(self.submit_prompt())

        # Then
        self.assertIn("Current Orca tab title: ABC-2 export.", context)
        self.assertNotIn("ABC-3", context)

    def test_오르카_터미널_밖이면_제목을_기록하지도_알리지도_않는다(self):
        # Regression: the line appears in sessions with no Orca tab
        # Given
        outside = {"ORCA_TERMINAL_HANDLE": None}
        self.rename('"ABC-1 login fix"', env=outside)

        # When
        before = self.submit_prompt()
        self.rename('"ABC-2 recorded inside"')
        after = self.submit_prompt(outside)

        # Then
        self.assertIsNone(before)
        self.assertIsNone(after)


class NoOrcaWriteTest(HookCase):
    def events(self):
        yield "pull request", lambda env, **extra: self.tool_event("Bash", {"command": PULL_REQUEST}, {"stdout": PR_URL}, env, **extra)
        yield "edit", lambda env, **extra: self.tool_event("Edit", {"file_path": f"{WORKTREE}/a.py"}, None, env, **extra)
        yield "commit", lambda env, **extra: self.tool_event("Bash", {"command": "git commit -m x"}, None, env, **extra)

    def test_풀리퀘스트_생성_완료_상태_워크트리의_편집_질문으로_끝난_턴은_오르카_설정을_호출하지_않는다(self):
        # Regression: the hook wrote stale board statuses, comments, and unread flags into Orca
        # Given
        self.set_orca(worktree_json(status="completed", comment="구현 중", name="my notes", mode="fixed"))
        self.write(prompt(), assistant(edit(f"{WORKTREE}/a.py"), text("Shall I push?")))

        # When
        for _, run in self.events():
            run({})
        self.stop()
        self.submit_prompt()

        # Then
        self.assertEqual(self.writes(), [])
        self.assertEqual([call for call in self.calls() if not call.startswith("worktree current")],
                         ["terminal list --json"])

    def test_이름_변경_뒤_다음_프롬프트는_탭_제목_줄을_받고_그_줄에_워크트리_코멘트가_없다(self):
        # Regression: the tab title line asks the session to refresh a worktree comment that is no longer written
        # Given
        command = 'orca terminal rename --terminal "$ORCA_TERMINAL_HANDLE" --title "ABC-123 demo" --json'
        output = json.dumps({"ok": True, "result": {"rename": {"handle": "term_test", "title": "ABC-123 demo"}}})
        self.tool_event("Bash", {"command": command}, {"stdout": output})

        # When
        context = self.submit_prompt()["hookSpecificOutput"]["additionalContext"]

        # Then
        self.assertIn("Current Orca tab title: ABC-123 demo.", context)
        self.assertIn("retitle the tab", context)
        self.assertNotIn("worktree comment", context)
        self.assertNotIn("--comment", " ".join(self.writes()))

    def test_오르카_밖이거나_서브에이전트이면_아무것도_하지_않는다(self):
        # Regression: noise outside Orca or in a subagent
        # Given
        self.set_orca(worktree_json(status="completed"))
        cases = {
            "outside Orca": ({"ORCA_TERMINAL_HANDLE": None}, {}),
            "assigned role": ({"HEI5ENBUG_ASSIGNED_ROLE": "worker"}, {}),
            "subagent": ({}, {"agent_id": "agent-1"}),
        }
        for name, (env, extra) in cases.items():
            for kind, run in self.events():
                with self.subTest(name=name, kind=kind):
                    self.state_reset()
                    self.log.unlink(missing_ok=True)

                    # When
                    run(env, **extra)

                    # Then
                    self.assertEqual(self.calls(), [])

    def test_오르카를_읽지_못하면_조용히_통과한다(self):
        # Regression: an Orca failure breaks the tool call or blocks the stop
        # Given
        self.set_orca(None)
        self.write(prompt(), assistant(bash("git branch demo"), bash(RENAME), text("Continue?")))

        # When / Then
        self.assertIsNone(self.tool_event("Bash", {"command": PULL_REQUEST}, {"stdout": PR_URL}))
        self.assertIsNone(self.tool_event("Edit", {"file_path": f"{WORKTREE}/a.py"}))
        self.assertIsNone(self.submit_prompt())
        self.assertIsNone(self.stop())


class NameAndTitleRuleTest(HookCase):
    def test_첫_프롬프트에서_기본_이름을_바꾸고_다음_프롬프트에는_오르카를_부르지_않는다(self):
        # Given
        self.set_orca(worktree_json(mode="fixed", name="feature-ABC-8", branch="feature/ABC-8"))

        # When
        first = self.submit_prompt()
        first_calls = self.calls()
        second = self.submit_prompt()

        # Then
        self.assertIsNone(first)
        self.assertIsNone(second)
        self.assertEqual(self.calls(), first_calls)
        self.assertEqual(self.reads(), ["worktree current --json"])
        self.assertEqual(self.writes(), [f"worktree set --worktree id:repo-id::{WORKTREE} --display-name demo-api.dev · ABC-8 --json"])

    def test_첫_프롬프트의_이름은_저장소_폴더와_티켓_키_또는_브랜치를_쓴다(self):
        cases = (
            (True, "main", "main", "main"),
            (True, "feature/ABC-8", "feature-ABC-8", "feature/ABC-8"),
            (False, "spike/cache", "CACHE", "spike/cache"),
            (False, "feature/ABC-8", "abc-123-API", "ABC-8"),
            (False, "feature/ABC-8", "feature/ABC-8", "ABC-8"),
        )
        for main, branch, name, suffix in cases:
            with self.subTest(branch=branch, name=name):
                # Given
                self.state_reset()
                self.log.unlink(missing_ok=True)
                self.set_orca(worktree_json(main=main, mode="fixed", name=name, branch=branch))

                # When
                output = self.submit_prompt()

                # Then
                self.assertIsNone(output)
                self.assertEqual(self.writes(), [
                    f"worktree set --worktree id:repo-id::{WORKTREE} --display-name demo-api.dev · {suffix} --json"
                ])

    def test_원본_저장소와_일치하는_개인_접미사만_표시_이름에서_뺀다(self):
        remote = "https://example.com/org/_git/demo"
        for folder, url, name, branch, expected in (
            ("demo.alice", remote, "demo.alice · main", "main", "demo · main"),
            ("demo.alice", remote, "demo.alice", "main", "demo · main"),
            ("demo.alice", remote, "my notes", "main", None),
            ("demo.alice", None, "demo.alice · main", "main", None),
            ("demo.alice", remote + "-other", "demo.alice · main", "main", None),
            ("demo.alice", remote + "%xx", "demo.alice · main", "main", None),
            ("demo", remote, "demo · main", "main", None),
            ("demo.alice.backup", remote, "demo.alice.backup · main", "main", None),
            ("demo.alice", "git@example.com:org/demo.git", "demo.alice · main", "main", "demo · main"),
            ("demo.alice", remote + "/", "demo.alice · main", "main", "demo · main"),
            ("My App.alice", "https://example.com/My%20App.git", "main", "main", "My App · main"),
            ("demo.alice", remote, "child", "feature/ABC-123-fix", "demo · ABC-123"),
            ("demo.alice", remote, "demo.alice · ABC-123", "spike", "demo · ABC-123"),
        ):
            with self.subTest(folder=folder, url=url, name=name, branch=branch), tempfile.TemporaryDirectory() as base:
                # Given
                self.state_reset()
                self.log.unlink(missing_ok=True)
                repo = Path(base) / folder
                subprocess.run(["git", "init", "-q", str(repo)], check=True)
                subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", remote], check=True)
                if url:
                    subprocess.run(["git", "-C", str(repo), "remote", "add", "upstream", url], check=True)
                path = repo if branch == "main" else Path(base) / "child"
                self.set_orca(worktree_json(path=str(path), main=path == repo, branch=branch, name=name,
                                           mode="fixed"), repos_json(str(repo)))

                # When
                self.submit_prompt()

                # Then
                self.assertEqual(self.writes(), [] if not expected else [
                    f"worktree set --worktree id:repo-id::{path} --display-name {expected} --json"
                ])

    def test_이전_세션에서_확인한_브랜치도_다음_프롬프트에서_개인_접미사를_한_번만_뺀다(self):
        # Given
        repo = self.root / "demo.alice"
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "remote", "add", "upstream", "git@example.com:org/demo.git"], check=True)
        self.set_orca(worktree_json(path=str(repo), main=True, branch="main", name="demo.alice · main",
                                   mode="fixed"), repos_json(str(repo)))
        with patch.dict(os.environ, XDG_STATE_HOME=str(self.state)):
            state = orca_status_hook.State.load("s1")
            state.fired.add("unused-terminals")
            state.checked_workspace = [f"repo-id::{repo}", "main"]
            state.checked_path = str(repo)
            state.save()

        # When
        self.submit_prompt()
        self.submit_prompt()

        # Then
        self.assertEqual(self.reads(), ["worktree current --json"])
        self.assertEqual(self.writes(), [
            f"worktree set --worktree id:repo-id::{repo} --display-name demo · main --json"
        ])

    def test_같은_브랜치에서_깃_명령을_실행한_턴은_오르카를_다시_부르지_않는다(self):
        # Given
        subprocess.run(["git", "init", "-q", "-b", "spike/cache", str(self.root)], check=True)
        self.set_orca(worktree_json(path=str(self.root), name="demo-api.dev · spike/cache", branch="spike/cache", mode="fixed"))
        self.submit_prompt(cwd=str(self.root))
        self.set_title()
        calls = self.calls()
        self.write(prompt(), assistant(bash("git commit -m x")))

        # When
        output = self.stop(cwd=str(self.root))

        # Then
        self.assertIsNone(output)
        self.assertEqual(self.calls(), calls)

    def test_깃_명령_없이_끝난_턴은_이름을_확인하지_않는다(self):
        # Given
        self.write(prompt(), assistant(edit(f"{WORKTREE}/a.py")))
        self.set_title()

        # When
        output = self.stop()

        # Then
        self.assertIsNone(output)
        self.assertEqual(self.calls(), [])

    def test_탭_제목을_한_번도_안_정한_세션은_도구를_쓴_첫_턴이_끝날_때_한_번만_제목을_정하라고_막는다(self):
        # Regression: tabs of sessions that never touched their workspace stayed at the default title
        # Given
        self.set_orca(worktree_json(main=True))
        self.write(prompt(), assistant(bash("ls")), tool_result(), assistant(text("fine.")))

        # When
        output = self.stop()

        # Then
        reason = self.assert_blocks(output, 'orca terminal rename --terminal "$ORCA_TERMINAL_HANDLE"')
        self.assertNotIn("--display-name", reason)
        self.write(prompt(), assistant(bash("ls")), prompt("n"), assistant(read("/tmp/a")))
        self.assertIsNone(self.stop())

    def test_도구를_쓰지_않은_첫_턴은_요청이_없고_도구를_쓴_다음_턴에서_한_번_받는다(self):
        # Regression: a greeting or a short answer is asked to title the tab
        # Given
        self.write(prompt("hi"), assistant(text("hello.")))

        # When / Then
        self.assertIsNone(self.stop())
        self.write(prompt("hi"), assistant(text("hello.")), prompt("read it"), assistant(read("/tmp/a")))
        self.assert_blocks(self.stop(), "orca terminal rename")
        self.assertIsNone(self.stop())

    def test_코덱스_기록에서도_도구를_쓴_첫_턴만_제목을_요청한다(self):
        # Regression: the Codex rollout records calls as `custom_tool_call` and `function_call` script text
        # Given
        calls = {
            "custom tool": codex_call(codex_script("ls")),
            "function": codex_function_call("ls"),
        }
        for name, call in calls.items():
            with self.subTest(name=name):
                self.state_reset()
                self.write(*CODEX_CONTEXT, codex_prompt("hi"), codex_reply("hello."))
                self.assertIsNone(self.stop())

                # When
                self.write(*CODEX_CONTEXT, codex_prompt("hi"), codex_reply("hello."), codex_prompt("go"), call, codex_reply("ok."))

                # Then
                self.assert_blocks(self.stop(), "orca terminal rename")
                self.assertIsNone(self.stop())

    def test_코덱스_기록에서_제목_명령을_언급만_한_호출은_제목을_바꾼_것으로_세지_않는다(self):
        # Regression: reading about `orca terminal rename` suppressed the tab title reminder for good
        # Given
        mentions = {
            "rg": codex_call(codex_script('rg "orca terminal rename" instructions')),
            "echo": codex_function_call("echo orca terminal rename"),
            "later segment": codex_call(codex_script("cat notes.md; orca worktree current --json")),
        }
        for name, call in mentions.items():
            with self.subTest(name=name):
                self.state_reset()
                self.write(*CODEX_CONTEXT, codex_prompt("go"), call, codex_reply("ok."))

                # When / Then
                self.assert_blocks(self.stop(), "orca terminal rename")

    def test_코덱스_기록에서_실행한_제목_명령은_함수_호출과_뒤_구간에서도_제목을_바꾼_것으로_센다(self):
        # Regression: the executed rename must still count after the mention-only fix
        # Given
        calls = {
            "function": codex_function_call(RENAME),
            "after another command": codex_call(codex_script(f"git status && {RENAME}")),
        }
        for name, call in calls.items():
            with self.subTest(name=name):
                self.state_reset()
                self.write(*CODEX_CONTEXT, codex_prompt("go"), call, codex_reply("ok."))

                # When / Then
                self.assertIsNone(self.stop())

    def test_제목을_바꿨거나_도구를_안_썼으면_제목_규칙은_발동하지_않는다(self):
        # Regression: reminding a session that already titled its tab, or one that never ran a tool
        cases = {
            "renamed": [prompt(), assistant(bash(SET_NAME), bash(RENAME)), prompt("n"), assistant(text("ok."))],
            "no tool": [prompt(), assistant(text("ok."))],
            "codex renamed": [codex_prompt(), codex_call(codex_script(RENAME)), codex_reply("ok.")],
        }
        for name, lines in cases.items():
            with self.subTest(name=name):
                self.state_reset()
                self.write(*lines)
                self.assertIsNone(self.stop())

    def test_제목을_이미_기록한_세션은_도구를_써도_제목을_요청하지_않는다(self):
        # Regression: a title the hook recorded is ignored when the transcript no longer shows the rename
        # Given
        self.set_title()
        self.write(prompt(), assistant(bash("ls")))

        # When / Then
        self.assertIsNone(self.stop())

    def test_오르카를_읽지_못하거나_기록을_읽지_못하면_통과한다(self):
        # Regression: a failed read turns into a blocked stop the agent cannot resolve
        # Given
        self.write(prompt(), assistant(bash("git switch main")))
        self.set_orca(None)
        self.set_title()

        # When / Then
        self.assertIsNone(self.stop())
        self.transcript.write_text('{"type":"response_item","payload":{"type":"message"}}\nnot json\n')
        self.set_orca(worktree_json())
        self.assertIsNone(self.stop())
        self.assertIsNone(self.stop(transcript_path=str(self.root / "missing.jsonl")))


class StaleNameTest(HookCase):
    REPO = "/home/test/work/demo-api.dev"

    def record(self, name: str, branch: str, main: bool = False, mode: str = "fixed", **options) -> None:
        self.set_orca(worktree_json(name=name, branch=branch, main=main, mode=mode), repos_json(self.REPO), **options)

    def stop_after(self, command: str, **options) -> dict | None:
        self.write(prompt(), assistant(bash(command)), tool_result(), assistant(text("done.")))
        return self.stop(**options)

    def setUp(self):
        super().setUp()
        self.set_title()

    def test_브랜치_이름을_바꾸지_못하면_정확한_명령을_한_번만_안내한다(self):
        # Regression: a pinned name keeps showing the branch the workspace left
        # Given
        self.record("demo-api.dev \u00b7 spike/cache", "spike/other", fail_set=True)

        # When
        output = self.stop_after("git switch spike/other")

        # Then
        reason = self.assert_blocks(
            output, f'orca worktree set --worktree id:repo-id::{WORKTREE} --display-name "demo-api.dev \u00b7 spike/other" --json'
        )
        self.assertNotIn("orca terminal rename", reason)
        self.assertIsNone(self.stop_after("git switch spike/other"))
        self.assertEqual(len(self.writes()), 1)

    def test_작업공간_경로에_공백이_있어도_선택자와_이름을_따옴표로_묶어_한_명령으로_준다(self):
        # Regression: an unquoted `--worktree id:<id>` ended at the first space of the path
        # Given
        path = "/home/test/work/Demo Project/demo-api.dev"
        self.set_orca(worktree_json(path=path, name="demo-api.dev \u00b7 spike/cache", branch="spike/other",
                                    mode="fixed"), repos_json(self.REPO), fail_set=True)

        # When
        reason = self.assert_blocks(self.stop_after("git switch spike/other"), "orca worktree set")

        # Then
        command = reason.split("`")[1]
        self.assertEqual(
            shlex.split(command),
            ["orca", "worktree", "set", "--worktree", f"id:repo-id::{path}", "--display-name",
             "demo-api.dev \u00b7 spike/other", "--json"],
        )

    def test_한_명령으로_만들_수_없는_작업공간_경로는_요청도_발동_기록도_하지_않는다(self):
        # Regression: a malformed command was sent once and its reminder marked as fired
        # Given
        self.set_orca(worktree_json(path="/home/test/work/we`ird", name="demo-api.dev \u00b7 spike/cache",
                                    branch="spike/other", mode="fixed"), repos_json(self.REPO), fail_set=True)

        # When / Then
        self.assertIsNone(self.stop_after("git switch spike/other"))
        fired = [json.loads(path.read_text()).get("fired") for path in self.state.rglob("s1.json")]
        self.assertEqual([[]], [[item for item in names if item.startswith("N:")] for names in fired])

    def test_이전_브랜치로_돌아오면_그_이름을_다시_설정한다(self):
        # Given
        self.record("demo-api.dev · spike/cache", "main")
        self.stop_after("git switch main")
        self.record("demo-api.dev · main", "spike/cache")
        self.stop_after("git switch spike/cache")
        self.record("demo-api.dev · spike/cache", "main")

        # When
        output = self.stop_after("git switch main")

        # Then
        self.assertIsNone(output)
        self.assertEqual([line.rsplit(" · ", 1)[-1] for line in self.writes()],
                         ["main --json", "spike/cache --json", "main --json"])

    def test_메인_클론을_메인으로_돌릴_때_이름도_다시_정하라고_지침이_말한다(self):
        # Regression: the return to main left the name the session set, which still showed its old branch
        # Given
        text = (Path(__file__).resolve().parents[1] / "instructions/orca-worktree-status.md").read_text(encoding="utf-8")

        # Then
        self.assertIn('--display-name "<repository folder> \u00b7 main" --json', text)
        self.assertNotIn("which stays automatic", text)

    def test_메인_클론의_브랜치가_바뀌면_새_브랜치_이름을_설정한다(self):
        # Given
        self.record("demo-api.dev · main", "release-1", main=True)

        # When
        output = self.stop_after("git checkout release-1")

        # Then
        self.assertIsNone(output)
        self.assertEqual(self.writes(), [
            f"worktree set --worktree id:repo-id::{WORKTREE} --display-name demo-api.dev · release-1 --json"
        ])

    def test_이슈_키_접미사와_형식이_아닌_이름과_이미_맞는_이름은_요청하지_않는다(self):
        # Regression: a ticket name is renamed behind the session's back, or a user's name is touched
        cases = {
            "ticket suffix": ("demo-api.dev \u00b7 ABC-1", "feature/ABC-7"),
            "user name": ("my notes", "feature/ABC-7"),
            "already current": ("demo-api.dev \u00b7 ABC-7", "ABC-7"),
            "already current branch": ("demo-api.dev \u00b7 spike/cache", "spike/cache"),
            "other folder": ("other \u00b7 spike/cache", "spike/other"),
            "no suffix": ("demo-api.dev \u00b7 ", "spike/other"),
        }
        for name, (display, branch) in cases.items():
            with self.subTest(name=name):
                self.state_reset()
                self.set_title()
                self.record(display, branch)
                self.assertIsNone(self.stop_after("git switch x"))
                self.assertEqual(self.writes(), [])

    def test_브랜치가_없으면_이름을_유지한다(self):
        # Given
        self.record("demo-api.dev · spike/cache", "")

        # When
        output = self.stop_after("git checkout --detach HEAD")

        # Then
        self.assertIsNone(output)
        self.assertEqual(self.writes(), [])

    def test_브랜치를_바꾸는_명령이_없는_턴은_오르카를_읽지_않는다(self):
        # Regression: every stop reads Orca
        # Given
        self.record("demo-api.dev \u00b7 spike/cache", "spike/other")

        # When
        output = self.stop_after("git status")

        # Then
        self.assertIsNone(output)
        self.assertEqual(self.reads(), [])

    def test_저장소_폴더를_읽지_못하면_요청하지_않고_읽은_작업공간은_한_번이다(self):
        # Regression: a name is made from a folder Orca could not confirm, or the workspace is read twice
        # Given
        self.set_orca(worktree_json(name="demo-api.dev \u00b7 spike/cache", branch="spike/other", mode="fixed"),
                      json.dumps({"ok": True, "result": {"repos": []}}))

        # When / Then
        self.assertIsNone(self.stop_after("git commit -m x"))
        self.assertEqual(len(self.reads()), 1)

    def test_이름_안내와_제목_안내가_함께_필요하면_한_번에_두_명령을_준다(self):
        # Regression: two blocks in a row for what one reminder can say
        # Given
        self.state_reset()
        self.record("demo-api.dev \u00b7 spike/cache", "spike/other", fail_set=True)

        # When
        output = self.stop_after("git switch spike/other")

        # Then
        self.assert_blocks(output, "--display-name", "orca terminal rename")
        self.assertIsNone(self.stop_after("git switch spike/other"))

    def test_코덱스_기록의_깃_명령도_찾는다(self):
        # Regression: the Codex rollout holds the command only as script text
        # Given
        self.record("demo-api.dev \u00b7 spike/cache", "spike/other")

        # When
        self.write(*CODEX_CONTEXT, codex_prompt("go"), codex_call(codex_script("git switch spike/other")), codex_reply("ok."))
        output = self.stop()

        # Then
        self.assertIsNone(output)
        self.assertEqual(self.writes(), [
            f"worktree set --worktree id:repo-id::{WORKTREE} --display-name demo-api.dev · spike/other --json"
        ])


class CreatedNameTest(HookCase):
    CREATED = "/home/test/work/demo-7"
    COMMAND = "orca worktree create --name demo-7 --branch feature/ABC-7"

    def hook_command(self) -> list[str]:
        run = f"import runpy, time; time.time = lambda: 1000; runpy.run_path({str(SCRIPT)!r}, run_name='__main__')"
        return [sys.executable, "-c", run]

    def creation(self, name="demo-7", **options):
        row = json.loads(worktree_json(path=self.CREATED, branch="feature/ABC-7", name=name, mode="fixed"))
        created = row["result"]["worktree"]
        created["lineage"] = {"createdAt": 1_000_000}
        self.set_orca(worktree_json(), created=created, **options)
        return row

    def test_워크트리를_만든_도구_호출이_끝나면_그_워크트리_이름만_바꾼다(self):
        for json_output in (False, True):
            with self.subTest(json_output=json_output):
                # Given
                self.state_reset()
                self.log.unlink(missing_ok=True)
                created = self.creation(terminals=[{"handle": "term_shell", "process": "sleep 100"}])
                command = self.COMMAND + (" --json" if json_output else "")
                response = {"stdout": json.dumps(created)} if json_output else {}

                # When
                output = self.tool_event("Bash", {"command": command}, response, duration_ms=100)

                # Then
                self.assertIsNone(output)
                self.assertEqual(self.writes(), [
                    f"worktree set --worktree id:repo-id::{self.CREATED} --display-name demo-api.dev · ABC-7 --json"
                ])

    def test_직접_지은_이름이나_다른_에이전트가_있는_워크트리의_이름은_그대로_둔다(self):
        for name, terminals in (
            ("spike notes", []),
            ("demo-7", [{"handle": "term_other", "agentIdentity": "codex"}]),
        ):
            with self.subTest(name=name):
                # Given
                self.state_reset()
                self.log.unlink(missing_ok=True)
                row = self.creation(name=name, terminals=terminals)
                row["result"]["worktree"]["displayName"] = "demo-7"

                # When
                output = self.tool_event("Bash", {"command": self.COMMAND + " --json"}, {"stdout": json.dumps(row)})

                # Then
                self.assertIsNone(output)
                self.assertEqual(self.writes(), [])

    def test_생성한_워크트리의_이름_설정만_실패하면_명령을_한_줄로_안내한다(self):
        # Given
        self.creation(fail_set=True)

        # When
        output = self.tool_event("Bash", {"command": self.COMMAND}, duration_ms=100)

        # Then
        self.assertEqual(output["hookSpecificOutput"]["hookEventName"], "PostToolUse")
        notice = output["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(len(notice.splitlines()), 1)
        self.assertIn(f'id:repo-id::{self.CREATED} --display-name "demo-api.dev · ABC-7" --json', notice)

    def test_이름_확인_시간이_지나면_다음_오르카_명령을_실행하지_않는다(self):
        # Given
        state = orca_status_hook.State(None)
        response = subprocess.CompletedProcess([], 0, stdout=worktree_json(), stderr="")
        with patch.object(orca_status_hook.time, "monotonic", side_effect=[0, 1, 4]), patch.object(
            orca_status_hook.subprocess, "run", return_value=response
        ) as run:
            # When
            result = orca_status_hook.check_current_name(state, orca_status_hook.naming_runner())

        # Then
        self.assertIsNone(result)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ["orca", "worktree", "current", "--json"])


class SignalDetectionTest(unittest.TestCase):
    def signals(self, command: str) -> orca_status_hook.Turn:
        turn = orca_status_hook.Turn()
        orca_status_hook.command_signals(command, turn)
        return turn

    def test_명령_안의_오르카와_깃_동작을_구분한다(self):
        # Regression: a quoted or unrelated command counted as an event
        self.assertTrue(self.signals("git commit -m x").commit)
        self.assertTrue(self.signals("orca terminal rename --terminal t --title x").rename)
        for command in ("git switch x", "git checkout -b y", "git -C /tmp/work branch z", "git commit -m x"):
            with self.subTest(command=command):
                self.assertTrue(self.signals(command).git_change)
        for command in ('echo "git commit"', "gh pr view 1", "git status", "orca worktree current --json"):
            with self.subTest(command=command):
                turn = self.signals(command)
                self.assertFalse(turn.commit or turn.git_change or turn.rename)


if __name__ == "__main__":
    unittest.main()
