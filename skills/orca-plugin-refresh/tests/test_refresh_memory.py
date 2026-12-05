from __future__ import annotations

import json
import shlex
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_orca_plugin_refresh import (CLAUDE_EMPTY, FINISHED_TURN, RUNNING_TURN, FakeOrca, assistant_record,
                                      refresh, terminal, tool_use, user_record, write_records)
from test_refresh_resume import FakeProcesses, HANDLE, ResumeCase, SESSION_ID, SHELL_AFTER_EXIT

import refresh_core
import refresh_memory
from refresh_process import SessionProcess


def sweep(*args, **kwargs):
    handler = getattr(refresh, "command_memory_sweep", None)
    if handler:
        handler(*args, **kwargs)


def logs(root):
    path = Path(root) / "hei5enbug-agent-setup" / "memory-resume.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@pytest.mark.parametrize(("mode", "level", "expected"), [
    pytest.param("log", 1, [], id="정상 압력에서는 후보를 기록하지 않는다"),
    pytest.param("off", 4, [], id="꺼짐이면 후보를 기록하지 않는다"),
    pytest.param("log", 2, ["demo-a", "demo-b"], id="메모리를 더 많이 쓰는 세션부터 기록한다"),
    pytest.param("on", 2, ["demo-a", "demo-b"], id="메일 보류 기능이 없으면 켜짐에서도 기록만 남긴다"),
])
def test_후보를_메모리순으로_기록하고_터미널에는_쓰지_않는다(tmp_path, monkeypatch, mode, level, expected):
    # given
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("ORCA_USER_DATA_PATH", str(tmp_path))
    fake = FakeOrca([terminal("demo-b", "claude"), terminal("demo-a", "claude"),
                     terminal("demo-other", "codex"), terminal("demo-self", "claude")])
    footprints = {"demo-b": 300, "demo-a": 500}
    def measurements(handle):
        unknown = handle == "demo-b"
        return refresh_memory.Sample(None, footprints[handle], {"demo-server": 20}, None if unknown else False,
                                     "mcp_attribution_unknown" if unknown else None)

    # when
    sweep(mode, "demo-self", "demo-session", orca=fake, pressure=lambda: level, measurements=measurements,
          check=lambda *args: (90, "would_resume", None, "claude --resume demo-session"))

    # then
    rows = logs(tmp_path)
    assert [row["terminal"] for row in rows] == expected
    assert [row["footprint_mib"] for row in rows] == [footprints[handle] for handle in expected]
    assert [row["mcp_footprint_mib"] for row in rows] == [{"demo-server": 20} for _ in expected]
    assert [row.get("mcp_attribution") for row in rows] == [None if handle == "demo-a" else "unknown" for handle in expected]
    assert all(row["idle_minutes"] == 90 and row["verdict"] == "would_resume" for row in rows)
    if mode == "on":
        assert all(row["mail_hold"] == "mail_hold_unavailable" for row in rows)
    assert fake.keystrokes == []
    assert fake.sent == []


def test_검사_잠금이_이미_있으면_새_후보를_기록하지_않는다(tmp_path, monkeypatch):
    # given
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("ORCA_USER_DATA_PATH", str(tmp_path))
    checks = []

    # when
    with refresh_core.exclusive("memory-sweep"):
        sweep("log", "demo-self", "demo-session", orca=FakeOrca([terminal("demo-a", "claude")]),
              pressure=lambda: 2, measurements=lambda handle: (500, {}),
              check=lambda *args: checks.append("unexpected"))

    # then
    assert checks == []
    assert logs(tmp_path) == []


def test_MCP_인라인_설정의_토큰을_메모리_로그에_남기지_않는다(tmp_path, monkeypatch):
    # given
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setenv("ORCA_USER_DATA_PATH", str(tmp_path))
    fake = FakeOrca([terminal("demo-a", "claude")])
    config = '{"mcpServers":{"demo":{"command":"demo","env":{"DEMO_TOKEN":"fictional-demo-value"}}}}'
    line = shlex.join(["claude", "--mcp-config", config, f"--mcp-config={config}", "--resume", SESSION_ID])

    # when
    sweep("log", "demo-self", "demo-session", orca=fake, pressure=lambda: 2,
          measurements=lambda _: refresh_memory.Sample(None, 40, {}, False),
          check=lambda *args: (90, "skipped", "permission_grants_unknown", line))

    # then
    logged = logs(tmp_path)[0]["resume_line"]
    assert "fictional-demo-value" not in logged
    assert "DEMO_TOKEN" not in logged
    assert "--resume" in logged and SESSION_ID in logged
    assert fake.sent == []


