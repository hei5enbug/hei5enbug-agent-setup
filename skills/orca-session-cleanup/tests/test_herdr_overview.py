"""개요와 정리가 Herdr 세션을 Orca 세션과 함께 다루는지 가짜 코어로 확인한다."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import herdr_sessions as herdr
import session_overview as overview
from test_session_overview import HANDLE_A, NOW_MS, PANE_A, FakeOrca, agent, terminal, worktree

SESSION = "11111111-2222-3333-4444-555555555555"
MIB = 1024 * 1024


class Core:
    """실행 중인 Herdr 코어. 명령을 기록하고 라벨과 삭제를 반영한다."""

    def __init__(self, monkeypatch, folder):
        self.rows: dict[str, dict] = {}
        self.folder, self.calls, self.exits = folder, [], []
        monkeypatch.setattr(herdr.herdr_core, "running", lambda env=None: True)
        monkeypatch.setattr(herdr.herdr_core, "read_json", self.read_json)
        monkeypatch.setattr(herdr.herdr_window, "tab_of", lambda address: None)
        monkeypatch.setattr(herdr.herdr_marker, "identity", lambda shown: shown)
        monkeypatch.setattr(herdr.herdr_marker, "read", lambda shown: shown.get("marker"))
        monkeypatch.setattr(herdr.herdr_session_exit, "exit_agent", self.exit_agent)
        fake = SimpleNamespace(run=self.hc, DEVNULL=subprocess.DEVNULL, SubprocessError=subprocess.SubprocessError)
        for module in (herdr, herdr.herdr_terminals):
            monkeypatch.setattr(module, "subprocess", fake)

    def add(self, address, state="idle", shell=True, message=None, **fields):
        marker = None
        if message is not None:
            path = self.folder / f"{SESSION[:-1]}{len(self.rows)}.jsonl"
            path.write_text(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": message}]}}) + "\n")
            marker = {"host": "claude", "transcript_path": str(path)}
        self.rows[address] = {
            "address": address, "state": "live", "status": {"state": state}, "status_ms": NOW_MS - 120_000, "created_ms": 1000, "pid": 10,
            "foreground": {"name": "claude", "pid": 11 if shell else 10, "cwd": str(self.folder)}, "labels": {}, "parent": None, "name": None,
            "marker": marker, "text": "screen text", **fields}

    def finish(self, address):
        self.rows[address] = {"address": address, "state": "finished", "created_ms": 1000, "name": None, "exit_code": 0, "labels": {}}

    def read_json(self, action, *arguments, env=None, timeout=0):
        if action == "ls":
            return {"terminals": [{"address": row["address"], "state": row["state"]} for row in self.rows.values()]}
        return dict(self.rows[arguments[-1]]) if arguments[-1] in self.rows else None

    def exit_agent(self, address, handoff):
        self.exits.append(address)
        self.rows[address].update(status=None, foreground={"name": "zsh", "pid": 10})
        return True

    def hc(self, argv, **options):
        self.calls.append(argv[1:])
        if argv[1] == "rm":
            del self.rows[argv[2]]
        if argv[1] == "label":
            key, value = argv[3].split("=")
            self.rows[argv[2]]["labels"] = {key: value}
        return SimpleNamespace(returncode=0, stdout="", stderr="")


@pytest.fixture
def core(monkeypatch, tmp_path):
    monkeypatch.delenv("HC_TERMINAL_ID", raising=False)
    return Core(monkeypatch, tmp_path)


def runner(orca):
    def answer(argv):
        if argv[0] == "ps":
            return 0, "10 1 1024\n11 10 2048\n12 11 1024\n99 1 9999\n", ""
        if argv[0] == "git":
            return 128, "", "not a repository"
        return orca(argv)
    return answer


def read(orca, capsys, arguments=(), env=None):
    code = overview.main(list(arguments), runner=runner(orca), now_ms=NOW_MS, env=env or {})
    out = capsys.readouterr()
    return code, json.loads(out.out) if out.out else None, out.err


def one_orca_session():
    return FakeOrca(ps=[worktree("a", [agent(PANE_A)])], terminals=[terminal(HANDLE_A, PANE_A)])


def unreachable():
    return FakeOrca(failures={("worktree", "ps"): (1, "", "runtime not reachable\n")})


def test_한_번_실행으로_두_앱의_세션을_앱_이름과_함께_보여_준다(core, capsys):
    """Herdr 행은 마지막 메시지, 상태가 이어진 시간, 하위 프로세스를 더한 메모리를 갖는다."""
    # given
    core.add("t1", "done", message="All tests pass.")
    # when
    code, data, _ = read(one_orca_session(), capsys)
    # then
    rows = {row["app"]: row for row in data["sessions"]}
    assert code == 0 and rows["orca"]["terminal_handle"] == HANDLE_A
    assert (rows["herdr"]["terminal_handle"], rows["herdr"]["last_assistant_message"], rows["herdr"]["minutes_in_state"], rows["herdr"]["memory_mb"]) == (
        "t1", "All tests pass.", 2, 4)
    assert data["apps"] == {"orca": {"read": True}, "herdr": {"running": True, "read": True}}


def test_Orca를_읽지_못해도_Herdr_세션을_보여_주고_빠진_앱을_알린다(core, capsys):
    """한 앱만 쓰는 사용자도 개요를 받는다."""
    # given
    core.add("t1", message="Done.")
    # when
    code, data, _ = read(unreachable(), capsys)
    # then
    assert code == 0 and [row["app"] for row in data["sessions"]] == ["herdr"]
    assert "runtime not reachable" in data["apps"]["orca"]["reason"] and any("Orca was not read" in item for item in data["warnings"])


def test_두_앱을_모두_읽을_수_없고_저장소도_없으면_종료_코드_2다(core, capsys, monkeypatch):
    """읽은 것이 하나도 없는데 빈 표를 내면 정리할 것이 없다고 오해한다."""
    # given
    monkeypatch.setattr(herdr.herdr_core, "running", lambda env=None: False)
    # when
    code, data, error = read(unreachable(), capsys, ["--cleanup-safe", "--repo", "/tmp/work/none"])
    # then
    assert (code, data) == (2, None) and "runtime not reachable" in error


@pytest.mark.parametrize(("state", "fields", "kind", "actions"), [
    ("blocked", {}, "needs you", ["answer"]),
    ("working", {}, "working", []),
    ("error", {}, "stalled", ["continue", "sleep", "end and clean up"]),
    ("idle", {}, None, ["continue", "sleep", "end and clean up"]),
    ("idle", {"shell": False}, None, ["continue", "end and clean up"]),
])
def test_상태가_분류와_가능한_동작을_정한다(core, capsys, state, fields, kind, actions):
    """사람을 기다리는 세션에는 answer만, 터미널의 첫 프로세스인 에이전트에는 sleep 없는 목록을 준다."""
    # given
    core.add("t1", state, message="Which one?", **fields)
    # when
    row = read(one_orca_session(), capsys)[1]["sessions"][-1]
    # then
    assert (row["class"], row["actions"]) == (kind, actions)


def test_도우미는_일하는_부모_아래에_두고_동작을_제안하지_않는다(core, capsys):
    """부모가 일하는 동안 도우미를 끝내면 부모가 결과를 받지 못한다."""
    # given
    core.add("t1", "working", message="Working.")
    core.add("t2", "idle", message="Waiting.", parent="t1")
    # when
    rows = {row["terminal_handle"]: row for row in read(one_orca_session(), capsys)[1]["sessions"] if row["app"] == "herdr"}
    # then
    assert (rows["t2"]["helper_of"], rows["t2"]["actions"]) == ("t1", [])


def test_현재_세션에는_어떤_동작도_하지_않는다(core, capsys, monkeypatch):
    """HC_TERMINAL_ID가 가리키는 세션은 표에만 보이고, 이름을 직접 넘겨도 거부한다."""
    # given
    core.add("t1", message="Done.")
    monkeypatch.setenv("HC_TERMINAL_ID", "t1")
    # when
    row = read(one_orca_session(), capsys, env={"HC_TERMINAL_ID": "t1"})[1]["sessions"][-1]
    results = [herdr.act(action, "t1", 1000) for action in ("sleep", "end", "remove-finished")]
    # then
    assert (row["is_current"], row["actions"]) == (True, [])
    assert {result["status"] for result in results} == {"kept"} and core.exits == core.calls == []


def test_개요는_아무것도_끝내거나_지우지_않고_끝난_터미널을_한_묶음으로_센다(core, capsys):
    """끝난 터미널은 승인받은 것만 지우고, 주소를 물려받은 다른 터미널은 남긴다."""
    # given
    for address in ("t1", "t2", "t3"):
        core.finish(address)
    # when
    data = read(one_orca_session(), capsys, ["--cleanup-safe"])[1]
    untouched = (list(core.calls), len(core.rows))
    results = [herdr.act("remove-finished", "t1", 1000), herdr.act("remove-finished", "t2", 5)]
    # then
    assert (data["herdr_finished"]["count"], untouched) == (3, ([], 3))
    assert [result["status"] for result in results] == ["removed", "kept"] and set(core.rows) == {"t2", "t3"}


def test_sleep은_대화_ID를_라벨에_남기고_터미널을_열어_둔다(core, capsys):
    """나중에 깨울 때 라벨의 ID로 같은 대화를 잇는다."""
    # given
    core.add("t1", message="Waiting for a review.")
    core.add("t2", message="Done.", shell=False)
    # when
    results = [herdr.act("sleep", address, 1000) for address in ("t1", "t2")]
    # then
    assert [result["status"] for result in results] == ["asleep", "kept"]
    assert core.rows["t1"]["labels"] == {"sleep": results[0]["conversation_id"]} and core.exits == ["t1"]
    sleeping = read(one_orca_session(), capsys)[1]["herdr_sleeping"][0]
    assert (sleeping["address"], sleeping["resume_command"]) == ("t1", f"claude --resume {results[0]['conversation_id']}")


def test_end는_에이전트를_끝낸_뒤_터미널을_닫는다(core):
    """상태가 working이면 아무것도 보내지 않는다."""
    # given
    core.add("t1", message="Done.")
    core.add("t2", "working")
    # when
    results = [herdr.act("end", address, 1000) for address in ("t1", "t2")]
    # then
    assert [result["status"] for result in results] == ["ended", "kept"]
    assert core.exits == ["t1"] and set(core.rows) == {"t2"}


@pytest.fixture
def repository(tmp_path):
    """원격에 합쳐진 worktree 하나를 가진 저장소."""
    git = ["git", "-c", "user.name=demo", "-c", "user.email=demo@example.com", "-c", "commit.gpgsign=false"]
    origin, repo, work = (tmp_path / name for name in ("origin.git", "demo-app", "demo-app-ABC-1"))
    for command in (["init", "-q", "--bare", "-b", "main", str(origin)], ["clone", "-q", str(origin), str(repo)],
                    ["-C", str(repo), "commit", "-q", "--allow-empty", "-m", "demo"], ["-C", str(repo), "push", "-q", "origin", "HEAD:main"],
                    ["-C", str(repo), "remote", "set-head", "origin", "main"],
                    ["-C", str(repo), "worktree", "add", "-q", str(work), "-b", "feature/ABC-1", "origin/main"]):
        subprocess.run([*git, *command], check=True, capture_output=True)
    return repo, work


@pytest.mark.parametrize("installed", [False, True])
def test_Orca_없이도_확인을_통과한_worktree를_정리한다(core, capsys, monkeypatch, repository, installed):
    """Orca가 설치돼 있지만 응답하지 않으면 Orca가 관리하는 worktree일 수 있으므로 지우지 않고 묻는다."""
    # given
    repo, work = repository
    monkeypatch.setattr(overview.shutil, "which", lambda name: "/usr/bin/orca" if installed else None)

    def answer(argv):
        if argv[0] == "lsof":
            return 0, "p1\nn/\n", ""
        return overview.subprocess_runner(argv) if argv[0] == "git" else unreachable()(argv)

    # when
    code = overview.main(["--cleanup-safe", "--repo", str(repo)], runner=answer, now_ms=NOW_MS, env={})
    data = json.loads(capsys.readouterr().out)
    row = next(item for item in data["cleanup"] if item.get("path") == str(work))
    # then
    assert (code, row["decision"], work.exists()) == (0, "ask" if installed else "removed", installed), row["checks"]
