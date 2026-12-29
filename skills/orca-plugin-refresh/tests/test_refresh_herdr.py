"""The refresh applies an installed update to sessions in Herdr terminals, together with those in Orca."""

from __future__ import annotations

import json
import shlex
import subprocess
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from test_orca_plugin_refresh import FINISHED_TURN, RUNNING_TURN, FakeOrca, refresh, setUpModule, tearDownModule, terminal, write_records
from test_refresh_resume import CLAUDE_PATH, HELP, NEW_EXE, SESSION_ID

import refresh_codex_session
import refresh_herdr
import refresh_process
import refresh_questions
import refresh_reload
import refresh_resume
import refresh_sessions

RULE = "─" * 40
EMPTY = f"{RULE}\n❯ \n{RULE}\n  ? for shortcuts"
SHELL = "demo % "
RUN_ID = "c" * 32
ProcessOs = refresh_process.ProcessOs


@pytest.fixture(scope="module", autouse=True)
def isolated_module():
    setUpModule()
    yield
    tearDownModule()


class Core:
    """A Herdr core whose Claude Code sessions react to the commands typed into them."""

    def __init__(self, folder, monkeypatch, name="core"):
        self.folder, self.socket = folder, folder / f"{name}.sock"
        self.terminals: dict[str, dict] = {}
        self.sent: list[tuple[str, str]] = []
        self.runs: list[list[str]] = []
        self.processes: dict[int, dict] = {}
        self.monkeypatch, self.up = monkeypatch, True

    def add(self, address="t1", screen=EMPTY, digest="d", turn=FINISHED_TURN, created=1000, first_process=False, **fields):
        pid = 500 + created
        shell = {"name": "zsh", "pid": pid, "argv": ["/bin/zsh"]}
        agent = {"name": "claude", "pid": pid if first_process else pid + 1, "argv": ["claude"], "cwd": str(self.folder)}
        self.terminals[address] = {
            "address": address, "state": "live", "status": {"state": "idle"}, "created_ms": created, "pid": pid, "name": None,
            "cwd": str(self.folder), "labels": {}, "parent": None, "die_with_parent": False, "status_ms": 0, "screen": screen,
            "argv": ["claude"] if first_process else ["/bin/zsh"], "foreground": agent, "shell": shell, **fields}
        self.processes[agent["pid"]] = {"argv": ["claude", "--model", "demo"], "address": address}
        transcript = self.folder / f"{SESSION_ID[:-1]}{len(self.terminals)}.jsonl"
        write_records(transcript, turn)
        self.mark(address, "startup", digest, transcript)
        return self.handle(address)

    def handle(self, address):
        self.activate()
        return refresh_herdr.handle_for(self.terminals[address])

    def mark(self, address, source, digest, transcript, later=0):
        path = refresh_herdr.core.marker_file(self.handle(address))
        path.parent.mkdir(parents=True, exist_ok=True)
        written = (datetime.now(timezone.utc) + timedelta(seconds=later)).isoformat(timespec="milliseconds")
        path.write_text(json.dumps({"schema": 1, "host": "claude", "root": str(self.folder), "digest": digest, "source": source,
                                    "transcript_path": str(transcript), "written_at": written}))
        self.terminals[address]["transcript"] = transcript

    def activate(self):
        self.monkeypatch.setenv("HC_TERMINAL_SOCKET", str(self.socket))

    def read_json(self, action, *arguments, env=None, timeout=0):
        if not self.up:
            return None
        if action == "ls":
            return {"terminals": [{key: row[key] for key in ("address", "state")} for row in self.terminals.values() if row["state"] == "live"]}
        row = self.terminals.get(arguments[-1])
        return row and ({"text": row["screen"]} if action == "read" else dict(row))

    def run(self, argv, **options):
        words = [word for word in argv[1:] if word != "--json"]
        assert "--force" not in words and "HC_TERMINAL_ID" not in (options.get("env") or {})
        if words[0] == "send":
            self.sent.append((words[1], words[2]))
            self.react(self.terminals[words[1]], words[2])
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        assert set(options) <= {"stdin", "capture_output", "text", "timeout", "check", "cwd", "env"}
        self.runs.append(words)
        return SimpleNamespace(returncode=0, stdout=json.dumps({"address": self.restart(words)}), stderr="")

    def react(self, row, text):
        if text == "/reload-plugins":
            record = {"type": "system", "subtype": "local_command", "content": "Reloaded: 7 plugins", "timestamp": refresh.now()}
            with row["transcript"].open("a") as stream:
                stream.write(json.dumps(record) + "\n")
        elif text == "/compact":
            self.mark(row["address"], "compact", "d", row["transcript"], later=2)
        elif text == "/exit":
            self.processes.pop(row["foreground"]["pid"])
            row.update({"state": "finished"} if row["foreground"]["pid"] == row["pid"] else {"screen": SHELL, "foreground": row["shell"]})
        elif "--resume" in text:
            self.processes[900] = {"argv": shlex.split(text), "address": row["address"]}
            row.update(screen=EMPTY, foreground={"name": "claude", "pid": 900})
            self.mark(row["address"], "resume", "d", row["transcript"], later=2)

    def restart(self, words):
        old = next(row for row in self.terminals.values() if row["state"] == "finished")
        command = words[words.index("--") + 1:]
        labels = dict(words[index + 1].split("=", 1) for index, word in enumerate(words) if word == "--label")
        new = {**old, "address": "t9", "state": "live", "created_ms": 9000, "pid": 900, "labels": labels,
               "name": words[words.index("--name") + 1], "foreground": {"name": "claude", "pid": 900}}
        self.terminals["t9"] = new
        self.processes[900] = {"argv": command, "address": "t9"}
        self.mark("t9", "resume", "d", old["transcript"], later=2)
        return "t9"

    def system(self):
        def arguments(pid):
            item = self.processes.get(pid)
            return item and (item["argv"], {"HC_TERMINAL_ID": item["address"], "HC_TERMINAL_SOCKET": str(self.socket)})

        return ProcessOs(list_processes=lambda: [(pid, "claude") for pid in self.processes], read_args=arguments, exe_path=lambda pid: NEW_EXE,
                         lsof_path=lambda pid: None, exists=lambda path: True, which=lambda name: CLAUDE_PATH, realpath=lambda path: NEW_EXE,
                         version_text=lambda path: None, help_text=lambda path: HELP)