@pytest.mark.parametrize(("source", "footprints", "reason"), [
    pytest.param("absolute", {"demo": 20}, None, id="설정 파일에서 MCP 서버의 메모리를 찾는다"),
    pytest.param("relative", {"demo": 20}, None, id="상대 경로는 대상 세션의 작업 폴더에서 찾는다"),
    pytest.param("inline", {"demo": 20}, None, id="인라인 설정에서 MCP 서버의 메모리를 찾는다"),
    pytest.param("missing", {}, "mcp_attribution_unknown", id="설정 파일을 읽을 수 없으면 분류를 알 수 없다고 기록한다"),
    pytest.param("implicit", {}, "mcp_attribution_unknown", id="다른 MCP 설정이 적용될 수 있으면 분류를 미확인으로 둔다"),
])
def test_MCP_설정_파일로_하위_프로세스를_분류한다(tmp_path, monkeypatch, source, footprints, reason):
    # given
    config = tmp_path / "demo-mcp.json"
    contents = '{"mcpServers":{"demo":{"command":"demo-mcp","args":["stdio"]}}}'
    if source in ("absolute", "relative"):
        config.write_text(contents)
    argv = ("claude",)
    if source != "implicit":
        value = {"relative": config.name, "inline": contents}.get(source, str(config))
        argv += ("--strict-mcp-config", "--mcp-config", value)
    process = SessionProcess(101, argv, {}, None)
    system = SimpleNamespace(read_args=lambda _: (["/tmp/work/demo-mcp", "stdio"], {}), cwd=lambda _: str(tmp_path))
    monkeypatch.setattr(refresh_memory, "physical_bytes", lambda _: 20 * 1024 * 1024)

    # when
    sample = refresh_memory.sample_tree(process, {101: [102]}, system)

    # then
    assert sample.footprint_mib == 40
    assert sample.mcp_footprint_mib == footprints
    assert sample.non_mcp_children is (False if reason is None else None)
    assert sample.problem == reason


@pytest.mark.parametrize(("condition", "expected"), [
    ("busy", "busy"),
    ("background", "background_task"),
    ("dialog", "dialog_open"),
    ("text", "unsent_input"),
    ("unknown", "input_unknown"),
    ("unread_mail", "orchestration_mail_pending"),
    ("unreadable_inbox", "orchestration_inbox_unavailable"),
    ("short_idle", "idle_too_short"),
    ("unreadable_claims", "session_claim_unavailable"),
    ("unknown_arguments", "launch_arguments_unknown"),
    ("child", "non_mcp_child"),
    ("mcp", "mcp_state_open"),
    ("added_directory", "runtime_options_changed"),
    ("tasks", "open_tasks"),
    ("grant", "session_permission_grant"),
    ("unknown_grant", "permission_grants_unknown"),
    ("permission_mode", "permission_mode_changed"),
    ("load_error", "plugin_load_error"),
    ("eligible", None),
])
def test_조건을_하나라도_통과하지_못하면_그_이유를_기록한다(tmp_path, monkeypatch, condition, expected):
    # given
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    if condition == "unreadable_claims":
        (refresh_core.state_root() / "claims.json").write_text("malformed record")
    import refresh_memory as module
    marker = {"host": "claude", "transcript_path": str(tmp_path / f"{SESSION_ID}.jsonl")}
    records = list(RUNNING_TURN if condition == "busy" else FINISHED_TURN)
    if condition == "background":
        records.insert(-1, assistant_record(tool_use("CronCreate")))
    if condition == "mcp":
        records.insert(-1, assistant_record(tool_use("mcp__example__session_open")))
    if condition == "tasks":
        records.insert(-1, assistant_record(tool_use("TaskCreate", subject="demo")))
    if condition == "added_directory":
        records[0] = user_record("<command-name>/add-dir</command-name>\n<command-args>/tmp/demo-extra</command-args>")
    write_records(Path(marker["transcript_path"]), records)
    fake = FakeOrca([terminal("demo-a", "claude")])
    if condition == "dialog":
        fake.screens["demo-a"] = ["Do you want to proceed?", "❯ 1. Yes", "  2. No"]
    if condition == "load_error":
        fake.screens["demo-a"] = [*CLAUDE_EMPTY[:1], "  ⎿  Reloaded: 1 plugin · 1 skill", "     1 error during load", *CLAUDE_EMPTY[2:]]
    mail = {"unread_mail": True, "unreadable_inbox": None}.get(condition, False)
    fake.mail_pending = lambda _handle, strict=False: mail
    processes = FakeProcesses()
    argv = ["claude", "--bad-option"] if condition == "unknown_arguments" else ["claude", "--model", "sonnet"]
    pid = processes.add("demo-a", argv, "/tmp/demo/claude", None)
    started = 1796342400.0
    mode = "bypassPermissions" if condition == "permission_mode" else "default"
    if module:
        monkeypatch.setattr(module, "read_marker", lambda _handle: marker)
        monkeypatch.setattr(module, "read_claude_draft", lambda *args, **kwargs: condition if condition in {"text", "unknown"} else "empty")
        monkeypatch.setattr(module, "permission_state", lambda *args: (
            None if condition == "unknown_grant" else condition == "grant", mode))
    age = 30 if condition == "short_idle" else 90
    agent = {"state": "done", "stateStartedAt": (started - 60 * age) * 1000}
    summary = SimpleNamespace(process=SimpleNamespace(pid=pid, config_dir=None, argv=argv),
                              non_mcp_children=condition == "child", footprint_mib=500, mcp_footprint_mib={})
    action = module.check_candidate if module else lambda *args: (None, "unavailable", "unavailable", None)

    # when
    _, verdict, reason, _ = action(fake, terminal("demo-a", "claude"), agent, summary, processes.system(), started)

    # then
    assert reason == expected
    assert verdict == ("skipped" if expected else "would_resume")
    assert fake.sent == []
    assert fake.keystrokes == []


