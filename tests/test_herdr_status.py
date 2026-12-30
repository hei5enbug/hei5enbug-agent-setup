"""The worktree status hook in a Herdr terminal: created worktrees and terminals, titles, cleanup, and session exit."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

import test_orca_worktree_cleanup as orca_world
from test_orca_worktree_cleanup import World, git

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
FAKE_HC = '''#!{python}
import json, sys
path = {path!r}
state = json.load(open(path))
arguments = [word for word in sys.argv[1:] if word != "--json"]
with open(path + ".calls", "a") as log:
    log.write(json.dumps(arguments) + "\\n")
rows = state["terminals"]
row = next((item for item in rows if item["address"] == arguments[-1]), None)
def save():
    json.dump(state, open(path, "w"))
if arguments[0] == "ls":
    if state.get("broken"):
        sys.exit(1)
    print(json.dumps({{"terminals": [item for item in rows if item["state"] == "live"]}}))
elif arguments[0] == "get":
    if row is None:
        sys.exit(3)
    print(json.dumps(row))
elif arguments[0] == "read":
    print(json.dumps({{"text": next(item for item in rows if item["address"] == arguments[-1])["screen"]}}))
elif arguments[0] == "send":
    target = next(item for item in rows if item["address"] == arguments[1])
    target.update(target.pop("after_exit"))
    save()
elif arguments[0] == "kill":
    row["state"] = "finished"
    save()
elif arguments[0] == "rm":
    rows.remove(row)
    save()
'''
FAKE_APP = '''#!{python}
import json, sys
path = {path!r}
state = json.load(open(path))
with open(path + ".calls", "a") as log:
    log.write(json.dumps(["app", *sys.argv[1:]]) + "\\n")
if state.get("window") is None:
    print("no Herdr window", file=sys.stderr)
    sys.exit(2)
print(json.dumps(state["window"] if sys.argv[1] == "ls" else {{}}))
'''


def terminal(address: str, folder: object, created: int = 1000, **fields) -> dict:
    pid = 900000 + created
    return {"address": address, "name": None, "state": "live", "status": None, "pid": pid, "created_ms": created,
            "cwd": str(folder), "foreground": {"name": "zsh", "pid": pid, "cwd": str(folder)}, "screen": "demo % ", **fields}


class HerdrWorld(World):
    def __init__(self, base: Path):
        super().__init__(base)
        self.sockets = Path(tempfile.mkdtemp(prefix="hc", dir="/tmp"))
        self.core = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.core.bind(str(self.sockets / "core.sock"))
        self.core.listen(64)
        self.herdr = base / "herdr.json"
        self.seed(terminal("t1", self.repo, status={"state": "working"}))
        for name, text in (("hc", FAKE_HC), ("herdr-app", FAKE_APP)):
            program = self.work / "fake-bin" / name
            program.write_text(text.format(python=sys.executable, path=str(self.herdr)))
            program.chmod(0o755)
            # macOS checks a new program file on its first run, which can outlast the hook's limit on a busy machine.
            subprocess.run([str(program), "ls"], capture_output=True, check=False)
        Path(f"{self.herdr}.calls").unlink()
        self.env = {key: value for key, value in self.env.items() if not key.startswith("ORCA_")}
        self.env |= {"ORCA_TERMINAL_HANDLE": "", "HC_TERMINAL_ID": "t1", "HC_TERMINAL_SOCKET": str(self.sockets / "core.sock")}

    def seed(self, *terminals: dict, **fields) -> None:
        self.herdr.write_text(json.dumps({"terminals": list(terminals), **fields}))

    def herdr_state(self) -> dict:
        return json.loads(self.herdr.read_text())

    def add(self, row: dict) -> None:
        state = self.herdr_state()
        self.herdr.write_text(json.dumps({**state, "terminals": [*state["terminals"], row]}))

    def addresses(self) -> set[str]:
        return {row["address"] for row in self.herdr_state()["terminals"]}

    def herdr_calls(self) -> list[list[str]]:
        log = Path(f"{self.herdr}.calls")
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def start(self, row: dict, command: str = "hc run --bg") -> None:
        """세션이 만든 터미널 하나를 훅에 알린다."""
        self.add(row)
        self.fire("PostToolUse", command, response={"address": row["address"], "state": "live"})

    def merged_worktree(self, name: str = "feature/ABC-1") -> Path:
        created = (self.work / "demo-herdr").resolve()
        assert self.git_tool("worktree", "add", str(created), "-b", name, "main", registered=True).returncode == 0
        return created

    def finish(self) -> None:
        assert self.git_tool("push", "origin", "main").returncode == 0
        self.wait_run()
        self.end_turn(registered=True)

    def close(self) -> None:
        super().close()
        self.core.close()
        shutil.rmtree(self.sockets)


@pytest.fixture
def world(tmp_path):
    instance = HerdrWorld(tmp_path)
    yield instance
    instance.close()


def test_병합된_워크트리와_브랜치를_지우고_다음_프롬프트에서_알린다(world):
    """Herdr에서도 세션이 만든 끝난 워크트리와 로컬 브랜치가 사라지고 결과를 한 번 알린다."""
    # given
    created = world.merged_worktree()
    # when
    world.finish()
    shown = world.fire("UserPromptSubmit", prompt="next", registered=True).output
    # then
    assert not created.exists() and not git(world.repo, "branch", "--list", "feature/ABC-1")
    assert "Herdr cleanup: Removed" in json.dumps(shown, ensure_ascii=False)
    assert not world.calls()


@pytest.mark.parametrize("obstacle", ["uncommitted", "unmerged", "agent", "process", "unreadable", "user_shell"])
def test_검사를_하나라도_통과하지_못한_워크트리는_이유와_함께_남는다(world, obstacle):
    """커밋하지 않은 파일, 병합하지 않은 커밋, 열린 에이전트나 사용자의 셸, 실행 중인 프로세스, 읽을 수 없는 목록이면 지우지 않는다."""
    # given
    created = world.merged_worktree()
    if obstacle == "uncommitted":
        (created / "new.txt").write_text("x")
    elif obstacle == "unmerged":
        (created / "new.txt").write_text("x")
        git(created, "add", "-A")
        git(created, "-c", "user.name=Demo", "-c", "user.email=demo@example.com", "commit", "-qm", "Work")
    elif obstacle == "agent":
        world.add(terminal("t5", created, 5, status={"state": "idle"}))
    elif obstacle == "user_shell":
        world.add(terminal("t6", created, 6))
    elif obstacle == "process":
        world.processes.append(subprocess.Popen(["sleep", "60"], cwd=created))
    else:
        world.herdr.write_text(json.dumps({**world.herdr_state(), "broken": True}))
    # when
    world.finish()
    # then
    assert created.exists()
    kept = [entry for entry in world.result()["entries"].values() if entry.get("state") == "kept"]
    assert len(kept) == 1 and kept[0]["reason"]
    assert {"agent": "t5", "user_shell": "t6"}.get(obstacle, "t1") in world.addresses()


def test_세션이_만든_빈_셸은_닫고_워크트리를_지운다(world):
    """기록한 셸이 빈 프롬프트에 있으면 닫은 뒤 워크트리를 정리한다."""
    # given
    created = world.merged_worktree()
    world.start(terminal("t7", created, 7))
    # when
    world.finish()
    # then
    assert "t7" not in world.addresses() and not created.exists()
    assert ["kill", "t7"] in world.herdr_calls() and ["rm", "t7"] in world.herdr_calls()


def test_주소가_같아도_만든_시각이_다른_터미널은_닫지_않는다(world):
    """코어가 다시 켜져 같은 주소를 다른 터미널이 쓰면 건드리지 않고 기록만 버린다."""
    # given
    world.start(terminal("t7", world.repo, 7))
    world.seed(terminal("t1", world.repo), terminal("t7", world.repo, 8))
    # when
    world.end_turn(registered=True)
    # then
    assert "t7" in world.addresses()
    assert world.terminal_records() == []


@pytest.mark.parametrize("state", ["running", "typed", "kept"])
def test_쓰고_있거나_사용자에게_남긴_셸은_닫지_않는다(world, state):
    """명령이 돌거나 입력한 글이 있거나 답변에서 알려 준 터미널은 그대로 둔다."""
    # given
    row = terminal("t7", world.repo, 7, name="web")
    if state == "running":
        row["foreground"]["pid"] = 5
    if state == "typed":
        row["screen"] = "demo % make te"
    world.start(row)
    # when
    world.end_turn(last_assistant_message="See terminal web." if state == "kept" else "done", registered=True)
    # then
    assert "t7" in world.addresses()


def test_끝난_명령의_터미널은_세션이_요청할_때만_지운다(world):
    """출력을 읽기 전에 사라지지 않게 턴 끝에는 남기고, close-terminal로 닫는다."""
    # given
    world.start(terminal("t7", world.repo, 7, name="checks"))
    state = world.herdr_state()
    state["terminals"][-1]["state"] = "finished"
    world.herdr.write_text(json.dumps(state))
    world.end_turn(registered=True)
    before = world.addresses()
    # when
    done = world.terminal_action("close-terminal", "checks")
    # then
    assert "t7" in before and done.returncode == 0, done.stderr
    assert "t7" not in world.addresses()


def with_tool_turn(world) -> str:
    path = world.work / "session.jsonl"
    rows = [
        {"type": "user", "message": {"role": "user", "content": "fix it"}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "u1", "name": "Bash", "input": {"command": "ls"}}]}},
    ]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return str(path)


@pytest.mark.parametrize("window", [None, {"spaces": [{"id": "s1", "tabs": [{"id": "b2", "panes": [{"terminal": "t1"}]}]}]}])
def test_창이_열려_있을_때만_탭_이름을_한_번_요청한다(world, window):
    """창이 없으면 알림도 오류도 없고, 있으면 이 세션의 탭 번호가 든 명령을 준다."""
    # given
    world.herdr.write_text(json.dumps({**world.herdr_state(), "window": window}))
    transcript = with_tool_turn(world)
    # when
    first = world.fire("Stop", transcript_path=transcript, registered=True)
    again = world.fire("Stop", transcript_path=transcript, registered=True)
    # then
    assert (first.code, again.code, first.error) == (0, 0, "")
    assert ("tab.rename --id b2" in json.dumps(first.output)) is (window is not None)
    assert "tab.rename" not in json.dumps(again.output)


def test_지은_탭_이름을_기억해_다음_프롬프트에_보여_준다(world):
    """이 세션의 탭에 붙인 이름만 기억한다."""
    # given
    window = {"spaces": [{"id": "s1", "tabs": [{"id": "b2", "panes": [{"terminal": "t1"}]}, {"id": "b3", "panes": []}]}]}
    world.herdr.write_text(json.dumps({**world.herdr_state(), "window": window}))
    # when
    world.fire("PostToolUse", 'herdr-app do tab.rename --id b3 --name "Other tab"', response={})
    other = world.fire("UserPromptSubmit", prompt="x").output
    world.fire("PostToolUse", 'herdr-app do tab.rename --id b2 --name "ABC-1 export"', response={})
    own = world.fire("UserPromptSubmit", prompt="x").output
    # then
    assert "Other tab" not in json.dumps(other) and "ABC-1 export" in json.dumps(own)


def test_이_세션이_연_빈_공간은_워크트리와_함께_닫는다(world):
    """워크트리를 위해 연 공간에 터미널이 남지 않았을 때만 닫는다."""
    # given
    created = world.merged_worktree()
    window = {"spaces": [{"id": "s4", "tabs": []}, {"id": "s5", "tabs": []}]}
    world.herdr.write_text(json.dumps({**world.herdr_state(), "window": window}))
    world.fire("PostToolUse", f"herdr-app do space.new --name demo --folder {created}", response={"space": "s4", "tab": "b9"})
    # when
    world.finish()
    # then
    closed = [call for call in world.herdr_calls() if call[:3] == ["app", "do", "space.close"]]
    assert not created.exists() and [call[4] for call in closed] == ["s4"]


def test_Orca_터미널에서는_Herdr_명령을_실행하지_않는다(world):
    """두 앱의 명령이 섞이지 않는다."""
    # given
    orca = {"HC_TERMINAL_ID": "", "ORCA_TERMINAL_HANDLE": "term_demo_a", "ORCA_USER_DATA_PATH": str(world.work / "data")}
    # when
    for event in ("UserPromptSubmit", "Stop"):
        world.fire(event, prompt="x", env=orca, registered=True)
    world.wait_run()
    # then
    assert world.herdr_calls() == []


def test_두_변수가_모두_없으면_파이썬을_시작하지_않는다(tmp_path):
    """Orca도 Herdr도 아닌 세션의 비용은 그대로다."""
    # given
    marker = tmp_path / "python-started"
    interpreter = tmp_path / "python3"
    interpreter.write_text(f"#!/bin/sh\ntouch {marker}\n")
    interpreter.chmod(0o755)
    environment = {"PATH": f"{tmp_path}:/usr/bin:/bin", "HOME": str(tmp_path)}
    # when
    for terminal_id in ("", "t1"):
        done = subprocess.run(["sh", str(SCRIPTS / "hook_python.sh"), "orca_status_hook.py"], input="{}", text=True,
                              env={**environment, "HC_TERMINAL_ID": terminal_id}, capture_output=True)
        assert done.returncode == 0
        # then
        assert marker.exists() is bool(terminal_id)


COMPOSER = "──────────\n❯ \n──────────"


@pytest.mark.parametrize(("case", "ended", "remains"), [
    ("first_process", True, True), ("shell", True, True), ("shell_handoff", True, False),
    ("draft", False, True), ("dialog", False, True),
])
def test_끝난_세션은_빈_입력줄에서만_종료하고_종료를_확인한다(world, case, ended, remains):
    """에이전트가 첫 프로세스면 끝난 터미널이, 아니면 셸 프롬프트가 종료의 증거다."""
    # given
    row = terminal("t1", world.repo, status={"state": "idle"}, screen=COMPOSER)
    row["foreground"] = {"name": "claude", "pid": 5}
    row["after_exit"] = ({"state": "finished"} if case == "first_process" else
                         {"status": None, "screen": "demo % ", "foreground": {"name": "zsh", "pid": row["pid"]}})
    if case == "draft":
        row["screen"] = COMPOSER.replace("❯ ", "❯ draft text")
    if case == "dialog":
        row["status"] = {"state": "blocked"}
    world.seed(row)
    arguments = ["--handoff-owned"] if case == "shell_handoff" else []
    # when
    done = subprocess.run([sys.executable, "-B", "-c", (
        f"import sys; sys.path.insert(0, {str(SCRIPTS)!r}); import herdr_session_exit as e; e.IDLE_SECONDS = {3 if case in ('draft', 'dialog') else 30}; "
        f"sys.exit(0 if e.exit_agent('t1', {bool(arguments)}) else 1)")],
        env={**os.environ, **world.env}, capture_output=True, text=True, timeout=40)
    # then
    assert (done.returncode == 0) is ended, done.stderr
    assert ("t1" in world.addresses()) is remains
    assert (["send", "t1", "/exit"] in world.herdr_calls()) is ended


def test_모의_환경은_Orca_테스트와_같은_저장소를_쓴다():
    """두 앱의 정리 규칙을 같은 조건에서 비교한다."""
    # given / when / then
    assert issubclass(HerdrWorld, orca_world.World)


def start_session(world, **environment):
    """세션 시작 훅을 실행하고, 남긴 표식과 문맥을 돌려준다."""
    transcript = world.work / "started.jsonl"
    transcript.write_text("")
    event = {"hook_event_name": "SessionStart", "session_id": "s9", "cwd": str(world.repo), "transcript_path": str(transcript), "source": "startup"}
    env = {**os.environ, **world.env, "CLAUDE_CODE_ENTRYPOINT": "cli", "CLAUDE_PLUGIN_OPTION_HOST_SETTINGS": "report",
           "CLAUDE_CONFIG_DIR": str(world.work / "claude"), "CODEX_HOME": str(world.work / "codex"), **environment}
    env = {key: value for key, value in env.items() if key != "PLUGIN_ROOT"}
    done = subprocess.run([sys.executable, "-B", str(SCRIPTS / "session_context.py")], input=json.dumps(event), text=True,
                          capture_output=True, env=env, timeout=30)
    folder = world.state_dir / "hei5enbug-agent-setup" / "herdr-terminals"
    markers = [json.loads(path.read_text()) for path in folder.glob("*.json")] if folder.is_dir() else []
    return markers, json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"]


def test_대화형_세션은_자기_Herdr_터미널의_표식을_남긴다(world):
    """표식은 코어의 소켓, 주소, 만든 시각을 담아 다른 코어의 같은 주소와 구별되고, 문맥은 Herdr 규칙을 한 줄로 알린다."""
    # given / when
    markers, context = start_session(world)
    # then
    marker = markers[0]
    assert (len(markers), marker["terminal"], marker["created_ms"], marker["host"]) == (1, "t1", 1000, "claude")
    assert marker["socket"].endswith("core.sock") and marker["transcript_path"].endswith("started.jsonl")
    assert "herdr-sessions.md" in context


def test_자식_실행은_Herdr_표식을_남기지_않는다(world):
    """role runner가 터미널 주소를 뺀 환경으로 시작한 자식은 부모의 표식을 덮어쓰지 않는다."""
    # given
    child = {"HC_TERMINAL_ID": "", "HEI5ENBUG_ASSIGNED_ROLE": "scout"}
    # when
    markers, context = start_session(world, **child)
    # then
    assert markers == [] and "herdr-sessions.md" not in context