@pytest.fixture
def core(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("ORCA_USER_DATA_PATH", str(tmp_path / "orca"))
    monkeypatch.delenv("ORCA_TERMINAL_HANDLE", raising=False)
    fake = Core(tmp_path, monkeypatch)
    shared = refresh_herdr.herdr_core
    monkeypatch.setattr(shared, "running", lambda env=None: fake.up)
    monkeypatch.setattr(shared, "read_json", fake.read_json)
    monkeypatch.setattr(refresh_herdr.subprocess, "run", fake.run)
    monkeypatch.setattr(refresh_sessions, "POLL_SECONDS", 0)
    monkeypatch.setattr(refresh_process, "ProcessOs", lambda: fake.system())
    monkeypatch.setattr(refresh_reload, "enabled_count", lambda *arguments: 7)
    for name, value in (("POLL", 0), ("EXIT_TIMEOUT", 0.05), ("LATE_EXIT_TIMEOUT", 0.05), ("MARKER_TIMEOUT", 0.05), ("READY_TIMEOUT", 0.05)):
        monkeypatch.setattr(refresh_resume, name, value)
    target = {"digest": "d", "root": str(tmp_path)}
    refresh.save_json(refresh.run_path(RUN_ID), {"run_id": RUN_ID, "hosts": {"claude": target, "codex": target}, "sessions": {}})
    monkeypatch.setattr(refresh, "Orca", orca_down)
    return fake


def orca_down():
    raise refresh.RefreshError("command_missing", "Required command is unavailable: orca.")


def apply(seconds=5):
    return refresh.command_apply(RUN_ID, "auto", [], seconds, spawn=lambda run: 1, sleep=lambda wait: None)


def test_오래된_유휴_세션은_다시_불러오고_압축한_뒤에만_done이다(core):
    """기록과 표식이 각 명령을 확인해야 끝나고, 앱과 주소를 함께 알린다."""
    # given
    core.add(digest="old")
    # when
    result = apply()
    # then
    session = result["sessions"][0]
    assert core.sent == [("t1", "/reload-plugins"), ("t1", "/compact")]
    assert (session["status"], session["completed"], session["app"], session["terminal"]) == ("done", ["reload", "compact"], "herdr", "t1")


def test_Orca를_읽을_수_없어도_Herdr_세션에_적용하고_읽지_못한_앱을_알린다(core):
    """한 앱의 실패가 다른 앱을 막지 않는다."""
    # given
    core.add()
    # when
    result = apply()
    # then
    assert result["ok"] and result["sessions"][0]["status"] == "done"
    assert result["apps"] == {"orca": {"read": False, "reason": "command_missing"}, "herdr": {"read": True}}


def test_두_앱이_모두_켜져_있으면_한_번에_함께_적용한다(core, monkeypatch):
    """각 명령은 자기 앱의 터미널로만 간다."""
    # given
    core.add()
    orca = FakeOrca([terminal("term_demo", "claude")])
    monkeypatch.setattr(refresh, "Orca", lambda: orca)
    # when
    result = apply(seconds=1)
    # then
    assert {session["app"] for session in result["sessions"]} == {"orca", "herdr"}
    assert core.sent == [("t1", "/reload-plugins")] and [handle for handle, _ in orca.sent] == ["term_demo"]


@pytest.mark.parametrize(("fields", "detail"), [
    ({"screen": EMPTY.replace("❯ ", "❯ draft text")}, "unsent_input"),
    ({"status": {"state": "blocked"}}, "agent_blocked"),
    ({"status": {"state": "error"}}, "agent_blocked"),
])
def test_입력_중이거나_사람을_기다리는_세션에는_아무것도_보내지_않는다(core, fields, detail):
    """입력한 글을 지우거나 되돌리지 않고 도우미에게 넘기며, 기한이 되면 그 이유로 건너뛴다."""
    # given
    core.add(**fields)
    # when
    result = apply(seconds=1)
    entry = {**refresh.load_run(RUN_ID)["follow_up"][0], "deadline": time.time() - 1, "status": "pending", "initiator": False}
    refresh.follow_up(refresh_herdr.connect(orca_down), [entry], refresh.load_run(RUN_ID), sleep=lambda wait: None)
    # then
    assert core.sent == [] and result["sessions"][0]["status"] == "deferred"
    assert (entry["status"], entry["detail"], result["sessions"][0]["detail"]) == ("skipped", detail, detail)


def test_입력줄의_제안만_보이는_세션은_비어_있는_것으로_본다(core, monkeypatch):
    """아무것도 치지 않았다는 입력 기록이 있을 때만 화면의 글을 제안으로 본다."""
    # given
    handle = core.add(screen=EMPTY.replace("❯ ", "❯ run the tests"))
    import hashlib
    import refresh_composer_record
    record = {"typed_length": 0, "typed_sha256": refresh_herdr.EMPTY_DIGEST, "suggestion_sha256": hashlib.sha256(b"run the tests").hexdigest()}
    orca = refresh_herdr.connect(orca_down)
    entry = {"handle": handle, "host": "claude"}
    # when
    without = refresh_herdr.input_ready(orca, entry)[0]
    monkeypatch.setattr(refresh_composer_record, "read_composer_record", lambda *arguments: record)
    recorded = refresh_herdr.input_ready(orca, entry)[0]
    # then
    assert (without, recorded) == ("unsent_input", None)


def test_작업_중인_세션은_줄을_세우지_않고_턴이_끝난_뒤에_적용한다(core, monkeypatch):
    """바쁜 세션은 deferred가 되고, 도우미가 hc wait로 기다린 뒤 명령을 보낸다."""
    # given
    handle = core.add(turn=RUNNING_TURN, status={"state": "working"})
    first = apply(seconds=0)
    waits = []

    class Wait:
        def __init__(self, argv, **options):
            waits.append(argv)
            write_records(core.terminals["t1"]["transcript"], FINISHED_TURN)
            core.terminals["t1"]["status"] = {"state": "idle"}

        def wait(self, timeout=None):
            return 0

        def poll(self):
            return 0

    monkeypatch.setattr(refresh_herdr.subprocess, "Popen", Wait)
    monkeypatch.setattr("refresh_follow.install_current", lambda *arguments: True)
    before = list(core.sent)
    entry = {**refresh.load_run(RUN_ID)["follow_up"][0], "deadline": time.time() + 30, "status": "pending", "initiator": False}
    # when
    refresh.follow_up(refresh_herdr.connect(orca_down), [entry], refresh.load_run(RUN_ID), sleep=lambda wait: time.sleep(0.01))
    # then
    assert (first["sessions"][0]["status"], before) == ("deferred", [])
    assert waits[0][:3] == ["hc", "wait", "t1"] and entry["handle"] == handle
    assert core.sent == [("t1", "/reload-plugins")] and entry["status"] == "done"


def test_두_코어의_같은_주소는_서로_다른_표식을_쓴다(core, tmp_path, monkeypatch):
    """코어의 소켓, 주소, 만든 시각이 함께 터미널 하나를 가리킨다."""
    # given
    first = core.add()
    other = Core(tmp_path, monkeypatch, "other")
    second = other.add(digest="other")
    # when
    markers = [refresh.read_marker(handle)["digest"] for handle in (first, second)]
    # then
    assert first != second and markers == ["d", "other"]


@pytest.mark.parametrize("first_process", [True, False])
def test_승인된_재개는_대화와_이름과_라벨을_지키고_새_주소를_알린다(core, first_process):
    """첫 프로세스인 에이전트는 새 터미널에서, 셸 안의 에이전트는 같은 셸에서 같은 대화를 잇는다."""
    # given
    handle = core.add(first_process=first_process, name="lead", labels={"group": "ABC-1"}, parent="t0")
    # when
    result = refresh_resume.run_resume(RUN_ID, [handle], orca=refresh_herdr.connect(orca_down), system=core.system(), sleep=lambda wait: None)
    # then
    session = result["sessions"][0]
    assert result["ok"], session
    address = "t9" if first_process else "t1"
    assert (session["terminal"], core.terminals[address]["name"], core.terminals[address]["labels"]) == (address, "lead", {"group": "ABC-1"})
    if first_process:
        command = core.runs[0]
        assert session["previous_terminal"] == "t1"
        assert command[command.index("--parent") + 1] == "t0" and "--outlive-parent" in command
        assert command[-2:] == ["--resume", core.terminals["t1"]["transcript"].stem]


def test_열려_있던_앱을_잠시_읽지_못해도_세션을_닫힌_것으로_보지_않는다(core):
    """한 번 읽은 앱의 목록이 실패하면 목록 전체를 실패로 보고 다음에 다시 읽는다."""
    # given
    core.add()
    apps = refresh_herdr.connect(orca_down)
    apps.terminals()
    core.up = False
    # when / then
    with pytest.raises(refresh.RefreshError):
        apps.terminals()


def test_Codex_설치_질문은_Herdr_터미널을_이름으로_가리킨다(core, tmp_path, monkeypatch):
    """Orca 밖이라고 하지 않고 주소를 알려 주며, 키를 보내야 하는 선택지는 주지 않는다."""
    # given
    handle = core.add(address="t4")
    rollout = tmp_path / "rollout-demo.jsonl"
    rollout.write_text(json.dumps({"type": "session_meta", "payload": {"id": SESSION_ID, "source": "cli", "cwd": str(tmp_path)}}) + "\n")
    path = refresh_herdr.core.marker_file(handle)
    path.write_text(json.dumps({**json.loads(path.read_text()), "host": "codex", "transcript_path": str(rollout)}))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    gate = refresh.RefreshError("codex_turn_in_progress", "busy", {"rollouts": [str(rollout)], "holders": {}})
    # when
    session = refresh_codex_session.gate_sessions(gate, {}, core.system())[0]
    question = refresh_questions.question_view(refresh_questions.codex_question_record("q1", session))
    # then
    assert (question["terminal"], question["app"], "outside_orca" in question) == ("t4", "herdr", False)
    assert [option["choice"] for option in question["options"]] == ["wait", "skip"]


def test_고아_터미널_정리에는_Herdr_터미널을_넣지_않는다(core, monkeypatch):
    """탭이 없는 Herdr 터미널은 정상 상태다."""
    # given
    import refresh_orphans
    core.add()
    monkeypatch.setattr(refresh_orphans, "Orca", lambda: FakeOrca([]))
    # when
    result = refresh_orphans.run_orphans(RUN_ID)
    # then
    assert not [item for key in result for item in (result[key] if isinstance(result[key], list) else [])]


def test_보류된_명령은_시간_안에_멈추고_다시_시도한다(core, monkeypatch):
    """Herdr가 명령을 붙잡고 있으면 사용자가 치는 글과 함께 제출되기 전에 끊는다."""
    # given
    handle = core.add()

    def held(argv, **options):
        raise subprocess.TimeoutExpired(argv, options["timeout"])

    monkeypatch.setattr(refresh_herdr.subprocess, "run", held)
    monkeypatch.setattr(refresh_herdr.time, "sleep", lambda wait: None)
    # when / then
    with pytest.raises(refresh.RefreshError) as error:
        refresh_herdr.Herdr().send(handle, "/reload-plugins")
    assert error.value.code in refresh.claims.TRANSIENT


def test_메모리_압박_점검은_Herdr_세션도_같은_근거로_기록한다(core, tmp_path):
    """기록만 하고 터미널에는 쓰지 않으며, 점검을 시작한 세션은 뺀다."""
    # given
    handle = core.add(status_ms=1)
    rows = []

    def check(orca, terminal, row, sample, system, now):
        rows.append((terminal["handle"], row))
        return 90, "skipped", ["idle_too_short"], None

    sample = SimpleNamespace(footprint_mib=10, mcp_footprint_mib=0, problem=None)
    # when
    refresh.command_memory_sweep("log", "", "other", orca=refresh_herdr.connect(orca_down), pressure=lambda: 2,
                                 measurements=lambda target: sample, check=check, system=core.system())
    # then
    assert rows == [(handle, {"state": "done", "stateStartedAt": 1})] and core.sent == []