class HeldMail:
    def __init__(self, events):
        self.events = events

    def hold(self, handle):
        self.events.append(("hold", handle))
        return self

    def count(self):
        return 2

    def release(self):
        self.events.append(("deliver", 2))


class MemoryResumeCase(ResumeCase):
    def setUp(self):
        super().setUp()
        self.comment = "Previous note."
        self.events = []
        self.fake.call = self.orca_call
        self.eligible = lambda *args: (90, "would_resume", None, self.line())
        self.initial = self.transcript.read_bytes()
        self.fake.on_send = self.on_send

    def line(self):
        from refresh_resume import resume_line
        return resume_line("claude", self.config_dir, [], self.transcript.stem)

    def orca_call(self, area, action, *args, **kwargs):
        if (area, action) == ("worktree", "show"):
            return {"worktree": {"comment": self.comment}}
        if (area, action) == ("worktree", "set"):
            self.comment = args[-1]
            self.events.append(("comment", self.comment))
            return {}
        raise AssertionError((area, action))

    def on_send(self, fake, handle, line):
        self.events.append(("send", line))
        self.simulate(fake, handle, line)
        if "--resume" in line:
            with self.transcript.open("ab") as stream:
                stream.write(b'{"type":"system","subtype":"demo"}\n')

    def run_sweep(self):
        from refresh_memory import Sample
        from refresh_process import find_session_process

        def measure(handle):
            process = find_session_process(handle, self.processes.system())
            return Sample(process, 500 if process and process.pid == self.pid else 250, {"demo-mcp": 20}, False)

        def pressure():
            return 1 if ("deliver", 2) in self.events else 2

        sweep("on", "demo-self", "demo-session", orca=self.fake, pressure=pressure, measurements=measure,
              check=self.eligible, mail_hold=HeldMail(self.events), sleep=lambda _: None, system=self.processes.system())

    def test_메일을_보류하고_재개를_확인한_뒤_메일과_메모리_기록을_남긴다(self):
        # given
        self.fake.list.append(terminal("demo-b", "claude"))

        # when
        self.run_sweep()

        # then
        self.assertEqual(self.fake.sent, [(HANDLE, "/exit"), (HANDLE, self.line())])
        self.assertEqual(self.fake.keystrokes, [])
        self.assertEqual(self.events[:4], [("hold", HANDLE), ("send", "/exit"), ("send", self.line()), ("deliver", 2)])
        self.assertTrue(self.transcript.read_bytes().startswith(self.initial))
        self.assertIn("500 MiB to 250 MiB", self.comment)
        self.assertIn(self.line(), self.comment)
        self.assertTrue(self.comment.endswith("\nPrevious note."))

    def test_재개를_확인하지_못하면_메일을_보류하고_나머지_세션을_건너뛴다(self):
        # given
        self.fake.list.append(terminal("demo-b", "claude"))
        self.resumed_source = None

        # when
        self.run_sweep()

        # then
        self.assertEqual(self.fake.sent, [(HANDLE, "/exit"), (HANDLE, self.line())])
        self.assertNotIn(("deliver", 2), self.events)
        self.assertIn(self.line(), self.comment)
        self.assertIn("2 held messages", self.comment)
        notice = (Path(self.temp.name) / "hei5enbug-agent-setup" / "memory-resume-notices")
        self.assertTrue(any(self.line() in item.read_text() and "2 held messages" in item.read_text() for item in notice.glob("*.txt")))
        self.assertEqual([row["terminal"] for row in logs(self.temp.name)], [HANDLE])

    def test_재시작에_실패해_빈_셸만_남으면_터미널을_닫는다(self):
        # given
        self.fake.list.append(terminal("demo-b", "claude"))
        self.fake.on_send = lambda fake, handle, line: self.simulate(fake, handle, line) if line == "/exit" else None
        self.fake.close = lambda handle: self.fake.list.remove(
            next(item for item in self.fake.list if item["handle"] == handle))

        # when
        self.run_sweep()

        # then
        self.assertEqual(self.fake.screens[HANDLE], SHELL_AFTER_EXIT)
        self.assertEqual([item["handle"] for item in self.fake.terminals()], ["demo-b"])
        self.assertNotIn(("deliver", 2), self.events)
        self.assertEqual([row["terminal"] for row in logs(self.temp.name)], [HANDLE])
